"""The path each ClickUp task takes through statuses and lists (#768).

Four sources fill ``cmap.clickup_task_event``:

* ``webhook``: ClickUp calls us on every change from now on.
* ``history``: ClickUp's own status history (only kept since the
  "Total time in Status" setting was turned on).
* ``activity``: observed task activity backfilled from ClickUp.
* ``inferred``: rebuilt from what is already stored for each task: created,
  each filled date field, done and closed dates, and the current status.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
from psycopg.types.json import Jsonb

from brain.graph_ms import get_retry
from brain.intake.sizing import CLICKUP

# Every task change ClickUp can tell us about that shapes a task's path.
WEBHOOK_EVENTS = [
    "taskCreated",
    "taskStatusUpdated",
    "taskMoved",
    "taskAssigneeUpdated",
    "taskDueDateUpdated",
    "taskPriorityUpdated",
    "taskTagUpdated",
    "taskUpdated",
    "taskDeleted",
    "taskCommentPosted",
]

_INSERT = """
INSERT INTO cmap.clickup_task_event
  (event_key, task_id, kind, field, before, after, actor_ref, at, raw)
VALUES (%(event_key)s, %(task_id)s, %(kind)s, %(field)s, %(before)s, %(after)s,
        %(actor_ref)s, %(at)s, %(raw)s)
ON CONFLICT (event_key) DO NOTHING
"""


def ms(value: Any) -> datetime | None:
    """ClickUp millisecond timestamp to a UTC datetime; blank or bad gives None."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(n / 1000, tz=UTC) if n > 0 else None


def insert_events(conn: psycopg.Connection, events: Iterable[dict]) -> int:
    n = 0
    for ev in events:
        cur = conn.execute(
            _INSERT,
            {
                **ev,
                "before": Jsonb(ev.get("before")),
                "after": Jsonb(ev.get("after")),
                "actor_ref": ev.get("actor_ref"),
                "raw": Jsonb(ev.get("raw")),
            },
        )
        n += cur.rowcount
    return n


# --- live: webhook -----------------------------------------------------------


def signature_ok(secret: str, body: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want.encode(), signature.encode())


def webhook_events(payload: dict) -> Iterator[dict]:
    """One event per history item in a ClickUp webhook delivery."""
    task_id = str(payload.get("task_id") or "")
    if not task_id:
        return
    items = payload.get("history_items") or []
    if not items:
        # Without a history item ID, ClickUp gives us no stable identity for
        # distinguishing identical task events from retries.
        yield {
            "event_key": f"webhook:delivery:{uuid4()}",
            "task_id": task_id,
            "kind": "webhook",
            "field": str(payload.get("event") or "unknown"),
            "before": None,
            "after": None,
            "at": datetime.now(tz=UTC),
            "raw": payload,
        }
        return
    for it in items:
        user = it.get("user") or {}
        yield {
            "event_key": f"webhook:{it.get('id')}",
            "task_id": task_id,
            "kind": "webhook",
            "field": str(it.get("field") or payload.get("event") or "unknown"),
            "before": it.get("before"),
            "after": it.get("after"),
            "actor_ref": str(user["id"]) if user.get("id") else None,
            "at": ms(it.get("date")) or datetime.now(tz=UTC),
            "raw": {"event": payload.get("event"), "item": it},
        }


def is_reply(payload: dict) -> bool:
    """A comment written inside another comment, not on the task itself."""
    if payload.get("event") != "taskCommentPosted":
        return False
    parents = [
        (it.get("comment") or {}).get("parent")
        for it in payload.get("history_items") or []
    ]
    return any(p and str(p) != str(payload.get("task_id")) for p in parents)


