"""Admin listing of staged message-intake threads (plan_pm_message_intake.md 1.5).

Returns title (never for mail or Teams), dates, counts, verdict, gate scores and summary only. Never
message text.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from psycopg.types.json import Json
from pydantic import AwareDatetime, BaseModel, Field, JsonValue, StringConstraints

from brain.api.deps import User, require_admin
from brain.config import get_settings
from brain.db import INTAKE_BACKFILL_LANE, get_pool
from brain.intake.collect import ORIGINS
from brain.intake.ingest import recent_intake_cost_logs

router = APIRouter()

VERDICTS = frozenset({"pending", "kept", "dropped"})


@router.get("/intake/cost-logs", include_in_schema=False)
def hourly_intake_cost_logs(
    request: Request, response: Response
) -> dict[str, list[dict[str, str | float]]]:
    """A dedicated credential can read only the cost fields from hourly intake logs."""
    verifier = get_settings().brain_intake_log_reader_sha256
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if (
        not re.fullmatch(r"[a-f0-9]{64}", verifier or "")
        or scheme != "Bearer"
        or not re.fullmatch(r"[a-zA-Z0-9]{48}", token)
        or not hmac.compare_digest(hashlib.sha256(token.encode("ascii")).hexdigest(), verifier)
    ):
        raise HTTPException(
            status_code=401, detail="Unauthorized", headers={"Cache-Control": "no-store"}
        )
    response.headers["Cache-Control"] = "no-store"
    return {"runs": recent_intake_cost_logs()}


@router.get("/intake/threads")
def list_threads(
    user: Annotated[User, Depends(require_admin)],
    verdict: str | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[dict[str, Any]]:
    if verdict is not None and verdict not in VERDICTS:
        raise HTTPException(
            status_code=422, detail="verdict must be pending, kept or dropped"
        )
    with get_pool().connection() as conn:
        rows = conn.execute(
            # Nobody reads mail subjects or chat names (owner rulings, #2080).
            "SELECT origin, CASE WHEN origin IN ('email', 'teams_chat') THEN NULL "
            "ELSE title END, started_at, ended_at, item_count, token_count, "
            "verdict, gate_scores, summary FROM cmap.intake_thread "
            "WHERE %(v)s::text IS NULL OR verdict = %(v)s "
            "ORDER BY ended_at DESC NULLS LAST LIMIT %(n)s",
            {"v": verdict, "n": limit},
        ).fetchall()
    keys = (
        "origin",
        "title",
        "started_at",
        "ended_at",
        "item_count",
        "token_count",
        "verdict",
        "gate_scores",
        "summary",
    )
    return [dict(zip(keys, r, strict=True)) for r in rows]


# --- #768 Step 1.3: monitored-staff roster and connector pause/resume ---------

_ROSTER_KEYS = (
    "employee_id",
    "display_name",
    "origins",
    "active",
    "backfill_days",
    "backfill_done_at",
    "updated_at",
)


class RosterUpdate(BaseModel):
    active: bool | None = None
    origins: list[str] | None = None
    backfill_days: int | None = Field(default=None, ge=1, le=365)


def _roster_rows(conn: Any, employee_id: str | None = None) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT employee_id::text, display_name, origins, active, backfill_days, "
        "backfill_done_at, updated_at FROM cmap.intake_roster "
        "WHERE %(e)s::uuid IS NULL OR employee_id = %(e)s::uuid "
        "ORDER BY display_name, employee_id",
        {"e": employee_id},
    ).fetchall()
    return [dict(zip(_ROSTER_KEYS, r, strict=True)) for r in rows]


@router.get("/intake/roster")
def get_roster(user: Annotated[User, Depends(require_admin)]) -> list[dict[str, Any]]:
    """Monitored staff. Names only; emails never leave the database."""
    with get_pool().connection() as conn:
        return _roster_rows(conn)


@router.put("/intake/roster/{employee_id}")
def put_roster(
    employee_id: str,
    body: RosterUpdate,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Add or change one monitored employee (must exist in ``public.employees``).

    Enabling collection for an employee, adding an origin, or widening the
    history window makes a backfill due when collection is enabled.
    """
    if body.origins is not None:
        bad = sorted(set(body.origins) - set(ORIGINS))
        if bad or not body.origins:
            raise HTTPException(
                status_code=422,
                detail="origins must be a non-empty subset of clickup, teams_chat, email",
            )
    try:
        employee_id = str(UUID(employee_id))
    except ValueError:
        raise HTTPException(
            status_code=422, detail="employee_id must be a uuid"
        ) from None
    with get_pool().connection() as conn:
        emp = conn.execute(
            "SELECT id, email, COALESCE(name, '') FROM public.employees WHERE id = %s::uuid",
            (employee_id,),
        ).fetchone()
        if emp is None:
            raise HTTPException(status_code=404, detail="employee not found")
        conn.execute(
            "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, "
            "active, backfill_days) VALUES (%(e)s, %(m)s, %(n)s, "
            "COALESCE(%(o)s::text[], ARRAY['clickup', 'teams_chat', 'email']::text[]), "
            "COALESCE(%(a)s, true), COALESCE(%(b)s, 90)) "
            "ON CONFLICT (employee_id) DO UPDATE SET "
            "origins = COALESCE(%(o)s::text[], cmap.intake_roster.origins), "
            "active = COALESCE(%(a)s, cmap.intake_roster.active), "
            "backfill_days = COALESCE(%(b)s, cmap.intake_roster.backfill_days), "
            "backfill_done_at = CASE WHEN "
            "  (%(a)s IS TRUE AND NOT cmap.intake_roster.active) "
            "  OR NOT (%(o)s::text[] <@ cmap.intake_roster.origins) "
            "  OR %(b)s > cmap.intake_roster.backfill_days "
            "  THEN NULL ELSE cmap.intake_roster.backfill_done_at END, "
            "updated_at = CASE WHEN "
            "  COALESCE(%(a)s, cmap.intake_roster.active) IS DISTINCT FROM cmap.intake_roster.active "
            "  OR COALESCE(%(o)s::text[], cmap.intake_roster.origins) IS DISTINCT FROM cmap.intake_roster.origins "
            "  OR COALESCE(%(b)s, cmap.intake_roster.backfill_days) IS DISTINCT FROM cmap.intake_roster.backfill_days "
            "  THEN clock_timestamp() ELSE cmap.intake_roster.updated_at END",
            {
                "e": employee_id,
                "m": emp[1],
                "n": emp[2],
                "o": body.origins,
                "a": body.active,
                "b": body.backfill_days,
            },
        )
        row = _roster_rows(conn, employee_id)[0]
        backfill_queued = False
        if (
            row["active"]
            and row["backfill_done_at"] is None
            and get_settings().brain_intake_collect_enabled
        ):
            backfill_queued = (
                conn.execute(
                    "INSERT INTO cmap.job (kind, payload, lane) "
                    "SELECT 'intake_collect', %s, %s "
                    "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
                    "AND payload->>'mode' = 'backfill' AND payload->>'employee_id' = %s "
                    "AND state IN ('queued', 'running')) RETURNING id",
                    (
                        Json({"mode": "backfill", "employee_id": employee_id}),
                        INTAKE_BACKFILL_LANE,
                        employee_id,
                    ),
                ).fetchone()
                is not None
            )
        conn.commit()
    return {**row, "backfill_queued": backfill_queued}


