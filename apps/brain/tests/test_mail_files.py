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
def _spend_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.config import get_settings

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _text_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about the files; tests/test_email_files.py covers the check."""
    from brain.intake import email_files

    monkeypatch.setattr(email_files, "judge_file", lambda *a: (True, email_files.READ))


@pytest.fixture(autouse=True)
def _reset(db: Any) -> None:
    db.execute(
        "TRUNCATE cmap.mail_occurrence, cmap.mailbox_freshness, cmap.mail_folder_cursor, "
        "cmap.intake_item, cmap.intake_thread, cmap.message_file CASCADE"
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

    assert counts.pop("passages") >= 1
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
    graph.files["m-fwd"] = [("x2", "Renamed costing.xlsx", v1)]
    graph.files["m-rev"] = [("x3", "PO 4471 costing.xlsx", v2)]
    with graph.client() as client:
        for row in (rev, fwd, orig):  # the sweep reads newest mail first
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
    assert len(storage.objects) == 2  # the renamed copy left no stray object
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.source_parent_link WHERE source_id = %s::uuid "
            "AND retracted_at IS NULL",
            (s_orig,),
        ).fetchone()[0]
        == 2
    )
    # The changed spreadsheet in the same conversation is linked as a revision,
    # never the other way round.
    assert rev_of == s_orig and files[orig[2]][1] is None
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


def _capture(db: Any, graph: FakeGraph, *rows: tuple) -> None:
    with graph.client() as client:
        for row in rows:
            message_files.capture_message(db, client, row)


def _file_source(db: Any, message_ref: str) -> str:
    return db.execute(
        "SELECT source_id::text FROM cmap.message_file WHERE message_ref = %s", (message_ref,)
    ).fetchone()[0]


def _scanned(db: Any, item_id: str) -> bool:
    done = db.execute(
        "SELECT files_scanned_at IS NOT NULL FROM cmap.intake_item WHERE id = %s::uuid",
        (item_id,),
    ).fetchone()[0]
    db.commit()
    return done


def test_quarantine_ends_with_the_last_usable_carrier(db: Any, storage: Any) -> None:
    """#1661: a link from a quarantined conversation never keeps a file in use."""
    from brain.intake.retract import quarantine_or_revoke_source

    graph = FakeGraph()
    _, a = _message(db, "u-a", "conv-ua", T0)
    _, b = _message(db, "u-b", "conv-ub", T0 + timedelta(hours=1))
    for row, pid in ((a, "u-a"), (b, "u-b")):
        graph.files[pid] = [(f"f-{pid}", "shared.xlsx", _sheet(31))]
        _capture(db, graph, row)
    sid = _file_source(db, a[2])
    # The forward's conversation is not assembled yet; its copy still counts.
    quarantine_or_revoke_source(db, _thread_source(db, "conv-ua"), "b1_no_mailbox_copy")
    db.commit()
    assert not _quarantined(db, sid) and _source_live(db, sid)
    retract_intake_item(db, "email", b[2])
    db.commit()
    assert _quarantined(db, sid) and not _source_live(db, sid)


@pytest.mark.parametrize(
    ("other", "hidden"),
    [
        (None, True),
        ("assembled", False),
        ("unassembled", False),
        ("rebuilding", False),
        ("clickup", False),
        ("clickup_quarantined", True),
        ("quarantined", True),
        ("private", True),
        ("secret", True),
        ("withdrawn", True),
    ],
)
def test_quarantined_file_stays_hidden_without_a_usable_carrier(
    db: Any, storage: Any, other: str | None, hidden: bool
) -> None:
    """#1661: only a carrier staff may see keeps a quarantined conversation's file."""
    from brain.intake.retract import quarantine_or_revoke_source
    from brain.visibility import upsert_parent_link

    graph = FakeGraph()
    _, a = _message(db, "q-a", "conv-qa", T0)
    rows = [(a, "q-a")]
    if other not in (None, "clickup", "clickup_quarantined"):
        b_id, b = _message(db, "q-b", "conv-qb", T0)
        rows.append((b, "q-b"))
    for row, pid in rows:
        graph.files[pid] = [(f"f-{pid}", "same.xlsx", _sheet(41))]
        _capture(db, graph, row)
    sid = _file_source(db, a[2])
    if other in ("assembled", "rebuilding", "quarantined"):
        thread_b = _thread_source(db, "conv-qb")
        if other == "rebuilding":
            db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s::uuid", (thread_b,))
        elif other == "quarantined":
            quarantine_or_revoke_source(db, thread_b, "b1_no_mailbox_copy")
            assert not _quarantined(db, sid)  # the first conversation still carries it
    elif other in ("clickup", "clickup_quarantined"):
        scope = "quarantined" if other == "clickup_quarantined" else "workspace"
        upsert_parent_link(
            db, source_id=sid, origin="clickup", workspace_id="w", parent_type="task",
            parent_id="t1", surface="task", locator={"acl": {"scope": scope}},
        )
    elif other == "private":
        db.execute("UPDATE cmap.intake_item SET restricted_review = true WHERE id = %s", (b_id,))
    elif other == "secret":
        db.execute("UPDATE cmap.intake_item SET drop_reason = 'secret' WHERE id = %s", (b_id,))
    elif other == "withdrawn":
        retract_intake_item(db, "email", b[2])
    quarantine_or_revoke_source(db, _thread_source(db, "conv-qa"), "b1_no_mailbox_copy")
    db.commit()
    assert _quarantined(db, sid) is hidden
    assert _source_live(db, sid) is not hidden
    if other == "unassembled":
        quarantine_or_revoke_source(db, _thread_source(db, "conv-qb"), "b1_no_mailbox_copy")
        db.commit()
        assert _quarantined(db, sid) and not _source_live(db, sid)