def register_webhooks(
    c: httpx.Client, conn: psycopg.Connection, endpoint: str
) -> dict[str, Any]:
    """Make sure every team has one webhook pointing at ``endpoint``."""
    have = {
        r[0]
        for r in conn.execute(
            "SELECT team_id FROM cmap.clickup_webhook WHERE endpoint = %s", (endpoint,)
        ).fetchall()
    }
    created = 0
    teams = get_retry(c, f"{CLICKUP}/team").json().get("teams", [])
    for team in teams:
        tid = str(team["id"])
        if tid in have:
            continue
        r = c.post(
            f"{CLICKUP}/team/{tid}/webhook",
            json={"endpoint": endpoint, "events": WEBHOOK_EVENTS},
        )
        r.raise_for_status()
        body = r.json()
        hook = body.get("webhook") or {}
        conn.execute(
            "INSERT INTO cmap.clickup_webhook (webhook_id, team_id, secret, endpoint) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (webhook_id) DO NOTHING",
            (
                str(body.get("id") or hook.get("id")),
                tid,
                body.get("secret") or hook.get("secret"),
                endpoint,
            ),
        )
        conn.commit()
        created += 1
    return {"teams": len(teams), "created": created, "already": len(have)}


# --- past: ClickUp's own status history --------------------------------------


def history_events(task_id: str, body: dict) -> Iterator[dict]:
    for h in body.get("status_history") or []:
        since = (h.get("total_time") or {}).get("since")
        at = ms(since)
        if at is None:
            continue
        yield {
            "event_key": f"history:{task_id}:{h.get('status')}:{since}",
            "task_id": task_id,
            "kind": "history",
            "field": "status",
            "before": None,
            "after": h.get("status"),
            "at": at,
            "raw": h,
        }


def fetch_history(c: httpx.Client, task_ids: list[str]) -> Iterator[dict]:
    """Status history for many tasks, 100 per call."""
    for i in range(0, len(task_ids), 100):
        chunk = task_ids[i : i + 100]
        r = get_retry(
            c,
            f"{CLICKUP}/task/bulk_time_in_status/task_ids",
            params=[("task_ids", t) for t in chunk],
        )
        for tid, body in (r.json() or {}).items():
            yield from history_events(str(tid), body or {})


def activity_events(task_id: str, items: Iterable[dict]) -> Iterator[dict]:
    """Normalized, observed ClickUp activity with stable per-task keys."""
    for item in items:
        item_id = item.get("id")
        canonical = json.dumps(
            item, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        source_key = ["id", item_id] if item_id else ["values", canonical]
        identity = json.dumps([task_id, *source_key], separators=(",", ":"))
        digest = hashlib.sha256(identity.encode()).hexdigest()
        yield {
            "event_key": f"activity:{digest}",
            "task_id": task_id,
            "kind": "activity",
            "field": item["field"],
            "before": item["before"],
            "after": item["after"],
            "actor_ref": item.get("actor_ref"),
            "at": datetime(1970, 1, 1, tzinfo=UTC)
            + timedelta(milliseconds=item["date"]),
            "raw": item,
        }


# --- past: rebuilt from stored task fields -----------------------------------


def inferred_events(task: dict) -> Iterator[dict]:
    """Steps that the stored task itself proves, each with its own date."""
    tid = str(task.get("id") or "")
    if not tid:
        return

    def ev(
        field: str, after: Any, at: datetime | None, raw: Any = None
    ) -> Iterator[dict]:
        if at is not None:
            yield {
                "event_key": f"inferred:{tid}:{field}:{int(at.timestamp() * 1000)}",
                "task_id": tid,
                "kind": "inferred",
                "field": field,
                "before": None,
                "after": after,
                "at": at,
                "raw": raw,
            }

    creator = task.get("creator") or {}
    yield from ev(
        "created",
        {"list": (task.get("list") or {}).get("name")},
        ms(task.get("date_created")),
        {"creator": creator.get("id")},
    )
    for cf in task.get("custom_fields") or []:
        if cf.get("type") != "date":
            continue
        name = cf.get("name")
        value = cf.get("value")
        if isinstance(value, dict):
            for bound in ("start", "end"):
                yield from ev(f"date:{name}:{bound}", name, ms(value.get(bound)))
        else:
            yield from ev(f"date:{name}", name, ms(value))
    yield from ev("done", None, ms(task.get("date_done")))
    yield from ev("closed", None, ms(task.get("date_closed")))
    status = (task.get("status") or {}).get("status")
    yield from ev("status_now", status, ms(task.get("date_updated")))
