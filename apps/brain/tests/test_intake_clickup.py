"""Step 1.2 gate: the ClickUp collector against recorded SYNTHETIC responses.

Every name, id, email and value below is invented. Responses come from an
httpx MockTransport, so no test reaches ClickUp. Only the database test needs
Postgres (the shared conftest applies migrations); the rest run without it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
import pytest

from brain import graph_ms
from brain.intake import clickup, sizing

SINCE = datetime(2026, 10, 1, tzinfo=UTC)
PEOPLE = [("pm.one@example.test", "Pat Example")]
TEAM = {
    "id": "T1",
    "members": [
        {
            "user": {
                "id": 101,
                "email": "pm.one@example.test",
                "username": "Pat Example",
            }
        },
        {"user": {"id": 202, "email": "other@example.test", "username": "Ola Other"}},
    ],
}


def make_task(tid: str, assignees: tuple[int, ...] = (101,), **extra: Any) -> dict:
    base: dict[str, Any] = {
        "id": tid,
        "name": f"Synthetic task {tid}",
        "list": {"name": "Synthetic list"},
        "status": {"status": "open"},
        "assignees": [{"id": a, "username": f"user {a}"} for a in assignees],
        "watchers": [],
        "creator": {"id": 202, "username": "Ola Other"},
        "due_date": None,
        "dependencies": [],
        "text_content": "",
        "date_created": "1790000000000",
    }
    base.update(extra)
    return base


def make_client(
    pages: dict[int, list[dict]],
    comments: dict[str, list[dict]] | None = None,
    throttle: int = 0,
) -> tuple[httpx.Client, list[httpx.Request]]:
    """Fake ClickUp: one team, task pages, comments; the first ``throttle`` task calls get 429."""
    seen: list[httpx.Request] = []
    state = {"throttle": throttle}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [TEAM]})
        if path == "/api/v2/team/T1/task":
            if state["throttle"]:
                state["throttle"] -= 1
                return httpx.Response(429, headers={"Retry-After": "2"}, json={})
            page = int(request.url.params["page"])
            return httpx.Response(200, json={"tasks": pages.get(page, [])})
        if path.startswith("/api/v2/task/") and path.endswith("/comment"):
            tid = path.split("/")[4]
            return httpx.Response(200, json={"comments": (comments or {}).get(tid, [])})
        return httpx.Response(404, json={"err": "unexpected synthetic path"})

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


# --- header rendering -------------------------------------------------------


def test_header_fields_copied_exactly_one_per_line():
    task = make_task(
        "t1",
        assignees=(101, 202),
        name="  Spaced  Name ",
        list={"name": "Ünïcode — list"},
        status={"status": "In Progress"},
        due_date="1790086400000",
        dependencies=[{"task_id": "11", "depends_on": "12"}],
    )
    task["assignees"] = [
        {"id": 101, "username": "Pat Example"},
        {"id": 202, "username": "Ola Other"},
    ]
    assert clickup.header_text(task) == (
        "Task name:   Spaced  Name \n"
        "List: Ünïcode — list\n"
        "Status: In Progress\n"
        "Assignee: Pat Example, Ola Other\n"
        "Due date: 1790086400000\n"
        "Dependencies: 11 depends on 12"
    )


def test_header_line_breaks_escaped_so_each_field_stays_one_line():
    task = make_task("t2", name="Line one\nClickUp: spoof\r\nend")
    lines = clickup.header_text(task).split("\n")
    assert len(lines) == 6
    assert lines[0] == "Task name: Line one\\nClickUp: spoof\\r\\nend"


def test_header_missing_fields_render_empty_values():
    task = make_task("t3", assignees=(), list=None, status=None, due_date=None)
    task["name"] = None
    assert clickup.header_text(task).split("\n") == [
        "Task name: ",
        "List: ",
        "Status: ",
        "Assignee: ",
        "Due date: ",
        "Dependencies: ",
    ]


# --- items ------------------------------------------------------------------


def test_items_header_description_and_comments_with_author_and_time():
    task = make_task("t4", text_content="Synthetic description")
    comments = [
        {
            "id": "c1",
            "comment_text": "Synthetic comment",
            "date": "1790000600000",
            "user": {"id": 101},
        }
    ]
    items = clickup.task_items(task, comments)
    assert [i["external_id"] for i in items] == [
        "task:t4:header",
        "task:t4:description",
        "comment:c1",
    ]
    assert items[0]["author_ref"] == "ClickUp"
    assert items[0]["sent_at"] == datetime.fromtimestamp(1790000000, UTC)
    assert items[1]["body_text"] == "Synthetic description"
    assert items[1]["author_ref"] == "202"
    assert items[2]["author_ref"] == "101"
    assert items[2]["sent_at"] == datetime.fromtimestamp(1790000600, UTC)
    assert all(i["thread_key"] == "t4" for i in items)


def test_empty_description_adds_no_item():
    items = clickup.task_items(make_task("t5", text_content="  \n"), [])
    assert [i["external_id"] for i in items] == ["task:t5:header"]


def test_malformed_timestamp_becomes_none_not_an_error():
    assert clickup._ms_to_dt("not-a-number") is None
    assert clickup._ms_to_dt(None) is None


# --- paging, filtering, rate limits -----------------------------------------


def test_paging_reads_every_page_until_a_short_page():
    page0 = [make_task(f"p{i}") for i in range(100)]
    page1 = [make_task(f"q{i}") for i in range(3)]
    client, seen = make_client({0: page0, 1: page1})
    with client:
        got = [t["id"] for t, _ in clickup.collect(client, PEOPLE, SINCE)]
    assert len(got) == 103
    task_calls = [r for r in seen if r.url.path == "/api/v2/team/T1/task"]
    assert [int(r.url.params["page"]) for r in task_calls] == [0, 1]
    assert task_calls[0].url.params["include_closed"] == "true"
    assert task_calls[0].url.params["subtasks"] == "true"
    assert "date_updated_gt" in task_calls[0].url.params


def test_only_tasks_involving_the_person_and_each_task_once():
    pages = {
        0: [make_task("t1", assignees=(101,))]
        + [make_task(f"uninvolved_{i}", assignees=(202,)) for i in range(99)],
        1: [make_task("t1", assignees=(101,))],
    }
    client, seen = make_client(pages)
    with client:
        got = [t["id"] for t, _ in clickup.collect(client, PEOPLE, SINCE)]
    assert got == ["t1"]
    assert [
        int(r.url.params["page"]) for r in seen if r.url.path == "/api/v2/team/T1/task"
    ] == [0, 1]


def test_creator_counts_as_involved():
    pages = {0: [make_task("t9", assignees=(202,), creator={"id": 101})]}
    client, _ = make_client(pages)
    with client:
        got = [t["id"] for t, _ in clickup.collect(client, PEOPLE, SINCE)]
    assert got == ["t9"]


def test_rate_limit_429_backs_off_on_retry_after(monkeypatch: pytest.MonkeyPatch):
    sleeps: list[float] = []
    monkeypatch.setattr(graph_ms.time, "sleep", sleeps.append)
    client, _ = make_client({0: [make_task("t1")]}, throttle=1)
    with client:
        got = [t["id"] for t, _ in clickup.collect(client, PEOPLE, SINCE)]
    assert got == ["t1"]
    assert sleeps == [2.0]


def test_dry_run_counts_without_a_connection():
    pages = {
        0: [
            make_task("t1", text_content="Synthetic description"),
            make_task("t2"),
        ]
    }
    comments = {
        "t1": [
            {
                "id": "c1",
                "comment_text": "Synthetic",
                "date": "1790000600000",
                "user": {"id": 101},
            }
        ]
    }
    client, _ = make_client(pages, comments)
    with client:
        counts = clickup.run(client, PEOPLE, SINCE)
    # t1: header, description, one comment; t2: header only.
    assert (counts.tasks, counts.items) == (2, 4)


# --- database ---------------------------------------------------------------


def test_upsert_is_idempotent_and_updates_changed_comments(db: psycopg.Connection):
    db.execute("DELETE FROM cmap.intake_item WHERE origin = 'clickup'")
    db.execute("DELETE FROM cmap.intake_thread WHERE origin = 'clickup'")
    db.commit()
    pages = {0: [make_task("t1", text_content="Synthetic description")]}
    comments = {
        "t1": [
            {
                "id": "c1",
                "comment_text": "first",
                "date": "1790000600000",
                "user": {"id": 101},
            }
        ]
    }

    client, _ = make_client(pages, comments)
    with client:
        clickup.run(client, PEOPLE, SINCE, conn=db)
    db.commit()
    first = db.execute(
        "SELECT count(*) FROM cmap.intake_item WHERE origin='clickup'"
    ).fetchone()[0]
    threads = db.execute(
        "SELECT item_count, title FROM cmap.intake_thread WHERE origin='clickup' AND thread_key='t1'"
    ).fetchall()
    assert first == 3
    assert threads == [(3, "Synthetic task t1")]

    comments["t1"][0]["comment_text"] = "edited"
    client, _ = make_client(pages, comments)
    with client:
        clickup.run(client, PEOPLE, SINCE, conn=db)
    db.commit()
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.intake_item WHERE origin='clickup'"
        ).fetchone()[0]
        == first
    )
    assert db.execute(
        "SELECT body_text FROM cmap.intake_item WHERE origin='clickup' AND external_id='comment:c1'"
    ).fetchone() == ("edited",)
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.intake_thread WHERE origin='clickup' AND thread_key='t1'"
        ).fetchone()[0]
        == 1
    )


def _comment(cid: int, date: int, user: int = 202) -> dict:
    return {
        "id": str(cid),
        "date": str(date),
        "comment_text": f"c{cid}",
        "user": {"id": user},
    }


def test_task_comments_pages_back_to_oldest() -> None:
    """25 newest first, then older pages via start/start_id, returned oldest first."""
    all_c = [_comment(i, 1000 + i) for i in range(30)]
    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(dict(req.url.params))
        start = req.url.params.get("start")
        older = [c for c in all_c if start is None or int(c["date"]) < int(start)]
        page = sorted(older, key=lambda c: -int(c["date"]))[:25]
        return httpx.Response(200, json={"comments": page})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        got = sizing.task_comments(c, "X1")
    assert [cm["id"] for cm in got] == [str(i) for i in range(30)]
    assert len(calls) == 2


def test_commenter_counts_as_involved() -> None:
    task = make_task("Z9", assignees=())
    assert not sizing.involves(task, {101})
    assert sizing.involves(task, {101}, [_comment(1, 1, user=101)])


def test_involves_handles_none_lists_and_mixed_id_types() -> None:
    task_none = make_task("n1", assignees=(), watchers=None)
    task_none["assignees"] = None
    assert not sizing.involves(task_none, {101})

    task_str = make_task("s1", assignees=(), watchers=None)
    task_str["assignees"] = [{"id": "101", "username": "Pat Example"}]
    assert sizing.involves(task_str, {101})
    assert sizing.involves(task_str, {"101"})

    task_int = make_task("i1", assignees=(101,))
    assert sizing.involves(task_int, {"101"})

    watcher_str = make_task("w1", assignees=(), watchers=[{"id": "101"}])
    assert sizing.involves(watcher_str, {101})

    comment_str = _comment(1, 1, user="101")  # type: ignore[arg-type]
    assert sizing.involves(make_task("c1", assignees=()), {101}, [comment_str])


def test_comment_404_and_403_skipped_with_warning_and_counter(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pages = {
        0: [
            make_task("t_404", assignees=(101,), text_content="kept body"),
            make_task("t_403", assignees=(202,)),
            make_task("t_ok", assignees=(101,)),
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [TEAM]})
        if path == "/api/v2/team/T1/task":
            page = int(request.url.params["page"])
            return httpx.Response(200, json={"tasks": pages.get(page, [])})
        if path == "/api/v2/task/t_404/comment":
            return httpx.Response(404, json={"err": "Task not found"})
        if path == "/api/v2/task/t_403/comment":
            return httpx.Response(403, json={"err": "Forbidden"})
        if path == "/api/v2/task/t_ok/comment":
            return httpx.Response(
                200, json={"comments": [_comment(1, 1790000600000, user=101)]}
            )
        return httpx.Response(404)

    with caplog.at_level("WARNING", logger="brain.intake.clickup"):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            counts = clickup.run(client, PEOPLE, SINCE)

    assert counts.tasks == 2
    assert counts.comment_errors == 2
    assert counts.unread == {"t_404", "t_403"}
    assert any("404" in rec.message for rec in caplog.records)
    assert any("403" in rec.message for rec in caplog.records)


def test_collect_skips_unrelated_team_when_members_matched_elsewhere() -> None:
    unrelated_team = {
        "id": "T_OTHER",
        "members": [{"user": {"id": 999, "username": "Other", "email": "o@x.test"}}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [unrelated_team, TEAM]})
        if path == "/api/v2/team/T1/task":
            return httpx.Response(
                200, json={"tasks": [make_task("t_matched", assignees=(101,))]}
            )
        if path == "/api/v2/task/t_matched/comment":
            return httpx.Response(200, json={"comments": []})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        got = [t["id"] for t, _ in clickup.collect(client, PEOPLE, SINCE)]
    assert got == ["t_matched"]


# --- whole-workspace collection (#768) ---------------------------------------


def test_workspace_follows_explicit_last_page_past_short_or_empty_pages():
    pages = {
        ("false", "0"): ([{"id": str(i)} for i in range(99)], False),
        ("false", "1"): ([], False),
        ("false", "2"): ([{"id": "99"}], False),
        ("false", "3"): ([{"id": str(i)} for i in range(100, 200)], True),
        ("true", "0"): ([{"id": "archived-task"}], True),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        tasks, last_page = pages[params["archived"], params["page"]]
        return httpx.Response(200, json={"tasks": tasks, "last_page": last_page})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        got = [task["id"] for task in clickup.workspace_tasks(client, TEAM["id"])]

    assert got == [str(i) for i in range(200)] + ["archived-task"]


@pytest.mark.parametrize("stalled_tasks", [[], [{"id": "first-task"}]])
def test_workspace_raises_when_continuing_pages_make_no_progress(
    stalled_tasks: list[dict[str, str]],
):
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested_pages.append(page)
        tasks = [{"id": "first-task"}] if page == 0 else stalled_tasks
        return httpx.Response(200, json={"tasks": tasks, "last_page": False})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="task pagination made no progress"):
            list(clickup.workspace_tasks(client, TEAM["id"]))

    assert requested_pages == [0, 1, 2]


def test_workspace_reads_everyone_open_and_archived_and_skips_unchanged():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [TEAM]})
        if path == "/api/v2/team/T1/task":
            arch = request.url.params["archived"]
            page = int(request.url.params["page"])
            if arch == "false" and page == 0:
                tasks = [
                    make_task(f"a{i}", assignees=(202,), date_updated="5")
                    for i in range(100)
                ]
            elif arch == "false" and page == 1:
                tasks = [
                    make_task("a0", date_updated="5"),
                    make_task("b1", date_updated="7"),
                ]
            elif arch == "true" and page == 0:
                tasks = [make_task("z1", date_updated="9")]
            else:
                tasks = []
            assert "date_updated_gt" not in request.url.params
            return httpx.Response(200, json={"tasks": tasks})
        if path.endswith("/comment"):
            return httpx.Response(200, json={"comments": []})
        return httpx.Response(404, json={})

    counts = clickup.Counts()
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        got = [t["id"] for t, _ in clickup.collect_workspace(c, {"a5": "5"}, counts)]
    assert counts.tasks == 102
    assert "a5" not in got and "a6" in got and "b1" in got and "z1" in got
    assert len(got) == 101
    assert not any(r.url.path == "/api/v2/task/a5/comment" for r in seen)
    assert [
        (r.url.params["archived"], r.url.params["page"])
        for r in seen
        if r.url.path == "/api/v2/team/T1/task"
    ] == [("false", "0"), ("false", "1"), ("true", "0")]


def test_window_continues_past_a_short_page_in_the_middle():
    """#2555: a page of 99 is not the end of the listing."""
    pages = [
        ([{"id": f"p{p}-{i}"} for i in range(n)], p == 2)
        for p, n in enumerate((100, 99, 5))
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert "date_updated_gt" in request.url.params
        tasks, last_page = pages[int(request.url.params["page"])]
        return httpx.Response(200, json={"tasks": tasks, "last_page": last_page})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        got = list(sizing.window_tasks(client, TEAM["id"], SINCE))
    assert len(got) == 204


def test_workspace_limit_stops_and_the_next_run_goes_on(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2555: ``limit`` counts stored tasks; a stored task is not read again."""
    from brain.config import Settings
    from brain.intake import collect

    listed = [make_task(f"w{i}", date_updated=str(i + 1)) for i in range(5)]
    comments_read: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [TEAM]})
        if path == f"/api/v2/team/{TEAM['id']}/space":
            return httpx.Response(200, json={"spaces": []})
        if path.endswith("/comment"):
            comments_read.append(path.split("/")[-2])
            return httpx.Response(200, json={"comments": []})
        assert path == f"/api/v2/team/{TEAM['id']}/task"
        page = int(request.url.params["page"])
        if request.url.params["archived"] == "true":
            return httpx.Response(200, json={"tasks": [], "last_page": True})
        # A short page in the middle, as ClickUp sends.
        tasks = listed[:3] if page == 0 else listed[3:]
        return httpx.Response(200, json={"tasks": tasks, "last_page": page == 1})

    real_client = httpx.Client
    monkeypatch.setattr(
        collect.httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    settings = Settings(clickup_api_token="synthetic", brain_intake_enabled=False)

    def stored() -> list[str]:
        rows = db.execute(
            "SELECT thread_key FROM cmap.intake_thread "
            "WHERE origin = 'clickup' ORDER BY thread_key"
        ).fetchall()
        db.rollback()
        return [r[0] for r in rows]

    first = collect.run_clickup_workspace(settings, limit=2)
    assert (first["threads_written"], first["stopped_at_limit"]) == (2, True)
    assert stored() == ["w0", "w1"]
    second = collect.run_clickup_workspace(settings, limit=2)
    assert (second["threads_written"], second["stopped_at_limit"]) == (2, True)
    third = collect.run_clickup_workspace(settings, limit=2)
    assert (third["threads_written"], third["stopped_at_limit"]) == (1, False)
    assert stored() == ["w0", "w1", "w2", "w3", "w4"]
    assert comments_read == ["w0", "w1", "w2", "w3", "w4"]

    # #2565: a protected task never takes ClickUp's new date. It must not fill
    # the batch, or the tasks listed after it are never reached.
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = now(), suppress_recollect = true, "
        "raw = jsonb_set(raw, '{date_updated}', '\"0\"') WHERE external_id = 'task:w0:header'"
    )
    db.commit()
    listed += [make_task("w5", date_updated="6"), make_task("w6", date_updated="7")]
    for expected in ("w5", "w6"):
        run = collect.run_clickup_workspace(settings, limit=1)
        assert (run["new_tasks"], run["stopped_at_limit"]) == (1, True)
        assert stored()[-1] == expected
    held = db.execute(
        "SELECT suppress_recollect, raw->>'date_updated' FROM cmap.intake_item "
        "WHERE external_id = 'task:w0:header'"
    ).fetchone()
    db.rollback()
    assert held == (True, "0")


# --- replies inside comments (#2596) ----------------------------------------


def test_replies_are_read_past_the_first_page() -> None:
    """ClickUp lists 25 replies at a time, newest first."""
    replies = [_comment(i, 1000 + i) for i in range(30)]

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/v2/comment/9/reply"
        start = int(req.url.params.get("start", 10**9))
        page = sorted(
            (r for r in replies if int(r["date"]) < start), key=lambda r: -int(r["date"])
        )
        return httpx.Response(200, json={"comments": page[:25]})

    parent = {**_comment(9, 1), "reply_count": "30"}
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        got = clickup.with_replies(c, [parent])
    assert len(got) == 31
    assert {r["parent_comment_id"] for r in got[1:]} == {"9"}


def test_a_reply_added_later_is_stored_and_a_deleted_one_is_withdrawn(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.config import Settings
    from brain.intake import clickup_replies

    monkeypatch.setattr(clickup_replies, "PAUSE_SECONDS", 0)
    replies: list[dict] = []
    state: dict[str, Any] = {"count": None, "status": 200}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v2/task/aaa/comment":
            return httpx.Response(404)
        if req.url.path == "/api/v2/task/reply1/comment":
            count = len(replies) if state["count"] is None else state["count"]
            parent = {**_comment(1, 1790000600000), "reply_count": str(count)}
            return httpx.Response(200, json={"comments": [parent]})
        assert req.url.path == "/api/v2/comment/1/reply"
        return httpx.Response(state["status"], json={"comments": replies})

    clickup.store_task(
        db,
        make_task("reply1"),
        clickup.task_items(make_task("reply1"), [_comment(1, 1790000600000)]),
    )
    db.commit()

    def reread(**kw: Any) -> dict[str, int]:
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            return clickup_replies.run(
                Settings(clickup_api_token="synthetic", brain_intake_enabled=False),
                client=c,
                **kw,
            )

    def live() -> list[str]:
        rows = db.execute(
            "SELECT external_id FROM cmap.intake_item WHERE thread_key = 'reply1' "
            "AND external_id LIKE 'comment:%' AND retracted_at IS NULL ORDER BY 1"
        ).fetchall()
        db.rollback()
        return [r[0] for r in rows]

    # Added later: the reply is its own dated item with its own author.
    replies += [_comment(2, 1790000700000), _comment(3, 1790000800000)]
    assert reread(task_ids=["reply1"])["replies"] == 2
    assert live() == ["comment:1", "comment:2", "comment:3"]
    row = db.execute(
        "SELECT author_ref, body_text, sent_at FROM cmap.intake_item "
        "WHERE external_id = 'comment:2'"
    ).fetchone()
    db.rollback()
    assert row == ("202", "c2", datetime.fromtimestamp(1790000700, UTC))

    def age() -> None:
        db.execute(
            "UPDATE cmap.intake_item SET collected_at = now() - interval '1 hour' "
            "WHERE thread_key = 'reply1'"
        )
        db.commit()

    # A refused or partial answer removes nothing.
    age()
    state["status"] = 404
    assert reread(task_ids=["reply1"])["comment_errors"] == 1
    state["status"] = 200
    gone = replies.pop()
    state["count"] = 2
    assert reread(task_ids=["reply1"])["removed"] == 0
    assert live() == ["comment:1", "comment:2", "comment:3"]

    # Just stored, perhaps by a run that read ClickUp after this one: it stays.
    state["count"] = None
    db.execute("UPDATE cmap.intake_item SET collected_at = now() WHERE thread_key = 'reply1'")
    db.commit()
    assert reread(task_ids=["reply1"])["removed"] == 0

    # Deleted: ClickUp's own count agrees with the shorter list.
    age()
    assert reread(task_ids=["reply1"])["removed"] == 1
    assert live() == ["comment:1", "comment:2"]

    # Without task ids it takes the tasks whose replies are missing, once.
    replies.append({**gone, "id": "4"})
    db.execute(
        "UPDATE cmap.intake_item SET raw = jsonb_set(raw, '{reply_count}', '\"2\"') "
        "WHERE external_id = 'comment:1'"
    )
    db.commit()
    # A task ClickUp refuses comes first and must not use up the batch.
    clickup.store_task(
        db,
        make_task("aaa"),
        clickup.task_items(make_task("aaa"), [{**_comment(77, 1), "reply_count": "1"}]),
    )
    db.execute(
        "UPDATE cmap.intake_item SET collected_at = now() - interval '2 days' "
        "WHERE thread_key = 'aaa'"
    )
    db.commit()
    first = reread(limit=1)
    assert (first["tasks"], first["skipped"]) == (1, 1)
    assert live() == ["comment:1", "comment:2", "comment:4"]
    assert reread(limit=5)["tasks"] == 0


@pytest.mark.parametrize(
    "answer",
    [{}, {"comments": {}}, {"comments": ""}, {"comments": [_comment(i, 5) for i in range(25)]}],
)
def test_an_incomplete_comment_list_raises(answer: dict) -> None:
    """#2634: no list, or the same full page again, must not pass as complete."""
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=answer))
    with httpx.Client(transport=transport) as c, pytest.raises(RuntimeError):
        sizing.task_comments(c, "X1")


