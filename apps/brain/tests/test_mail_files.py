"""#768 B3: files on mail and Teams messages (plan §10 rows "Files and URLs"
and "Attachment revisions"). Synthetic content only."""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fixtures.build_office_fixtures import build_docx, build_xlsx, docx_paragraph

from brain.intake import mail_copies, message_files
from brain.intake.ingest import file_note
from brain.intake.message_files import inspect_untrusted
from brain.intake.retract import retract_intake_item
from brain.read.office import read_xlsx

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PDF = (FIXTURES / "licensing-approval-procedure.pdf").read_bytes()
TENANT = "tenant-b3"
BOX = "buyer@example.test"
EMP = "00000000-0000-4000-8000-0000000000a1"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
FAKE_CREDENTIAL = "password: Synthetic-B3-" + "x7Q2" * 3


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buf.getvalue()


def _png(width: int, height: int) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def _sheet(value: int) -> bytes:
    return build_xlsx([["Item", "Qty"], ["Mug 12oz", str(value)]])


HOSTILE: dict[str, tuple[str, bytes]] = {
    "spoofed": ("invoice.pdf", _png(10, 10)),
    "nested": ("bundle.zip", _zip({"inner.zip": _zip({"a.txt": b"hello"})})),
    "macro": (
        "costing.xlsx",
        _zip({"[Content_Types].xml": b"<x/>", "xl/vbaProject.bin": b"\x00" * 64}),
    ),
    "password_office": (
        "locked.xlsx",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512,
    ),
    "password_pdf": ("locked.pdf", PDF.replace(b"%%EOF", b"/Encrypt 5 0 R\n%%EOF", 1)),
    "oversized_image": ("huge.png", _png(20_000, 20_000)),
    "executable": ("tools.zip", _zip({"setup.exe": b"MZ" + b"\x00" * 64})),
    "credential": ("notes.docx", build_docx(docx_paragraph(FAKE_CREDENTIAL))),
}
EXPECTED_GAP = {
    "spoofed": message_files.GAP_TYPE_MISMATCH,
    "nested": message_files.GAP_NESTED,
    "macro": message_files.GAP_ACTIVE,
    "password_office": message_files.GAP_ENCRYPTED,
    "password_pdf": message_files.GAP_ENCRYPTED,
    "oversized_image": message_files.GAP_OVERSIZED_IMAGE,
    "executable": message_files.GAP_ACTIVE,
    "credential": message_files.GAP_SECRET,
}


class FakeGraph:
    """Graph attachments for synthetic messages; records every request."""

    def __init__(self) -> None:
        self.files: dict[str, list[tuple[str, str, bytes | str]]] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "graph.microsoft.com", "no arbitrary external fetch"
        path = unquote(request.url.path)
        msg_id = path.split("/messages/", 1)[1].split("/", 1)[0]
        files = self.files[msg_id]
        if path.endswith("/attachments"):
            value = [
                {
                    "id": aid,
                    "name": name,
                    "isInline": False,
                    "@odata.type": "#microsoft.graph.referenceAttachment"
                    if isinstance(body, str)
                    else "#microsoft.graph.fileAttachment",
                }
                for aid, name, body in files
            ]
            return httpx.Response(200, json={"value": value})
        aid = path.split("/attachments/", 1)[1].split("/", 1)[0]
        body = next(b for a, _, b in files if a == aid)
        if isinstance(body, str):
            return httpx.Response(200, json={"sourceUrl": body})
        return httpx.Response(200, content=body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture(autouse=True)
def _reset(db: Any) -> None:
    db.execute(
        "TRUNCATE cmap.mail_occurrence, cmap.mailbox_freshness, cmap.mail_folder_cursor, "
        "cmap.intake_item, cmap.intake_thread, cmap.message_file"
    )
    db.commit()


def _message(db: Any, pid: str, thread: str, at: datetime) -> tuple[str, tuple]:
    item_id = mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX,
        provider_id=pid,
        internet_id=f"<{pid}@example.test>",
        thread_key=thread,
        sender="vendor@example.test",
        subject="synthetic",
        sent_at=at,
        body_text="see attached",
        folder_id="inbox",
        allowed_employee_ids=[EMP],
        observed_at=at,
        raw={"hasAttachments": True},
    )
    row = db.execute(
        "SELECT id::text, origin, external_id, thread_key, raw FROM cmap.intake_item WHERE id = %s",
        (item_id,),
    ).fetchone()
    db.commit()
    return item_id, row


