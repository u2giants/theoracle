"""#768: ClickUp task paths. All values are invented."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime
from functools import partial
from unittest.mock import MagicMock

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from brain.api import intake
from brain.config import Settings
from brain.intake import clickup_path, collect
from brain.main import app

TASK = {
    "id": "t1",
    "list": {"name": "Synthetic list"},
    "creator": {"id": 9},
    "date_created": "1790000000000",
    "date_done": "1790500000000",
    "date_closed": "1790600000000",
    "date_updated": "1790600000000",
    "status": {"status": "complete"},
    "custom_fields": [
        {"name": "Revision received", "type": "date", "value": "1790200000000"},
        {"name": "Blank date", "type": "date", "value": None},
        {"name": "Note", "type": "text", "value": "x"},
    ],
}

HOOK = {
    "event": "taskStatusUpdated",
    "task_id": "t1",
    "webhook_id": "w1",
    "history_items": [
        {
            "id": "h1",
            "field": "status",
            "date": "1790300000000",
            "user": {"id": 7},
            "before": {"status": "open"},
            "after": {"status": "in review"},
        }
    ],
}


def test_inferred_steps_use_each_date_and_skip_blanks():
    evs = list(clickup_path.inferred_events(TASK))
    assert [e["field"] for e in evs] == [
        "created",
        "date:Revision received",
        "done",
        "closed",
        "status_now",
    ]
    assert evs[-1]["after"] == "complete"


def test_inferred_date_range_records_each_bound():
    task = {
        "id": "t1",
        "custom_fields": [
            {
                "name": "Review",
                "type": "date",
                "value": {"start": "1790200000000", "end": "1790300000000"},
            },
            {"name": "Open range", "type": "date", "value": {"end": "1790300000000"}},
        ],
    }
    assert [(e["field"], e["at"]) for e in clickup_path.inferred_events(task)] == [
        ("date:Review:start", datetime.fromtimestamp(1790200000, tz=UTC)),
        ("date:Review:end", datetime.fromtimestamp(1790300000, tz=UTC)),
        ("date:Open range:end", datetime.fromtimestamp(1790300000, tz=UTC)),
    ]


def test_webhook_items_become_events_with_before_and_after():
    (ev,) = clickup_path.webhook_events(HOOK)
    assert ev["field"] == "status" and ev["actor_ref"] == "7"
    assert ev["before"] == {"status": "open"} and ev["after"] == {"status": "in review"}


def test_webhook_deliveries_without_history_have_distinct_keys():
    payload = {**HOOK, "history_items": []}
    (first,) = clickup_path.webhook_events(payload)
    (second,) = clickup_path.webhook_events(payload)
    assert first["event_key"] != second["event_key"]


def test_signature_checked():
    body = json.dumps(HOOK).encode()
    sig = hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    assert clickup_path.signature_ok("s3", body, sig)
    assert not clickup_path.signature_ok("s3", body, "0" * 64)
    assert not clickup_path.signature_ok("s3", body, "é")
    assert not clickup_path.signature_ok("s3", body, None)


def test_history_parsed():
    body = {
        "status_history": [
            {"status": "open", "total_time": {"since": "1790000000000"}},
            {"status": "done", "total_time": {"since": "1790100000000"}},
        ]
    }
    evs = list(clickup_path.history_events("t1", body))
    assert [e["after"] for e in evs] == ["open", "done"]


@pytest.mark.parametrize("status", [403, 404, 400])
def test_rebuild_with_unavailable_history(monkeypatch, status):
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchall.return_value = [(TASK,)]
    conn.execute.return_value.rowcount = 1
    monkeypatch.setattr(collect, "get_pool", lambda _settings: pool)
    transport = httpx.MockTransport(lambda _req: httpx.Response(status))
    monkeypatch.setattr(
        collect.httpx, "Client", partial(httpx.Client, transport=transport)
    )
    settings = Settings(clickup_api_token="test-token")
    if status == 400:
        with pytest.raises(httpx.HTTPStatusError):
            collect.run_clickup_paths(settings)
    else:
        result = collect.run_clickup_paths(settings)
        assert result["inferred"] == 5
        assert result["history"] == 0
        assert result["history_unavailable"] == status
    conn.commit.assert_called_once()


def test_events_stored_once(db: psycopg.Connection):
    evs = list(clickup_path.inferred_events(TASK)) + list(
        clickup_path.webhook_events(HOOK)
    )
    assert clickup_path.insert_events(db, evs) == 6
    assert clickup_path.insert_events(db, evs) == 0
    db.commit()


@pytest.mark.parametrize(
    "body", [{"id": "w1", "secret": "s3"}, {"id": "w1", "webhook": {"secret": "s3"}}]
)
def test_register_webhooks_once_per_team(db: psycopg.Connection, body):
    posts = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [{"id": "T1"}]})
        posts.append(json.loads(req.content))
        return httpx.Response(200, json=body)

    c = httpx.Client(transport=httpx.MockTransport(handler))
    assert clickup_path.register_webhooks(c, db, "https://x.test/h")["created"] == 1
    assert clickup_path.register_webhooks(c, db, "https://x.test/h")["created"] == 0
    assert len(posts) == 1
    assert "taskStatusUpdated" in posts[0]["events"]
    assert db.execute(
        "SELECT secret FROM cmap.clickup_webhook WHERE webhook_id = 'w1'"
    ).fetchone() == ("s3",)


def _post(path, **kwargs):
    async def request():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.post(path, **kwargs)

    return asyncio.run(request())


@pytest.mark.parametrize("body", [b"{", b"null", b"[]", b"1"])
def test_webhook_route_rejects_bad_json(body):
    response = _post("/intake/clickup/webhook", content=body)
    assert response.status_code == 400


def test_only_a_reply_queues_its_task_and_once_while_waiting(db: psycopg.Connection):
    """#2596: a reply never changes the task's own date, so its event queues it."""
    from brain.intake.clickup_replies import queue_task

    def posted(parent: str) -> dict:
        return {
            "event": "taskCommentPosted",
            "task_id": "t1",
            "history_items": [{"id": "h", "comment": {"id": "9", "parent": parent}}],
        }

    assert clickup_path.is_reply(posted("c7"))
    assert not clickup_path.is_reply(posted("t1"))
    assert not clickup_path.is_reply(HOOK)
    queue_task(db, "t1")
    queue_task(db, "t1")
    rows = db.execute(
        "SELECT payload FROM cmap.job WHERE payload->>'mode' = 'clickup_replies'"
    ).fetchall()
    assert [r[0]["task_ids"] for r in rows] == [["t1"]]