def _set_connector(origin: str, status: str) -> dict[str, Any]:
    if origin not in ORIGINS:
        raise HTTPException(status_code=404, detail="unknown connector")
    with get_pool().connection() as conn:
        row = conn.execute(
            "UPDATE cmap.connector_state SET status = %s, backoff_until = NULL, "
            "updated_at = now() WHERE origin = %s RETURNING origin, status",
            (status, origin),
        ).fetchone()
        conn.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown connector")
    return {"origin": row[0], "status": row[1]}


class WorkspaceBackfillBody(BaseModel):
    limit: int | None = Field(default=None, ge=1, le=50000)


@router.post("/intake/clickup/workspace-backfill")
def clickup_workspace_backfill(
    user: Annotated[User, Depends(require_admin)],
    body: WorkspaceBackfillBody | None = None,
) -> dict[str, Any]:
    """Queue one job that reads ClickUp tasks not stored yet: all, or ``limit`` (#768)."""
    payload: dict[str, Any] = {"mode": "clickup_workspace"}
    if body and body.limit is not None:
        payload["limit"] = body.limit
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane) "
            "SELECT 'intake_collect', %s, %s WHERE NOT EXISTS ("
            "  SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
            "  AND payload->>'mode' = 'clickup_workspace' "
            "  AND state IN ('queued', 'running')) RETURNING id::text",
            (Json(payload), INTAKE_BACKFILL_LANE),
        ).fetchone()
        conn.commit()
    return {"queued": row is not None, "job_id": row[0] if row else None}