def _source_live(db: Any, source_id: str) -> bool:
    return db.execute(
        "SELECT retracted_at IS NULL FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()[0]


def test_isolate_untrusted_content(db: Any, storage: Any) -> None:
    for case, (name, data) in HOSTILE.items():
        assert inspect_untrusted(name, data).gap == EXPECTED_GAP[case], case
    assert inspect_untrusted("procedure.pdf", PDF).kind == "pdf"

    graph = FakeGraph()
    _, row = _message(db, "m-hostile", "conv-hostile", T0)
    graph.files["m-hostile"] = [
        (f"a-{case}", name, data) for case, (name, data) in HOSTILE.items()
    ] + [
        ("a-link", "phish.pdf", "https://evil.example.test/payload.pdf"),
        ("a-good", "procedure.pdf", PDF),
    ]
    with graph.client() as client:
        counts = message_files.capture_message(db, client, row)
    db.commit()

    assert counts == {"ready": 1, "gap": len(HOSTILE) + 1, "retry": 0, "skipped": 0}
    # Only the safe file was stored; hostile bytes never reached storage.
    assert len(storage.objects) == 1 and next(iter(storage.objects.values())) == PDF
    gaps = dict(
        db.execute(
            "SELECT file_ref, gap_reason FROM cmap.message_file WHERE status = 'gap'"
        ).fetchall()
    )
    assert gaps["a-link"] == message_files.GAP_EXTERNAL
    assert gaps["a-credential"] == message_files.GAP_SECRET
    # The credential file leaves no name, hash or bytes behind.
    assert db.execute(
        "SELECT name_key, sha256 FROM cmap.message_file WHERE file_ref = 'a-credential'"
    ).fetchone() == (None, None)
    # Every request went to Graph; the external link was never requested.
    assert all(r.url.host == "graph.microsoft.com" for r in graph.requests)
    assert not any("evil" in str(r.url) for r in graph.requests)
    # The message is marked captured and the gaps are visible to the Brain.
    assert db.execute(
        "SELECT files_scanned_at IS NOT NULL FROM cmap.intake_item WHERE id = %s::uuid",
        (row[0],),
    ).fetchone()[0]
    note = file_note({"read": 1, "gaps": sorted(set(gaps.values()))})
    assert note and "could not be read" in note and "secret" in note

    # Teams: an external link is a gap and is never fetched.
    refs = message_files.teams_files(
        {
            "attachments": [
                {
                    "id": "t1",
                    "contentType": "reference",
                    "name": "x.pdf",
                    "contentUrl": "https://evil.example.test/x.pdf",
                }
            ]
        }
    )
    assert [r.gap for r in refs] == [message_files.GAP_EXTERNAL]


def test_revision_and_copy_access(db: Any, storage: Any) -> None:
    v1, v2 = _sheet(100), _sheet(250)
    graph = FakeGraph()
    _, orig = _message(db, "m-orig", "conv-a", T0)
    _, fwd = _message(db, "m-fwd", "conv-b", T0 + timedelta(hours=1))
    _, rev = _message(db, "m-rev", "conv-a", T0 + timedelta(hours=2))
    graph.files["m-orig"] = [("x1", "PO 4471 costing.xlsx", v1)]
    graph.files["m-fwd"] = [("x2", "PO 4471 costing.xlsx", v1)]
    graph.files["m-rev"] = [("x3", "PO 4471 costing.xlsx", v2)]
    with graph.client() as client:
        for row in (orig, fwd, rev):
            message_files.capture_message(db, client, row)
            db.commit()

    files = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT message_ref, source_id::text, revision_of::text FROM cmap.message_file"
        ).fetchall()
    }
    s_orig, _ = files[orig[2]]
    s_fwd, _ = files[fwd[2]]
    s_rev, rev_of = files[rev[2]]
    # Forwarded identical bytes: one stored file, one parent link per message.
    assert s_orig == s_fwd and s_rev != s_orig
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.source_parent_link WHERE source_id = %s::uuid "
            "AND retracted_at IS NULL",
            (s_orig,),
        ).fetchone()[0]
        == 2
    )
    # The changed spreadsheet in the same conversation is linked as a revision.
    assert rev_of == s_orig
    # Cell citation for the changed value.
    chunks = read_xlsx(v2)
    cited = [c for c in chunks if "250" in c.text]
    assert cited and cited[0].locator.get("range") and cited[0].locator.get("sheet")

    # Revoking the original keeps the forwarded copy's access.
    retract_intake_item(db, "email", orig[2])
    db.commit()
    assert _source_live(db, s_orig)
    # Revoking the last copy retracts the file everywhere.
    retract_intake_item(db, "email", fwd[2])
    db.commit()
    assert not _source_live(db, s_orig)
    assert _source_live(db, s_rev)


