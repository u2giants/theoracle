"""Decision precedent ledger API (#768 Step 4.2).

``GET /decisions`` lists decisions, approvals, exceptions and overrides (any
signed-in employee), filterable by ``function_id``, ``kind`` and
``lifecycle_state``. Each row carries its verbatim quote, the source it came
from and a deterministic ``policy_stale`` flag: true when the policy source in
force at decision time has since been superseded (``cmap.source_version``).

``PATCH /decisions/{id}`` (admin only) moves a record between ``active``,
``superseded`` and ``reverted``; ``superseded_by`` names the newer record.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from brain.api.deps import User, current_user, require_admin
from brain.db import get_pool
from brain.visibility import source_visible_sql

router = APIRouter()

Kind = Literal["decision", "approval", "exception", "override"]
Lifecycle = Literal["active", "superseded", "reverted"]

# A record's policy is stale when a supersession was confirmed after the decision.
POLICY_STALE_SQL = (
    "(d.policy_source_id IS NOT NULL AND EXISTS (SELECT 1 FROM cmap.source_version v "
    "WHERE v.supersedes_source_id = d.policy_source_id AND v.decided_at > d.decided_at))"
)

_SELECT = (
    "SELECT d.id::text, d.kind, d.title, d.summary, d.condition_text, d.rationale_text, "
    "d.outcome_text, d.lifecycle_state, d.superseded_by::text, d.decided_at, "
    "d.decided_at_precision, d.quote, d.confidence, d.authority_tier, "
    "d.snapshot_timing, d.context_snapshot, d.source_id::text, d.chunk_id::text, "
    "s.title AS source_title, d.function_id::text, f.name AS function_name, "
    "d.subject_entity_id::text, se.canonical_name AS subject_name, "
    "d.decider_person_entity_id::text, pe.canonical_name AS decider_name, "
    "d.decider_role_entity_id::text, re.canonical_name AS decider_role_name, "
    "d.policy_source_id::text, ps.title AS policy_title, "
    f"{POLICY_STALE_SQL} AS policy_stale "
    "FROM cmap.decision_record d "
    "JOIN cmap.source s ON s.id = d.source_id "
    "LEFT JOIN cmap.function f ON f.id = d.function_id "
    "LEFT JOIN cmap.entity se ON se.id = d.subject_entity_id "
    "LEFT JOIN cmap.entity pe ON pe.id = d.decider_person_entity_id "
    "LEFT JOIN cmap.entity re ON re.id = d.decider_role_entity_id "
    "LEFT JOIN cmap.source ps ON ps.id = d.policy_source_id "
    "WHERE d.retracted_at IS NULL AND s.retracted_at IS NULL"
)


def _row(names: list[str], values: tuple) -> dict[str, Any]:
    item = dict(zip(names, values, strict=True))
    if item["decided_at"] is not None:
        item["decided_at"] = item["decided_at"].isoformat()
    return item


def stale_precedent_count(conn: Any, employee_id: str | None = None) -> int:
    """Active decisions whose policy source has since been superseded (Step 8.1)."""
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    return int(
        conn.execute(
            "SELECT count(*) FROM cmap.decision_record d "
            "JOIN cmap.source s ON s.id = d.source_id "
            f"WHERE d.lifecycle_state = 'active' AND d.retracted_at IS NULL AND {vis_sql} AND "
            + POLICY_STALE_SQL,
            vis_params,
        ).fetchone()[0]
    )


@router.get("/decisions")
def list_decisions(
    user: Annotated[User, Depends(current_user)],
    function_id: Annotated[UUID | None, Query()] = None,
    kind: Annotated[Kind | None, Query()] = None,
    lifecycle_state: Annotated[Lifecycle | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    """Decision records, newest first, with source and stale-policy flag."""
    vis_sql, vis_params = source_visible_sql("s", user.employee_id)
    sql = (
        "SELECT d.id::text, d.kind, d.title, d.summary, d.condition_text, d.rationale_text, "
        "d.outcome_text, d.lifecycle_state, d.superseded_by::text, d.decided_at, "
        "d.decided_at_precision, d.quote, d.confidence, d.authority_tier, "
        "d.snapshot_timing, d.context_snapshot, d.source_id::text, d.chunk_id::text, "
        "s.title AS source_title, d.function_id::text, f.name AS function_name, "
        "d.subject_entity_id::text, se.canonical_name AS subject_name, "
        "d.decider_person_entity_id::text, pe.canonical_name AS decider_name, "
        "d.decider_role_entity_id::text, re.canonical_name AS decider_role_name, "
        "d.policy_source_id::text, ps.title AS policy_title, "
        f"{POLICY_STALE_SQL} AS policy_stale "
        "FROM cmap.decision_record d "
        "JOIN cmap.source s ON s.id = d.source_id "
        "LEFT JOIN cmap.function f ON f.id = d.function_id "
        "LEFT JOIN cmap.entity se ON se.id = d.subject_entity_id "
        "LEFT JOIN cmap.entity pe ON pe.id = d.decider_person_entity_id "
        "LEFT JOIN cmap.entity re ON re.id = d.decider_role_entity_id "
        "LEFT JOIN cmap.source ps ON ps.id = d.policy_source_id "
        f"WHERE d.retracted_at IS NULL AND {vis_sql}"
    )
    params: list[Any] = list(vis_params)
    if function_id is not None:
        sql += " AND d.function_id = %s"
        params.append(str(function_id))
    if kind is not None:
        sql += " AND d.kind = %s"
        params.append(kind)
    if lifecycle_state is not None:
        sql += " AND d.lifecycle_state = %s"
        params.append(lifecycle_state)
    sql += " ORDER BY d.decided_at DESC NULLS LAST, d.created_at DESC LIMIT %s"
    params.append(limit)
    with get_pool().connection() as conn:
        cur = conn.execute(sql, params)
        names = [d.name for d in cur.description]
        rows = [_row(names, r) for r in cur.fetchall()]
        stale = stale_precedent_count(conn, user.employee_id)
    return {"decisions": rows, "stale_precedents": stale}


class LifecycleBody(BaseModel):
    lifecycle_state: Lifecycle
    superseded_by: UUID | None = None


@router.patch("/decisions/{decision_id}")
def set_decision_lifecycle(
    decision_id: UUID,
    body: LifecycleBody,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Admin: mark a record active, superseded (optionally by another) or reverted."""
    del user
    if body.superseded_by is not None and body.lifecycle_state != "superseded":
        raise HTTPException(
            status_code=400, detail="superseded_by needs lifecycle_state 'superseded'"
        )
    if body.superseded_by is not None and body.superseded_by == decision_id:
        raise HTTPException(status_code=400, detail="a record cannot supersede itself")
    with get_pool().connection() as conn:
        if body.superseded_by is not None:
            found = conn.execute(
                "SELECT 1 FROM cmap.decision_record WHERE id = %s",
                (str(body.superseded_by),),
            ).fetchone()
            if found is None:
                raise HTTPException(status_code=404, detail="superseded_by not found")
        row = conn.execute(
            "UPDATE cmap.decision_record SET lifecycle_state = %s, superseded_by = %s "
            "WHERE id = %s RETURNING id::text, lifecycle_state, superseded_by::text",
            (
                body.lifecycle_state,
                str(body.superseded_by) if body.superseded_by else None,
                str(decision_id),
            ),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="decision not found")
        conn.commit()
    return {"id": row[0], "lifecycle_state": row[1], "superseded_by": row[2]}