@pytest.mark.parametrize("carrier", ["clickup", "upload"])
def test_mail_never_takes_a_file_something_else_holds(
    db: Any, storage: Any, carrier: str
) -> None:
    from brain.intake.retract import quarantine_or_revoke_source
    from brain.visibility import upsert_parent_link

    graph = FakeGraph()
    _, a = _message(db, "h-a", "conv-ha", T0)
    _, b = _message(db, "h-b", "conv-hb", T0)
    for row, pid in ((a, "h-a"), (b, "h-b")):
        graph.files[pid] = [(f"f-{pid}", "held.xlsx", _sheet(77))]
        _capture(db, graph, row)
    sid = _file_source(db, a[2])
    if carrier == "clickup":
        upsert_parent_link(
            db, source_id=sid, origin="clickup", workspace_id="w", parent_type="task",
            parent_id="t1", surface="task",
        )
    else:
        db.execute("UPDATE cmap.source SET origin = NULL WHERE id = %s::uuid", (sid,))
    quarantine_or_revoke_source(db, _thread_source(db, "conv-ha"), "b1_no_mailbox_copy")
    retract_intake_item(db, "email", b[2])
    db.commit()
    assert not _quarantined(db, sid) and _source_live(db, sid)


def test_withdrawal_during_a_download_wins(db: Any, storage: Any) -> None:
    import psycopg

    from brain.config import get_settings

    graph = FakeGraph()
    item_id, row = _message(db, "race", "conv-race", T0)
    graph.files["race"] = [("r1", "late.xlsx", _sheet(5))]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/$value"):
            with psycopg.connect(get_settings().database_url) as other:
                other.execute("SET lock_timeout = '5s'")
                retract_intake_item(other, "email", row[2])
                other.commit()
        return graph.handler(request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        counts = message_files.capture_message(db, client, row)
    assert counts["ready"] == 0
    assert db.execute("SELECT count(*) FROM cmap.message_file").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM cmap.source").fetchone()[0] == 0
    assert storage.list() == []


def test_replaced_file_is_read_and_a_shared_old_version_stays(db: Any, storage: Any) -> None:
    """#2052: new bytes under one file id are a new source, not an overwrite."""
    graph = FakeGraph()
    a_id, a = _message(db, "v-a", "conv-va", T0)
    _, b = _message(db, "v-b", "conv-vb", T0)
    graph.files["v-a"] = [("same-id", "plan.xlsx", _sheet(61))]
    graph.files["v-b"] = [("other-id", "plan.xlsx", _sheet(61))]
    _capture(db, graph, a, b)
    old = _file_source(db, a[2])
    graph.files["v-a"] = [("same-id", "plan.xlsx", _sheet(62))]
    _capture(db, graph, a)
    new = _file_source(db, a[2])
    assert new != old and _source_live(db, new)
    assert _source_live(db, old) and _file_source(db, b[2]) == old
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'read_source' AND payload->>'source_id' = %s",
        (new,),
    ).fetchone()[0] == 1
    retract_intake_item(db, "email", b[2])
    db.commit()
    assert not _source_live(db, old) and _source_live(db, new)


def test_restored_message_gets_its_files_back(db: Any, storage: Any) -> None:
    graph = FakeGraph()
    item_id, row = _message(db, "back", "conv-back", T0)
    graph.files["back"] = [("b1", "again.xlsx", _sheet(6))]
    _capture(db, graph, row)
    sid = _file_source(db, row[2])
    retract_intake_item(db, "email", row[2])
    db.commit()
    assert not _source_live(db, sid)
    with graph.client() as client:
        assert message_files.sweep(db, client)["messages"] == 0
        db.execute(
            "UPDATE cmap.intake_item SET retracted_at = NULL, suppress_recollect = false "
            "WHERE id = %s::uuid",
            (item_id,),
        )
        db.commit()
        assert message_files.sweep(db, client)["ready"] == 1
        assert _source_live(db, sid)
        assert message_files.sweep(db, client)["messages"] == 0