def _thread_source(db: Any, thread: str) -> str:
    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('transcript', 'synthetic thread', %s, %s, 1) RETURNING id::text",
        (f"test/{thread}.txt", f"sha-{thread}"),
    ).fetchone()[0]
    db.execute(
        "UPDATE cmap.intake_thread SET source_id = %s::uuid "
        "WHERE origin = 'email' AND thread_key = %s",
        (sid, thread),
    )
    if not db.execute(
        "SELECT 1 FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = %s",
        (thread,),
    ).fetchone():
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, source_id) "
            "VALUES ('email', %s, %s::uuid)",
            (thread, sid),
        )
    db.commit()
    return sid


def _quarantined(db: Any, source_id: str) -> bool:
    return db.execute(
        "SELECT visibility_scope = 'quarantined' FROM cmap.source WHERE id = %s",
        (source_id,),
    ).fetchone()[0]


def test_quarantined_thread_takes_its_files_unless_another_copy_is_live(
    db: Any, storage: Any
) -> None:
    from brain.intake.retract import quarantine_or_revoke_source

    graph = FakeGraph()
    _, a = _message(db, "q-a", "conv-qa", T0)
    _, b = _message(db, "q-b", "conv-qb", T0 + timedelta(hours=1))
    _, c = _message(db, "q-c", "conv-qc", T0 + timedelta(hours=2))
    graph.files["q-a"] = [("y1", "shared.xlsx", _sheet(7))]
    graph.files["q-b"] = [("y2", "shared.xlsx", _sheet(7))]
    graph.files["q-c"] = [("y3", "only.xlsx", _sheet(9))]
    with graph.client() as client:
        for row in (a, b, c):
            message_files.capture_message(db, client, row)
            db.commit()
    files = dict(
        db.execute(
            "SELECT message_ref, source_id::text FROM cmap.message_file"
        ).fetchall()
    )
    ta, tb, tc = (_thread_source(db, t) for t in ("conv-qa", "conv-qb", "conv-qc"))

    # Only copy lives in a quarantined thread: the file is quarantined too.
    quarantine_or_revoke_source(db, tc, "b1_no_mailbox_copy")
    db.commit()
    assert _quarantined(db, files[c[2]])
    # Same file still carried by a live thread: it stays usable.
    quarantine_or_revoke_source(db, ta, "b1_no_mailbox_copy")
    db.commit()
    assert not _quarantined(db, files[a[2]])
    # Last live carrier quarantined: the file goes with it.
    quarantine_or_revoke_source(db, tb, "b1_no_mailbox_copy")
    db.commit()
    assert _quarantined(db, files[b[2]])