def test_a_deleted_comment_leaves_with_its_replies_but_only_after_a_full_read(
    db: psycopg.Connection,
) -> None:
    """#2624: a refused comment list is not an empty one."""
    task = make_task("gone1")
    kept, deleted = _comment(501, 1790000600000), _comment(502, 1790000700000)
    reply = {**_comment(503, 1790000800000), "parent_comment_id": "502"}
    stored = clickup.task_items(task, [kept, {**deleted, "reply_count": "1"}, reply])
    clickup.store_task(db, task, stored)
    db.execute(
        "UPDATE cmap.intake_item SET collected_at = now() - interval '1 hour' "
        "WHERE thread_key = 'gone1'"
    )

    def gone(comments: list[dict], counts: clickup.Counts) -> list[str]:
        items = clickup.task_items(task, comments)
        return sorted(clickup.gone_comments(db, "gone1", items, counts))

    assert gone([kept], clickup.Counts()) == ["comment:502", "comment:503"]
    assert gone([], clickup.Counts(unread={"gone1"})) == []
    # The replies of a listed comment were refused: they stay.
    assert gone([kept, {**deleted, "reply_count": "1"}], clickup.Counts()) == []
    # No count at all proves nothing either.
    assert gone([kept, deleted], clickup.Counts()) == []
    db.rollback()