def test_every_page_and_an_alternate_copy_are_read(db: Any, storage: Any) -> None:
    item_id, row = _message(db, "gone-copy", "conv-copy", T0)
    db.execute(
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id, "
        "folder_id, allowed_employee_ids, first_seen_at, last_verified_at) VALUES "
        "(%s, 'second@example.test', 'good-copy', %s, 'inbox', %s::uuid[], %s, %s)",
        (TENANT, item_id, [EMP], T0, T0 - timedelta(days=1)),
    )
    db.commit()
    kind = "#microsoft.graph.fileAttachment"

    def handler(request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        if "gone-copy" in path:
            return httpx.Response(404)
        if path.endswith("/$value"):
            return httpx.Response(200, content=_sheet(1 if "/p1/" in path else 2))
        second = request.url.params.get("page") == "2"
        aid = "p2" if second else "p1"
        body: dict[str, Any] = {"value": [{"id": aid, "name": f"{aid}.xlsx", "@odata.type": kind}]}
        if not second:
            body["@odata.nextLink"] = f"{message_files.GRAPH}{path[len('/v1.0'):]}?page=2"
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        counts = message_files.capture_message(db, client, row)
    assert counts["ready"] == 2 and counts["gap"] == 0
    assert _scanned(db, item_id)


def test_corrupt_archive_is_a_gap_and_its_siblings_are_kept(db: Any, storage: Any) -> None:
    good = _zip({"notes.txt": b"approved by the factory " * 40})
    at = good.index(b"notes.txt") + len("notes.txt")
    corrupt = good[:at] + b"\xff" * 12 + good[at + 12 :]
    assert inspect_untrusted("bad.zip", corrupt).gap == message_files.GAP_UNREADABLE
    graph = FakeGraph()
    item_id, row = _message(db, "m-corrupt", "conv-corrupt", T0)
    graph.files["m-corrupt"] = [("c1", "ok.xlsx", _sheet(3)), ("c2", "bad.zip", corrupt)]
    with graph.client() as client:
        counts = message_files.capture_message(db, client, row)
    assert (counts["ready"], counts["gap"]) == (1, 1) and _scanned(db, item_id)


def test_whole_file_is_screened_for_credentials() -> None:
    secret = message_files.GAP_SECRET
    late = "\n".join(f"line {n * 7919 % 1000003}" for n in range(500_000)).encode()
    late += b"\n" + FAKE_CREDENTIAL.encode()
    assert inspect_untrusted("notes.txt", late).gap == secret
    assert inspect_untrusted("notes.zip", _zip({"a.txt": late})).gap == secret
    # Word splits one word across runs.
    split = "<w:p><w:r><w:t>pass</w:t></w:r><w:r><w:t>word: Synthetic-x7Q2x7Q2</w:t></w:r></w:p>"
    assert inspect_untrusted("split.docx", build_docx(split)).gap == secret
    assert inspect_untrusted("fine.zip", _zip({"a.pdf": PDF})).gap is None


def test_recovery_asks_for_the_ids_oracle_stores(db: Any) -> None:
    item_id, _ = _message(db, "imm-1", "conv-imm", T0)
    db.execute("UPDATE cmap.intake_item SET raw = '{}'::jsonb WHERE id = %s::uuid", (item_id,))
    db.commit()
    asked: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.headers.get("Prefer"))
        if request.url.params.get("page") == "2":
            return httpx.Response(200, json={"value": [{"id": "imm-1"}]})
        nxt = f"{message_files.GRAPH}/users/x/messages?page=2"
        return httpx.Response(200, json={"value": [], "@odata.nextLink": nxt})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        flagged = message_files.mark_mail_with_files(db, client, BOX, "2026-12-01T00:00:00Z")
    assert flagged == 1 and asked == ['IdType="ImmutableId"'] * 2