def test_webhook_route_checks_signature_before_recording(monkeypatch):
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = ("s3",)
    conn.execute.return_value.rowcount = 1
    monkeypatch.setattr(intake, "get_pool", lambda: pool)
    url = "/intake/clickup/webhook"
    body = json.dumps(HOOK).encode()
    for signature in (b"bad", "é".encode()):
        response = _post(url, content=body, headers=[(b"x-signature", signature)])
        assert response.status_code == 401
    assert conn.execute.call_count == 2  # only secret lookups
    conn.commit.assert_not_called()

    sig = hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    response = _post(url, content=body, headers={"x-signature": sig})
    assert response.status_code == 200
    assert response.json() == {"recorded": 1}
    sql, event = conn.execute.call_args.args
    assert "INSERT INTO cmap.clickup_task_event" in sql
    assert event["event_key"] == "webhook:h1"
    assert event["task_id"] == "t1"
    conn.commit.assert_called_once()


def test_paths_route_rejects_non_admin(
    client: TestClient, user_headers: dict[str, str]
):
    response = client.post("/intake/clickup/paths", headers=user_headers)
    assert response.status_code == 403


def test_history_writeback_bounded_and_never_completes(db: psycopg.Connection):
    """#768 Step 8: persist official status history for incomplete tasks only."""
    from brain.intake.clickup_history_recovery import writeback_incomplete_page

    db.execute(
        "INSERT INTO cmap.clickup_process_capture (task_id, complete, suppressed) VALUES "
        "('h1', false, false), ('h2', NULL, false), ('h3', true, false), ('h4', false, true)"
    )
    db.commit()
    seen: list[list[str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        ids = req.url.params.get_list("task_ids")
        seen.append(ids)
        hist = {
            "status_history": [
                {"status": "open", "total_time": {"since": "1790000000000"}},
                {"status": "done", "total_time": {"since": "1790100000000"}},
                {"status": "no-time", "total_time": {}},
            ]
        }
        return httpx.Response(200, json={t: hist for t in ids})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    page = writeback_incomplete_page(db, c, limit=1)
    assert page["next_after"] == "h1"
    assert page["counts"]["events_written"] == 2
    out = writeback_incomplete_page(db, c, after=page["next_after"], limit=1)
    assert out["counts"]["events_written"] == 2
    assert writeback_incomplete_page(db, c, after="h2", limit=1)["counts"]["tasks"] == 0
    # Complete and suppressed tasks are never probed.
    assert [i for batch in seen for i in batch] == ["h1", "h2"]
    # Idempotent repeat writes nothing new.
    again = writeback_incomplete_page(db, c, limit=10)
    assert again["counts"]["events_written"] == 0
    assert again["counts"].get("boundary_complete_claimed", 0) == 0
    assert again["gap_reasons"] == {"unverified_oldest_boundary": 2}
    rows = db.execute(
        "SELECT kind, raw->'recovery'->>'boundary_complete', "
        "raw->'recovery'->>'gap_reason', raw->'recovery'->>'provenance' "
        "FROM cmap.clickup_task_event ORDER BY task_id, at"
    ).fetchall()
    assert len(rows) == 4
    assert set(rows) == {("history", "false", "unverified_oldest_boundary", "observed")}
    caps = dict(
        db.execute(
            "SELECT task_id, complete FROM cmap.clickup_process_capture"
        ).fetchall()
    )
    assert caps == {"h1": False, "h2": None, "h3": True, "h4": False}


def test_history_writeback_task_ids_filter(db: psycopg.Connection):
    from brain.intake.clickup_history_recovery import writeback_incomplete_page

    db.execute(
        "INSERT INTO cmap.clickup_process_capture (task_id, complete) VALUES "
        "('a1', false), ('a2', false)"
    )
    db.commit()
    c = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    )
    out = writeback_incomplete_page(db, c, task_ids=["a2", "zz"])
    assert out["counts"]["tasks"] == 1
    assert out["counts"]["events_written"] == 0
