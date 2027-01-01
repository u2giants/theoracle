"""The bridge records verified content and distinguishes collection from search."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import psycopg
import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain.intake import clickup_docs, clickup_files, collect, graph_chats
from brain.meetings.sweep import stage_recall_transcript
from brain.read import image, pdf, vision
from brain.read.attachment_relevance import EXTRACTED_PDF_SUFFIX
from ops import intake_bridge
from ops.intake_adapter import Message


@pytest.mark.parametrize("origin", ["mail", "teams_chat", "clickup_private_task", "teams_meeting"])
def test_credential_spans_removed_from_all_revisions(ops_db, origin):
    external = uuid4().hex
    item = intake_bridge.publish(ops_db, Message(
        origin, external, "SKU T-204 password: sample-pass PO 583221", "test", "test",
        author="Authorization: Bearer test-token",
        raw_meta={"api_key": "fake-key", "po": "583221", "note": "sample-pass"},
    ))
    body, meta = ops_db.execute(
        "SELECT body_text, raw_meta FROM ops.evidence_revision WHERE evidence_id = %s", (item,),
    ).fetchone()
    assert body == "SKU T-204 [credential redacted] PO 583221"
    assert meta == {"api_key": "[credential redacted]", "po": "583221", "note": "[credential redacted]"}
    assert ops_db.execute(
        "SELECT span_text, said_by FROM ops.evidence_span WHERE evidence_id = %s", (item,),
    ).fetchall() == [(body, "[credential redacted]")]
    assert ops_db.execute(
        "SELECT raw_display_allowed FROM ops.evidence_access(%s, NULL)", (item,),
    ).fetchone() == (False,)


def test_uploaded_workbook_and_email_attachment_eligibility(ops_db):
    data = b"SKU,password,PO\nT-204,246810,583221\n"
    for origin, verdict in ((None, None), ("email", "does_not_explain"), ("email", "explains_operations")):
        source = str(uuid4())
        ops_db.execute(
            "INSERT INTO cmap.source (id, kind, title, original_filename, storage_path, sha256, bytes, "
            "origin, read_state, visibility_scope) VALUES (%s, 'text', 'fixture', 'fixture.csv', "
            "'fixture.csv', %s, %s, %s, 'read', 'workspace')",
            (source, source, len(data), origin),
        )
        ops_db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}', 'flattened spreadsheet', 3)", (source,),
        )
        if verdict:
            ops_db.execute(
                "INSERT INTO cmap.intake_item (origin, external_id, thread_key, body_text, content_hash) "
                "VALUES ('email', %s, %s, 'eligible context', %s)", (source, source, source),
            )
            ops_db.execute(
                "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, parent_type, parent_id, "
                "surface, locator) VALUES (%s, 'email', 'workspace', 'message', %s, 'attachment', "
                "jsonb_build_object('email_file_text', %s::text))", (source, source, verdict),
            )
        row = ops_db.execute(collect._SOURCE_LOOKUP + " WHERE s.id = %s", (source,)).fetchone()
        collect._publish_source(ops_db, row, data)
        entries = ops_db.execute(
            "SELECT w.typed_cells_json FROM ops.sheet_row w JOIN ops.evidence_item i "
            "ON i.id = w.workbook_item_id WHERE i.external_id = %s", (f"source:{source}",),
        ).fetchall()
        assert entries == ([] if verdict == "does_not_explain" else [
            ({"1": "T-204", "2": "[credential redacted]", "3": 583221},),
        ])
        assert ops_db.execute(
            "SELECT count(*) FROM ops.evidence_span s JOIN ops.evidence_item i ON i.id = s.evidence_id "
            "WHERE i.external_id = %s", (f"source:{source}",),
        ).fetchone() == (0,)


def test_clickup_nested_page_dispositions():
    def respond(request):
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "page_listing":
            return httpx.Response(200, json=[{"id": "parent", "pages": [
                {"id": "read"}, {"id": "denied"}, {"id": "failed"},
            ]}])
        if name == "pages":
            return httpx.Response(200, json=[{"id": "parent", "content": "Parent"}])
        if name == "read":
            return httpx.Response(200, json={"id": "read", "content": "PO 583221"})
        return httpx.Response(403 if name == "denied" else 404)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        tree = clickup_docs.collect_doc_tree(client, "workspace", {"id": "doc"})
    assert tree.outcomes() == {"parent": "read", "read": "read", "denied": "denied", "failed": "failed"}


def test_clickup_unsupported_attachment_revision_resumes_without_downloading(ops_db, monkeypatch):
    workspace = uuid4().hex
    candidate = clickup_files.AttachmentCandidate(
        workspace_id=workspace, provider_id="file", surface="task",
        parent_type="task", parent_id="test", task_id="test", filename="file.unknown",
        url="https://attachments.clickup.com/file", visibility_scope="workspace",
        locator={"file_version": "revision-1"},
    )
    calls = []

    def download(*args, **kwargs):
        calls.append(1)
        return b"placeholder", {}

    monkeypatch.setattr(clickup_files, "safe_download_attachment", download)
    with httpx.Client() as client:
        for _ in range(2):
            result = clickup_files.ingest_attachment_candidate(ops_db, client, candidate)
            assert result["status"] == "skipped_unsupported"
    assert calls == [1]
    assert ops_db.execute(
        "SELECT r.raw_meta->>'disposition' FROM ops.evidence_revision r JOIN ops.evidence_item i "
        "ON i.id = r.evidence_id WHERE i.origin = 'intake_receipt' AND i.external_id = %s",
        (f"clickup_attachment:{workspace}:file:revision-1",),
    ).fetchall() == [("unsupported",)]


def test_graph_chat_replay_reads_direct_and_group_with_stale_previews(ops_db):
    now = datetime.now(UTC)
    previous = (now - timedelta(days=1)).isoformat()
    identifiers = {f"19:{uuid4()}@thread.v2": kind for kind in ("oneOnOne", "group")}

    def respond(request):
        if request.url.path.endswith("/chats"):
            return httpx.Response(200, json={"value": [
                {"id": chat_id, "chatType": kind, "lastMessagePreview": {"createdDateTime": previous}}
                for chat_id, kind in identifiers.items()
            ]})
        chat_id = request.url.path.split("/")[-2]
        return httpx.Response(200, json={"value": [{
            "id": chat_id.split("@")[0][3:], "createdDateTime": now.isoformat(),
            "messageType": "message", "from": {"user": {"id": "test"}},
            "body": {"content": "PO 583221 moved."},
        }]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        stats = graph_chats.Stats()
        threads = graph_chats.collect(client, [("test@invalid.example", "")],
                                      now - timedelta(hours=1), stats, replay_after="")
    assert stats.replayed == len(threads) == 2
    graph_chats.store(ops_db, threads, commit=False)
    for thread in threads:
        assert ops_db.execute(
            "SELECT usable_for_reasoning, raw_display_allowed FROM ops.evidence_item i "
            "CROSS JOIN LATERAL ops.evidence_access(i.id, NULL) WHERE external_id = %s",
            (thread.items[0].external_id,),
        ).fetchone() == (True, False)


def test_pdf_and_image_gaps_stay_with_the_respective_concurrent_read(ops_db, monkeypatch):
    def pdf_read(*args, locator, **kwargs):
        if locator["page"] == 2:
            raise vision.VisionError("timeout")
        return {"page_text": "SKU T-204 password: secret-pass PO 583221"}

    def image_read(*args, **kwargs):
        raise vision.VisionError("timeout")

    monkeypatch.setattr(pdf, "visual_read", pdf_read)
    monkeypatch.setattr(image, "visual_read", image_read)
    monkeypatch.setattr(image, "check_image_bounds", lambda *args, **kwargs: None)

    def read_pages():
        with vision.collect_read_notes() as notes:
            chunks = pdf._read_pages([pdf._Page(n, "", b"synthetic", True) for n in (1, 2, 3)], None)
        return [c.locator["page"] for c in chunks], notes, [c.text for c in chunks]

    def read_image():
        with vision.collect_read_notes() as notes:
            return image.read_image(b"synthetic"), notes

    with ThreadPoolExecutor(2) as pool:
        pages, picture = pool.submit(read_pages), pool.submit(read_image)
        numbers, page_notes, text = pages.result()
        chunks, image_notes = picture.result()
    assert numbers == [1, 3]
    assert [note["locator"] for note in page_notes] == [{"page": 2}]
    item = intake_bridge.publish(ops_db, Message(
        "workspace_doc", uuid4().hex, "\n".join(text), "pdf", "pdf",
    ))
    body = ops_db.execute("SELECT body_text FROM ops.evidence_revision WHERE evidence_id = %s",
                          (item,)).fetchone()[0]
    assert "secret-pass" not in body and "PO 583221" in body
    assert chunks == []
    assert [note["locator"] for note in image_notes] == [{"image": True}]


def test_oversized_pdf_coverage_keeps_the_uninspected_pages(ops_db):
    source = str(uuid4())
    ops_db.execute(
        "INSERT INTO cmap.source (id, kind, title, original_filename, storage_path, sha256, bytes, "
        "origin, read_state, visibility_scope, provider_item_type) VALUES (%s, 'text', 'fixture', "
        "'fixture.pdf', %s, %s, 20, 'clickup', 'read', 'workspace', 'attachment')",
        (source, f"fixture{EXTRACTED_PDF_SUFFIX}", source),
    )
    ops_db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, jsonb_build_object('page', 1), 'PO 583221', 2)", (source,),
    )
    ops_db.execute(
        "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, parent_type, parent_id, "
        "surface, locator) VALUES (%s, 'clickup', 'workspace', 'task', 'test', 'attachment', "
        "jsonb_build_object('extracted_from_oversized_pdf', true, 'page_count', 7, 'pages_inspected', 1))",
        (source,),
    )
    row = ops_db.execute(collect._SOURCE_LOOKUP + " WHERE s.id = %s", (source,)).fetchone()
    collect._publish_source(ops_db, row, None)
    assert ops_db.execute(
        "SELECT upstream_count, held_count FROM ops.coverage_window "
        "WHERE connector = 'clickup_private_file' AND scope_key = %s", (f"source:{source}",),
    ).fetchall() == [(7, 1)]


def test_recall_duplicate_delivery_records_one_arrived_transcript(ops_dsn):
    text = f"Speaker: PO {uuid4().hex} is in review."
    first = stage_recall_transcript(text, "Bot completion")
    second = stage_recall_transcript(text, "Transcript completion")
    assert not first["duplicate"] and second["duplicate"]
    sid = first["candidate_id"]
    try:
        with psycopg.connect(ops_dsn) as conn:
            collect._reconcile_recall_transcripts(conn)
            collect._reconcile_recall_transcripts(conn)
            assert conn.execute(
                "SELECT r.raw_meta->>'disposition', r.body_text FROM ops.evidence_revision r "
                "JOIN ops.evidence_item i ON i.id = r.evidence_id "
                "WHERE i.origin = 'intake_receipt' AND i.external_id = %s",
                (f"recall_transcript:{sid}",),
            ).fetchall() == [("arrived", "")]
            assert conn.execute(
                "SELECT upstream_count, held_count FROM ops.coverage_window "
                "WHERE connector = 'recall_transcript' AND scope_key = %s", (sid,),
            ).fetchall() == [(1, 0)]
    finally:
        with psycopg.connect(ops_dsn) as conn:
            conn.execute("DELETE FROM cmap.transcript_candidate WHERE id = %s", (sid,))
            conn.execute("DELETE FROM ops.coverage_window WHERE scope_key = %s", (sid,))
            conn.execute("DELETE FROM ops.evidence_item WHERE external_id = %s", (f"recall_transcript:{sid}",))