def test_recovered_older_mail_is_parked_until_it_is_released(db: Any) -> None:
    cutoff = datetime.fromisoformat(message_files.PARK_BEFORE)
    ids = {}
    for pid, at in (("old", cutoff - timedelta(minutes=1)), ("new", cutoff)):
        ids[pid], _ = _message(db, pid, f"conv-{pid}", at)
    db.execute("UPDATE cmap.intake_item SET raw = '{}'::jsonb")
    db.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"value": [{"id": "old"}, {"id": "new"}]})

    def waiting() -> set[str]:
        return {r[0] for r in db.execute(message_files._PENDING_SQL, (10,)).fetchall()}

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        since = "2026-10-24T00:00:00Z"
        assert message_files.mark_mail_with_files(db, client, BOX, since) == 2
        assert waiting() == {ids["new"]}
        # A second mailbox or a second run does not take it out of the park.
        assert message_files.mark_mail_with_files(db, client, BOX, since) == 0
    db.execute(
        "UPDATE cmap.intake_item SET files_scanned_at = NULL WHERE files_scanned_at = %s",
        (message_files.PARKED_AT,),
    )
    assert waiting() == {ids["new"], ids["old"]}


def test_mail_with_only_pasted_pictures_is_read_from_the_cutoff(db: Any) -> None:
    new = datetime(2026, 12, 26, tzinfo=UTC)
    for pid, at, text in (
        ("pic-new", new, "please see [cid:image001.png@01] thanks"),
        ("pic-old", T0, "please see [cid:image001.png@01] thanks"),
        ("no-pic", new, "thanks"),
    ):
        item_id, _ = _message(db, pid, f"conv-{pid}", at)
        db.execute(
            "UPDATE cmap.intake_item SET raw = jsonb_build_object('hasAttachments', false, "
            "'body', jsonb_build_object('content', %s::text)) WHERE id = %s::uuid",
            (text, item_id),
        )
    rows = db.execute(message_files._PENDING_INLINE_SQL, (10,)).fetchall()
    assert [r[2] for r in rows] == ["<pic-new@example.test>"]


@pytest.mark.parametrize("failure", ["token", 401, 503])
@pytest.mark.parametrize("down", [True, False])
def test_an_outage_never_uses_up_a_files_attempts(
    db: Any, storage: Any, failure: str | int, down: bool
) -> None:
    """#1831: an outage stops the sweep; one bad file does not."""
    graph = FakeGraph()
    for n in range(2):
        _message(db, f"out-{n}", f"conv-out-{n}", T0 + timedelta(hours=n))
        graph.files[f"out-{n}"] = [(f"o{n}", f"f{n}.xlsx", _sheet(700 + n))]

    def fail(request: httpx.Request) -> httpx.Response:
        if failure == "token":
            raise httpx.ConnectError("sign-in is down", request=request)
        return httpx.Response(int(failure))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sites/root"):
            return fail(request) if down else httpx.Response(200, json={"id": "root"})
        if request.url.path.endswith("/$value") and (down or "out-1" in request.url.path):
            return fail(request)
        return graph.handler(request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        report = message_files.sweep(db, client)
    recorded = db.execute("SELECT status FROM cmap.message_file ORDER BY status").fetchall()
    if down:
        assert report["deferred"] == "GraphUnavailableError"
        assert recorded == [] and report["messages"] == 0
    else:
        assert "deferred" not in report
        assert recorded == [("gap",), ("ready",)]


def test_sweep_stops_at_the_spend_cap(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.config import get_settings

    graph = FakeGraph()
    for n in range(3):
        _message(db, f"cap-{n}", f"conv-cap-{n}", T0 + timedelta(hours=n))
        graph.files[f"cap-{n}"] = [(f"k{n}", f"f{n}.xlsx", _sheet(900 + n))]
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "0.000001")
    get_settings.cache_clear()
    with graph.client() as client:
        first = message_files.sweep(db, client)
        assert (first["messages"], first["stopped"]) == (1, "spend_cap")
        assert message_files.sweep(db, client)["messages"] == 1  # always moves on
        monkeypatch.delenv("BRAIN_INTAKE_MAX_USD")
        get_settings.cache_clear()
        assert message_files.sweep(db, client)["stopped"] == "no_spend_cap"


def test_captured_file_reopens_a_dropped_thread_with_its_name(db: Any, storage: Any) -> None:
    from brain.intake.gate import _load_gate_candidates

    graph = FakeGraph()
    _, row = _message(db, "re-1", "conv-re", T0)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict) "
        "VALUES ('email', 'conv-re', 'dropped')"
    )
    db.commit()
    graph.files["re-1"] = [("n1", "PO 4471 costing.xlsx", _sheet(12))]
    _capture(db, graph, row)
    (cand,) = _load_gate_candidates(db, origin="email")
    assert "[Attached files: po 4471 costing.xlsx]" in cand["items"][0]["body_text"]
    # A verdict already being decided without the file can no longer publish.
    assert cand["input_digest"] is None
    # Reading the same file again is not news once the new verdict's input is recorded.
    for _ in range(2):
        db.execute("UPDATE cmap.intake_thread SET verdict = 'dropped'")
        db.commit()
        _capture(db, graph, row)
    assert _load_gate_candidates(db, origin="email") == []