class PathsBody(BaseModel):
    webhook_endpoint: str | None = None


@router.post("/intake/clickup/paths")
def clickup_paths(
    user: Annotated[User, Depends(require_admin)], body: PathsBody | None = None
) -> dict[str, Any]:
    """Queue the path rebuild and, if asked, register ClickUp webhooks (#768)."""
    import httpx

    from brain.intake import clickup_path

    out: dict[str, Any] = {}
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane) "
            "SELECT 'intake_collect', %s, %s WHERE NOT EXISTS ("
            "  SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
            "  AND payload->>'mode' = 'clickup_paths' "
            "  AND state IN ('queued', 'running')) RETURNING id::text",
            (Json({"mode": "clickup_paths"}), INTAKE_BACKFILL_LANE),
        ).fetchone()
        conn.commit()
        out["queued"] = row is not None
        if body and body.webhook_endpoint:
            token = get_settings().clickup_api_token
            if not token:
                raise HTTPException(
                    status_code=503, detail="CLICKUP_API_TOKEN is not set"
                )
            with httpx.Client(headers={"Authorization": token}, timeout=60) as c:
                out["webhooks"] = clickup_path.register_webhooks(
                    c, conn, body.webhook_endpoint
                )
    return out


ActivityRef = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)
]


class ClickUpActivityItem(BaseModel):
    field: Literal["created", "status", "list", "assignee"]
    date: Annotated[int, Field(gt=0, le=253402300799999)]
    before: JsonValue
    after: JsonValue
    actor_ref: ActivityRef | None = None
    id: ActivityRef | None = None


class ClickUpActivityBody(BaseModel):
    task_id: ActivityRef
    items: Annotated[list[ClickUpActivityItem], Field(min_length=1, max_length=500)]


