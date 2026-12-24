"""One-time repair: bring back ClickUp tasks withdrawn only because they were archived.

Archived means done, not wrong (OPS-11, Albert 2026-12-24). Queue
``intake_collect`` with ``{"mode": "clickup_restore_archived", "limit": 200}``.
A task is restored only after ClickUp confirms it is archived, one commit per
task, so a stopped run resumes by queueing it again. Restored threads are
re-assembled by ``intake_ingest``, which builds a fresh source and reads it.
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

# The old probe withdrew the header and current source in one transaction.
# Deleting an older version suppresses items but leaves the current source live.
_CANDIDATES = (
    "SELECT i.thread_key, i.retracted_at FROM cmap.intake_item i "
    "JOIN cmap.intake_thread t ON t.origin = i.origin AND t.thread_key = i.thread_key "
    "JOIN cmap.source s ON s.id = t.source_id AND s.origin = i.origin "
    "AND s.external_ref = i.thread_key AND s.retracted_at = i.retracted_at "
    "WHERE i.origin = 'clickup' AND i.external_id = 'task:' || i.thread_key || ':header' "
    "AND i.suppress_recollect AND i.withdrawal_reason IS NULL "
    "AND s.visibility_scope <> 'quarantined' "
)


def task_archived(client: httpx.Client, task_id: str) -> bool | None:
    """Return None for a deleted task, and require explicit archive confirmation."""
    from brain.intake.sizing import CLICKUP

    r = client.get(f"{CLICKUP}/task/{task_id}")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json().get("archived") is True


def restore_task(conn: Any, task_id: str) -> int:
    """Undo one task's withdrawal; returns the items restored. Caller commits."""
    lock_intake_source_changes(conn)
    # Recheck under the lock after the network request.
    row = conn.execute(_CANDIDATES + "AND i.thread_key = %s", (task_id,)).fetchone()
    if not row:
        return 0
    _, withdrawn_at = row
    # ingest reads ``restored_retractions`` to rebuild over the retracted source.
    restored = conn.execute(
        "UPDATE cmap.intake_item SET retracted_at = NULL, suppress_recollect = false, "
        "withdrawal_evidence = jsonb_build_object('restored_retractions', "
        "COALESCE(withdrawal_evidence->'restored_retractions', '[]'::jsonb) "
        "|| jsonb_build_array(retracted_at), 'proof', 'clickup_task_archived') "
        "WHERE origin = 'clickup' AND thread_key = %s AND retracted_at = %s "
        "AND suppress_recollect AND withdrawal_reason IS NULL",
        (task_id, withdrawn_at),
    ).rowcount
    # The activity evidence is not rebuilt by re-assembly: put it back.
    conn.execute(
        "UPDATE cmap.source s SET retracted_at = NULL "
        "FROM cmap.clickup_process_capture c WHERE c.task_id = %s AND s.id = c.source_id "
        "AND s.origin = 'clickup_activity' AND s.external_ref = c.task_id "
        "AND s.retracted_at = %s",
        (task_id, withdrawn_at),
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
    return restored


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
            keys = conn.execute(_CANDIDATES + "ORDER BY i.thread_key").fetchall()
            conn.commit()
            checked = 0
            for task_id, _ in keys:
                if report["tasks"] >= limit:
                    break
                time.sleep(PAUSE_SECONDS)
                checked += 1
                archived = task_archived(client, task_id)
                if archived is None:
                    report["deleted_in_clickup"] += 1
                    continue
                if not archived:
                    continue
                restored = restore_task(conn, task_id)
                if not restored:
                    conn.commit()
                    continue
                report["items"] += restored
                report["tasks"] += 1
                # Keep a queued rebuild locked until the restoration is visible.
                conn.execute(
                    "INSERT INTO cmap.job (kind, payload, lane) "
                    "SELECT 'intake_collect', %s, %s "
                    "WHERE NOT EXISTS (SELECT 1 FROM cmap.job "
                    "WHERE kind = 'intake_collect' AND state = 'queued' "
                    "AND payload->>'mode' = 'clickup_process' FOR UPDATE)",
                    (Json({"mode": "clickup_process"}), INTAKE_BACKFILL_LANE),
                )
                conn.commit()
            report["left"] = len(keys) - checked
    finally:
        if own:
            client.close()
    return report
