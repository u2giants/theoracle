"""Step 5.1 gate: email collector on synthetic Graph fixtures (no live calls)."""

from __future__ import annotations

import json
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


PERSON = "person@example.test"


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


@pytest.mark.parametrize("recent", [True, False])
@pytest.mark.parametrize(
    ("subject", "folder", "folder_known", "skipped", "sender"),
    [
        ("Synchronization Log: ", "sync", True, True, PERSON),
        ("同步处理日志: ", "sync", True, True, PERSON),
        ("Modification Resolution", "sync", True, True, PERSON),
        # Email about a synchronization problem, or anything a person files there.
        ("Synchronization Log: ", "inbox", True, False, PERSON),
        ("RE: Synchronization Log: ", "sync", True, False, PERSON),
        ("Synchronization problem with the item list", "inbox", True, False, PERSON),
        ("Order 1234", "sync", True, False, PERSON),
        # An unknown folder skips nothing.
        ("Synchronization Log: ", "sync", False, False, PERSON),
        # A notice from Teams, in any language, but not email about Teams.
        ("Ana sent a message", "inbox", True, True, "No-Reply@teams.mail.microsoft"),
        ("Ana 发送了一条消息", "inbox", False, True, "no-reply@teams.mail.microsoft"),
        ("Ana sent a message", "inbox", True, False, PERSON),
        ("Fwd: Ana sent a message in Microsoft Teams", "inbox", True, False, PERSON),
        ("Your order", "inbox", True, False, "no-reply@customer.example"),
        ("Team news", "inbox", True, False, "news@teams.mail.microsoft"),
    ],
)
def test_only_mail_a_program_writes_is_skipped(
    subject: str, folder: str, folder_known: bool, skipped: bool, sender: str, recent: bool
) -> None:
    when = "2026-11-06T10:00:00Z" if recent else "2026-10-01T00:00:00Z"
    message = mail(
        "m", "conv", when, parentFolderId=folder, subject=subject,
        **{"from": {"emailAddress": {"address": sender}}},
    )
    root = f"/v1.0/users/{BOX_A}"
    client = make_client({
        f"{root}/messages": [{"value": [message]}],
        "/v1.0/$batch": [{"responses": [{"id": "0", "status": 200, "body": message}]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
        f"{root}/mailFolders/syncissues": [{"id": "sync"} if folder_known else {}],
    })
    floor = datetime(2026, 9, 1, tzinfo=UTC)
    stats = graph_mail.Stats()
    threads, present = graph_mail.reconcile_mailbox(client, BOX_A, SINCE, stats, [], floor)
    assert (len(threads), present) == (0 if skipped else 1, {"m"})
    # One stored before this rule is left alone, not reported as removed.
    stats = graph_mail.Stats()
    tracked = [("m", message["internetMessageId"], False, None, 1)]
    _, present = graph_mail.reconcile_mailbox(client, BOX_A, SINCE, stats, tracked, floor)
    assert (present, stats.removed) == ({"m"}, [])


@pytest.mark.parametrize(
    ("link", "skipped"),
    [
        ("chat/19:a1@thread.v2/conversations?tenantId=t", True),
        ("chat/19:a_b@unq.gbl.spaces/conversations?tenantId=t", True),
        ("message/19:a_B-1@thread.tacv2/1700000000000?tenantId=t", False),
        ("message/19%3aa_B-1%40thread.tacv2/1700000000000?tenantId=t", False),
        # A summary of several chats and one channel.
        ("chat/19:a1@thread.v2/x> <https://teams.microsoft.com/l/message/19:b@thread.tacv2/1", False),
    ],
)
@pytest.mark.parametrize("part", ["uniqueBody", "body"])
def test_a_notice_of_a_channel_post_is_collected(link: str, skipped: bool, part: str) -> None:
    text = f"Ana posted <https://teams.microsoft.com/l/{link}>"
    message = mail("m", "conv", "2026-11-06T10:00:00Z", parentFolderId="inbox")
    message["from"] = {"emailAddress": {"address": "no-reply@teams.mail.microsoft"}}
    message[part] = {"contentType": "text", "content": text}
    root = f"/v1.0/users/{BOX_A}"
    client = make_client({
        f"{root}/messages": [{"value": [message]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    })
    threads, present = graph_mail.reconcile_mailbox(client, BOX_A, SINCE, graph_mail.Stats(), [])
    assert (len(threads), present) == (0 if skipped else 1, {"m"})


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


def test_withdrawn_removed_copy_is_not_fetched_again() -> None:
    seen: list[httpx.Request] = []
    ext = "<immutable@example.test>"
    _, present = graph_mail.reconcile_mailbox(
        _batch_client({"status": 404}, seen), BOX_A, SINCE, graph_mail.Stats(),
        [("immutable", ext, True, "mandatory_erasure", 1)], withdrawn={ext},
    )
    assert present == {"immutable"}
    assert not any(r.method == "POST" or r.url.path.endswith("/messages/immutable") for r in seen)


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
    """A stalled rights lookup must leave the real sync health route runnable."""
    import asyncio
    import threading

    from anyio.to_thread import current_default_thread_limiter

    from brain import db, main

    monkeypatch.setattr(main, "get_settings", lambda: None)
    monkeypatch.setattr(main, "check_database", lambda settings: True)
    monkeypatch.setattr(main, "check_graph", lambda settings: True)

    async def probe() -> None:
        current_default_thread_limiter().total_tokens = 1
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()

        def stalled_pool() -> Any:
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=5)
            raise RuntimeError("rights unavailable")

        monkeypatch.setattr(db, "get_pool", stalled_pool)
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            pending = asyncio.create_task(client.get("/report"))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                response = await asyncio.wait_for(client.get("/health"), timeout=2)
                assert response.status_code == 200
                body = response.json()
                assert (body["ok"], body["db"], body["graph"]) == (True, True, True)
            finally:
                release.set()
                withheld = await pending
            assert withheld.status_code == 503

    asyncio.run(probe())


def test_mailbox_failure_keeps_only_graph_error_code() -> None:
    """#768 B1: an unreachable mailbox shows Graph's code, never its message."""
    from brain.intake.collect import graph_error_code

    req = httpx.Request("GET", "https://example.invalid/users/x/messages")

    def err(body: Any) -> httpx.HTTPStatusError:
        resp = httpx.Response(404, request=req, json=body)
        return httpx.HTTPStatusError("boom", request=req, response=resp)

    body = {"error": {"code": "MailboxNotEnabledForRESTAPI", "message": "secret@x"}}
    assert graph_error_code(err(body)) == "MailboxNotEnabledForRESTAPI"
    assert graph_error_code(err({"error": {"code": "a b@x"}})) is None
    assert graph_error_code(err({})) is None
    assert graph_error_code(ValueError()) is None


def test_inventory_collects_moved_in_window_mail_the_date_read_missed() -> None:
    """#768 B1: mail older than the delta window but inside the collection
    window (moved in from another folder, or delivered late) is collected."""
    moved = mail("moved", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    old = mail("old", "conv2", "2026-06-01T00:00:00Z", parentFolderId="inbox")
    root = f"/v1.0/users/{BOX_A}"
    client = make_client({
        f"{root}/messages": [{"value": [moved, old]}],
        "/v1.0/$batch": [{"responses": [{"id": "0", "status": 200, "body": moved}]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    })
    stats = graph_mail.Stats()
    threads, present = graph_mail.reconcile_mailbox(
        client, BOX_A, SINCE, stats, [], datetime(2026, 9, 1, tzinfo=UTC)
    )
    assert present == {"moved", "old"}
    assert stats.caught_up == 1
    assert [i.external_id for t in threads for i in t.items] == [moved["internetMessageId"]]
    # Without a floor nothing outside the delta window is read.
    stats = graph_mail.Stats()
    threads, _ = graph_mail.reconcile_mailbox(client, BOX_A, SINCE, stats, [])
    assert stats.caught_up == 0 and threads == []


@pytest.mark.parametrize(("removed", "read"), [(False, 0), (True, 1)])
def test_a_long_message_id_is_not_collected_again_every_pass(removed: bool, read: int) -> None:
    """#2271: the mailbox list shortens a message id of over 255 characters."""
    whole = f"<{'x' * 260}@example.test>"
    message = mail("long", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    message["internetMessageId"] = whole
    root = f"/v1.0/users/{BOX_A}"
    client = make_client({
        f"{root}/messages": [{"value": [{**message, "internetMessageId": whole[:255]}]}],
        "/v1.0/$batch": [{"responses": [{"id": "0", "status": 200, "body": message}]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    })
    stats = graph_mail.Stats()
    _, present = graph_mail.reconcile_mailbox(
        client, BOX_A, SINCE, stats,
        [("long", whole, removed, "last_copy" if removed else None, 1)],
        datetime(2026, 9, 1, tzinfo=UTC),
    )
    # A copy that was removed and is back is still read.
    assert (present, stats.caught_up, stats.removed) == ({"long"}, read, [])


@pytest.mark.parametrize("failure_status", [None, 401, 429, 503])
def test_catch_up_drains_all_batches_or_stops_on_provider_failure(
    failure_status: int | None,
) -> None:
    messages = {
        f"m{i}": mail(f"m{i}", f"c{i}", "2026-10-01T00:00:00Z", parentFolderId="inbox")
        for i in range(201)
    }
    root = f"/v1.0/users/{BOX_A}"
    listing = make_client({
        f"{root}/messages": [{"value": list(messages.values())}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    })
    batch_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.path in {
                f"{root}/messages",
                f"{root}/mailFolders/junkemail",
                f"{root}/mailFolders/deleteditems",
            }
            return listing.send(request)
        assert request.url.path == "/v1.0/$batch"
        reads = json.loads(request.content)["requests"]
        batch_sizes.append(len(reads))
        return httpx.Response(200, json={"responses": [
            {"id": read["id"], "status": failure_status or 200,
             "body": messages[read["url"].split("?")[0].rsplit("/", 1)[1]]}
            for read in reversed(reads)
        ]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    args = (client, BOX_A, SINCE, graph_mail.Stats(), [], datetime(2026, 9, 1, tzinfo=UTC))
    if failure_status is not None:
        with pytest.raises(httpx.HTTPStatusError) as failure:
            graph_mail.reconcile_mailbox(*args)
        assert failure.value.response.status_code == failure_status
        assert batch_sizes == [20]
    else:
        threads, _ = graph_mail.reconcile_mailbox(*args)
        assert {item.raw["id"] for thread in threads for item in thread.items} == messages.keys()
        assert batch_sizes == [20] * 10 + [1]


def test_unreadable_catch_up_batch_falls_back_to_single_reads() -> None:
    """#768 B1: a non-JSON $batch reply no longer fails the mailbox."""
    moved = mail("moved", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    root = f"/v1.0/users/{BOX_A}"
    routes = {
        f"{root}/messages": [{"value": [moved]}],
        f"{root}/messages/moved": [moved],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("$batch"):
            return httpx.Response(200, content=b"not json")
        pages = routes.get(request.url.path)
        if pages is None:
            return httpx.Response(404, json={})
        return httpx.Response(200, json=pages[0])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = graph_mail.Stats()
    threads, _ = graph_mail.reconcile_mailbox(
        client, BOX_A, SINCE, stats, [], datetime(2026, 9, 1, tzinfo=UTC)
    )
    assert stats.caught_up == 1
    assert [i.external_id for t in threads for i in t.items] == [moved["internetMessageId"]]


def test_catch_up_skips_withdrawn_and_reads_newest_first() -> None:
    """#768 B1: copies withdrawn for good are not read again; misses are read
    newest first."""
    msgs = [
        mail(f"m{i}", f"c{i}", f"2026-10-0{i + 1}T00:00:00Z", parentFolderId="inbox")
        for i in range(3)
    ]
    root = f"/v1.0/users/{BOX_A}"
    seen: list[httpx.Request] = []
    client = make_client(
        {
            f"{root}/messages": [{"value": msgs}],
            f"{root}/mailFolders/junkemail": [{"id": "junk"}],
            f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
        },
        seen,
    )
    withdrawn = {msgs[2]["internetMessageId"]}
    try:
        graph_mail.reconcile_mailbox(
            client, BOX_A, SINCE, graph_mail.Stats(), [], datetime(2026, 9, 1, tzinfo=UTC),
            withdrawn,
        )
    except Exception:  # noqa: BLE001 - the mock has no $batch route
        pass
    batch = [r for r in seen if r.url.path.endswith("$batch")]
    assert batch
    body = batch[0].content.decode()
    assert "m2" not in body and body.index("m1") < body.index("m0")


@pytest.mark.parametrize("paused", [True, False])
def test_reread_pause_and_retry(monkeypatch: pytest.MonkeyPatch, paused: bool) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    from brain.intake import collect

    conn = Mock()
    monkeypatch.setattr(
        collect, "get_pool", lambda _: SimpleNamespace(connection=lambda: nullcontext(conn))
    )
    monkeypatch.setattr(
        collect,
        "_states",
        lambda _: {
            "email": {
                "status": "paused" if paused else "healthy",
                "backoff_until": None,
                "cursor": {"b1_reread_started_at": datetime.now(UTC).isoformat()},
            }
        },
    )
    roster = Mock(return_value=[
        SimpleNamespace(origins=["email"], email="a@test.invalid", employee_id="a", backfill_days=30)
    ])
    read = Mock(side_effect=GraphPagingError("incomplete inventory"))
    failure = Mock()
    monkeypatch.setattr(collect, "_roster", roster)
    monkeypatch.setattr(collect, "_mail_baseline", lambda *_: ([], None))
    monkeypatch.setattr(collect, "_read_mail", read)
    monkeypatch.setattr(collect, "_record_mail_failure", failure)

    if paused:
        assert collect.run_mail_reread()["skipped"] == "paused"
        roster.assert_not_called()
        read.assert_not_called()
        failure.assert_not_called()
    else:
        with pytest.raises(RuntimeError, match="Mail reread incomplete"):
            collect.run_mail_reread()
        read.assert_called_once()
        failure.assert_called_once()
        conn.rollback.assert_called_once()
    conn.execute.assert_not_called()


def test_reread_records_inventory_before_removing_copies(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from brain.intake import collect, mail_copies

    conn = Mock()
    person = SimpleNamespace(email="a@test.invalid", employee_id="a")
    stats = graph_mail.Stats()
    stats.removed.append((person.email, "deleted", "<message@test.invalid>"))
    remove = Mock(return_value="copy_removed")
    monkeypatch.setattr(mail_copies, "mark_verified", Mock())
    monkeypatch.setattr(mail_copies, "remove_occurrence", remove)

    collect._record_mail_copies(conn, person, stats, present=set(), defer_removals=True)
    remove.assert_not_called()
    collect._record_mail_copies(conn, person, stats, present=set())
    remove.assert_called_once()


def test_missing_catch_up_copy_does_not_fail_the_mailbox() -> None:
    moved = mail("moved", "conv", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    root = f"/v1.0/users/{BOX_A}"
    client = make_client({
        f"{root}/messages": [{"value": [moved]}],
        "/v1.0/$batch": [{"responses": [{"id": "0", "status": 404}]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    })
    stats = graph_mail.Stats()
    threads, present = graph_mail.reconcile_mailbox(
        client, BOX_A, SINCE, stats, [], datetime(2026, 9, 1, tzinfo=UTC)
    )
    assert present == {"moved"} and threads == []
    assert stats.caught_up == 0 and stats.skipped["catch_up_unreadable"] == 1


def test_catch_up_item_500_is_read_singly_then_skipped(monkeypatch) -> None:
    """#768 B1: one message Graph cannot serve no longer fails the mailbox."""
    monkeypatch.setattr("brain.graph_ms.time.sleep", lambda _s: None)
    good = mail("good", "c1", "2026-10-01T00:00:00Z", parentFolderId="inbox")
    bad = mail("bad", "c2", "2026-10-02T00:00:00Z", parentFolderId="inbox")
    root = f"/v1.0/users/{BOX_A}"
    routes = {
        f"{root}/messages": [{"value": [good, bad]}],
        f"{root}/mailFolders/junkemail": [{"id": "junk"}],
        f"{root}/mailFolders/deleteditems": [{"id": "deleted"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("$batch"):
            reads = json.loads(request.content)["requests"]
            return httpx.Response(200, json={"responses": [
                {"id": r["id"], "status": 500 if "/bad" in r["url"] else 200,
                 "body": {} if "/bad" in r["url"] else good}
                for r in reads
            ]})
        if request.url.path == f"{root}/messages/bad":
            return httpx.Response(500, json={})
        pages = routes.get(request.url.path)
        if pages is None:
            return httpx.Response(404, json={})
        return httpx.Response(200, json=pages[0])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = graph_mail.Stats()
    threads, _ = graph_mail.reconcile_mailbox(
        client, BOX_A, SINCE, stats, [], datetime(2026, 9, 1, tzinfo=UTC)
    )
    assert [i.raw["id"] for t in threads for i in t.items] == ["good"]
    assert stats.skipped.get("catch_up_unreadable") == 1


def test_catch_up_singles_stop_at_the_time_budget(monkeypatch) -> None:
    """#768 B1: unreadable catch-up mail never holds a pass on one mailbox."""
    monkeypatch.setattr(graph_mail.time, "sleep", lambda _s: None)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(500, json={})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = graph_mail.Stats()
    items = [(f"m{i}", "inbox", f"<m{i}>") for i in range(5)]
    past = graph_mail.time.monotonic() - 1
    assert list(graph_mail._catch_up_singly(client, BOX_A, items, stats, past)) == []
    assert calls == [] and stats.skipped == {"catch_up_deferred": 5}


def _failing_mailbox(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str] | None = None
) -> tuple[httpx.Client, list[float], list[str]]:
    """Every catch-up batch answers 500 and every single read answers ``status``."""
    clock = [0.0]
    sleeps: list[float] = []
    calls: list[str] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(graph_mail.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(graph_mail.time, "sleep", sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("$batch"):
            return httpx.Response(500, json={})
        clock[0] += 20
        calls.append(request.url.path.rsplit("/", 1)[1])
        # Every third message reads, so the failures never look like an outage.
        if int(calls[-1][1:]) % 3 == 0:
            return httpx.Response(200, json={"id": calls[-1]})
        return httpx.Response(status, json={}, headers=headers)

    return httpx.Client(transport=httpx.MockTransport(handler)), sleeps, calls


def test_catch_up_singles_share_one_budget_and_rotate(monkeypatch) -> None:
    """#1781: ten failing batches hold a mailbox for two minutes, not twenty,
    and the next run does not start with the same messages."""
    monkeypatch.setattr(graph_mail.random, "shuffle", lambda groups: groups.reverse())
    client, _, calls = _failing_mailbox(monkeypatch, 500)
    stats = graph_mail.Stats()
    items = [(f"m{i}", "inbox", f"<m{i}>") for i in range(200)]
    read = list(graph_mail._catch_up_messages(client, BOX_A, items, stats))
    assert graph_mail.time.monotonic() <= graph_mail.CATCH_UP_BUDGET_SECONDS + 20
    assert calls[0] == "m180"
    assert len(read) + sum(stats.skipped.values()) == 200
    assert stats.skipped["catch_up_deferred"] > 190


def test_catch_up_single_waits_as_long_as_graph_asks(monkeypatch) -> None:
    client, sleeps, _ = _failing_mailbox(monkeypatch, 429, {"Retry-After": "7"})
    items = [("m1", "inbox", "<m1>")]
    with pytest.raises(httpx.HTTPStatusError):
        list(graph_mail._catch_up_messages(client, BOX_A, items, graph_mail.Stats()))
    assert sleeps == [7.0]
    # A wait past the budget is not cut short: throttling stops the mailbox,
    # a plain 500 leaves the message for the next run.
    for status in (429, 500):
        client, sleeps, calls = _failing_mailbox(monkeypatch, status, {"Retry-After": "600"})
        stats = graph_mail.Stats()
        run = graph_mail._catch_up_messages(client, BOX_A, items, stats)
        if status == 429:
            with pytest.raises(httpx.HTTPStatusError):
                list(run)
        else:
            assert list(run) == [] and stats.skipped == {"catch_up_deferred": 1}
        assert sleeps == [] and calls == ["m1"]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_catch_up_service_outage_fails_the_mailbox(monkeypatch, status: int) -> None:
    client, _, calls = _failing_mailbox(monkeypatch, status)
    stats = graph_mail.Stats()
    with pytest.raises(httpx.HTTPStatusError):
        list(graph_mail._catch_up_messages(client, BOX_A, [("m1", "inbox", "<m1>")], stats))
    assert calls == ["m1", "m1"] and not stats.skipped


@pytest.mark.parametrize("fail", [False, True])
def test_mail_freshness_waits_for_last_removal(monkeypatch: pytest.MonkeyPatch, fail: bool) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from brain.intake import collect, mail_copies

    conn = Mock()
    person = SimpleNamespace(email=BOX_A, employee_id="a", mail_floor=SINCE)
    stats = graph_mail.Stats(removed=[(BOX_A, "a", "<a>"), (BOX_A, "b", "<b>")])
    monkeypatch.setattr(collect, "_mail_baseline", lambda *_: ([], None))
    monkeypatch.setattr(collect, "_withdrawn_ids", lambda *_: frozenset())
    monkeypatch.setattr(collect, "_read_mail", lambda *_: ([], set(), stats))
    monkeypatch.setattr(collect, "has_mail_occurrence", lambda *_: False)
    monkeypatch.setattr(mail_copies, "remove_occurrence", lambda *a, **kw: "unknown")
    verified = Mock()
    monkeypatch.setattr(mail_copies, "mark_verified", verified)

    def retract(_conn: Any, origin: str, ext: str, legacy_only: bool) -> bool:
        verified.assert_not_called()
        if ext == "<b>" and fail:
            raise RuntimeError("removal failed")
        return True

    monkeypatch.setattr(collect, "retract_intake_item", retract)
    if fail:
        with pytest.raises(RuntimeError, match="removal failed"):
            collect._fetch_mail(conn, person, SINCE)
        verified.assert_not_called()
    else:
        assert collect._fetch_mail(conn, person, SINCE).retracted == 2
        verified.assert_called_once()


def _exchange_cid(mailbox_guid: str, suffix: bytes) -> str:
    import base64

    assert len(suffix) == 16
    raw = b"\x00\x04\x24\x00" + mailbox_guid.encode("ascii") + b"\x00\x10\x00" + suffix
    return base64.urlsafe_b64encode(raw).decode("ascii")


def test_exchange_conversation_key_strips_mailbox_guid() -> None:
    suffix = bytes(range(16))
    cid_a = _exchange_cid("11111111-2222-3333-4444-555555555555", suffix)
    cid_b = _exchange_cid("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", suffix)
    cid_other = _exchange_cid("11111111-2222-3333-4444-555555555555", bytes(range(16, 32)))
    key_a = graph_mail.exchange_conversation_key(cid_a)
    assert key_a == f"exconv:{suffix.hex()}"
    assert graph_mail.exchange_conversation_key(cid_b) == key_a
    assert graph_mail.exchange_conversation_key(cid_other) != key_a
    assert graph_mail.exchange_conversation_key("conv-1") is None
    assert graph_mail.exchange_conversation_key("ilona-607-v1:abc") is None
    assert graph_mail.exchange_conversation_key(None) is None


def test_collect_groups_cross_mailbox_exchange_conversations() -> None:
    suffix = b"\x12\x34" * 8
    cid_a = _exchange_cid("11111111-2222-3333-4444-555555555555", suffix)
    cid_b = _exchange_cid("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", suffix)
    client = make_client(
        {
            f"/v1.0/users/{BOX_A}/messages": [
                {"value": [mail("m1", cid_a, "2026-11-05T10:00:00Z", text="first")]}
            ],
            f"/v1.0/users/{BOX_B}/messages": [
                {"value": [mail("m2", cid_b, "2026-11-06T10:00:00Z", text="reply")]}
            ],
        }
    )
    stats = graph_mail.Stats()
    threads = graph_mail.collect(client, [(BOX_A, "a"), (BOX_B, "b")], SINCE, stats)
    assert len(threads) == 1
    assert threads[0].thread_key == cid_a
    assert [i.external_id for i in threads[0].items] == [
        "<m1@example.test>",
        "<m2@example.test>",
    ]
    assert all(i.thread_key == cid_a for i in threads[0].items)


def test_resolve_and_merge_split_exchange_conversations(db: Any) -> None:
    migrate()
    mbx_a = "11111111-2222-3333-4444-555555555555"
    mbx_b = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    # Pair 1: dropped in mailbox A, late reply arrives in mailbox B (via store).
    s1 = b"\xa1" * 16
    c1a, c1b = _exchange_cid(mbx_a, s1), _exchange_cid(mbx_b, s1)
    # Pair 2: pre-existing split fragments (kept winner + dropped loser with file).
    s2 = b"\xb2" * 16
    c2a, c2b = _exchange_cid(mbx_a, s2), _exchange_cid(mbx_b, s2)
    keys = [c1a, c1b, c2a, c2b]
    ckeys = [graph_mail.exchange_conversation_key(c1a), graph_mail.exchange_conversation_key(c2a)]

    def cleanup() -> None:
        db.execute(
            "DELETE FROM cmap.message_file WHERE origin = 'email' AND thread_key = ANY(%s)",
            (keys,),
        )
        db.execute(
            "DELETE FROM cmap.intake_item WHERE origin = 'email' AND thread_key = ANY(%s)",
            (keys,),
        )
        db.execute(
            "DELETE FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = ANY(%s)",
            (keys,),
        )
        db.execute(
            "DELETE FROM cmap.email_conversation_alias WHERE conversation_key = ANY(%s)",
            (ckeys,),
        )
        db.commit()

    cleanup()
    try:
        # 1. Store initial message in mailbox A, then mark it dropped.
        graph_mail.store(
            db,
            [
                graph_mail.Thread(
                    c1a,
                    "s1",
                    [graph_mail._item(mail("reopen-1", c1a, "2026-11-05T10:00:00Z", text="ok"))],
                )
            ],
        )
        db.execute(
            "UPDATE cmap.intake_thread SET verdict = 'dropped', gate_reason = 'short' "
            "WHERE origin = 'email' AND thread_key = %s",
            (c1a,),
        )
        db.commit()

        # Late reply collected from mailbox B (different mailbox GUID, same 16-byte suffix).
        graph_mail.store(
            db,
            [
                graph_mail.Thread(
                    c1b,
                    "s1",
                    [
                        graph_mail._item(
                            mail("reopen-2", c1b, "2026-11-06T10:00:00Z", text="approved for shipment")
                        )
                    ],
                )
            ],
        )
        verdict, item_cnt = db.execute(
            "SELECT verdict, (SELECT count(*) FROM cmap.intake_item i "
            "WHERE i.origin = 'email' AND i.thread_key = t.thread_key) "
            "FROM cmap.intake_thread t WHERE origin = 'email' AND thread_key = %s",
            (c1a,),
        ).fetchone()
        assert verdict == "pending" and item_cnt == 2
        assert (
            db.execute(
                "SELECT count(*) FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = %s",
                (c1b,),
            ).fetchone()[0]
            == 0
        )

        # 2. Pre-existing split fragments in DB before alias existed.
        for tk, mid, when, verdict_val in (
            (c2a, "split-1", "2026-11-05T10:00:00Z", "kept"),
            (c2b, "split-2", "2026-11-06T10:00:00Z", "dropped"),
        ):
            it = graph_mail._item(mail(mid, tk, when, text="details " + mid))
            db.execute(
                "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
                "sent_at, body_text, raw, content_hash) "
                "VALUES ('email', %s, %s, %s, %s, %s, %s, %s)",
                (
                    it.external_id,
                    tk,
                    it.author_ref,
                    it.sent_at,
                    it.body_text,
                    json.dumps(it.raw),
                    it.content_hash,
                ),
            )
            db.execute(
                "INSERT INTO cmap.intake_thread (origin, thread_key, title, started_at, "
                "ended_at, item_count, verdict) VALUES ('email', %s, 's2', %s, %s, 1, %s)",
                (tk, it.sent_at, it.sent_at, verdict_val),
            )
        db.execute(
            "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, "
            "surface, status) VALUES ('email', '<split-2@example.test>', %s, 'f1', 'attachment', 'ready')",
            (c2b,),
        )
        db.commit()

        rep = graph_mail.merge_split_email_conversations(db, limit=10)
        assert rep["merged_groups"] == 1
        assert rep["merged_threads"] == 1
        assert rep["items_moved"] == 1
        assert rep["files_moved"] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = ANY(%s)",
                ([c2a, c2b],),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM cmap.intake_item WHERE origin = 'email' AND thread_key = %s",
                (c2a,),
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT thread_key FROM cmap.message_file WHERE message_ref = '<split-2@example.test>'"
            ).fetchone()[0]
            == c2a
        )
        assert graph_mail.resolve_email_thread_key(db, c2b, "fb") == c2a
    finally:
        cleanup()


def test_mailbox_bounds_body_before_buffering(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.intake import clean

    message = mail("x", "a", "2026-11-05T10:00:00Z", body={"content": "x" * 500})

    def pages(*args: Any) -> Any:
        yield message
        assert len(message["body"]["content"]) == 100

    monkeypatch.setattr(clean, "MAX_BODY_CHARS", 100)
    monkeypatch.setattr(graph_mail, "graph_pages", pages)
    with httpx.Client() as client:
        assert graph_mail.mailbox_messages(client, BOX_A, SINCE, graph_mail.Stats()) == [message]


def test_conflicting_history_restricts_same_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib
    from unittest.mock import Mock

    from brain.intake import mail_copies

    conn = Mock()
    digest = hashlib.sha256(b"FYI").hexdigest()
    conn.execute.return_value.fetchone.side_effect = [
        (
            "item", digest, None, None,
            {"body": {"content": "FYI\nApproved"}, "uniqueBody": {"content": "FYI"}},
        ),
        None,
        ("external",),
        (False,),  # ops is unavailable in this legacy-only fixture
    ]
    retract = Mock()
    monkeypatch.setattr(mail_copies, "_invalidate_item_sources", Mock())
    monkeypatch.setattr(mail_copies, "retract_intake_item", retract)
    mail_copies.record_occurrence(
        conn, tenant_id="tenant", mailbox=BOX_B, provider_id="copy",
        internet_id="external", thread_key="thread", sender=None, subject=None,
        sent_at=SINCE, body_text="FYI", folder_id="inbox", allowed_employee_ids=[],
        observed_at=SINCE, raw={"body": {"content": "FYI\nRejected"}},
    )
    retract.assert_called_once_with(conn, "email", "external")