@router.post("/intake/clickup/activity")
def clickup_activity(
    user: Annotated[User, Depends(require_admin)], body: ClickUpActivityBody
) -> dict[str, int]:
    """Record observed task activity. Send created only when ClickUp shows it."""
    from brain.intake import clickup_path

    try:
        events = list(
            clickup_path.activity_events(
                body.task_id, (item.model_dump() for item in body.items)
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid activity values") from exc
    with get_pool().connection() as conn:
        recorded = clickup_path.insert_events(conn, events)
        conn.commit()
    return {"recorded": recorded}


class ClickUpCaptureTask(BaseModel):
    task_id: ActivityRef
    complete: bool | None = None
    context: dict[str, JsonValue] | None = None


class ClickUpCaptureBody(BaseModel):
    tasks: Annotated[list[ClickUpCaptureTask], Field(min_length=1, max_length=500)]


class ClickUpProcessPage(BaseModel):
    after: ActivityRef | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 100
    queue: bool = False
    actors_only: bool = False


class ClickUpSnapshotPage(BaseModel):
    after: Annotated[str, StringConstraints(pattern=r"^(-|[0-9a-f-]{36})$")] | None = (
        None
    )
    limit: Annotated[int, Field(ge=1, le=10)] = 3


@router.post("/intake/clickup/process-capture")
def clickup_process_capture(
    user: Annotated[User, Depends(require_admin)], body: ClickUpCaptureBody
) -> dict[str, int]:
    """Submit the independently verified per-task capture census."""
    from brain.intake.clickup_projection import clear_catalog, record_capture

    with get_pool().connection() as conn:
        try:
            changed = record_capture(
                conn,
                [(task.task_id, task.complete, task.context) for task in body.tasks],
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid task context") from exc
        conn.commit()
    if changed and any(task.context for task in body.tasks):
        clear_catalog()
    return {"changed": changed}


@router.post("/intake/clickup/process-project")
def clickup_process_project(
    user: Annotated[User, Depends(require_admin)], body: ClickUpProcessPage
) -> dict[str, Any]:
    """Publish one bounded page, or use the normal intake worker for the full run."""
    from brain.intake.clickup_projection import (
        ActorRosterUnavailable,
        load_catalog,
        project_batch,
    )

    if body.queue:
        if body.actors_only:
            raise HTTPException(
                status_code=422, detail="Actor refresh must use bounded pages"
            )
        with get_pool().connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('cmap.clickup_process_queue'))"
            )
            row = conn.execute(
                "INSERT INTO cmap.job (kind, payload, lane) "
                "SELECT 'intake_collect', %s, %s WHERE NOT EXISTS ("
                "  SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
                "  AND payload->>'mode' = 'clickup_process' "
                "  AND state IN ('queued', 'running')) RETURNING id",
                (Json({"mode": "clickup_process"}), INTAKE_BACKFILL_LANE),
            ).fetchone()
            conn.commit()
        return {"queued": row is not None}
    cfg = get_settings()
    try:
        catalog = (
            load_catalog(cfg, create_people=True)
            if body.actors_only
            else load_catalog(cfg)
        )
    except ActorRosterUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return project_batch(
        cfg, body.after, body.limit, catalog, actors_only=body.actors_only
    )


@router.post("/intake/clickup/process-snapshots")
def clickup_process_snapshots(
    user: Annotated[User, Depends(require_admin)], body: ClickUpSnapshotPage
) -> dict[str, Any]:
    """Refresh a bounded page of task slices without claiming unrelated jobs."""
    from brain.intake.clickup_projection import refresh_snapshots

    return refresh_snapshots(get_settings(), body.after, body.limit)


class ClickUpHistoryRecoveryPage(BaseModel):
    after: ActivityRef | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 100
    task_ids: Annotated[list[ActivityRef], Field(max_length=200)] | None = None


@router.post("/intake/clickup/history-recovery")
def clickup_history_recovery(
    user: Annotated[User, Depends(require_admin)], body: ClickUpHistoryRecoveryPage
) -> dict[str, Any]:
    """Persist official status history for one bounded page of incomplete tasks (#768 Step 8).

    Never marks a task's history complete and never writes to ClickUp.
    """
    import httpx

    from brain.intake.clickup_history_recovery import writeback_incomplete_page

    token = get_settings().clickup_api_token
    if not token:
        raise HTTPException(status_code=503, detail="CLICKUP_API_TOKEN is not set")
    with (
        get_pool().connection() as conn,
        httpx.Client(headers={"Authorization": token}, timeout=60) as c,
    ):
        return writeback_incomplete_page(
            conn, c, after=body.after, limit=body.limit, task_ids=body.task_ids
        )


class ClickUpProductLink(BaseModel):
    task_id: ActivityRef
    product_id: UUID
    product_code: ActivityRef | None = None


class ClickUpProductLinksBody(BaseModel):
    observed_at: AwareDatetime
    links: Annotated[list[ClickUpProductLink], Field(min_length=1, max_length=200)]


@router.post("/intake/clickup/product-links")
def clickup_product_links(
    user: Annotated[User, Depends(require_admin)], body: ClickUpProductLinksBody
) -> dict[str, int]:
    """Publish privately verified PIM crosswalk rows with no historical event writes."""
    from brain.intake.clickup_products import publish_products

    if body.observed_at > datetime.now(UTC):
        raise HTTPException(
            status_code=422, detail="Observation cannot be in the future"
        )
    with get_pool().connection() as conn:
        counts = publish_products(
            conn,
            body.observed_at,
            [
                (row.task_id, str(row.product_id), row.product_code)
                for row in body.links
            ],
        )
        conn.commit()
    return counts


@router.post("/intake/clickup/webhook")
async def clickup_webhook(request: Request) -> dict[str, Any]:
    """ClickUp calls this on every task change; signed with the webhook's secret."""
    from brain.intake import clickup_path
    from brain.intake.clickup_replies import queue_task

    body = await request.body()
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad json") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="expected a JSON object")
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT secret FROM cmap.clickup_webhook WHERE webhook_id = %s",
            (str(payload.get("webhook_id") or ""),),
        ).fetchone()
        if row is None or not clickup_path.signature_ok(
            row[0], body, request.headers.get("x-signature")
        ):
            raise HTTPException(status_code=401, detail="bad signature")
        n = clickup_path.insert_events(conn, clickup_path.webhook_events(payload))
        if n and clickup_path.is_reply(payload):
            queue_task(conn, str(payload["task_id"]))
        conn.commit()
    return {"recorded": n}