def test_file_captured_on_already_quarantined_thread_is_quarantined(
    db: Any, storage: Any
) -> None:
    from brain.intake.retract import quarantine_or_revoke_source

    graph = FakeGraph()
    _, q_mail = _message(db, "q-pre", "conv-q-pre", T0)
    _, live_mail = _message(db, "live-pre", "conv-live-pre", T0 + timedelta(minutes=5))
    _, q_shared = _message(db, "q-shared", "conv-q-pre", T0 + timedelta(minutes=10))
    tq = _thread_source(db, "conv-q-pre")
    _thread_source(db, "conv-live-pre")
    quarantine_or_revoke_source(db, tq, "b1_no_mailbox_copy")
    db.commit()

    # Exclusive file on an already-quarantined thread is born quarantined and never queued.
    graph.files["q-pre"] = [("z1", "exclusive.xlsx", _sheet(42))]
    # Shared bytes carried by a live unquarantined thread stay usable even if also seen on a quarantined thread.
    shared_bytes = _sheet(88)
    graph.files["live-pre"] = [("z2", "shared2.xlsx", shared_bytes)]
    graph.files["q-shared"] = [("z3", "shared2.xlsx", shared_bytes)]

    with graph.client() as client:
        message_files.capture_message(db, client, q_mail)
        message_files.capture_message(db, client, live_mail)
        message_files.capture_message(db, client, q_shared)
        db.commit()

    by_msg = dict(
        db.execute(
            "SELECT message_ref, source_id::text FROM cmap.message_file"
        ).fetchall()
    )
    assert _quarantined(db, by_msg[q_mail[2]])
    assert not _quarantined(db, by_msg[live_mail[2]])
    assert by_msg[q_shared[2]] == by_msg[live_mail[2]]
    queued = {
        r[0]
        for r in db.execute(
            "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'read_source'"
        ).fetchall()
    }
    assert by_msg[q_mail[2]] not in queued
    assert by_msg[live_mail[2]] in queued

    # Reverse order: quarantined copy arrives first, then a live un-ingested thread
    # carries the same bytes -> file is unquarantined and queued for reading.
    _, q_first = _message(db, "q-first", "conv-q-pre", T0 + timedelta(minutes=15))
    _, live_pending = _message(db, "live-pending", "conv-pending-no-src", T0 + timedelta(minutes=20))
    _, q_after_pending = _message(db, "q-after-pend", "conv-q-pre", T0 + timedelta(minutes=25))
    rev_bytes = _sheet(99)
    pend_bytes = _sheet(123)
    graph.files["q-first"] = [("z4", "rev.xlsx", rev_bytes)]
    graph.files["live-pending"] = [("z5", "rev.xlsx", rev_bytes), ("z6", "pend.xlsx", pend_bytes)]
    graph.files["q-after-pend"] = [("z7", "pend.xlsx", pend_bytes)]
    with graph.client() as client:
        message_files.capture_message(db, client, q_first)
        db.commit()
        rev_sid = db.execute(
            "SELECT source_id::text FROM cmap.message_file WHERE message_ref = %s",
            (q_first[2],),
        ).fetchone()[0]
        assert _quarantined(db, rev_sid)
        message_files.capture_message(db, client, live_pending)
        message_files.capture_message(db, client, q_after_pending)
        db.commit()
    assert not _quarantined(db, rev_sid)
    pend_sid = db.execute(
        "SELECT source_id::text FROM cmap.message_file WHERE file_ref = 'z6'"
    ).fetchone()[0]
    assert not _quarantined(db, pend_sid)
    queued_after = {
        r[0]
        for r in db.execute(
            "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'read_source'"
        ).fetchall()
    }
    assert rev_sid in queued_after and pend_sid in queued_after
