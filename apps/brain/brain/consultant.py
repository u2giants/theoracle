"""The daily consultant pass (#520): from evidence to understanding.

One job, ``consultant_refresh``, runs the steps that turn the stored map into
what a consultant would say about the company, in the order they need each
other. A step that fails does not stop the others; the job still fails at the
end, so a broken step is never reported as a finished pass.

It shares one worker with the syncs, so a run lasts about ten minutes. While
processes are still unread, a run reads only those and queues the next one; the
other steps count over all of them, so they wait until the reading is done.
A retry runs only the steps that failed or never ran, so nothing is paid twice.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from psycopg.types.json import Json

from brain.config import get_settings
from brain.conversations import refresh_unanswered
from brain.db import get_pool
from brain.gaps import refresh_coverage_scores, refresh_gaps
from brain.insights import refresh_insights, refresh_patterns
from brain.late_samples import refresh_late_samples
from brain.metrics import refresh_order_to_invoice
from brain.recommend.follow_up import run_due_checks

logger = logging.getLogger(__name__)

KIND = "consultant_refresh"
INTERVAL_SECONDS = 24 * 3600
NEXT_RUN_SECONDS = 300
RUN_SECONDS = 480.0
RETIRED_GRAPHRAG_STEPS = frozenset({"order_to_invoice", "insights", "patterns", "gaps", "unanswered", "coverage"})

STEPS: tuple[tuple[str, Callable[[], Any]], ...] = (
    ("late_samples", refresh_late_samples),
    ("order_to_invoice", refresh_order_to_invoice),
    ("insights", refresh_insights),
    ("patterns", refresh_patterns),
    ("gaps", refresh_gaps),
    ("unanswered", refresh_unanswered),
    ("coverage", refresh_coverage_scores),
    ("follow_up", run_due_checks),
)


def maybe_queue_consultant_refresh() -> bool:
    """Queue one pass a day, never a second while one waits or runs."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT %s, '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = %s "
            "AND (state IN ('queued', 'running') "
            "OR created_at > now() - make_interval(secs => %s))) RETURNING id",
            (KIND, KIND, INTERVAL_SECONDS),
        ).fetchone()
        conn.commit()
    return row is not None


def _reading_continues(result: dict[str, int], took: float) -> bool:
    """Queue the next run soon when this one spent its time reading processes.

    Only after progress, so processes that cannot be read never cause a loop.
    """
    if not result["read"] or not (result["waiting"] or took > RUN_SECONDS / 2):
        return False
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.job (kind, payload, run_after) "
            "VALUES (%s, '{}'::jsonb, now() + make_interval(secs => %s))",
            (KIND, NEXT_RUN_SECONDS),
        )
        conn.commit()
    return True


def _save_results(job: dict[str, Any], results: dict[str, Any]) -> None:
    """Keep each step's result with the job, where a retry of it reads them."""
    if job.get("id") is None:
        return
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET payload = jsonb_set(payload, '{stats}', %s::jsonb) "
            "WHERE id = %s",
            (Json(results), job["id"]),
        )
        conn.commit()


def handle_consultant_refresh(job: dict[str, Any]) -> None:
    """Run unfinished, active steps and fail the job if any fails."""
    frozen = get_settings().brain_legacy_graphrag_frozen
    earlier = (job.get("payload") or {}).get("stats") or {}
    results: dict[str, Any] = {
        name: result for name, result in earlier.items()
        if not (isinstance(result, dict) and "error" in result)
    }
    failed: list[str] = []
    for name, step in STEPS:
        if name in results or (frozen and name in RETIRED_GRAPHRAG_STEPS):
            continue
        started = time.monotonic()
        try:
            results[name] = step()
            _save_results(job, results)
            if name == "flows" and _reading_continues(
                results[name], time.monotonic() - started
            ):
                break
        except Exception as exc:  # noqa: BLE001 - one step never hides the others
            logger.exception("consultant step %s failed", name)
            results[name] = {"error": str(exc)[:300]}
            failed.append(name)
            _save_results(job, results)
    if failed:
        raise RuntimeError(f"consultant steps failed: {', '.join(failed)}: {results}")
