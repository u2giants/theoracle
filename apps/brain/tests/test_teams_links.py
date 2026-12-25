"""#768 (owner approval 2026-12-14): files linked in Teams chats are read only
when the chat makes them look like company business. Synthetic content only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from psycopg.types.json import Json

from brain.intake import message_files, teams_links
from brain.intake.retract import retract_intake_item

PDF_BYTES = (
    Path(__file__).resolve().parent / "fixtures" / "licensing-approval-procedure.pdf"
).read_bytes()
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LINK = "https://contoso.sharepoint.com/:x:/s/Sales/EabcDEF123?e=xyz"
NAMED = "https://contoso.sharepoint.com/sites/Sales/Shared%20Documents/PO%204471%20costing.pdf"


STAFF = {
    "roles": ["read"],
    "grantedToV2": {
        "siteUser": {"loginName": "c:0-.f|rolemanager|spo-grid-all-users/tenant"}
    },
}
ORG_LINK = {
    "id": "p-org",
    "roles": ["read"],
    "link": {"scope": "organization", "webUrl": NAMED},
}


class FakeShares:
    """Graph /shares metadata and the tenant download URL; records every request."""

    def __init__(
        self,
        name: str = "PO 4471 costing.pdf",
        folder: bool = False,
        shares_ok: bool = False,
        grants: list[dict[str, Any]] | None = None,
        owner: str | None = "emp-1",
    ) -> None:
        self.pages = [grants or []]  # one list of permissions per page
        self.owner = owner
        self.permission_status = 200
        self.name, self.folder, self.shares_ok = name, folder, shares_ok
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.requests.append(f"{host}{unquote(request.url.path)}")
        if host == "graph.microsoft.com":
            path = unquote(request.url.path)
            if path.endswith("/drives/d1/items/i1/content"):
                return httpx.Response(
                    302,
                    headers={
                        "location": "https://contoso.sharepoint.com/_layouts/download?x=1"
                    },
                )
            if path.endswith("/drives/d1/items/i1/permissions"):
                if self.permission_status != 200:
                    return httpx.Response(self.permission_status, json={})
                page = int(request.url.params.get("page") or 0)
                listed: dict[str, Any] = {"value": self.pages[page]}
                if page + 1 < len(self.pages):
                    listed["@odata.nextLink"] = (
                        f"{message_files.GRAPH}/drives/d1/items/i1/permissions?page={page + 1}"
                    )
                return httpx.Response(200, json=listed)
            if path.endswith("/drives/d1"):
                who = {"user": {"id": self.owner}} if self.owner else {"group": {"id": "g"}}
                return httpx.Response(200, json={"id": "d1", "owner": who})
            if path.endswith("/sites/root"):
                return httpx.Response(200, json={"id": "root"})
            if "/shares/" in path and not self.shares_ok:
                return httpx.Response(403, json={"error": {"code": "accessDenied"}})
            if path.endswith("/drives"):
                web = "https://contoso.sharepoint.com/sites/Sales/Shared Documents"
                return httpx.Response(
                    200, json={"value": [{"id": "d1", "webUrl": web}]}
                )
            if "/root:/" not in path and "/shares/" not in path:
                assert path.endswith("/sites/contoso.sharepoint.com:/sites/Sales")
                return httpx.Response(200, json={"id": "site-1"})
            assert "/shares/" in path or path.endswith(
                "/drives/d1/root:/PO 4471 costing.pdf"
            )
            body: dict[str, Any] = {
                "id": "i1",
                "name": self.name,
                "size": len(PDF_BYTES),
                "parentReference": {"driveId": "d1"},
            }
            if self.folder:
                body["folder"] = {"childCount": 3}
            else:
                body["file"] = {}  # no downloadUrl: Graph omits it for app reads
            return httpx.Response(200, json=body)
        assert host == "contoso.sharepoint.com", "no arbitrary external fetch"
        return httpx.Response(200, content=PDF_BYTES)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    @property
    def downloads(self) -> int:
        return sum(1 for r in self.requests if "/_layouts/download" in r)


@pytest.fixture(autouse=True)
def _spend_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.config import get_settings

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _reset(db: Any) -> None:
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread, cmap.message_file")
    db.commit()


def _chat(db: Any, ext: str, html: str, body_text: str, at: datetime) -> tuple:
    raw = {
        "id": ext,
        "body": {"contentType": "html", "content": html},
        "attachments": [],
    }
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
        "sent_at, body_text, raw, content_hash) VALUES ('teams_chat', %s, 'chat-1', "
        "'emp-1', %s, %s, %s, %s)",
        (ext, at, body_text, Json(raw), f"h-{ext}"),
    )
    row = db.execute(
        "SELECT id::text, origin, external_id, thread_key, raw FROM cmap.intake_item "
        "WHERE external_id = %s",
        (ext,),
    ).fetchone()
    db.commit()
    return row


def _files(db: Any) -> list[tuple]:
    return db.execute(
        "SELECT surface, status, gap_reason, source_id::text FROM cmap.message_file "
        "ORDER BY first_seen_at"
    ).fetchall()


def test_body_links_only_tenant_files() -> None:
    raw = {
        "body": {
            "content": (
                f'<p>see <a href="{NAMED}">costing</a> and {LINK}. '
                "also https://evil.example.com/x.pdf and "
                "https://graph.microsoft.com/v1.0/chats/1/messages/2/hostedContents/3/$value</p>"
            )
        },
        "attachments": [],
    }
    assert message_files.body_links(raw) == [NAMED, LINK]
    refs = message_files.teams_files(raw)
    links = [r for r in refs if r.surface == "link"]
    assert [r.url for r in links] == [NAMED, LINK]
    assert links[0].name == "PO 4471 costing.pdf" and links[1].name == ""


def test_link_already_attached_is_not_doubled() -> None:
    raw = {
        "body": {"content": f'<a href="{NAMED}">x</a>'},
        "attachments": [
            {
                "id": "a1",
                "contentType": "reference",
                "contentUrl": NAMED,
                "name": "x.pdf",
            }
        ],
    }
    refs = message_files.teams_files(raw)
    assert [r.surface for r in refs] == ["reference"]


@pytest.mark.parametrize(
    "name",
    ["Jane resume 2026.pdf", "wedding photos.zip", "2025 tax return.pdf", "W-2.pdf"],
)
def test_personal_names_skip_without_a_model(name: str) -> None:
    assert teams_links.judge_relevance("here you go", name) == (False, "personal_name")


def test_relevant_link_is_read_and_retracted_with_its_message(
    db: Any, storage: Any
) -> None:
    _chat(
        db,
        "m0",
        "<p>Factory needs the PO 4471 costing today</p>",
        f"Factory needs the PO 4471 costing today {LINK}",
        T0,
    )
    row = _chat(
        db,
        "m1",
        f'<p>here: <a href="{NAMED}">link</a></p>',
        f"here: {NAMED}",
        T0 + timedelta(minutes=1),
    )
    seen: dict[str, str] = {}

    def judge(context: str, name: str) -> tuple[bool, str]:
        seen["context"], seen["name"] = context, name
        return True, "company_operations"

    shares = FakeShares(grants=[STAFF])
    with shares.client() as client:
        counts = message_files.capture_message(db, client, row, judge=judge)
    db.commit()
    assert counts["ready"] == 1 and counts["skipped"] == 0
    # The gate saw the earlier chat line and the real name from Graph metadata.
    assert "PO 4471 costing today" in seen["context"]
    assert "sharepoint.com" not in seen["context"]
    assert seen["name"] == "PO 4471 costing.pdf"
    ((surface, status, gap, source_id),) = _files(db)
    assert (surface, status, gap) == ("link", "ready", None)

    retract_intake_item(db, "teams_chat", "m1")
    db.commit()
    assert db.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s::uuid",
        (source_id,),
    ).fetchone()[0]


def test_irrelevant_link_is_skipped_with_reason_and_never_downloaded(
    db: Any, storage: Any
) -> None:
    row = _chat(db, "m2", f"<p>lol look {NAMED}</p>", "lol look", T0)
    shares = FakeShares(name="beach day.jpg", grants=[STAFF])
    with shares.client() as client:
        counts = message_files.capture_message(
            db, client, row, judge=lambda c, n: (False, "personal")
        )
    db.commit()
    assert counts["skipped"] == 1 and counts["ready"] == 0
    assert shares.downloads == 0
    assert _files(db) == [("link", "gap", "not_relevant:personal", None)]
    assert storage.list() == []


def test_unjudged_link_is_retried_not_read(db: Any, storage: Any) -> None:
    row = _chat(db, "m3", f"<p>{NAMED}</p>", "", T0)
    shares = FakeShares(grants=[STAFF])
    with shares.client() as client:
        counts = message_files.capture_message(db, client, row, judge=lambda c, n: None)
    db.commit()
    assert counts["retry"] == 1 and shares.downloads == 0
    assert db.execute(
        "SELECT files_scanned_at IS NULL FROM cmap.intake_item WHERE external_id = 'm3'"
    ).fetchone()[0]


def test_folder_link_is_a_gap(db: Any, storage: Any) -> None:
    row = _chat(db, "m4", f"<p>{NAMED}</p>", "", T0)
    shares = FakeShares(folder=True)
    with shares.client() as client:
        counts = message_files.capture_message(
            db, client, row, judge=lambda c, n: (True, "company_operations")
        )
    db.commit()
    assert counts["gap"] == 1
    assert _files(db)[0][2] == message_files.GAP_NOT_FILE


def test_recovery_rescans_old_messages_with_links(db: Any) -> None:
    _chat(db, "m5", f"<p>{LINK}</p>", "", T0)
    _chat(db, "m6", "<p>no link</p>", "no link", T0)
    db.execute("UPDATE cmap.intake_item SET files_scanned_at = now()")
    assert message_files.mark_teams_links(db) == 1
    db.commit()
    pending = db.execute(message_files._PENDING_SQL, (10,)).fetchall()
    assert [r[2] for r in pending] == ["m5"]


@pytest.mark.parametrize("still_denied", [False, True])
def test_sweep_requeues_denied_links_once(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, still_denied: bool
) -> None:
    db.execute(
        "UPDATE cmap.connector_state SET cursor = cursor - 'teams_link_content_recovery' "
        "WHERE origin = 'teams_chat'"
    )
    row = _chat(db, "m9", f"<p>{NAMED}</p>", "", T0)
    ref = message_files.teams_files(row[4])[0]
    db.execute(
        "INSERT INTO cmap.message_file "
        "(origin, message_ref, thread_key, file_ref, surface, status, gap_reason) "
        "VALUES ('teams_chat', 'm9', 'chat-1', %s, 'link', 'gap', %s)",
        (ref.file_ref, message_files.GAP_DENIED),
    )
    db.execute("UPDATE cmap.intake_item SET files_scanned_at = now()")
    db.commit()
    monkeypatch.setattr(teams_links, "judge_relevance", lambda c, n: (True, "business"))
    shares = FakeShares(grants=[STAFF])

    def handler(request: httpx.Request) -> httpx.Response:
        if still_denied and request.url.host == "contoso.sharepoint.com":
            return httpx.Response(403)
        return shares.handler(request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        report = message_files.sweep(db, client)
        assert report["gap" if still_denied else "ready"] == 1
        assert message_files.sweep(db, client)["messages"] == 0
    expected = ("gap", message_files.GAP_DENIED) if still_denied else ("ready", None)
    assert _files(db)[0][1:3] == expected


def test_short_link_is_a_known_gap(db: Any, storage: Any) -> None:
    row = _chat(db, "m7", f"<p>{LINK}</p>", "", T0)
    shares = FakeShares()
    with shares.client() as client:
        counts = message_files.capture_message(
            db, client, row, judge=lambda c, n: (True, "company_operations")
        )
    db.commit()
    assert counts["gap"] == 1 and shares.downloads == 0
    assert _files(db) == [("link", "gap", message_files.GAP_SHORT_LINK, None)]


def test_short_link_read_when_graph_resolves_it(db: Any, storage: Any) -> None:
    row = _chat(db, "m8", f"<p>{LINK}</p>", "", T0)
    shares = FakeShares(shares_ok=True, grants=[STAFF])
    with shares.client() as client:
        counts = message_files.capture_message(
            db, client, row, judge=lambda c, n: (True, "company_operations")
        )
    db.commit()
    assert counts["ready"] == 1 and shares.downloads == 1
    assert _files(db)[0][:3] == ("link", "ready", None)


def test_business_event_names_reach_chat_judgment() -> None:
    assert teams_links.name_screen("Wedding collection pricing.xlsx") is None


def test_link_screens_graph_name_before_download(db: Any) -> None:
    url = "https://contoso.sharepoint.com/sites/Sales/_layouts/15/Doc.aspx?id=1"
    row = _chat(db, "renamed", url, "see attached", T0)
    shares = FakeShares(name="Jane resume.pdf", shares_ok=True, grants=[STAFF])
    with shares.client() as client:
        counts = message_files.capture_message(db, client, row)
    assert counts["skipped"] == 1 and shares.downloads == 0
    assert _files(db)[0][2] == "not_relevant:personal_name"


def test_recovery_compares_current_links_and_ignores_attachments(db: Any) -> None:
    row = _chat(db, "edited", LINK, "see attached", T0)
    old = message_files.teams_files(row[4])[0]
    db.execute(
        "INSERT INTO cmap.message_file "
        "(origin, message_ref, thread_key, file_ref, surface, status, gap_reason) "
        "VALUES ('teams_chat', 'edited', 'chat-1', %s, 'link', 'gap', 'short_link')",
        (old.file_ref,),
    )
    db.execute("UPDATE cmap.intake_item SET files_scanned_at = now()")
    assert message_files.mark_teams_links(db) == 0
    raw = row[4]
    raw["body"]["content"] = NAMED
    db.execute("UPDATE cmap.intake_item SET raw = %s", (Json(raw),))
    assert message_files.mark_teams_links(db) == 1
    raw["attachments"] = [{"contentType": "reference", "contentUrl": NAMED}]
    db.execute(
        "UPDATE cmap.intake_item SET raw = %s, files_scanned_at = now()", (Json(raw),)
    )
    assert message_files.mark_teams_links(db) == 0


@pytest.mark.parametrize("still_denied", [False, True])
def test_sweep_requeues_denied_references_once(
    db: Any, storage: Any, still_denied: bool
) -> None:
    db.execute(
        "UPDATE cmap.connector_state SET cursor = cursor - 'teams_reference_access_recovery' "
        "WHERE origin = 'teams_chat'"
    )
    row = _chat(db, "m10", "<p>attached file</p>", "attached file", T0)
    raw = row[4]
    raw["attachments"] = [
        {
            "id": "att-ref-1",
            "contentType": "reference",
            "name": "PO 4471 costing.pdf",
            "contentUrl": NAMED,
        }
    ]
    db.execute(
        "UPDATE cmap.intake_item SET raw = %s, files_scanned_at = now() "
        "WHERE external_id = 'm10'",
        (Json(raw),),
    )
    db.execute(
        "INSERT INTO cmap.message_file "
        "(origin, message_ref, thread_key, file_ref, surface, status, gap_reason) "
        "VALUES ('teams_chat', 'm10', 'chat-1', 'att-ref-1', 'reference', 'gap', %s)",
        (message_files.GAP_DENIED,),
    )
    db.commit()
    shares = FakeShares(grants=[STAFF])

    def handler(request: httpx.Request) -> httpx.Response:
        if still_denied and request.url.host == "contoso.sharepoint.com":
            return httpx.Response(403)
        return shares.handler(request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        report = message_files.sweep(db, client)
        assert report["gap" if still_denied else "ready"] == 1
        assert message_files.sweep(db, client)["messages"] == 0
    expected = ("gap", message_files.GAP_DENIED) if still_denied else ("ready", None)
    assert _files(db)[0][1:3] == expected


@pytest.mark.parametrize(
    "link, library, wanted",
    [
        # Office's "open in app" form still names the site and the file.
        (
            "https://contoso.sharepoint.com/:x:/r/sites/Sales/Shared%20Documents/PO.xlsx?web=1",
            "https://contoso.sharepoint.com/sites/Sales/Shared%20Documents",
            "PO.xlsx",
        ),
        # A name holding a literal "%20" is decoded once, not twice.
        (
            "https://contoso.sharepoint.com/sites/Sales/Shared%20Documents/PO%2520Final.pdf",
            "https://contoso.sharepoint.com/sites/Sales/Shared%20Documents",
            "PO%2520Final.pdf",
        ),
        # SharePoint addresses ignore case.
        (
            "https://contoso.sharepoint.com/sites/sales/shared%20documents/New/PO.xlsx",
            "https://contoso.sharepoint.com/sites/Sales/Shared%20Documents",
            "New/PO.xlsx",
        ),
    ],
)
def test_path_links_find_their_file(link: str, library: str, wanted: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/drives"):
            if request.url.params.get("page") != "2":
                other = "https://contoso.sharepoint.com/sites/Sales/Other"
                return httpx.Response(
                    200,
                    json={
                        "value": [{"id": "d0", "webUrl": other}],
                        "@odata.nextLink": f"{message_files.GRAPH}/sites/s1/drives?page=2",
                    },
                )
            return httpx.Response(200, json={"value": [{"id": "d1", "webUrl": library}]})
        return httpx.Response(200, json={"id": "s1"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        found = message_files._path_item_url(client, link)
    assert found == f"{message_files.GRAPH}/drives/d1/root:/{wanted}"


def test_link_to_another_library_is_not_matched() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/drives"):
            web = "https://contoso.sharepoint.com/sites/Sales/Shared"
            return httpx.Response(200, json={"value": [{"id": "d1", "webUrl": web}]})
        return httpx.Response(200, json={"id": "s1"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert message_files._path_item_url(client, NAMED) is None


def test_edited_message_is_read_again_and_loses_removed_files(db: Any, storage: Any) -> None:
    from brain.intake import graph_chats

    def store(content: str, reactions: list[str]) -> None:
        item = graph_chats.Item(
            external_id="edit-1",
            thread_key="chat-e:edit-1",
            author_ref="emp-1",
            sent_at=T0,
            body_text="see file",
            raw={"body": {"content": content}, "attachments": [], "reactions": reactions},
            content_hash="h",
        )
        thread = graph_chats.Thread(
            thread_key="chat-e:edit-1", title="t", items=[item]
        )
        graph_chats.store(db, [thread])
        db.commit()

    def pending() -> list[tuple]:
        rows = db.execute(message_files._PENDING_SQL, (10,)).fetchall()
        db.commit()
        return rows

    store(f"<p>{NAMED}</p>", [])
    with FakeShares(grants=[STAFF]).client() as client:
        message_files.capture_message(
            db, client, pending()[0], judge=lambda c, n: (True, "company_operations")
        )
        ((_, status, _, source_id),) = _files(db)
        assert status == "ready"
        store(f"<p>{NAMED}</p>", ["like"])
        assert pending() == []  # a reaction changes no file
        store("<p>never mind</p>", ["like"])  # the only file is gone
        assert message_files.sweep(db, client)["messages"] == 1
        assert message_files.sweep(db, client)["messages"] == 0
    assert _files(db) == []
    assert db.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s::uuid", (source_id,)
    ).fetchone()[0]


# ---------------------------------------------------------------- who may open it (#2080)


def _named(user: str, pid: str = "p-user", **extra: Any) -> dict[str, Any]:
    return {"id": pid, "roles": ["read"], "grantedToV2": {"user": {"id": user}}, **extra}


def _capture(
    db: Any, ext: str, shares: FakeShares, *, reference: bool = False
) -> dict[str, int]:
    row = _chat(db, ext, "<p>file</p>" if reference else f"<p>{NAMED}</p>", "PO file", T0)
    if reference:
        attached = {
            "id": "a1",
            "contentType": "reference",
            "name": "PO.pdf",
            "contentUrl": NAMED,
        }
        raw = {**row[4], "attachments": [attached]}
        db.execute(
            "UPDATE cmap.intake_item SET raw = %s WHERE external_id = %s", (Json(raw), ext)
        )
        db.commit()
        row = (*row[:4], raw)
    with shares.client() as client:
        return message_files.capture_message(
            db, client, row, judge=lambda c, n: (True, "company_operations")
        )


def _refused(db: Any, storage: Any, shares: FakeShares) -> None:
    assert _files(db)[0][1:] == ("gap", message_files.GAP_NOT_SHARED, None)
    assert shares.downloads == 0
    assert not any(r.endswith("/content") for r in shares.requests)
    assert storage.list() == []


def test_link_to_restricted_file_is_not_stored(db: Any, storage: Any) -> None:
    """Open only to other named people; the relevance check said yes."""
    shares = FakeShares(grants=[_named("emp-2")], owner="emp-3")
    assert _capture(db, "r1", shares)["gap"] == 1
    _refused(db, storage, shares)


@pytest.mark.parametrize("owner", ["emp-1", "emp-3"])
def test_link_to_private_file_is_not_stored(db: Any, storage: Any, owner: str) -> None:
    shares = FakeShares(owner=owner)
    assert _capture(db, "r2", shares)["gap"] == 1
    _refused(db, storage, shares)


def test_relevance_cannot_override_permission(db: Any, storage: Any) -> None:
    asked: list[str] = []

    def judge(context: str, name: str) -> tuple[bool, str]:
        asked.append(name)
        return True, "company_operations"

    row = _chat(db, "r3", f"<p>company business, please read {NAMED}</p>", "business", T0)
    shares = FakeShares(owner="emp-3")
    with shares.client() as client:
        message_files.capture_message(db, client, row, judge=judge)
    _refused(db, storage, shares)
    assert asked == []  # a refused file's name never reaches the model


def test_reference_attachment_checks_permission(db: Any, storage: Any) -> None:
    shares = FakeShares(owner="emp-3")
    assert _capture(db, "r4", shares, reference=True)["gap"] == 1
    _refused(db, storage, shares)
    named = FakeShares(grants=[_named("EMP-1")], owner="emp-3")
    assert _capture(db, "r5", named, reference=True)["gap"] == 1
    _refused(db, storage, named)


def test_company_wide_link_is_stored(db: Any, storage: Any) -> None:
    shares = FakeShares(grants=[ORG_LINK], owner="emp-3")
    assert _capture(db, "r6", shares)["ready"] == 1
    assert _files(db)[0][:3] == ("link", "ready", None)


def test_permission_error_retries_then_gap(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("brain.graph_ms.time.sleep", lambda s: None)
    shares = FakeShares()  # the sender owns it, but Graph is not answering
    shares.permission_status = 503
    row = _chat(db, "r7", f"<p>{NAMED}</p>", "PO file", T0)
    seen = []
    with shares.client() as client:
        for _ in range(message_files.MAX_ATTEMPTS):
            counts = message_files.capture_message(
                db, client, row, judge=lambda c, n: (True, "company_operations")
            )
            seen.append((counts["retry"], counts["gap"]))
    assert seen == [(1, 0)] * (message_files.MAX_ATTEMPTS - 1) + [(0, 1)]
    assert _files(db)[0][1:3] == ("gap", message_files.GAP_FETCH)
    assert shares.downloads == 0 and storage.list() == []


def _audience(
    shares: FakeShares, sender: str | None = "emp-1", shared_url: str | None = NAMED
) -> str | None:
    meta = {"id": "i1", "parentReference": {"driveId": "d1"}}
    with shares.client() as client:
        return message_files.file_audience(client, meta, sender, shared_url=shared_url)


@pytest.mark.parametrize("scope", ["organization", "anonymous"])
def test_company_link_requires_the_url_in_the_message(scope: str) -> None:
    grant = {**ORG_LINK, "link": {"scope": scope, "webUrl": LINK}}
    shares = FakeShares(grants=[grant], owner=None)
    assert _audience(shares, shared_url=LINK) == "company"
    assert _audience(shares, shared_url=NAMED) is None
    assert _audience(shares, shared_url=None) is None


def test_permission_pages_are_all_read() -> None:
    shares = FakeShares(owner="emp-3")
    shares.pages = [[_named("emp-2", "p1")], [_named("emp-1", "p2")]]
    assert _audience(shares) == "sender"
    shares.pages = [[_named("emp-2", "p1")], [_named("emp-4", "p2")]]
    assert _audience(shares) is None


@pytest.mark.parametrize(
    "grant",
    [
        {},
        {"id": "p", "link": ORG_LINK["link"]},  # no roles
        {**ORG_LINK, "link": {"scope": "organization"}},  # no URL
        {"id": "p", "roles": ["read"], "link": {"scope": "users"}},
        {"id": "p", "roles": ["read"], "link": {"scope": "existingAccess"}},
        {"id": "p", "roles": ["read"], "link": {"scope": "something-new"}},
        {"id": "p", "roles": ["read"], "link": "organization"},
        {"id": "p", "roles": ["read"], "grantedToV2": {"group": {"id": "emp-1"}}},
        {
            "id": "p",
            "roles": ["read"],
            "grantedToV2": {"siteGroup": {"displayName": "Everyone"}},
        },
        {**ORG_LINK, "expirationDateTime": "2020-01-01T00:00:00Z"},
        {**ORG_LINK, "expirationDateTime": "soon"},
        {**ORG_LINK, "hasPassword": True},
        {**ORG_LINK, "link": {**ORG_LINK["link"], "preventsDownload": True}},
        _named("emp-1", expirationDateTime="2020-01-01T00:00:00Z"),
    ],
)
def test_unclear_permission_fails_closed(grant: dict[str, Any]) -> None:
    assert _audience(FakeShares(grants=[grant], owner="emp-3")) is None
    assert _audience(FakeShares(grants=[grant], owner=None)) is None


def test_file_audience_cases() -> None:
    assert _audience(FakeShares(grants=[STAFF], owner=None)) == "company"
    live = {**ORG_LINK, "expirationDateTime": "0001-01-01T00:00:00Z"}
    assert _audience(FakeShares(grants=[live], owner=None)) == "company"
    link = {
        "id": "p",
        "roles": ["read"],
        "link": {"scope": "users"},
        "grantedToIdentitiesV2": [{"user": {"id": "emp-2"}}, {"user": {"id": "emp-1"}}],
    }
    assert _audience(FakeShares(grants=[link], owner="emp-3")) == "sender"
    assert _audience(FakeShares()) == "sender"  # the sender's own OneDrive
    # An unknown sender proves nothing, even against an unnamed owner.
    assert _audience(FakeShares(owner=None), None) is None
    assert _audience(FakeShares(owner=""), "") is None
    denied = FakeShares(owner="emp-3")
    denied.permission_status = 403
    assert _audience(denied) is None
    with FakeShares().client() as client:
        assert message_files.file_audience(client, {"id": "i1"}, "emp-1") is None


def _saved_counts(db: Any) -> dict[str, int]:
    counts = db.execute(
        "SELECT cursor->'file_access_counts' FROM cmap.connector_state "
        "WHERE origin = 'teams_chat'"
    ).fetchone()[0]
    db.commit()
    return counts


def test_access_check_job_counts_and_changes_no_file(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files read before #2080: counted by who may open them, never altered."""
    from brain.intake import collect

    _capture(db, "c1", FakeShares(grants=[STAFF]))
    before = (_files(db), storage.list())
    db.commit()
    refused = FakeShares()  # the sender's own drive, but Graph will not list it
    refused.permission_status = 403
    real = httpx.Client
    for shares, wanted in (
        (FakeShares(), "link_sender"),
        (FakeShares(grants=[ORG_LINK]), "link_company"),
        (FakeShares(owner="emp-3"), "link_not_proven"),
        (FakeShares(folder=True), "link_unknown"),
        (refused, "link_unknown"),
    ):
        transport = httpx.MockTransport(shares.handler)
        monkeypatch.setattr(
            collect.httpx, "Client", lambda _t=transport, **kw: real(transport=_t)
        )
        collect.handle_intake_collect(
            {"payload": {"mode": "file_access_check", "limit": 99999}}
        )
        assert _saved_counts(db) == {"sample": 1, "checked": 1, wanted: 1}
        assert shares.downloads == 0
    assert (_files(db), storage.list()) == before


def test_access_count_stops_at_its_time_limit(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.db import get_pool

    _capture(db, "c2", FakeShares(grants=[STAFF]))
    monkeypatch.setattr(message_files, "ACCESS_COUNT_SECONDS", -1)
    shares = FakeShares()
    with shares.client() as client:
        counts = message_files.count_file_access(get_pool(), client)
    assert counts == {"sample": 1, "checked": 0, "stopped_early": 1}
    assert shares.requests == []
