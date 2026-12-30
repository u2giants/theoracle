"""One-time repair: bring back ClickUp tasks withdrawn only because they were archived.

Archived means done, not wrong (OPS-11, Albert 2026-12-24). Queue
``intake_collect`` with ``{"mode": "clickup_restore_archived", "limit": 200}``.
A task is restored only after ClickUp confirms it still exists, one commit per
task, so a stopped run resumes by queueing it again. Restored threads are
re-assembled by ``intake_ingest``, which builds a fresh source and reads it.
Process events are rebuilt for the restored tasks only, never by a full pass.
Counts only in the report.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
from psycopg.types.json import Json

from brain.config import Settings
from brain.db import INTAKE_BACKFILL_LANE, get_pool
from brain.intake.retract import lock_intake_source_changes, queue_thread_reassembly

# Leaves most of ClickUp's 100 requests a minute to the live collector.
PAUSE_SECONDS = 0.8

# The rebuild waits until the run is quiet, but never past this age.
REBUILD_QUIET_MINUTES = 5
REBUILD_MAX_WAIT_MINUTES = 30

# Proof of a task-check withdrawal: the activity evidence and the current thread
# source were retracted in the same transaction as the task header. An admin
# delete removes the evidence, or leaves the current source unretracted.
_CANDIDATES = (
    "SELECT i.thread_key FROM cmap.intake_item i "
    "JOIN cmap.intake_thread t ON t.origin = i.origin AND t.thread_key = i.thread_key "
    "LEFT JOIN cmap.source s ON s.id = t.source_id "
    "JOIN cmap.clickup_process_capture c ON c.task_id = i.thread_key "
    "JOIN cmap.source a ON a.id = c.source_id AND a.origin = 'clickup_activity' "
    "AND a.external_ref = c.task_id AND a.retracted_at = i.retracted_at "
    "WHERE i.origin = 'clickup' AND i.external_id = 'task:' || i.thread_key || ':header' "
    "AND i.suppress_recollect "
    "AND (t.verdict IS DISTINCT FROM 'kept' OR s.retracted_at = i.retracted_at) "
    "ORDER BY i.thread_key"
)


def task_exists(client: httpx.Client, task_id: str) -> bool:
    """False when ClickUp says the task is deleted; any other failure raises."""
    from brain.intake.sizing import CLICKUP

    r = client.get(f"{CLICKUP}/task/{task_id}")
    if r.status_code == 404:
        return False
    r.raise_for_status()
    return True


def queue_process_rebuild(conn: Any, task_id: str) -> None:
    """Add one task to the waiting process-event rebuild. Caller commits.

    A claimed or retried job is left alone and a new one is queued, so every
    listed task is read by a run that starts after its restore committed.
    """
    added = conn.execute(
        "UPDATE cmap.job SET "
        "payload = jsonb_set(payload, '{task_ids}', payload->'task_ids' || to_jsonb(%s::text)), "
        "run_after = LEAST(now() + make_interval(mins => %s), "
        "created_at + make_interval(mins => %s)) "
        "WHERE id = (SELECT id FROM cmap.job WHERE kind = 'intake_collect' "
        "AND state = 'queued' AND attempts = 0 "
        "AND payload->>'mode' = 'clickup_process_tasks' "
        "ORDER BY created_at, id LIMIT 1 FOR UPDATE)",
        (task_id, REBUILD_QUIET_MINUTES, REBUILD_MAX_WAIT_MINUTES),
    ).rowcount
    if not added:
        conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane, run_after) "
            "VALUES ('intake_collect', %s, %s, now() + make_interval(mins => %s))",
            (
                Json({"mode": "clickup_process_tasks", "task_ids": [task_id]}),
                INTAKE_BACKFILL_LANE,
                REBUILD_QUIET_MINUTES,
            ),
        )


def restore_task(conn: Any, task_id: str) -> int:
    """Undo one task's withdrawal; returns the items restored. Caller commits."""
    lock_intake_source_changes(conn)
    times = [
        r[0]
        for r in conn.execute(
            "SELECT retracted_at FROM cmap.intake_item WHERE origin = 'clickup' "
            "AND thread_key = %s AND retracted_at IS NOT NULL AND suppress_recollect",
            (task_id,),
        ).fetchall()
    ]
    if not times:
        return 0
    # ingest reads ``restored_retractions`` to rebuild over the retracted source.
    conn.execute(
        "UPDATE cmap.intake_item SET retracted_at = NULL, suppress_recollect = false, "
        "withdrawal_evidence = jsonb_build_object('restored_retractions', "
        "COALESCE(withdrawal_evidence->'restored_retractions', '[]'::jsonb) "
        "|| jsonb_build_array(retracted_at), 'proof', 'clickup_task_exists') "
        "WHERE origin = 'clickup' AND thread_key = %s AND retracted_at IS NOT NULL "
        "AND suppress_recollect",
        (task_id,),
    )
    # The activity evidence is not rebuilt by re-assembly: put it back.
    conn.execute(
        "UPDATE cmap.source s SET retracted_at = NULL "
        "FROM cmap.clickup_process_capture c WHERE c.task_id = %s AND s.id = c.source_id "
        "AND s.origin = 'clickup_activity' AND s.external_ref = c.task_id "
        "AND s.retracted_at = ANY(%s)",
        (task_id, times),
    )
    conn.execute(
        "UPDATE cmap.clickup_process_capture SET suppressed = false WHERE task_id = %s",
        (task_id,),
    )
    conn.execute(
        "UPDATE cmap.intake_thread SET item_count = (SELECT count(*) "
        "FROM cmap.intake_item WHERE origin = 'clickup' AND thread_key = %s "
        "AND retracted_at IS NULL), updated_at = now() "
        "WHERE origin = 'clickup' AND thread_key = %s",
        (task_id, task_id),
    )
    queue_thread_reassembly(conn, "clickup", task_id)
    # Same commit as the restore, so a stopped run cannot lose the rebuild.
    queue_process_rebuild(conn, task_id)
    return len(times)


def run(
    settings: Settings, limit: int, *, client: httpx.Client | None = None
) -> dict[str, int]:
    """Check and restore up to ``limit`` withdrawn tasks."""
    if not settings.clickup_api_token:
        raise RuntimeError("CLICKUP_API_TOKEN is not set")
    report = {"tasks": 0, "items": 0, "deleted_in_clickup": 0, "left": 0}
    own = client is None
    client = client or httpx.Client(
        headers={"Authorization": settings.clickup_api_token}, timeout=30
    )
    try:
        with get_pool(settings).connection() as conn:
            keys = [r[0] for r in conn.execute(_CANDIDATES).fetchall()]
            conn.commit()
        checked = 0
        for task_id in keys:
            if report["tasks"] >= limit:
                break
            time.sleep(PAUSE_SECONDS)
            checked += 1
            if not task_exists(client, task_id):
                report["deleted_in_clickup"] += 1
                continue
            with get_pool(settings).connection() as conn:
                report["items"] += restore_task(conn, task_id)
                report["tasks"] += 1
                conn.commit()
        report["left"] = len(keys) - checked
    finally:
        if own:
            client.close()
    return report
