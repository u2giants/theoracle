"""ClickUp permission, storage and reconciliation rules (#1092, #1101, #1104, #1108, #1139).

All IDs, names, emails and URLs here are strictly synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from brain import storage as storage_mod
from brain.intake import clickup_docs, clickup_files
from brain.visibility import upsert_provider_source

ADMIN = "00000000-0000-4000-8000-0000000000a1"
STAFF = "00000000-0000-4000-8000-0000000000b1"
CDN = "https://cdn.p.clickup-attachments.com"
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _public_dns(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


def _client(routes: dict[str, Any]) -> httpx.Client:
    """Answer each path with JSON, ``(status, body)`` or a function of the request."""

    def handler(request: httpx.Request) -> httpx.Response:
        found = routes.get(request.url.path, (404, {}))
        if callable(found):
            found = found(request)
        status, body = found if isinstance(found, tuple) else (200, found)
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _open_only(key: str, items: list[dict[str, Any]]) -> Callable[[httpx.Request], Any]:
    return lambda r: {key: [] if r.url.params.get("archived") == "true" else items}


def _workspace(*spaces: dict[str, Any], **routes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "/api/v2/team": {
            "teams": [
                {
                    "id": "W1",
                    "members": [
                        {"user": {"id": 1, "email": "admin@test.invalid"}},
                        {"user": {"id": 2, "email": "employee@test.invalid"}},
                        {"user": {"id": 3, "email": "guest@test.invalid"}},
                    ],
                }
            ]
        },
        "/api/v2/team/W1/space": _open_only("spaces", list(spaces)),
    }
    for space in spaces:
        base[f"/api/v2/space/{space['id']}/folder"] = {"folders": []}
        base[f"/api/v2/space/{space['id']}/list"] = {"lists": []}
    return {**base, **routes}


def _candidate(provider_id: str, task_id: str = "T1", **over: Any) -> Any:
    fields: dict[str, Any] = {
        "workspace_id": "W1",
        "provider_id": provider_id,
        "surface": "task_attachment",
        "parent_type": "task",
        "parent_id": task_id,
        "task_id": task_id,
        "filename": "spec.pdf",
        "url": f"{CDN}/{provider_id}.pdf",
        "visibility_scope": "workspace",
        "locator": {"task_id": task_id, "attachment_id": provider_id},
    }
    return clickup_files.AttachmentCandidate(**{**fields, **over})


def _ingest(db: Any, cand: Any, body: Any = PDF, **kw: Any) -> dict[str, Any]:
    reply = body if isinstance(body, tuple) else (200, body)
    with _client({f"/{cand.provider_id}.pdf": reply}) as cli:
        res = clickup_files.ingest_attachment_candidate(
            db, cli, cand, resolver=_public_dns, **{"enqueue_reads": False, **kw}
        )
    db.commit()
    return res


def _source(db: Any, source_id: str) -> tuple[Any, ...]:
    return db.execute(
        "SELECT visibility_scope, allowed_employee_ids::text[], retracted_at IS NULL "
        "FROM cmap.source WHERE id = %s::uuid",
        (source_id,),
    ).fetchone()


# --- Containers -------------------------------------------------------------


def test_lists_inherit_and_unknown_containers_fail_closed(db: Any) -> None:
    """#1092 pts 2, 4, 5: inherited privacy, unverified spaces and unseen lists."""
    routes = _workspace(
        {"id": "OPEN", "private": False},
        {"id": "PRIV", "private": True, "members": [{"user": {"id": 1}}]},
        {"id": "GUEST", "private": True, "members": [{"user": {"id": 3}}]},
        {"id": "UNSAID"},
    )
    routes["/api/v2/space/OPEN/folder"] = _open_only(
        "folders", [{"id": "F1", "lists": [{"id": "L_OPEN"}]}]
    )
    routes["/api/v2/folder/F1/list"] = {"lists": [{"id": "L_ARCHIVED"}]}
    routes["/api/v2/space/PRIV/list"] = {"lists": [{"id": "L_PRIV"}]}
    # A guest space nobody here belongs to, whose list names a real employee.
    routes["/api/v2/space/GUEST/list"] = {
        "lists": [{"id": "L_GUEST", "private": True, "members": [{"user": {"id": 2}}]}]
    }
    with _client(routes) as cli:
        acl = clickup_docs.resolve_workspace_acl(cli, db, "W1")

    def scope(list_id: str, space_id: str) -> tuple[str, list[str]]:
        task = {"list": {"id": list_id}, "space": {"id": space_id}}
        return acl.resolve_task_visibility(task)[:2]

    assert scope("L_OPEN", "OPEN") == ("workspace", [])
    assert scope("L_ARCHIVED", "OPEN") == ("workspace", [])
    # Owner ruling 2026-12-24 (#2053): tasks are usable company-wide, Docs are not.
    assert scope("L_PRIV", "PRIV") == ("workspace", [])
    assert acl.resolve_doc_visibility({"parent": {"id": "PRIV", "type": 4}})[:2] == (
        "restricted",
        [ADMIN],
    )
    assert scope("L_HIDDEN", "PRIV") == ("quarantined", [])
    assert scope("L_GUEST", "GUEST") == ("quarantined", [])
    # An open space cannot vouch for a list the listing never showed.
    assert acl.resolve_task_visibility(
        {"list": {"id": "L_HIDDEN"}, "space": {"id": "OPEN"}}
    ) == ("quarantined", [], "unknown_list_acl")
    assert acl.spaces["UNSAID"].to_visibility()[2] == "space_privacy_unverified"


# --- Shared files -----------------------------------------------------------


def test_shared_file_keeps_the_narrowest_parent(db: Any, storage: Any) -> None:
    """Replaying an open parent never widens; the last private parent leaving does."""
    first = _ingest(db, _candidate("a1", "T1"))
    sid = first["source_id"]
    assert _source(db, sid)[0] == "workspace"

    private = _candidate(
        "a2", "T2", visibility_scope="restricted", allowed_employee_ids=[ADMIN]
    )
    assert _ingest(db, private)["source_id"] == sid
    assert _source(db, sid) == ("restricted", [ADMIN], True)

    _ingest(db, _candidate("a1", "T1"))
    assert _source(db, sid) == ("restricted", [ADMIN], True)

    # The private task no longer carries the file.
    assert (
        clickup_files.reconcile_file_links(db, "W1", seen=set(), task_id="T2") == 1
    )
    assert _source(db, sid) == ("workspace", [], True)
    # Nor does the open one: nothing carries it now.
    clickup_files.reconcile_file_links(db, "W1", seen=set(), task_id="T1")
    db.commit()
    row = db.execute(
        "SELECT retracted_at FROM cmap.source WHERE id = %s::uuid", (sid,)
    ).fetchone()
    assert row is None or row[0] is not None


