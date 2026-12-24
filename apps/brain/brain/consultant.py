"""The daily consultant pass (#520): from evidence to understanding.

One job, ``consultant_refresh``, runs the steps that turn the stored map into
what a consultant would say about the company, in the order they need each
other. A step that fails does not stop the others; the job still fails at the
end, so a broken step is never reported as a finished pass.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from psycopg.types.json import Json

from brain.conversations import refresh_unanswered
from brain.db import get_pool
from brain.flow_understanding import understand_flows
from brain.gaps import refresh_coverage_scores, refresh_gaps
from brain.insights import refresh_insights, refresh_patterns
from brain.metrics import refresh_order_to_invoice
from brain.recommend.follow_up import run_due_checks

logger = logging.getLogger(__name__)

KIND = "consultant_refresh"
INTERVAL_SECONDS = 24 * 3600

STEPS: tuple[tuple[str, Callable[[], Any]], ...] = (
    ("flows", understand_flows),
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


def handle_consultant_refresh(job: dict[str, Any]) -> None:
    """Run every step; record each result; fail when any step failed."""
    results: dict[str, Any] = {}
    failed: list[str] = []
    for name, step in STEPS:
        try:
            results[name] = step()
        except Exception as exc:  # noqa: BLE001 - one step never hides the others
            logger.exception("consultant step %s failed", name)
            results[name] = {"error": str(exc)[:300]}
            failed.append(name)
    if job.get("id") is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{stats}', %s::jsonb) "
                "WHERE id = %s",
                (Json(results), job["id"]),
            )
            conn.commit()
    if failed:
        raise RuntimeError(f"consultant steps failed: {', '.join(failed)}: {results}")
