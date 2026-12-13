"""Step 5.1 gate: email collector on synthetic Graph fixtures (no live calls)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from brain import graph_ms
from brain.graph_ms import GraphPagingError
from brain.intake import graph_mail
from brain.migrate import migrate


@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    """No database needed for the pure tests in this module."""


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Nothing here truncates tables."""


SINCE = datetime(2026, 11, 1, tzinfo=UTC)
BOX_A = "person-a@example.test"
BOX_B = "person-b@example.test"


def mail(
    mid: str, conv: str, when: str, text: str = "synthetic words", **kw: Any
) -> dict[str, Any]:
    m = {
        "id": mid,
        "internetMessageId": f"<{mid}@example.test>",
        "conversationId": conv,
        "subject": "synthetic subject",
        "from": {"emailAddress": {"address": "Sender@Example.test"}},
        "receivedDateTime": when,
        "sentDateTime": when,
        "isDraft": False,
        "uniqueBody": {"contentType": "text", "content": text + "\r\nsecond line"},
    }
    m.update(kw)
    return m


def make_client(
    routes: dict[str, list[dict[str, Any]]], record: list[httpx.Request] | None = None
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if record is not None:
            record.append(request)
        pages = routes.get(request.url.path)
        if pages is None:
            return httpx.Response(404, json={})
        i = int(request.url.params.get("page", "0"))
        body = dict(pages[i])
        if i + 1 < len(pages):
            body["@odata.nextLink"] = (
                f"https://graph.microsoft.com{request.url.path}?page={i + 1}"
            )
        return httpx.Response(200, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_only_named_mailboxes_and_window_filter_requested() -> None:
    seen: list[httpx.Request] = []
    client = make_client(
        {
            f"/v1.0/users/{BOX_A}/messages": [{"value": []}],
            f"/v1.0/users/{BOX_B}/messages": [{"value": []}],
        },
        seen,
    )
    graph_mail.collect(client, [(BOX_A, "a"), (BOX_B, "b")], SINCE, graph_mail.Stats())
    msg_reqs = [r for r in seen if r.url.path.endswith("/messages")]
    assert {r.url.path for r in msg_reqs} == {
        f"/v1.0/users/{BOX_A}/messages",
        f"/v1.0/users/{BOX_B}/messages",
    }
    assert all(
        r.url.path.startswith((f"/v1.0/users/{BOX_A}/", f"/v1.0/users/{BOX_B}/"))
        for r in seen
    )
    for r in msg_reqs:
        assert r.url.params["$filter"] == "receivedDateTime ge 2026-11-01T00:00:00Z"
        assert "uniqueBody" in r.url.params["$select"]
        assert "internetMessageHeaders" in r.url.params["$select"]
        assert "parentFolderId" in r.url.params["$select"]
        # Subtype-only eventMessage property causes Graph HTTP 400 on /messages.
        assert "meetingMessageType" not in r.url.params["$select"]


def test_junk_and_deleted_folder_messages_are_skipped() -> None:
    client = make_client(
        {
            f"/v1.0/users/{BOX_A}/mailFolders/junkemail": [{"id": "junk-fid"}],
            f"/v1.0/users/{BOX_A}/mailFolders/deleteditems": [{"id": "del-fid"}],
            f"/v1.0/users/{BOX_A}/messages": [
                {
                    "value": [
                        mail("ok1", "conv-ok", "2026-11-06T10:00:00Z", parentFolderId="inbox-fid"),
                        mail("sp1", "conv-sp", "2026-11-06T09:00:00Z", parentFolderId="junk-fid"),
                        mail("dl1", "conv-dl", "2026-11-06T08:00:00Z", parentFolderId="del-fid"),
                    ]
                }
            ],
        }
    )
    stats = graph_mail.Stats()
    threads = graph_mail.collect(client, [(BOX_A, "a")], SINCE, stats)
    assert [t.thread_key for t in threads] == ["conv-ok"]
    assert stats.skipped == {"junk_or_deleted": 2}


def test_threads_by_conversation_paging_drafts_and_both_mailboxes() -> None:
    shared = mail("s1", "conv-1", "2026-11-05T10:00:00Z")
    client = make_client(
        {
            f"/v1.0/users/{BOX_A}/messages": [
                {"value": [mail("a2", "conv-1", "2026-11-06T10:00:00Z"), shared]},
                {
                    "value": [
                        mail("a1", "conv-2", "2026-11-04T10:00:00Z"),
                        mail("d1", "conv-2", "2026-11-03T10:00:00Z", isDraft=True),
                        mail("old", "conv-3", "2026-10-01T10:00:00Z"),
                    ]
                },
            ],
            f"/v1.0/users/{BOX_B}/messages": [
                {"value": [dict(shared, id="other-copy")]}
            ],
        }
    )
    stats = graph_mail.Stats()
    threads = graph_mail.collect(client, [(BOX_A, "a"), (BOX_B, "b")], SINCE, stats)
    by_key = {t.thread_key: t for t in threads}
    assert set(by_key) == {"conv-1", "conv-2"}
    assert [i.external_id for i in by_key["conv-1"].items] == [
        "<s1@example.test>",
        "<a2@example.test>",
    ]
    assert stats.skipped == {"draft": 1, "in_both_mailboxes": 1}
    assert stats.messages_kept == 3 and stats.threads == 2


def test_item_keeps_plain_text_and_original() -> None:
    m = mail("x1", "conv-9", "2026-11-05T10:00:00Z", text="hello")
    it = graph_mail._item(m)
    assert it.body_text == "hello\nsecond line"
    assert it.raw is m and it.author_ref == "sender@example.test"
    assert it.sent_at == datetime(2026, 11, 5, 10, tzinfo=UTC)


def test_retry_after_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(graph_ms.time, "sleep", sleeps.append)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "9999"}, json={})
        return httpx.Response(
            200, json={"value": [mail("r1", "c", "2026-11-05T10:00:00Z")]}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    threads = graph_mail.collect(client, [(BOX_A, "a")], SINCE, graph_mail.Stats())
    assert len(threads) == 1 and sleeps == [60.0]


def test_paging_loop_detected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "value": [],
                "@odata.nextLink": f"https://graph.microsoft.com/v1.0/users/{BOX_A}/messages?loop=1",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(GraphPagingError):
        graph_mail.collect(client, [(BOX_A, "a")], SINCE, graph_mail.Stats())


def test_inventory_finds_old_move_and_disappearance() -> None:
    message = mail("immutable", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    root = f"/v1.0/users/{BOX_A}"
    seen: list[httpx.Request] = []
    client = make_client({
        f"{root}/messages": [{"value": [message]}],
        f"{root}/messages/immutable": [message],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    }, seen)
    stats = graph_mail.Stats()
    _, present = graph_mail.reconcile_mailbox(client, BOX_A, SINCE, stats, [
        ("legacy-id", message["internetMessageId"], False, None, 1),
        ("missing", "<missing@example.test>", False, None, 1),
    ])
    assert present == {"immutable"}
    assert stats.copies == [(BOX_A, message)]
    assert stats.removed == [
        (BOX_A, "legacy-id", message["internetMessageId"]),
        (BOX_A, "missing", "<missing@example.test>"),
    ]
    assert "$filter" not in seen[0].url.params
    assert seen[0].url.params["$top"] == "1000"


def _batch_client(sub: dict[str, Any], seen: list[httpx.Request]) -> httpx.Client:
    message = mail("immutable", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    root = f"/v1.0/users/{BOX_A}"
    return make_client({
        f"{root}/messages": [{"value": [message]}],
        "/v1.0/$batch": [{"responses": [{"id": "0", **sub}]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    }, seen)


def test_tracked_copies_are_read_in_one_batch() -> None:
    message = mail("immutable", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    seen: list[httpx.Request] = []
    stats = graph_mail.Stats()
    graph_mail.reconcile_mailbox(
        _batch_client({"status": 200, "body": message}, seen), BOX_A, SINCE, stats,
        [("legacy-id", message["internetMessageId"], False, None, 1)],
    )
    assert stats.copies == [(BOX_A, message)]
    assert [r.url.path for r in seen if r.method == "POST"] == ["/v1.0/$batch"]
    assert not any(r.url.path.endswith("/messages/immutable") for r in seen)


def test_batch_404_means_item_changed() -> None:
    message = mail("immutable", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    with pytest.raises(GraphPagingError):
        graph_mail.reconcile_mailbox(
            _batch_client({"status": 404, "body": {}}, []), BOX_A, SINCE, graph_mail.Stats(),
            [("legacy-id", message["internetMessageId"], False, None, 1)],
        )


def test_inventory_rejects_incomplete_page() -> None:
    client = make_client({f"/v1.0/users/{BOX_A}/messages": [{"value": []}, {}]})
    with pytest.raises(GraphPagingError):
        graph_mail.reconcile_mailbox(client, BOX_A, SINCE, graph_mail.Stats(), [])


def test_mailbox_404_is_denial_even_when_folders_are_missing() -> None:
    from brain.intake.collect import mail_failure_kind

    with pytest.raises(httpx.HTTPStatusError) as denied:
        graph_mail.reconcile_mailbox(make_client({}), BOX_A, SINCE, graph_mail.Stats(), [])
    assert mail_failure_kind(denied.value) == "grant_lost"


def test_report_response_is_withheld_if_rights_change(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from contextlib import nullcontext
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.responses import StreamingResponse

    from brain import db
    from brain.mail_privacy import MailPrivacyMiddleware

    version = 1

    def execute(query: str) -> Any:
        assert "cmap.rights_version" in query
        return SimpleNamespace(fetchone=lambda: (version,))

    async def body():
        yield b'{"report": "withdrawn evidence"}'

    async def report(request: Any) -> StreamingResponse:
        nonlocal version
        version = 2
        return StreamingResponse(body(), media_type="application/json")

    conn = SimpleNamespace(execute=execute)
    monkeypatch.setattr(db, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(conn)))
    middleware = MailPrivacyMiddleware(Starlette())
    response = asyncio.run(middleware.dispatch(None, report))
    assert response.status_code == 503
    assert b"withdrawn evidence" not in response.body


def test_store_upserts_are_idempotent(db: Any) -> None:
    migrate()
    threads = [
        graph_mail.Thread(
            "syn-conv-db",
            "s",
            [graph_mail._item(mail("dbm1", "syn-conv-db", "2026-11-05T10:00:00Z"))],
        )
    ]

    def cleanup() -> None:
        db.execute(
            "DELETE FROM cmap.intake_item WHERE origin = 'email' AND thread_key = 'syn-conv-db'"
        )
        db.execute(
            "DELETE FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = 'syn-conv-db'"
        )
        db.commit()

    cleanup()
    try:
        graph_mail.store(db, threads)
        graph_mail.store(db, threads)
        n = db.execute(
            "SELECT count(*) FROM cmap.intake_item WHERE origin = 'email' AND thread_key = 'syn-conv-db'"
        ).fetchone()[0]
        rows = db.execute(
            "SELECT item_count, verdict FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = 'syn-conv-db'"
        ).fetchall()
        assert n == 1 and rows == [(1, "pending")]
    finally:
        cleanup()


def test_health_does_not_wait_on_the_rights_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Liveness carries no evidence: an unreachable rights check never blocks it."""
    import asyncio
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.responses import JSONResponse

    from brain import db
    from brain.mail_privacy import MailPrivacyMiddleware

    def broken() -> Any:
        raise AssertionError("health must not touch the database pool")

    async def health(request: Any) -> JSONResponse:
        return JSONResponse({"ok": True})

    monkeypatch.setattr(db, "get_pool", lambda: SimpleNamespace(connection=broken))
    request = SimpleNamespace(url=SimpleNamespace(path="/health"))
    response = asyncio.run(MailPrivacyMiddleware(Starlette()).dispatch(request, health))
    assert response.status_code == 200


def test_history_changes_hash_and_is_bounded_before_next_message(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.intake.clean import MAX_BODY_CHARS

    prefix = "a" * (MAX_BODY_CHARS - 1) + " "
    first = mail("a", "c", "2026-11-06T10:00:00Z", body={"content": prefix + "first"})
    second = mail("b", "c", "2026-11-06T09:00:00Z", body={"content": prefix + "other"})

    def messages(*_args):
        yield first
        assert len(first["body"]["content"]) == MAX_BODY_CHARS
        yield second

    monkeypatch.setattr(graph_mail, "graph_pages", messages)
    collected = graph_mail.mailbox_messages(None, BOX_A, SINCE, graph_mail.Stats())
    first_item, second_item = map(graph_mail._item, collected)
    assert first_item.body_text == second_item.body_text
    assert first["body"]["content"] == second["body"]["content"] == prefix
    assert first_item.content_hash != second_item.content_hash
    assert second["capture_gap"]["reason"] == "oversize"


@pytest.mark.parametrize("another_copy", [False, True])
def test_mail_copy_history_refresh_or_conflict(another_copy: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from brain.intake import mail_copies

    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [
        ("item", "old-reply-hash", None, None, "FYI", {}, None),
        (False, []),
        (another_copy,),
        ("external" if another_copy else "conversation",),
    ]
    invalidate = Mock()
    retract = Mock()
    reassemble = Mock()
    monkeypatch.setattr(mail_copies, "_invalidate_item_sources", invalidate)
    monkeypatch.setattr(mail_copies, "retract_intake_item", retract)
    monkeypatch.setattr(mail_copies, "queue_thread_reassembly", reassemble)
    raw = {"body": {"content": "FYI\nFrom: Buyer\nSent: Monday\nApproved to release."}}
    assert mail_copies.record_occurrence(
        conn, tenant_id="tenant", mailbox=BOX_A, provider_id="provider", internet_id="external",
        thread_key="conversation", sender=None, subject=None, sent_at=SINCE, body_text="FYI",
        folder_id=None, allowed_employee_ids=[], observed_at=SINCE, raw=raw,
    ) == "item"
    queries = [call.args[0] for call in conn.execute.call_args_list]
    if another_copy:
        assert any("SET restricted_review = true" in sql for sql in queries)
        retract.assert_called_once_with(conn, "email", "external")
        reassemble.assert_not_called()
    else:
        assert any("SET raw =" in sql for sql in queries)
        reassemble.assert_called_once_with(conn, "email", "conversation")
        retract.assert_not_called()