@router.post("/intake/connectors/{origin}/pause")
def pause_connector(
    origin: str, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    return _set_connector(origin, "paused")


@router.post("/intake/connectors/{origin}/resume")
def resume_connector(
    origin: str, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    return _set_connector(origin, "healthy")


class ContentRecoveryBody(BaseModel):
    include_docs: bool = True
    include_files: bool = True
    include_fields_refresh: bool = True
    max_tasks: int | None = Field(default=None, ge=1, le=50000)
    max_attachments: int | None = Field(default=None, ge=1, le=10000)
    task_ids: list[str] | None = Field(default=None, max_length=500)
    assign_functions: bool = False


@router.post("/intake/clickup/content-recovery")
def queue_clickup_content_recovery(
    user: Annotated[User, Depends(require_admin)],
    body: ContentRecoveryBody | None = None,
) -> dict[str, Any]:
    """Queue a resumable ClickUp Docs/attachments/fields recovery job (#768 Step 10)."""
    cfg = body or ContentRecoveryBody()
    payload: dict[str, Any] = {
        "mode": "clickup_content",
        "include_docs": cfg.include_docs,
        "include_files": cfg.include_files,
        "include_fields_refresh": cfg.include_fields_refresh,
        "assign_functions": cfg.assign_functions,
    }
    if cfg.max_tasks is not None:
        payload["max_tasks"] = cfg.max_tasks
    if cfg.max_attachments is not None:
        payload["max_attachments"] = cfg.max_attachments
    if cfg.task_ids is not None:
        cleaned_ids = [t.strip() for t in cfg.task_ids if t and t.strip()]
        if not cleaned_ids:
            # An empty selection must never widen into a sweep of every task.
            raise HTTPException(status_code=422, detail="task_ids has no usable id")
        payload["task_ids"] = cleaned_ids
    # Every content pass runs on the backfill lane: on the intake lane a
    # 25-minute sweep held back the 30-minute delta (#768, 2026-12-09). A
    # targeted or no-files pass still queues beside a full file sweep.
    payload["pass"] = (
        "targeted" if (payload.get("task_ids") or not cfg.include_files) else "full"
    )
    with get_pool().connection() as conn:
        # One request at a time decides whether a pass is already queued.
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('cmap.clickup_content.queue'))"
        )
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane) "
            "SELECT 'intake_collect', %s, %s WHERE NOT EXISTS ("
            "  SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
            "  AND payload->>'mode' = 'clickup_content' "
            # Before pass was recorded, only targeted jobs used the intake lane.
            "  AND COALESCE(payload->>'pass', "
            "      CASE WHEN lane = 'intake' THEN 'targeted' ELSE 'full' END) = %s "
            "  AND state IN ('queued', 'running')) RETURNING id::text",
            (Json(payload), INTAKE_BACKFILL_LANE, payload["pass"]),
        ).fetchone()
        conn.commit()
    return {"queued": row is not None, "job_id": row[0] if row else None}


@router.get("/intake/clickup/content-status")
def clickup_content_status(
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Return aggregate ClickUp content recovery counts without titles or PII."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT item_type, visibility_scope, status, count(*) "
            "FROM cmap.clickup_content_item "
            "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ).fetchall()
        links_count = conn.execute(
            "SELECT count(*) FROM cmap.source_parent_link "
            "WHERE origin = 'clickup' AND retracted_at IS NULL"
        ).fetchone()[0]
        conn_row = conn.execute(
            "SELECT status, cursor, updated_at FROM cmap.connector_state "
            "WHERE origin = 'clickup'"
        ).fetchone()
        jobs = conn.execute(
            "SELECT id::text, state, created_at, finished_at, error "
            "FROM cmap.job WHERE kind = 'intake_collect' "
            "AND payload->>'mode' = 'clickup_content' "
            "ORDER BY created_at DESC LIMIT 5"
        ).fetchall()
    cur_raw = dict(conn_row[1] or {}) if conn_row else {}
    return {
        "items": [
            {
                "item_type": r[0],
                "visibility_scope": r[1],
                "status": r[2],
                "count": int(r[3]),
            }
            for r in rows
        ],
        "active_parent_links": int(links_count),
        "connector_status": conn_row[0] if conn_row else None,
        "cursor_keys": {
            k: cur_raw[k]
            for k in (
                "clickup_content_docs_at",
                "clickup_content_files_cursor",
                "clickup_content_fields_version",
            )
            if k in cur_raw
        },
        "recent_jobs": [
            {
                "id": j[0],
                "state": j[1],
                "created_at": j[2].isoformat() if j[2] else None,
                "finished_at": j[3].isoformat() if j[3] else None,
                "has_error": bool(j[4]),
            }
            for j in jobs
        ],
    }