def test_missing_query_respects_sql_limit_and_null_parent_ids(
    db: psycopg.Connection,
) -> None:
    """#2668: grouped _MISSING ignores JSON null parent_comment_id and pushes SQL LIMIT."""
    from brain.intake import clickup_replies

    db.execute("DELETE FROM cmap.intake_item WHERE origin = 'clickup'")
    db.execute("DELETE FROM cmap.intake_thread WHERE origin = 'clickup'")
    db.commit()

    # t_older: oldest, 2 expected vs 1 live -> 1st
    clickup.store_task(
        db,
        make_task("t_older"),
        clickup.task_items(
            make_task("t_older"),
            [
                {**_comment(50, 1790000100000), "reply_count": "2"},
                {**_comment(51, 1790000200000), "parent_comment_id": "50"},
            ],
        ),
    )
    # t_null: 1 expected, unrelated item has JSON null parent_comment_id -> still missing (2nd)
    clickup.store_task(
        db,
        make_task("t_null"),
        clickup.task_items(
            make_task("t_null"),
            [
                {**_comment(10, 1790000300000), "reply_count": "1"},
                {**_comment(11, 1790000400000), "parent_comment_id": None},
            ],
        ),
    )
    # t_null_zero: 0 expected + JSON null parent_comment_id -> never missing
    clickup.store_task(
        db,
        make_task("t_null_zero"),
        clickup.task_items(
            make_task("t_null_zero"),
            [
                {**_comment(20, 1790000500000), "reply_count": "0"},
                {**_comment(21, 1790000600000), "parent_comment_id": None},
            ],
        ),
    )
    # t_done: 1 expected, 1 live reply -> complete
    clickup.store_task(
        db,
        make_task("t_done"),
        clickup.task_items(
            make_task("t_done"),
            [
                {**_comment(30, 1790000700000), "reply_count": "1"},
                {**_comment(31, 1790000800000), "parent_comment_id": "30"},
            ],
        ),
    )
    # t_retracted: 1 expected, only reply retracted -> missing (3rd)
    clickup.store_task(
        db,
        make_task("t_retracted"),
        clickup.task_items(
            make_task("t_retracted"),
            [
                {**_comment(40, 1790000900000), "reply_count": "1"},
                {**_comment(41, 1790001000000), "parent_comment_id": "40"},
            ],
        ),
    )
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = now() "
        "WHERE origin = 'clickup' AND external_id = 'comment:41'"
    )
    for key, hours in (("t_older", 3), ("t_null", 2), ("t_retracted", 1)):
        db.execute(
            "UPDATE cmap.intake_item SET collected_at = now() - make_interval(hours => %s) "
            "WHERE origin = 'clickup' AND thread_key = %s",
            (hours, key),
        )
    db.commit()

    assert clickup_replies._missing_keys(db) == ["t_older", "t_null", "t_retracted"]
    assert clickup_replies._missing_keys(db, limit=2) == ["t_older", "t_null"]
    assert clickup_replies._missing_keys(db, limit=2, exclude=["t_older"]) == [
        "t_null",
        "t_retracted",
    ]
    plan = "\n".join(
        r[0] for r in db.execute(f"EXPLAIN {clickup_replies._MISSING} LIMIT %s", (2,)).fetchall()
    )
    assert "Limit" in plan
    assert "SubPlan" not in plan


# --- a person who left ClickUp (#768) ---------------------------------------

GONE = [("gone@example.test", "Zed Nobody")]


def test_unmatched_person_raises_by_default():
    client, _ = make_client({0: [make_task("t1", assignees=(101,))]})
    with client, pytest.raises(RuntimeError, match="not matched"):
        list(clickup.collect(client, GONE, SINCE))


def test_unmatched_person_is_skipped_for_a_partition():
    client, seen = make_client({0: [make_task("t1", assignees=(101,))]})
    with client:
        got = list(clickup.collect(client, GONE, SINCE, skip_unmatched=True))
    assert got == []
    assert not [r for r in seen if r.url.path == "/api/v2/team/T1/task"]
