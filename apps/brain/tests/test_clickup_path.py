"""#768: ClickUp task paths. All values are invented."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import psycopg

from brain.intake import clickup_path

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


def test_webhook_items_become_events_with_before_and_after():
    (ev,) = clickup_path.webhook_events(HOOK)
    assert ev["field"] == "status" and ev["actor_ref"] == "7"
    assert ev["before"] == {"status": "open"} and ev["after"] == {"status": "in review"}


def test_signature_checked():
    body = json.dumps(HOOK).encode()
    sig = hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    assert clickup_path.signature_ok("s3", body, sig)
    assert not clickup_path.signature_ok("s3", body, "0" * 64)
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


def test_events_stored_once(db: psycopg.Connection):
    evs = list(clickup_path.inferred_events(TASK)) + list(
        clickup_path.webhook_events(HOOK)
    )
    assert clickup_path.insert_events(db, evs) == 6
    assert clickup_path.insert_events(db, evs) == 0
    db.commit()


def test_register_webhooks_once_per_team(db: psycopg.Connection):
    posts = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v2/team":
            return httpx.Response(200, json={"teams": [{"id": "T1"}]})
        posts.append(json.loads(req.content))
        return httpx.Response(
            200, json={"id": "w1", "webhook": {"id": "w1", "secret": "s3"}}
        )

    c = httpx.Client(transport=httpx.MockTransport(handler))
    assert clickup_path.register_webhooks(c, db, "https://x.test/h")["created"] == 1
    assert clickup_path.register_webhooks(c, db, "https://x.test/h")["created"] == 0
    assert "taskStatusUpdated" in posts[0]["events"]
