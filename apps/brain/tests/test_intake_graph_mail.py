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


def test_catch_up_budget_and_resume_across_batches(monkeypatch) -> None:
    now = 0.0
    monkeypatch.setattr(graph_mail.time, "monotonic", lambda: now)
    items = [(f"m{i}", "inbox", f"<m{i}>") for i in range(45)]
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal now
        if request.method == "POST":
            return httpx.Response(500)
        now += 5
        calls.append(request.url.path.split("/")[-1])
        return httpx.Response(404 if now <= 120 else 200, json={"id": calls[-1]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = graph_mail.Stats()
    assert list(graph_mail._catch_up_messages(client, BOX_A, items, stats)) == []
    assert calls == [f"m{i}" for i in range(24)]
    assert stats.skipped == {"catch_up_unreadable": 24, "catch_up_deferred": 21}
    assert stats.catch_up_resume == "m24"
    resumed = graph_mail.Stats(catch_up_resume=stats.catch_up_resume)
    result = list(graph_mail._catch_up_messages(client, BOX_A, items, resumed))
    assert [pid for pid, _, _ in result] == [f"m{i}" for i in range(24, 45)] + [
        "m0", "m1", "m2"
    ]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_catch_up_repeated_outage_fails_mailbox(monkeypatch, status) -> None:
    waits = []
    monkeypatch.setattr(graph_mail.time, "sleep", waits.append)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    stats = graph_mail.Stats()
    with pytest.raises(httpx.HTTPStatusError) as failure:
        list(graph_mail._catch_up_singly(client, BOX_A, [("id", "inbox", "ext")],
                                         stats, graph_mail.time.monotonic() + 120))
    assert failure.value.response.status_code == status
    assert waits == [1] and not stats.skipped


@pytest.mark.parametrize("delay", [12, 180])
def test_catch_up_respects_retry_after(monkeypatch, delay) -> None:
    waits = []
    monkeypatch.setattr(graph_mail.time, "sleep", waits.append)
    replies = iter([httpx.Response(429, headers={"Retry-After": str(delay)}),
                    httpx.Response(200, json={"id": "id"})])
    client = httpx.Client(transport=httpx.MockTransport(lambda r: next(replies)))
    reads = graph_mail._catch_up_singly(
        client, BOX_A, [("id", "inbox", "ext")], graph_mail.Stats(),
        graph_mail.time.monotonic() + 120,
    )
    if delay > 120:
        with pytest.raises(httpx.HTTPStatusError) as failure:
            list(reads)
        assert failure.value.response.status_code == 429
        assert not waits
    else:
        assert list(reads) == [("id", "inbox", {"id": "id"})]
        assert waits == [delay]


def test_catch_up_saves_and_clears_mailbox_restart(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from brain.intake import collect, retract

    conn = Mock()
    person = SimpleNamespace(employee_id="a", email=BOX_A, mail_floor=SINCE, mail_resume=None)
    monkeypatch.setattr(collect, "_mail_baseline", lambda *_: ([], None))
    monkeypatch.setattr(collect, "_withdrawn_ids", lambda _: frozenset())
    monkeypatch.setattr(collect, "_record_mail_copies", lambda *a, **kw: [])
    monkeypatch.setattr(retract, "lock_intake_source_changes", lambda _: None)
    read = Mock(side_effect=[
        ([], set(), graph_mail.Stats(catch_up_resume="m24")),
        ([], set(), graph_mail.Stats()),
    ])
    monkeypatch.setattr(collect, "_read_mail", read)
    collect._fetch_mail(conn, person, SINCE)
    saved = conn.execute.call_args.args[1]
    assert saved["resume"].obj == {"mail_resume:a": "m24"}
    person.mail_resume = saved["resume"].obj["mail_resume:a"]
    collect._fetch_mail(conn, person, SINCE)
    assert read.call_args.args[-1] == "m24"
    cleared = conn.execute.call_args.args[1]
    assert cleared["key"] == "mail_resume:a" and cleared["resume"].obj == {}
