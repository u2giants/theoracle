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
