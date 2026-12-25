"""Proactive job admin API (#768 Step 8.1). Admin only.

``GET /proactive/runs`` is the admin feed: the latest non-invalidated runs
that found something, newest first, plus every job's settings.
``PUT /proactive/jobs/{key}`` turns one job on or off and sets its cap.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from brain.api.deps import User, require_admin
from brain.config import get_settings
from brain.db import get_pool
from brain.late_samples import admin_report
from brain.proactive import feed

router = APIRouter()


@router.get("/proactive/runs")
def list_runs(
    user: Annotated[User, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        runs = feed(conn, limit)
        if report := admin_report(conn):
            runs.append(report)
            runs.sort(key=lambda run: run["started_at"], reverse=True)
            runs = runs[:limit]
        jobs = conn.execute(
            "SELECT key, name, schedule_cron, delivery, enabled, max_usd_per_run, last_run_at "
            "FROM cmap.proactive_job ORDER BY key"
        ).fetchall()
    return {
        "enabled": get_settings().brain_proactive_jobs_enabled,
        "runs": runs,
        "jobs": [
            {
                "key": j[0],
                "name": j[1],
                "schedule_cron": j[2],
                "delivery": j[3],
                "enabled": j[4],
                "max_usd_per_run": j[5],
                "last_run_at": j[6].isoformat() if j[6] else None,
            }
            for j in jobs
        ],
    }


class JobBody(BaseModel):
    enabled: bool
    max_usd_per_run: float | None = Field(default=None, gt=0, le=5.0)
    delivery: Literal["admin_feed", "teams_admin"] | None = None


@router.put("/proactive/jobs/{key}")
def set_job(
    key: str, body: JobBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        row = conn.execute(
            "UPDATE cmap.proactive_job SET enabled = %s, "
            "max_usd_per_run = COALESCE(%s, max_usd_per_run), "
            "delivery = COALESCE(%s, delivery), updated_at = now() "
            "WHERE key = %s RETURNING key, enabled, max_usd_per_run, delivery",
            (body.enabled, body.max_usd_per_run, body.delivery, key),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="unknown proactive job")
        conn.commit()
    return {
        "key": row[0],
        "enabled": row[1],
        "max_usd_per_run": row[2],
        "delivery": row[3],
    }