def test_scan_keeps_seen_links_and_refusal_quarantines(db: Any, storage: Any) -> None:
    sid = _ingest(db, _candidate("a1"))["source_id"]
    seen = {("task_attachment", "T1", "a1")}
    assert clickup_files.reconcile_file_links(db, "W1", seen=seen, task_id="T1") == 0
    assert _source(db, sid) == ("workspace", [], True)
    assert (
        clickup_files.reconcile_file_links(
            db, "W1", seen=set(), task_id="T1", denied_reason="http_403_denied"
        )
        == 1
    )
    row = db.execute(
        "SELECT visibility_scope, retracted_at FROM cmap.source WHERE id = %s::uuid",
        (sid,),
    ).fetchone()
    assert row is None or row[0] == "quarantined" or row[1] is not None


def test_a_file_losing_its_last_link_is_cleared_ahead(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _ingest(db, _candidate("a1", "T1"))["source_id"]
    _ingest(db, _candidate("a2", "T2"))
    asked: list[list[str]] = []
    monkeypatch.setattr(
        clickup_files, "preclear_descriptions", lambda _c, ids: asked.append(ids)
    )
    clickup_files.reconcile_file_links(db, "W1", seen=set(), task_id="T2")
    clickup_files.reconcile_file_links(db, "W1", seen=set(), task_id="T1")
    db.commit()
    assert asked == [[], [sid]]


@pytest.mark.parametrize("refused", [None, "http_403_denied"])
@pytest.mark.parametrize(
    "carrier,kept", [("upload", True), ("message", True), ("secret_message", False)]
)
def test_file_used_elsewhere_survives_its_task(
    db: Any, storage: Any, refused: str | None, carrier: str, kept: bool
) -> None:
    sid = _ingest(db, _candidate("a1"))["source_id"]
    if carrier == "upload":
        db.execute("UPDATE cmap.source SET origin = NULL WHERE id = %s", (sid,))
    else:
        db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
            "VALUES ('teams_chat', 'C1', 'Synthetic', 'kept')"
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, thread_key, external_id, author_ref, "
            "body_text, raw, content_hash, drop_reason) VALUES ('teams_chat', 'C1', "
            "'M1', 'Synthetic', 'Synthetic', '{}', 'h1', %s)",
            ("secret" if carrier == "secret_message" else None,),
        )
        db.execute(
            "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, parent_type, "
            "parent_id, surface) VALUES (%s, 'teams_chat', 'T', 'message', 'M1', 'message')",
            (sid,),
        )
    clickup_files.reconcile_file_links(
        db, "W1", seen=set(), task_id="T1", denied_reason=refused
    )
    row = _source(db, sid)
    assert (row == ("workspace", [], True)) is kept


@pytest.mark.parametrize("body", [PDF + b"%v2\n", (403, b"")])
def test_message_keeps_a_file_its_task_replaced_or_refused(
    db: Any, storage: Any, body: Any
) -> None:
    """#2095: ClickUp stored the file first, and a live message carries it too."""
    sid = _ingest(db, _candidate("a1"))["source_id"]
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    db.execute(
        "INSERT INTO cmap.intake_item (origin, thread_key, external_id, author_ref, "
        "body_text, raw, content_hash) VALUES ('teams_chat', 'C1', 'M1', 'Synthetic', "
        "'Synthetic', '{}', 'h1')"
    )
    db.execute(
        "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, "
        "parent_type, parent_id, surface) "
        "VALUES (%s, 'teams_chat', 'T', 'message', 'M1', 'message')",
        (sid,),
    )
    for _ in range(2):
        _ingest(db, _candidate("a1"), body)
        assert _source(db, sid) == ("workspace", [], True)


def test_uploaded_file_follows_a_page_that_becomes_protected(
    db: Any, storage: Any
) -> None:
    """#2095: the same rule as when an uploaded file is first linked to a page."""
    from brain.visibility import restrict_parent_files

    cand = _candidate("a1", parent_type="doc_page", parent_id="D1:P1", surface="doc_page")
    sid = _ingest(db, cand)["source_id"]
    db.execute(
        "UPDATE cmap.source SET origin = NULL, provider_item_type = NULL WHERE id = %s",
        (sid,),
    )
    restrict_parent_files(
        db, "W1", "doc_page", "D1:P1", ("quarantined", [], "page_protected")
    )
    assert _source(db, sid)[0] == "quarantined"


def test_legacy_link_without_permission_keeps_the_current_audience(db: Any) -> None:
    """A link stored before permissions were kept per parent still constrains."""
    common: dict[str, Any] = {
        "origin": "clickup",
        "workspace_id": "W1",
        "item_type": "attachment",
        "provider_version": "v1",
        "kind": "pdf",
        "title": "Spec",
        "original_filename": "spec.pdf",
        "storage_path": "test/spec.pdf",
        "sha256": "sha-legacy",
        "size_bytes": 5,
        "parent_type": "task",
        "surface": "task_attachment",
    }
    _, sid = upsert_provider_source(
        db,
        provider_id="a1",
        parent_id="T1",
        visibility_scope="restricted",
        allowed_employee_ids=[ADMIN],
        **common,
    )
    db.execute("UPDATE cmap.source_parent_link SET locator = '{}'::jsonb")
    upsert_provider_source(db, provider_id="a2", parent_id="T2", **common)
    assert _source(db, sid)[:2] == ("restricted", [ADMIN])
    # Scanning the original parent again settles its own permission.
    upsert_provider_source(db, provider_id="a1", parent_id="T1", **common)
    assert _source(db, sid)[:2] == ("workspace", [])


def test_replaced_file_leaves_shared_bytes_with_the_other_attachment(
    db: Any, storage: Any
) -> None:
    sid = _ingest(db, _candidate("a1", "T1"))["source_id"]
    _ingest(db, _candidate("a2", "T2"))
    changed = _ingest(db, _candidate("a1", "T1"), PDF + b"%v2\n")
    assert changed["source_id"] != sid
    assert _source(db, sid) == ("workspace", [], True)
    assert db.execute(
        "SELECT provider_item_id FROM cmap.source WHERE id = %s::uuid", (sid,)
    ).fetchone() == ("a2",)


@pytest.mark.parametrize("body", [PDF + b"%v2\n", (403, b"")])
@pytest.mark.parametrize("owner_gone", [False, True])
def test_shared_bytes_are_left_by_their_second_attachment(
    db: Any, storage: Any, body: Any, owner_gone: bool
) -> None:
    """#2054: a2's bytes are stored under a1, so a2's own id finds nothing."""
    sid = _ingest(db, _candidate("a1", "T1"))["source_id"]
    private = _candidate(
        "a2", "T2", visibility_scope="restricted", allowed_employee_ids=[ADMIN]
    )
    assert _ingest(db, private)["source_id"] == sid
    if owner_gone:
        clickup_files.reconcile_file_links(db, "W1", seen=set(), task_id="T1")
    _ingest(db, private, body)
    live = db.execute(
        "SELECT visibility_scope FROM cmap.source WHERE id = %s::uuid "
        "AND retracted_at IS NULL AND visibility_scope <> 'quarantined'",
        (sid,),
    ).fetchone()
    # Only the open task still carries the old file, unless it dropped it too.
    assert live == (None if owner_gone else ("workspace",))
    assert not db.execute(
        "SELECT 1 FROM cmap.source_parent_link WHERE source_id = %s::uuid "
        "AND parent_id = 'T2' AND retracted_at IS NULL",
        (sid,),
    ).fetchone()


