"""Read the comments and replies of named ClickUp tasks again (#2596).

A new reply does not change the task's ``date_updated``, so the regular
collection never sees it: ClickUp's own event queues the task here. Queue
``intake_collect`` with ``{"mode": "clickup_replies", "limit": 200}`` to take
stored tasks whose replies are missing; one commit per task, so queueing it
again goes on with the rest. Counts only in the report.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from brain.config import Settings
from brain.db import INTAKE_BACKFILL_LANE, get_pool

# Leaves most of ClickUp's 100 requests a minute to the live collector.
PAUSE_SECONDS = 0.8

_MISSING = (
    "SELECT c.thread_key FROM cmap.intake_item c "
    "WHERE c.origin = 'clickup' AND c.external_id LIKE 'comment:%' "
    "AND c.retracted_at IS NULL AND COALESCE((c.raw->>'reply_count')::int, 0) > ("
    "SELECT count(*) FROM cmap.intake_item r WHERE r.origin = 'clickup' "
    "AND r.thread_key = c.thread_key AND r.retracted_at IS NULL "
    "AND 'comment:' || (r.raw->>'parent_comment_id') = c.external_id) "
    # Those just read go to the back, so one that cannot be completed blocks none.
    "GROUP BY c.thread_key ORDER BY min(c.collected_at), c.thread_key"
)


def queue_task(conn: Any, task_id: str) -> None:
    """Queue one task, once while it waits. Caller commits."""
    payload = Jsonb({"mode": "clickup_replies", "task_ids": [task_id]})
    conn.execute(
        "INSERT INTO cmap.job (kind, payload, lane) SELECT 'intake_collect', %s, %s "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
        "AND state = 'queued' AND payload = %s)",
        (payload, INTAKE_BACKFILL_LANE, payload),
    )


def reread_task(
    conn: Any, client: httpx.Client, task_id: str, counts: Any
) -> tuple[int, int] | None:
    """One task's (replies stored, replies removed); None when it cannot be read."""
    from brain.intake import clickup
    from brain.intake.retract import retract_intake_item
    from brain.intake.sizing import task_comments

    try:
        comments = task_comments(client, task_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        return None
    comments = clickup.with_replies(client, comments, counts)
    # The stored task: ClickUp's single-task answer carries file links that the
    # credential screen would blank the whole header for (#2555).
    row = conn.execute(
        "SELECT raw FROM cmap.intake_item WHERE origin = 'clickup' "
        "AND external_id = %s AND retracted_at IS NULL AND drop_reason IS NULL "
        "FOR UPDATE",
        (f"task:{task_id}:header",),
    ).fetchone()
    if row is None:  # not collected yet, withdrawn, or blanked
        conn.commit()
        return None
    items = clickup.task_items(row[0], comments)
    clickup.store_task(conn, row[0], items)
    conn.commit()
    removed = sum(
        retract_intake_item(conn, "clickup", ext)
        for ext in clickup.gone_comments(conn, task_id, items, counts)
    )
    conn.commit()
    return sum("parent_comment_id" in it["raw"] for it in items), removed


def run(
    settings: Settings,
    *,
    task_ids: list[str] | None = None,
    limit: int | None = None,
    client: httpx.Client | None = None,
) -> dict[str, int]:
    """Re-read the named tasks, or up to ``limit`` tasks with missing replies."""
    from brain.intake.clickup import Counts
    from brain.intake.collect import _queue_unscoped_ingest

    if not settings.clickup_api_token:
        raise RuntimeError("CLICKUP_API_TOKEN is not set")
    counts = Counts()
    report = {"tasks": 0, "replies": 0, "removed": 0, "skipped": 0}
    own = client is None
    client = client or httpx.Client(
        headers={"Authorization": settings.clickup_api_token}, timeout=60
    )
    try:
        with get_pool(settings).connection() as conn:
            keys = task_ids or [r[0] for r in conn.execute(_MISSING).fetchall()]
            conn.commit()
            for task_id in keys:
                if limit is not None and report["tasks"] >= limit:
                    break
                time.sleep(PAUSE_SECONDS)
                done = reread_task(conn, client, task_id, counts)
                if done is None:
                    report["skipped"] += 1
                    continue
                report["tasks"] += 1
                report["replies"] += done[0]
                report["removed"] += done[1]
            if (
                report["tasks"]
                and settings.brain_intake_enabled
                and settings.brain_intake_max_usd
            ):
                _queue_unscoped_ingest(conn)
                conn.commit()
    finally:
        if own:
            client.close()
    return {**report, "comment_errors": counts.comment_errors}
