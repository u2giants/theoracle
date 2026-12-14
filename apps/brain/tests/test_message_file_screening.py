"""Offline regression tests for attachment collection and preflight screening."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from unittest.mock import MagicMock

import httpx
import pytest
from PIL import Image

from brain import graph_ms
from brain.intake import message_files
from brain.read import pipeline, vision

SECRET = "password: Synthetic-B3-" + "x7Q2" * 3


def test_screens_text_and_every_archive_member():
    text = b"normal content\n" * 400_000 + SECRET.encode()
    assert (
        message_files.inspect_untrusted("notes.txt", text).gap
        == message_files.GAP_SECRET
    )

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("notes.txt", text)
    assert (
        message_files.inspect_untrusted("notes.zip", archive.getvalue()).gap
        == message_files.GAP_SECRET
    )


def test_local_ocr_screens_images_before_storage_and_provider_calls(monkeypatch):
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "white").save(buffer, format="PNG")
    data = buffer.getvalue()
    monkeypatch.setattr(message_files, "local_image_text", lambda _: SECRET)
    conn = MagicMock()
    storage = MagicMock()
    monkeypatch.setattr(pipeline.storage_mod, "get_storage", storage)
    result = message_files.store_file(
        conn,
        "email",
        "message",
        "thread",
        message_files.FileRef("img", "inline", "scan.png"),
        "scan.png",
        data,
    )
    assert result == {"status": "gap", "reason": message_files.GAP_SECRET}
    storage.assert_not_called()

    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = (
        "source",
        "image",
        "scan.png",
        "scan.png",
        None,
        None,
        datetime.now(UTC),
        "email",
        "full",
        "attachment",
        None,
    )
    monkeypatch.setattr(pipeline, "get_pool", lambda: pool)
    monkeypatch.setattr(
        pipeline.storage_mod, "get_storage", lambda: MagicMock(download=lambda _: data)
    )
    monkeypatch.setattr(pipeline, "set_read_state", MagicMock())
    withheld = MagicMock()
    monkeypatch.setattr(pipeline, "withhold_secret_file", withheld)
    provider = MagicMock()
    monkeypatch.setattr(vision, "_post_chat", provider)
    pipeline.handle_read_source({"payload": {"source_id": "source"}})
    withheld.assert_called_once_with(conn, "source", reason=message_files.GAP_SECRET)
    provider.assert_not_called()


def test_reads_later_attachment_pages_and_inline_files():
    def handler(request):
        second_page = request.url.params.get("page") == "2"
        body = {
            "value": [
                {
                    "id": "two" if second_page else "one",
                    "name": "notes.txt",
                    "isInline": second_page,
                    "@odata.type": "#microsoft.graph.fileAttachment",
                }
            ]
        }
        if not second_page:
            body["@odata.nextLink"] = str(request.url.copy_with(query=b"page=2"))
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        refs = message_files.mail_files(client, "buyer@example.test", "id")
    assert [(ref.file_ref, ref.surface) for ref in refs] == [
        ("one", "attachment"),
        ("two", "inline"),
    ]


def test_attachment_paging_never_contacts_a_different_host():
    handler = MagicMock(
        return_value=httpx.Response(
            200,
            json={"value": [], "@odata.nextLink": "https://example.test/attachments"},
        )
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(graph_ms.GraphPagingError):
            message_files.mail_files(client, "buyer@example.test", "id")
    handler.assert_called_once()


def test_stale_sweep_row_cannot_fetch_or_capture_files():
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    client = MagicMock()
    result = message_files.capture_message(conn, client, ("stale-item",))
    assert result == {"ready": 0, "gap": 0, "retry": 0}
    client.get.assert_not_called()


def test_ocr_runs_an_in_memory_command_for_each_image_frame(monkeypatch):
    from brain.read import local_image

    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "white").save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=[Image.new("RGB", (12, 12), "black")],
    )
    run = MagicMock(
        side_effect=[
            MagicMock(stdout=b"first frame"),
            MagicMock(stdout=b"second frame"),
        ]
    )
    monkeypatch.setattr(local_image.subprocess, "run", run)
    assert (
        local_image.local_image_text(buffer.getvalue()) == "first frame\nsecond frame"
    )
    for request in run.call_args_list:
        assert request.args[0][:3] == ["tesseract", "stdin", "stdout"]
        assert request.kwargs["input"].startswith(b"\x89PNG")


def test_attachment_jobs_share_the_intake_spend_cap(monkeypatch):
    from brain.intake import ingest

    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchall.return_value = [
        ("oversize", 5),
        ("fits", 2),
        ("no_room_left", 3),
    ]
    monkeypatch.setattr(ingest, "get_pool", lambda _: pool)
    monkeypatch.setattr(ingest, "_threads", lambda *args, **kwargs: [])
    monkeypatch.setattr(ingest, "intake_spend_cap", lambda _: 0.04)
    monkeypatch.setattr(ingest, "estimated_usd_per_thread_passage", lambda *args: 0.01)
    queue = MagicMock()
    monkeypatch.setattr(ingest, "insert_job", queue)

    counts = ingest.run(MagicMock(), "email", None, run_gate=False)
    queue.assert_called_once_with(conn, "read_source", {"source_id": "fits"})
    assert counts["estimated_usd"] == 0.02
    assert counts["stopped_at_cap"] is True


def test_denied_primary_copy_uses_the_next_mailbox(monkeypatch):
    denied = "denied@example.test"
    allowed = "allowed@example.test"
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = ("email", "message", "thread", {})
    monkeypatch.setattr(
        message_files, "_mail_copies", lambda *_: [(denied, "one"), (allowed, "two")]
    )
    stored = MagicMock(return_value={"status": "created"})
    monkeypatch.setattr(message_files, "store_file", stored)

    def handler(request):
        if allowed not in request.url.path:
            return httpx.Response(403)
        if request.url.path.endswith("/attachments"):
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "a",
                            "name": "notes.txt",
                            "isInline": True,
                            "@odata.type": "#microsoft.graph.fileAttachment",
                        }
                    ]
                },
            )
        return httpx.Response(200, content=b"safe attachment")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        counts = message_files.capture_message(conn, client, ("stale-item",))
    assert counts == {"ready": 1, "gap": 0, "retry": 0}
    assert stored.call_args.args[-2:] == ("notes.txt", b"safe attachment")


def test_attachment_date_uses_local_evidence_without_a_model(monkeypatch):
    from datetime import date

    from brain.read import dates

    local_date = date(2026, 9, 1)
    monkeypatch.setattr(dates, "file_metadata_date", lambda *_: local_date)
    model = MagicMock()
    monkeypatch.setattr(dates, "document_text_date", model)
    assert dates.resolve_source_date(
        routed_kind="pdf",
        data=b"pdf",
        chunks=[({}, "test content")],
        stored_date=None,
        stored_origin=None,
        uploaded_at=datetime.now(UTC),
        settings=MagicMock(),
        allow_model=False,
    ) == (local_date, dates.ORIGIN_FILE_META)
    model.assert_not_called()


def test_ocr_reads_a_single_frame_jpeg(monkeypatch):
    from brain.read import local_image

    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "white").save(buffer, format="JPEG")
    run = MagicMock(return_value=MagicMock(stdout=b"jpeg text"))
    monkeypatch.setattr(local_image.subprocess, "run", run)
    assert local_image.local_image_text(buffer.getvalue()) == "jpeg text"
    run.assert_called_once()