def test_returning_bytes_are_current_again(db: Any, storage: Any) -> None:
    """A -> B -> A reads A again and nothing supersedes it."""
    _ingest(db, _candidate("a1"))
    _ingest(db, _candidate("a1"), PDF + b"%v2\n")
    back = _ingest(db, _candidate("a1"))
    assert db.execute(
        "SELECT retracted_at IS NULL, read_state FROM cmap.source WHERE id = %s::uuid",
        (back["source_id"],),
    ).fetchone() == (True, "queued")
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.source_version WHERE supersedes_source_id = %s::uuid",
            (back["source_id"],),
        ).fetchone()[0]
        == 0
    )


def test_narrowing_a_source_clears_shared_text(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.intake import mail_copies

    cleared: list[list[str]] = []
    monkeypatch.setattr(
        mail_copies, "drop_reports_for_sources", lambda _c, ids, **_: cleared.append(ids)
    )
    sid = _ingest(db, _candidate("a1"))["source_id"]
    _ingest(db, _candidate("a1"))
    assert cleared == []
    private = _candidate(
        "a1", visibility_scope="restricted", allowed_employee_ids=[STAFF]
    )
    _ingest(db, private)
    assert cleared == [[sid]]
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'project' AND state = 'queued'"
        ).fetchone()[0]
        == 1
    )


# --- Storage ----------------------------------------------------------------


def test_stored_bytes_are_reused_under_their_old_key(db: Any, storage: Any) -> None:
    """#1104: a key written before names were sanitized must not cost an upload."""
    sid = _ingest(db, _candidate("a1"))["source_id"]
    db.execute(
        "UPDATE cmap.source SET storage_path = 'old/key.pdf' WHERE id = %s::uuid",
        (sid,),
    )
    db.commit()
    storage.objects.clear()
    assert _ingest(db, _candidate("a1"))["source_id"] == sid
    assert storage.objects == {}


