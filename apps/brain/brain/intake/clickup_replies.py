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

_MISSING_BODY = (
    "WITH comments AS ("
    "SELECT thread_key, external_id, collected_at, "
    "COALESCE((raw->>'reply_count')::int, 0) AS expected "
    "FROM cmap.intake_item "
    "WHERE origin = 'clickup' AND starts_with(external_id, 'comment:') "
    "AND retracted_at IS NULL"
    "), replies AS ("
    "SELECT thread_key, 'comment:' || (raw->>'parent_comment_id') AS parent_ext, "
    "count(*) AS actual "
    "FROM cmap.intake_item "
    "WHERE origin = 'clickup' AND retracted_at IS NULL "
    "AND raw->>'parent_comment_id' IS NOT NULL "
    "GROUP BY 1, 2"
    ") "
    "SELECT c.thread_key FROM comments c "
    "LEFT JOIN replies r ON r.thread_key = c.thread_key AND r.parent_ext = c.external_id "
    "WHERE c.expected > COALESCE(r.actual, 0)"
)
_MISSING_TAIL = (
    # Those just read go to the back, so one that cannot be completed blocks none.
    " GROUP BY c.thread_key ORDER BY min(c.collected_at), c.thread_key"
)
_MISSING = _MISSING_BODY + _MISSING_TAIL


def _missing_keys(
    conn: Any, limit: int | None = None, exclude: list[str] | None = None
) -> list[str]:
    """Return ClickUp thread keys whose stored comments are missing replies."""
    sql = _MISSING_BODY
    params: list[Any] = []
    if exclude:
        sql += " AND NOT (c.thread_key = ANY(%s::text[]))"
        params.append(exclude)
    sql += _MISSING_TAIL
    if limit is not None:
        sql += " LIMIT %s"
        params.append(limit)
    return [r[0] for r in conn.execute(sql, tuple(params) or None).fetchall()]


def queue_task(conn: Any, task_id: str) -> None:
    """Queue one task, once while it waits. Caller commits."""
    payload = Jsonb({"mode": "clickup_replies", "task_ids": [task_id]})
    conn.execute(
        "INSERT INTO cmap.job (kind, payload, lane) SELECT 'intake_collect', %s, %s "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
        "AND state = 'queued' AND payload = %s)",
        (payload, INTAKE_BACKFILL_LANE, payload),
    )


def _fetch_task_comments(
    client: httpx.Client, task_id: str, counts: Any
) -> list[dict[str, Any]] | None:
    """Fetch top-level comments and replies from ClickUp; None on 403/404."""
    from brain.intake import clickup
    from brain.intake.sizing import task_comments

    try:
        comments = task_comments(client, task_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        return None
    return clickup.with_replies(client, comments, counts)


def _store_task_replies(
    conn: Any, task_id: str, comments: list[dict[str, Any]], counts: Any
) -> tuple[int, int] | None:
    """Persist fetched comments/replies and retract gone ones; None if header missing."""
    from brain.intake import clickup
    from brain.intake.retract import retract_intake_item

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


def reread_task(
    conn: Any, client: httpx.Client, task_id: str, counts: Any
) -> tuple[int, int] | None:
    """One task's (replies stored, replies removed); None when it cannot be read."""
    comments = _fetch_task_comments(client, task_id, counts)
    if comments is None:
        return None
    return _store_task_replies(conn, task_id, comments, counts)


def _process_task(
    settings: Settings,
    client: httpx.Client,
    task_id: str,
    counts: Any,
    report: dict[str, int],
) -> None:
    """Sleep and fetch over HTTP with zero DB connections held, then persist."""
    time.sleep(PAUSE_SECONDS)
    comments = _fetch_task_comments(client, task_id, counts)
    if comments is None:
        report["skipped"] += 1
        return
    with get_pool(settings).connection() as conn:
        done = _store_task_replies(conn, task_id, comments, counts)
    if done is None:
        report["skipped"] += 1
        return
    report["tasks"] += 1
    report["replies"] += done[0]
    report["removed"] += done[1]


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
    if limit is not None and limit <= 0:
        return {**report, "comment_errors": counts.comment_errors}
    own = client is None
    client = client or httpx.Client(
        headers={"Authorization": settings.clickup_api_token}, timeout=60
    )
    try:
        if task_ids is not None:
            for task_id in task_ids:
                if limit is not None and report["tasks"] >= limit:
                    break
                _process_task(settings, client, task_id, counts, report)
        elif limit is None:
            with get_pool(settings).connection() as conn:
                keys = _missing_keys(conn)
                conn.commit()
            for task_id in keys:
                _process_task(settings, client, task_id, counts, report)
        else:
            tried: set[str] = set()
            while report["tasks"] < limit:
                need = limit - report["tasks"]
                with get_pool(settings).connection() as conn:
                    batch = _missing_keys(conn, need, sorted(tried))
                    conn.commit()
                fresh = [k for k in batch if k not in tried]
                if not fresh:
                    break
                for task_id in fresh:
                    tried.add(task_id)
                    if report["tasks"] >= limit:
                        break
                    _process_task(settings, client, task_id, counts, report)
                if len(batch) < need:
                    break
        if (
            report["tasks"]
            and settings.brain_intake_enabled
            and settings.brain_intake_max_usd
        ):
            with get_pool(settings).connection() as conn:
                _queue_unscoped_ingest(conn)
                conn.commit()
    finally:
        if own:
            client.close()
    return {**report, "comment_errors": counts.comment_errors}