def test_skipped_new_bytes_still_apply_the_new_permission(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _ingest(db, _candidate("a1"))["source_id"]
    monkeypatch.setattr(clickup_files, "MAX_RAW_STORAGE_BYTES", 20)
    private = _candidate(
        "a1",
        filename="spec.png",
        visibility_scope="restricted",
        allowed_employee_ids=[ADMIN],
    )
    res = _ingest(db, private, b"\x89PNG\r\n\x1a\n" + b"\x00" * 60)
    assert res["status"] == "skipped_oversized"
    assert _source(db, sid)[:2] == ("restricted", [ADMIN])
    # The new bytes were not stored, so the item may not claim to be ready.
    assert (
        db.execute(
            "SELECT status FROM cmap.clickup_content_item WHERE provider_id = 'a1'"
        ).fetchone()[0]
        == "skipped"
    )


def _text_pdf(pages: int) -> bytes:
    """A small real PDF whose pages carry selectable text."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count %d /Kids [%s] >>"
        % (pages, b" ".join(b"%d 0 R" % (4 + 2 * n) for n in range(pages))),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for n in range(pages):
        text = b"BT /F1 12 Tf 20 100 Td (Synthetic trim width on page %d) Tj ET" % (
            n + 1
        )
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents %d 0 R "
            b"/Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * n)
        )
        objects.append(
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text)
        )
    out = io.BytesIO(b"%PDF-1.4\n")
    out.seek(0, io.SEEK_END)
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % o for o in offsets))
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, xref)
    )
    return out.getvalue()


def test_storage_refusal_keeps_a_pdfs_text_with_its_pages(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1108: a 413 falls back to page text that says what it does not cover."""
    from brain.read.pipeline import read_extracted_pdf
    from brain.read.vision import collect_read_notes

    data = _text_pdf(3)
    upload = storage.upload

    def refuse_pdf(key: str, body: bytes, content_type: str) -> None:
        if body == data:
            raise storage_mod.StoragePayloadTooLargeError("too large")
        upload(key, body, content_type)

    monkeypatch.setattr(storage, "upload", refuse_pdf)
    monkeypatch.setattr(clickup_files, "MAX_PDF_EXTRACT_PAGES", 2)
    res = _ingest(db, _candidate("a1"), data)
    assert res["status"] == "created"
    path, size, kind = db.execute(
        "SELECT storage_path, bytes, kind FROM cmap.source WHERE id = %s::uuid",
        (res["source_id"],),
    ).fetchone()
    assert (size, kind) == (len(storage.objects[path]), "text")
    assert db.execute(
        "SELECT status, status_reason FROM cmap.clickup_content_item"
    ).fetchone() == ("ready", "partial_pdf_text:2_of_3_pages")

    with collect_read_notes() as notes:
        chunks = read_extracted_pdf(storage.objects[path].decode())
    assert [c.locator["page"] for c in chunks] == [1, 2]
    assert "trim width on page 2" in chunks[1].text
    if notes is not None:
        assert "2 of 3 pages" in str(notes)

    # Once Storage accepts the real PDF it is not mistaken for the text copy.
    monkeypatch.setattr(storage, "upload", upload)
    again = _ingest(db, _candidate("a1"), data)
    assert again["source_id"] != res["source_id"]


@pytest.mark.parametrize("refused", [True, False])
def test_text_copy_under_the_pdfs_own_digest_is_replaced(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    """#1108: a copy stored before #2044 is not taken for the PDF itself."""
    data = _text_pdf(2)
    upload = storage.upload

    def refuse_pdf(key: str, body: bytes, content_type: str) -> None:
        if body == data:
            raise storage_mod.StoragePayloadTooLargeError("too large")
        upload(key, body, content_type)

    monkeypatch.setattr(storage, "upload", refuse_pdf)
    old = _ingest(db, _candidate("a1"), data)
    db.execute(
        "UPDATE cmap.source SET sha256 = %s WHERE id = %s::uuid",
        (hashlib.sha256(data).hexdigest(), old["source_id"]),
    )
    if not refused:
        monkeypatch.setattr(storage, "upload", upload)

    new = _ingest(db, _candidate("a1"), data)
    assert (new["status"], new["source_id"] != old["source_id"]) == ("versioned", True)
    assert db.execute(
        "SELECT kind, retracted_at IS NULL FROM cmap.source ORDER BY created_at"
    ).fetchall() == [("text", False), ("text" if refused else "pdf", True)]
    # The replacement is stable: the same bytes change nothing the next time.
    assert _ingest(db, _candidate("a1"), data)["status"] == "unchanged"


# --- Discovery --------------------------------------------------------------


def _scan(routes: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    scan: dict[str, Any] = {}
    with _client(routes) as cli:
        found = clickup_files.discover_task_attachments(
            cli, "W1", {"id": "T1"}, fetch_task_detail=True, scan=scan
        )
    return found, scan


def test_discovery_reports_refusal_foreign_tasks_and_completeness() -> None:
    task = {"id": "T1", "team_id": "W1", "attachments": [{"id": "a1", "url": f"{CDN}/a"}]}
    comments = {"/api/v2/task/T1/comment": {"comments": []}}
    assert _scan({"/api/v2/task/T1": (403, {})}) == (
        [],
        {"denied": 403, "complete": False},
    )
    # #1104 pt 4: another workspace's task is never filed under this one.
    assert _scan({"/api/v2/task/T1": {**task, "team_id": "W2"}, **comments}) == (
        [],
        {"denied": None, "complete": False},
    )
    found, scan = _scan({"/api/v2/task/T1": task, **comments})
    assert [c.provider_id for c in found] == ["a1"] and scan["complete"] is True
    # Unread comments prove nothing about the files they may carry.
    assert _scan({"/api/v2/task/T1": task})[1]["complete"] is False


def test_comment_text_link_is_found_beside_a_real_attachment() -> None:
    comment = {
        "id": "C1",
        "comment_text": f"See {CDN}/two.pdf and {CDN}/one.pdf?sig=9",
        "attachments": [{"id": "a1", "title": "one.pdf", "url": f"{CDN}/one.pdf"}],
    }
    found, _ = _scan(
        {
            "/api/v2/task/T1": {"id": "T1"},
            "/api/v2/task/T1/comment": {"comments": [comment]},
            "/api/v2/comment/C1/reply": {"comments": []},
        }
    )
    assert sorted(c.url.split("?")[0] for c in found) == [
        f"{CDN}/one.pdf",
        f"{CDN}/two.pdf",
    ]


def test_expired_link_is_refreshed_by_attachment_id() -> None:
    fresh = {"id": "T1", "attachments": [{"id": "a1", "url": f"{CDN}/new.pdf"}]}
    with _client({"/api/v2/task/T1": fresh}) as cli:
        assert (
            clickup_files.refresh_attachment_url(cli, _candidate("a1"))
            == f"{CDN}/new.pdf"
        )
        assert clickup_files.refresh_attachment_url(cli, _candidate("gone")) is None


# --- Docs -------------------------------------------------------------------


class _Docs:
    """One workspace with one Doc whose replies a test may change."""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.listed = True
        self.routes = _workspace({"id": "OPEN", "private": False})
        self.routes["/api/v3/workspaces/W1/docs"] = lambda r: {
            "docs": [{"id": "D1", "name": "SOP", "parent": {"id": "OPEN", "type": 4}}]
            if self.listed and r.url.params.get("archived") != "true"
            else []
        }
        self.set(pages)

    def set(self, pages: list[dict[str, Any]], listing: Any = None) -> None:
        base = "/api/v3/workspaces/W1/docs/D1"
        self.routes[f"{base}/pages"] = {"pages": pages}
        self.routes[f"{base}/page_listing"] = {"pages": listing or pages}

    def sync(self, db: Any) -> dict[str, Any]:
        with _client(self.routes) as cli:
            out = clickup_docs.sync_workspace_docs(db, cli, "W1", enqueue_reads=False)
        db.commit()
        return out


def _live_pages(db: Any) -> dict[str, str]:
    return dict(
        db.execute(
            "SELECT provider_item_id, visibility_scope FROM cmap.source "
            "WHERE provider_item_type = 'doc_page' AND retracted_at IS NULL "
            "AND visibility_scope <> 'quarantined'"
        ).fetchall()
    )


PAGE = {"id": "P1", "name": "One", "content": "Synthetic guidance"}


def test_protected_page_restricts_its_children(db: Any, storage: Any) -> None:
    child = {"id": "P2", "name": "Two", "content": "Synthetic child"}
    docs = _Docs([{**PAGE, "protected": True, "pages": [child]}])
    docs.sync(db)
    assert _live_pages(db) == {}
    docs.set([{**PAGE, "pages": [child]}])
    docs.sync(db)
    assert _live_pages(db) == {"D1:P1": "workspace", "D1:P2": "workspace"}


def test_protection_shown_only_in_the_page_list_counts(db: Any, storage: Any) -> None:
    """#2054: for the page itself as well as everything below it."""
    child = {"id": "P2", "name": "Two", "content": "Synthetic child"}
    tree = [{**PAGE, "pages": [child]}]
    docs = _Docs(tree)
    docs.sync(db)
    assert _live_pages(db) == {"D1:P1": "workspace", "D1:P2": "workspace"}
    docs.set(tree, listing=[{"id": "P1", "protected": True, "pages": [{"id": "P2"}]}])
    docs.sync(db)
    assert _live_pages(db) == {}


def test_files_follow_a_page_that_becomes_protected(db: Any, storage: Any) -> None:
    """#2054: even when the pass that downloads files is switched off."""
    page = {**PAGE, "content": f"Synthetic ![pic]({CDN}/doc1.pdf)"}
    docs = _Docs([page])
    media = docs.sync(db)["media_links"]
    (cand,) = clickup_files.candidates_from_doc_media("W1", media)
    with _client({"/doc1.pdf": (200, PDF)}) as cli:
        sid = clickup_files.ingest_attachment_candidate(
            db, cli, cand, resolver=_public_dns, enqueue_reads=False
        )["source_id"]
    db.commit()
    assert _source(db, sid) == ("workspace", [], True)
    docs.set([{**page, "protected": True}])
    docs.sync(db)
    assert _source(db, sid)[0] == "quarantined"


def test_refused_doc_preclears_large_file_before_withdrawing_pages(
    db: Any, storage: Any
) -> None:
    page = {**PAGE, "content": f"Synthetic ![pic]({CDN}/doc1.pdf)"}
    docs = _Docs([page, {**PAGE, "id": "P2"}])
    (cand,) = clickup_files.candidates_from_doc_media(
        "W1", docs.sync(db)["media_links"]
    )
    with _client({"/doc1.pdf": (200, PDF)}) as cli:
        sid = clickup_files.ingest_attachment_candidate(
            db, cli, cand, resolver=_public_dns, enqueue_reads=False
        )["source_id"]
    db.execute(
        "WITH chunk AS ("
        " INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count)"
        " VALUES (%s, 0, '{}', 'Synthetic file', 2) RETURNING id"
        "), entities AS ("
        " INSERT INTO cmap.entity (entity_type, canonical_name, mention_count, description)"
        " SELECT 'System', 'system ' || n, 1, 'old' FROM generate_series(1, 101) n"
        " RETURNING id, canonical_name"
        ") INSERT INTO cmap.mention"
        " (chunk_id, entity_type, surface_name, normalized_name, quote, entity_id)"
        " SELECT c.id, 'System', e.canonical_name, e.canonical_name, 'Synthetic file', e.id"
        " FROM chunk c CROSS JOIN entities e",
        (sid,),
    )
    db.commit()

    clickup_docs._quarantine_doc(db, "W1", "D1", "http_403_denied")
    assert _live_pages(db) == {}
    assert _source(db, sid)[0] == "quarantined"
    db.rollback()
    # Only the advance cleanup commits independently of the withdrawal.
    assert len(_live_pages(db)) == 2
    assert _source(db, sid) == ("workspace", [], True)
    assert db.execute(
        "SELECT count(*) FROM cmap.entity WHERE description IS NULL"
    ).fetchone() == (101,)


def test_refused_or_cleared_doc_withdraws_its_pages(db: Any, storage: Any) -> None:
    base = "/api/v3/workspaces/W1/docs/D1"
    docs = _Docs([PAGE])
    docs.sync(db)
    assert _live_pages(db) == {"D1:P1": "workspace"}

    docs.set([{**PAGE, "content": ""}])
    assert docs.sync(db)["pages_retracted"] == 1
    assert _live_pages(db) == {}

    docs.set([PAGE])
    docs.sync(db)
    assert _live_pages(db) == {"D1:P1": "workspace"}
    # The listing still answers, but the pages themselves are refused.
    docs.routes[f"{base}/pages"] = (403, {})
    docs.routes[f"{base}/pages/P1"] = (403, {})
    assert docs.sync(db)["docs_quarantined"] == 1
    assert _live_pages(db) == {}


def test_unlisted_doc_is_withdrawn_only_when_unreadable(db: Any, storage: Any) -> None:
    """Leaving the listing is not deletion (#1921)."""
    docs = _Docs([PAGE])
    docs.sync(db)
    docs.listed = False
    docs.routes["/api/v3/workspaces/W1/docs/D1"] = {"id": "D1"}
    assert docs.sync(db)["docs_withdrawn"] == 0
    assert _live_pages(db) == {"D1:P1": "workspace"}
    docs.routes["/api/v3/workspaces/W1/docs/D1"] = (404, {})
    assert docs.sync(db)["docs_withdrawn"] == 1
    assert _live_pages(db) == {}


# --- Reading and recovery ---------------------------------------------------


def test_unread_source_is_queued_once_allowed(db: Any, storage: Any) -> None:
    hidden = _candidate(
        "a1", visibility_scope="quarantined", quarantine_reason="unknown_list_acl"
    )
    sid = _ingest(db, hidden, enqueue_reads=True)["source_id"]

    def jobs() -> int:
        return db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'read_source' "
            "AND payload->>'source_id' = %s",
            (sid,),
        ).fetchone()[0]

    assert jobs() == 0
    _ingest(db, _candidate("a1"), enqueue_reads=True)
    _ingest(db, _candidate("a1"), enqueue_reads=True)
    assert _source(db, sid)[0] == "workspace"
    assert jobs() == 1


def test_giant_pdf_page_is_drawn_within_the_image_limits() -> None:
    import pypdfium2 as pdfium
    from PIL import Image

    from brain.read import pdf

    doc = pdfium.PdfDocument.new()
    page = doc.new_page(14_000, 7_000)
    image = Image.open(io.BytesIO(pdf._render_page_png(page)))
    assert max(image.size) <= pdf.MAX_RENDER_DIM + 1
    assert image.width * image.height <= pdf.MAX_RENDER_PIXELS * 1.01
    doc.close()


def test_failed_history_batch_is_the_next_one_read(db: Any) -> None:
    from brain.intake.clickup_history_recovery import writeback_incomplete_page

    for n in range(101):
        db.execute(
            "INSERT INTO cmap.clickup_process_capture (task_id, complete) VALUES (%s, false)",
            (f"h{n:03}",),
        )
    db.commit()
    bulk = "/api/v2/task/bulk_time_in_status/task_ids"

    def second_batch_refused(request: httpx.Request) -> Any:
        ids = request.url.params.get_list("task_ids")
        return (403, {}) if ids == ["h100"] else {}

    with _client({bulk: second_batch_refused}) as cli:
        out = writeback_incomplete_page(db, cli, limit=200)
        assert (out["failed"], out["next_after"]) == (True, "h099")
        assert out["counts"]["tasks"] == 100
        # An empty selection reads nothing instead of everything.
        assert writeback_incomplete_page(db, cli, task_ids=[])["counts"]["tasks"] == 0


def test_blank_task_selection_is_refused(client: Any, admin_headers: Any, db: Any) -> None:
    url = "/intake/clickup/content-recovery"
    for ids in ([], ["  "]):
        assert (
            client.post(url, headers=admin_headers, json={"task_ids": ids}).status_code
            == 422
        )
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 0


# --- The collector ----------------------------------------------------------


class _Sweep:
    """Runs the content pass over staged tasks against scripted ClickUp replies."""

    def __init__(self, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        def no_wait(cli: httpx.Client, url: str, **kw: Any) -> httpx.Response:
            resp = cli.get(url, **kw)
            resp.raise_for_status()
            return resp

        for module in ("clickup_files", "clickup_docs", "sizing"):
            monkeypatch.setattr(f"brain.intake.{module}.get_retry", no_wait)
        db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
        db.execute(
            "INSERT INTO cmap.connector_state (origin, status, cursor) "
            "VALUES ('clickup', 'healthy', '{}') ON CONFLICT (origin) DO UPDATE "
            "SET cursor = '{}', status = 'healthy'"
        )
        self.db = db
        self.asked: list[str] = []
        self.routes = _workspace({"id": "OPEN", "private": False})
        self.routes["/api/v2/space/OPEN/list"] = {"lists": [{"id": "L1"}]}

    def task(self, task_id: str, *names: str, archived: bool = False) -> None:
        body = {
            "id": task_id,
            "name": task_id,
            "team_id": "W1",
            "archived": archived,
            "list": {"id": "L1"},
            "attachments": [
                {"id": n, "title": f"{n}.pdf", "url": f"{CDN}/{n}.pdf"} for n in names
            ],
        }
        self.routes[f"/api/v2/task/{task_id}"] = body
        self.routes[f"/api/v2/task/{task_id}/comment"] = {"comments": []}
        for name in names:
            self.routes[f"/{name}.pdf"] = (200, PDF + name.encode())
        self.db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
            "VALUES ('clickup', %s, %s, 'kept') ON CONFLICT DO NOTHING",
            (task_id, task_id),
        )
        self.db.execute(
            "INSERT INTO cmap.intake_item (origin, thread_key, external_id, author_ref, "
            "body_text, raw, content_hash) VALUES ('clickup', %s, %s, 'ClickUp', 'h', "
            "%s::jsonb, %s) ON CONFLICT DO NOTHING",
            (task_id, f"task:{task_id}:header", json.dumps({"id": task_id}), task_id),
        )
        self.db.commit()

    def run(self, **kw: Any) -> dict[str, Any]:
        from brain.config import Settings
        from brain.intake import collect

        def record(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                self.asked.append(request.url.path)
            with _client(self.routes) as inner:
                return inner.request(request.method, request.url)

        with httpx.Client(transport=httpx.MockTransport(record)) as cli:
            return collect.run_clickup_content(
                Settings(clickup_api_token="tok-test"),
                **{
                    "workspace_id": "W1",
                    "include_docs": False,
                    "include_fields_refresh": False,
                    "client": cli,
                    "download_client": cli,
                    "resolver": _public_dns,
                    "enqueue_reads": False,
                    **kw,
                },
            )

    def live(self) -> list[str]:
        """Attachments an employee may still search."""
        self.db.rollback()
        return [
            r[0]
            for r in self.db.execute(
                "SELECT provider_item_id FROM cmap.source WHERE retracted_at IS NULL "
                "AND provider_item_type = 'attachment' "
                "AND visibility_scope = 'workspace' ORDER BY 1"
            ).fetchall()
        ]

    def position(self) -> str | None:
        self.db.rollback()
        return self.db.execute(
            "SELECT cursor->>'clickup_content_files_cursor' FROM cmap.connector_state "
            "WHERE origin = 'clickup'"
        ).fetchone()[0]


@pytest.fixture()
def sweep(db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch) -> _Sweep:
    return _Sweep(db, monkeypatch)


def test_sweep_drops_files_a_task_no_longer_has(sweep: _Sweep) -> None:
    sweep.task("T1", "a1", "a2")
    sweep.run()
    assert sweep.live() == ["a1", "a2"]
    sweep.task("T1", "a2")
    assert sweep.run()["files_unlinked"] == 1
    assert sweep.live() == ["a2"]


def test_archived_task_keeps_its_files(sweep: _Sweep) -> None:
    """OPS-11: an archived task is a normal task."""
    sweep.task("T1", "a1")
    sweep.run()
    sweep.task("T1", "a1", archived=True)
    assert sweep.run()["files_unlinked"] == 0
    assert sweep.live() == ["a1"]


def test_one_refused_task_loses_only_its_own_files(sweep: _Sweep) -> None:
    sweep.task("T1", "a1")
    sweep.task("T2", "a2")
    sweep.run()
    sweep.routes["/api/v2/task/T1"] = (403, {})
    report = sweep.run()
    assert (report["status"], report["files_unlinked"]) == ("healthy", 1)
    assert sweep.live() == ["a2"]


@pytest.mark.parametrize("status", [401, 429, 500, 503])
def test_an_outage_withdraws_nothing(sweep: _Sweep, status: int) -> None:
    sweep.task("T1", "a1")
    sweep.run()
    sweep.routes["/api/v2/task/T1"] = (status, {})
    report = sweep.run()
    assert report["interrupted"] is True and report["status"] != "healthy"
    assert sweep.live() == ["a1"]


@pytest.mark.parametrize("spaces", [(401, {}), (403, {}), (429, {}), {"spaces": []}])
def test_a_refusal_during_a_wider_failure_withdraws_nothing(
    sweep: _Sweep, spaces: Any
) -> None:
    """The task is refused because the sign-in stopped working part-way through."""
    sweep.task("T1", "a1")
    sweep.run()

    def refuse(_request: httpx.Request) -> Any:
        sweep.routes["/api/v2/team/W1/space"] = spaces
        return 403, {}

    sweep.routes["/api/v2/task/T1"] = refuse
    assert sweep.run()["interrupted"] is True
    assert sweep.live() == ["a1"]


def test_limited_sweep_finishes_each_task_and_starts_over(sweep: _Sweep) -> None:
    """#1092 pt 13: no file is skipped and earlier tasks are visited again."""
    sweep.task("T1", "a1", "a2")
    sweep.task("T2", "a3")
    sweep.run(max_attachments=1)
    assert (sweep.live(), sweep.position()) == (["a1", "a2"], "T1")
    sweep.run(max_attachments=5)
    assert (sweep.live(), sweep.position()) == (["a1", "a2", "a3"], None)
    sweep.run(max_tasks=1)
    assert sweep.position() == "T1"
    sweep.run(max_tasks=5)
    assert sweep.position() is None


def test_withdrawn_task_is_not_fetched_when_targeted(sweep: _Sweep) -> None:
    """#1104 pt 1."""
    sweep.task("T1", "a1")
    sweep.db.execute(
        "UPDATE cmap.intake_item SET retracted_at = now(), suppress_recollect = true"
    )
    sweep.db.commit()
    sweep.run(task_ids=["T1"])
    assert not [p for p in sweep.asked if p.startswith("/api/v2/task/")]
    assert sweep.live() == []


def test_private_space_is_used_company_wide_but_never_shown(sweep: _Sweep) -> None:
    """Owner ruling 2026-12-24 (#2053): "Company-wide, like email"."""
    from brain.mail_privacy import redact_mail
    from brain.visibility import source_visible_sql

    sweep.routes |= _workspace(
        {"id": "OPEN", "private": False},
        {"id": "PRIV", "private": True, "members": [{"user": {"id": 1}}]},
    )
    sweep.routes["/api/v2/space/OPEN/list"] = {"lists": [{"id": "L1"}]}
    sweep.routes["/api/v2/space/PRIV/list"] = {"lists": [{"id": "L2"}]}
    sweep.task("T1", "a1")
    sweep.task("T2", "a2")
    detail = sweep.routes["/api/v2/task/T2"]
    detail |= {"list": {"id": "L2"}, "space": {"id": "PRIV"}}
    db = sweep.db
    db.execute(
        "UPDATE cmap.intake_item SET raw = raw || jsonb_build_object('space', "
        "jsonb_build_object('id', CASE thread_key WHEN 'T2' THEN 'PRIV' ELSE 'OPEN' END))"
    )
    db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref) VALUES ('transcript', 'Synthetic thread', 'x', 'sha-t2', 1, "
        "'clickup', 'T2')"
    )
    db.commit()
    sweep.run()

    # A non-member's answer may use both files.
    vis_sql, params = source_visible_sql("s", STAFF)
    usable = {
        ref: sid
        for ref, sid in db.execute(
            f"SELECT s.external_ref, s.id::text FROM cmap.source s WHERE {vis_sql}",
            params,
        ).fetchall()
    }
    assert set(usable) == {"a1", "a2", "T2"}

    # Nobody gets the private space's own text, title or file.
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', 'Synthetic raw text', 3) RETURNING id::text",
        (usable["a2"],),
    ).fetchone()[0]
    cites = [
        {
            "source_id": sid,
            "title": ref,
            "quote": "Synthetic raw text",
            "source_title": ref,
            "original_filename": "spec.pdf",
            "external_ref": ref,
            "storage_path": f"clickup/{ref}",
            "url": f"{CDN}/{ref}.pdf",
        }
        for ref, sid in sorted(usable.items())
    ] + [{"chunk_id": chunk, "quote": "Synthetic raw text"}]
    out = redact_mail(db, {"answer": "Synthetic finding.", "citations": cites})
    withheld = [c.get("raw_withheld", False) for c in out["citations"]]
    assert withheld == [True, False, True, True]
    assert out["answer"] == "Synthetic finding."
    assert out["citations"][1] == cites[1]
    assert out["citations"][2] == {
        "source_id": usable["a2"],
        "reference": {"system": "clickup"},
        "raw_withheld": True,
    }

    both = {"id": "X", "source_a_id": usable["a1"], "source_a_title": "a1"}
    both |= {"source_b_id": usable["a2"], "source_b_title": "a2"}
    shown = redact_mail(db, both)
    assert (shown["source_a_title"], shown["source_b_title"]) == ("a1", "ClickUp task")
    assert "source_title" not in redact_mail(
        db, {"source_id": usable["a2"], "source_title": "a2"}
    )

    def hidden() -> list[bool]:
        out = redact_mail(db, [{"source_id": s, "quote": "q"} for s in usable.values()])
        return sorted("quote" not in c for c in out)

    # A space ClickUp leaves out, or a failed read, keeps its rule; the hourly
    # run learns that one was opened, and not knowing withholds everything.
    for spaces, expected in (
        ([], [False, True, True]),
        (429, [False, True, True]),
        ([{"id": "PRIV", "private": False}], [False, False, False]),
        ([{"id": "PRIV"}], [False, True, True]),
        ([{"id": "PRIV", "private": False}], [False, False, False]),
        ([{"id": "PRIV", "private": True}], [False, True, True]),
    ):
        listed = spaces if isinstance(spaces, list) else []
        sweep.routes |= _workspace({"id": "OPEN", "private": False}, *listed)
        if spaces == 429:
            sweep.routes["/api/v2/team/W1/space"] = (429, {})
        with _client(sweep.routes) as cli:
            clickup_docs.refresh_spaces(db, cli)
        assert hidden() == expected
    db.execute(
        "UPDATE cmap.connector_state SET cursor = cursor - 'clickup_spaces' "
        "WHERE origin = 'clickup'"
    )
    assert hidden() == [True, True, True]


def test_hourly_run_stores_spaces_without_holding_a_lock(
    sweep: _Sweep, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from psycopg.pq import TransactionStatus

    from brain.intake import clickup, collect

    db = sweep.db
    db.execute(
        "UPDATE cmap.connector_state SET cursor = '{\"kept\": 1}' WHERE origin = 'clickup'"
    )
    db.commit()
    sweep.routes |= _workspace({"id": "PRIV", "private": True})
    seen = []

    def tasks(*_a: Any, **_k: Any) -> Any:
        seen.append(db.info.transaction_status)
        return iter(())

    monkeypatch.setattr(clickup, "collect", tasks)
    stub = _client(sweep.routes)
    monkeypatch.setattr(collect.httpx, "Client", lambda **_k: stub)
    monkeypatch.setattr(
        collect, "get_settings", lambda: SimpleNamespace(clickup_api_token="synthetic")
    )
    monkeypatch.setattr(collect, "_people", lambda _p: [])
    collect._fetch_clickup(db, SimpleNamespace(), datetime.now(UTC))
    assert seen == [TransactionStatus.IDLE]
    assert db.execute(
        "SELECT cursor FROM cmap.connector_state WHERE origin = 'clickup'"
    ).fetchone()[0] == {"kept": 1, "clickup_spaces": {"PRIV": True}}


def _collect_tasks(
    sweep: _Sweep, monkeypatch: pytest.MonkeyPatch, *tasks: tuple[str, str]
) -> None:
    """One ordinary collection of ``(task id, date_updated)`` for one person."""
    from contextlib import nullcontext
    from datetime import UTC, datetime

    from brain.intake import clickup, collect

    listed = [
        (
            {"id": tid, "name": tid, "team_id": "W1", "date_created": "1790000000000",
             "date_updated": at},
            [],
        )
        for tid, at in tasks
    ]
    settings = SimpleNamespace(clickup_api_token="synthetic")
    with _client(sweep.routes) as stub, monkeypatch.context() as patch:
        patch.setattr(
            clickup,
            "collect",
            lambda *_a, **_k: ((t, clickup.task_items(t, c)) for t, c in listed),
        )
        patch.setattr(collect.httpx, "Client", lambda **_k: nullcontext(stub))
        patch.setattr(collect, "get_settings", lambda: settings)
        patch.setattr(collect, "_people", lambda _p: [])
        collect._fetch_clickup(sweep.db, SimpleNamespace(), datetime.now(UTC))
    sweep.db.commit()


def _file_jobs(db: Any) -> list[list[str]]:
    return [
        r[0]["task_ids"]
        for r in db.execute(
            "SELECT payload FROM cmap.job WHERE payload->>'mode' = 'clickup_content' "
            "ORDER BY created_at, payload->'task_ids'->>0"
        ).fetchall()
    ]


def test_file_jobs_keep_each_workspace_through_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    from brain.intake import clickup, collect

    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    tasks = [({"id": "T1", "team_id": 1}, []), ({"id": "T2", "team_id": 2}, [])]
    monkeypatch.setattr(clickup, "collect", lambda *a, **kw: iter(tasks))
    monkeypatch.setattr(clickup, "store_task", lambda *a: None)
    monkeypatch.setattr(clickup, "gone_comments", lambda *a: [])
    monkeypatch.setattr(clickup_docs, "refresh_spaces", lambda *a: None)
    monkeypatch.setattr(collect, "get_settings", lambda: SimpleNamespace(clickup_api_token="test"))
    monkeypatch.setattr(collect.httpx, "Client", lambda **kw: MagicMock())
    reader = MagicMock(return_value={})
    monkeypatch.setattr(collect, "run_clickup_content", reader)
    person = SimpleNamespace(email="test@example.invalid", display_name="Test")
    collect._fetch_clickup(conn, person, datetime.now(UTC))
    for sql, params in (call.args for call in conn.execute.call_args_list):
        if sql.startswith("INSERT INTO cmap.job"):
            collect.handle_intake_collect({"payload": params[0].obj})
    assert [(c.kwargs["workspace_id"], c.kwargs["task_ids"]) for c in reader.call_args_list] == [
        ("1", ["T1"]), ("2", ["T2"])
    ]


def test_collection_queues_files_of_new_and_changed_tasks_only(
    sweep: _Sweep, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2555: a new task's files arrive without a manual request, and once."""
    db = sweep.db
    _collect_tasks(sweep, monkeypatch, ("T1", "1"), ("T2", "1"))
    assert _file_jobs(db) == [["T1", "T2"]]
    payload, lane = db.execute("SELECT payload, lane FROM cmap.job").fetchone()
    assert lane == "intake_backfill"
    assert payload["include_docs"] is False and payload["include_fields_refresh"] is False
    # Read again unchanged (the passes overlap, and people share tasks).
    db.execute("UPDATE cmap.job SET state = 'done'")
    _collect_tasks(sweep, monkeypatch, ("T1", "1"), ("T2", "1"))
    assert _file_jobs(db) == [["T1", "T2"]]
    # A changed task is queued once while its pass waits.
    _collect_tasks(sweep, monkeypatch, ("T1", "2"), ("T2", "1"))
    _collect_tasks(sweep, monkeypatch, ("T1", "3"), ("T2", "1"))
    assert _file_jobs(db) == [["T1", "T2"], ["T1"]]


def test_file_pass_does_not_make_a_task_look_changed(
    sweep: _Sweep, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = sweep.db
    sweep.task("T1", "a1")
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    _collect_tasks(sweep, monkeypatch, ("T1", "1"))
    before = db.execute("SELECT * FROM cmap.intake_item ORDER BY id").fetchall()
    db.commit()
    assert sweep.run(task_ids=["T1"])["files_created"] == 1
    db.rollback()
    assert db.execute("SELECT * FROM cmap.intake_item ORDER BY id").fetchall() == before
    db.execute("UPDATE cmap.job SET state = 'done'")
    _collect_tasks(sweep, monkeypatch, ("T1", "1"))
    assert _file_jobs(db) == [["T1"]]


def test_the_job_limit_leaves_no_task_behind(
    sweep: _Sweep, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [f"T{n:03}" for n in range(205)]
    _collect_tasks(sweep, monkeypatch, *((i, "1") for i in ids))
    jobs = _file_jobs(sweep.db)
    assert sorted(len(j) for j in jobs) == [5, 100, 100]
    assert sorted(t for j in jobs for t in j) == ids


def test_unchanged_file_is_not_downloaded_again(sweep: _Sweep) -> None:
    sweep.task("T1", "a1")
    assert sweep.run(task_ids=["T1"], enqueue_reads=True)["files_created"] == 1
    assert sweep.asked.count("/a1.pdf") == 1
    assert sweep.run(task_ids=["T1"], enqueue_reads=True)["files_unchanged"] == 1
    assert sweep.asked.count("/a1.pdf") == 1
    assert sweep.live() == ["a1"]
    assert (
        sweep.db.execute("SELECT count(*) FROM cmap.job WHERE kind = 'read_source'").fetchone()[0]
        == 1
    )
    # A new version of the same attachment, and a file put back after removal.
    sweep.routes["/api/v2/task/T1"]["attachments"][0]["version"] = 1
    sweep.routes["/a1.pdf"] = (200, PDF + b"second")
    assert sweep.run(task_ids=["T1"])["files_created"] == 1
    assert sweep.asked.count("/a1.pdf") == 2
    sweep.task("T1")
    assert sweep.run(task_ids=["T1"])["files_unlinked"] == 1
    sweep.task("T1", "a1")
    sweep.run(task_ids=["T1"])
    assert sweep.live() == ["a1"]


def test_file_access_probe_refreshes_before_reporting_denial() -> None:
    methods = []

    def refuse(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        methods.append((request.method, request.url.path))
        return httpx.Response(403)

    with httpx.Client(transport=httpx.MockTransport(refuse), headers={"Authorization": "test"}) as cli:
        with pytest.raises(clickup_files.AttachmentAccessError) as error:
            clickup_files.safe_download_attachment(
                cli, f"{CDN}/old", check_only=True, resolver=_public_dns,
                refresh_url=lambda _: f"{CDN}/fresh",
            )
    assert error.value.status_code == 403
    assert methods == [("HEAD", "/old"), ("GET", "/old"), ("GET", "/fresh")]


def test_unchanged_file_refused_on_revisit_leaves_answers(sweep: _Sweep) -> None:
    sweep.task("T1", "a1")
    sweep.run(task_ids=["T1"])
    assert sweep.live() == ["a1"]
    sweep.routes["/a1.pdf"] = (403, {})
    sweep.run(task_ids=["T1"])
    assert sweep.live() == []


def test_unsupported_file_is_not_downloaded_again(sweep: _Sweep) -> None:
    sweep.task("T1", "a1")
    sweep.routes["/api/v2/task/T1"]["attachments"][0]["title"] = "a1.xyz"
    assert sweep.run(task_ids=["T1"])["files_skipped"] == 1
    assert sweep.run(task_ids=["T1"])["files_skipped"] == 1
    assert sweep.asked.count("/a1.pdf") == 1


def test_stored_file_follows_its_task_out_of_a_readable_list(sweep: _Sweep) -> None:
    """The shortcut may not keep a file open that its task no longer opens."""
    sweep.task("T1", "a1")
    sweep.run(task_ids=["T1"])
    assert sweep.live() == ["a1"]
    sweep.routes["/api/v2/space/OPEN/list"] = {"lists": []}
    for _ in range(2):
        sweep.run(task_ids=["T1"])
        assert sweep.live() == []


def test_private_paper_stays_closed_when_its_task_changes(sweep: _Sweep) -> None:
    from brain.visibility import close_private_paper

    sweep.task("T1", "a1")
    sweep.run(task_ids=["T1"])
    sid = sweep.db.execute("SELECT id::text FROM cmap.source").fetchone()[0]
    sweep.db.execute("UPDATE cmap.source SET file_check = 'private'")
    close_private_paper(sweep.db, sid)
    sweep.db.commit()
    sweep.run(task_ids=["T1"])
    assert sweep.live() == []


def test_expired_link_is_refreshed_in_the_sweep(sweep: _Sweep) -> None:
    sweep.task("T1", "a1")
    stale = sweep.routes["/api/v2/task/T1"]
    fresh = {**stale, "attachments": [{"id": "a1", "url": f"{CDN}/fresh.pdf"}]}
    sweep.routes["/a1.pdf"] = (403, {})
    sweep.routes["/fresh.pdf"] = (200, PDF)
    replies = iter([stale, fresh])
    sweep.routes["/api/v2/task/T1"] = lambda _r: next(replies)
    assert sweep.run()["files_created"] == 1
    assert sweep.live() == ["a1"]


def test_interrupted_pass_fails_its_job(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.intake import collect

    job = {"id": "00000000-0000-4000-8000-000000000001", "payload": {"mode": "clickup_content"}}
    report: dict[str, Any] = {"status": "rate_limited", "error": "http_429"}
    monkeypatch.setattr(collect, "run_clickup_content", lambda *_a, **_k: report)
    collect.handle_intake_collect(job)
    report["interrupted"] = True
    with pytest.raises(RuntimeError, match="http_429"):
        collect.handle_intake_collect(job)


@pytest.mark.parametrize("scope", ["restricted", "quarantined"])
def test_hourly_intake_never_widens_a_task(db: Any, storage: Any, scope: str) -> None:
    """#1092 pt 1."""
    from datetime import UTC, datetime

    from brain.intake.ingest import ingest_thread

    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
        "VALUES ('clickup', 'T1', 'Synthetic', 'kept')"
    )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, thread_key, external_id, author_ref, "
        "body_text, raw, content_hash, sent_at) VALUES ('clickup', 'T1', "
        "'task:T1:header', 'ClickUp', 'Synthetic first wording', '{}', 'h1', now() - interval '1 minute')"
    )

    def ingest() -> tuple[str, tuple[Any, ...]]:
        outcome, _ = ingest_thread(db, "clickup", "T1", "Synthetic", datetime.now(UTC))
        row = db.execute(
            "SELECT s.visibility_scope, s.allowed_employee_ids::text[], s.map_eligible "
            "FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id"
        ).fetchone()
        return outcome, row

    assert ingest() == ("created", ("workspace", [], True))
    allowed = [ADMIN] if scope == "restricted" else []
    db.execute(
        "UPDATE cmap.source SET visibility_scope = %s, map_eligible = false, "
        "allowed_employee_ids = %s::uuid[]",
        (scope, allowed),
    )
    assert ingest() == ("unchanged", (scope, allowed, False))
    db.execute("UPDATE cmap.intake_item SET body_text = 'Synthetic second wording'")
    assert ingest() == ("versioned", (scope, allowed, False))
    # The first wording returns to a version that was open when it was stored.
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'workspace', map_eligible = true, "
        "allowed_employee_ids = '{}' WHERE id <> (SELECT source_id FROM "
        "cmap.intake_thread WHERE origin = 'clickup' AND thread_key = 'T1')"
    )
    db.execute("UPDATE cmap.intake_item SET body_text = 'Synthetic first wording'")
    assert ingest() == ("unchanged", (scope, allowed, False))
