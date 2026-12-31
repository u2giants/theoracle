"""Decision precedent ledger API (#768 Step 4.2).

``GET /decisions`` lists decisions, approvals, exceptions and overrides (any
signed-in employee), and standing rules, filterable by ``function_id``, ``kind`` and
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

from brain.api.deps import User, admin_or_service, current_user, require_admin
from brain.db import get_pool
from brain.extract import standing_rules
from brain.visibility import source_visible_sql, visible_names

router = APIRouter()

Kind = Literal["decision", "approval", "exception", "override", "rule"]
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
    "d.subject_entity_id::text, coalesce(se.canonical_name, nullif(d.subject_text, '')) AS subject_name, "
    "d.decider_person_entity_id::text, coalesce(pe.canonical_name, nullif(d.decider_text, '')) AS decider_name, "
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
    policy_sql, policy_params = source_visible_sql("ps", user.employee_id)
    sql = (
        "SELECT d.id::text, d.kind, d.title, d.summary, d.condition_text, d.rationale_text, "
        "d.outcome_text, d.lifecycle_state, d.superseded_by::text, d.decided_at, "
        "d.decided_at_precision, d.quote, d.confidence, d.authority_tier, "
        "d.snapshot_timing, d.context_snapshot, d.source_id::text, d.chunk_id::text, "
        "s.title AS source_title, d.function_id::text, f.name AS function_name, "
        "d.subject_entity_id::text, coalesce(se.canonical_name, nullif(d.subject_text, '')) AS subject_name, "
        "d.decider_person_entity_id::text, coalesce(pe.canonical_name, nullif(d.decider_text, '')) AS decider_name, "
        "d.decider_role_entity_id::text, re.canonical_name AS decider_role_name, "
        "ps.id::text AS policy_source_id, ps.title AS policy_title, d.standing_rule_id::text, "
        f"{POLICY_STALE_SQL} AS policy_stale "
        "FROM cmap.decision_record d "
        "JOIN cmap.source s ON s.id = d.source_id "
        "LEFT JOIN cmap.function f ON f.id = d.function_id "
        "LEFT JOIN cmap.entity se ON se.id = d.subject_entity_id "
        "LEFT JOIN cmap.entity pe ON pe.id = d.decider_person_entity_id "
        "LEFT JOIN cmap.entity re ON re.id = d.decider_role_entity_id "
        # The policy has its own audience; a hidden one is not named here.
        f"LEFT JOIN cmap.source ps ON ps.id = d.policy_source_id AND {policy_sql} "
        f"WHERE d.retracted_at IS NULL AND {vis_sql}"
    )
    params: list[Any] = [*policy_params, *vis_params]
    if function_id is not None:
        sql += " AND d.function_id = %s"
        params.append(str(function_id))
    if kind is not None:
        sql += " AND d.kind = %s"
        params.append(kind)
    if lifecycle_state is not None:
        sql += " AND d.lifecycle_state = %s"
        params.append(lifecycle_state)
    else:
        sql += f" AND NOT {standing_rules.REPLACED_SQL}"  # their rule stands for them
    sql += " ORDER BY d.decided_at DESC NULLS LAST, d.created_at DESC LIMIT %s"
    params.append(limit)
    with get_pool().connection() as conn:
        cur = conn.execute(sql, params)
        names = [d.name for d in cur.description]
        rows = [_row(names, r) for r in cur.fetchall()]
        # The role comes from the staff list or another document, not this one.
        roles = visible_names(conn, {r["decider_role_entity_id"] for r in rows}, user.employee_id)
        for r in rows:
            if r["decider_role_entity_id"] not in roles:
                r["decider_role_entity_id"] = r["decider_role_name"] = None
        rules = [r["standing_rule_id"] for r in rows if r["kind"] == "rule"]
        repeats = standing_rules.repeats(conn, rules, user.employee_id) if rules else {}
        for r in rows:
            r["repeats"] = repeats.get(r["standing_rule_id"]) if r["kind"] == "rule" else None
        stale = stale_precedent_count(conn, user.employee_id)
    return {"decisions": rows, "stale_precedents": stale}


@router.get("/decisions/rule-proposals")
def rule_proposals(_: Annotated[User | None, Depends(admin_or_service)]) -> dict[str, Any]:
    """Repeated wordings an AI chat should decide on; ids and counts, no text."""
    with get_pool().connection() as conn:
        return {"proposals": standing_rules.propose(conn)}


ROLLUP_KINDS = ("exception", "override")

# Local decision time. Date-only decisions are stored at midnight UTC
# (extract/decisions.py), so they keep their written date.
DECISION_DAY_SQL = (
    "(d.decided_at AT TIME ZONE CASE WHEN d.decided_at_precision = 'date_only' "
    "THEN 'UTC' ELSE 'America/New_York' END)"
)
_NOT_FUTURE_SQL = f"{DECISION_DAY_SQL} <= (now() AT TIME ZONE 'America/New_York')"

_QUOTE_IN_THREAD = (
    "md5(lower(regexp_replace(btrim(d.quote), '\\s+', ' ', 'g'))), "
    "coalesce(s.external_ref, s.id::text)"
)
# A copy whose subject was not recognised belongs with the copy whose was.
_STATEMENT_KEY = (
    f"{_QUOTE_IN_THREAD}, coalesce(d.subject_entity_id::text, "
    f"min(d.subject_entity_id::text) OVER (PARTITION BY {_QUOTE_IN_THREAD}))"
)


def distinct_decisions_sql(vis_sql: str) -> str:
    """Subquery ``d``: each statement once, not once per quoted copy (#768).

    A reply quotes the mail above it, so one decision is stored again in every
    later message. The earliest copy this reader may see stands for all of
    them. The same words in another thread, or about another known subject,
    stay a separate decision. Callers filter by date outside
    this, so a late copy never moves an old decision into a new period.
    A standing rule and the copies it replaced are no decisions.
    """
    return (
        f"(SELECT DISTINCT ON ({_STATEMENT_KEY}) "
        "d.id, d.source_id, d.function_id, d.kind, d.decided_at, d.decided_at_precision "
        "FROM cmap.decision_record d JOIN cmap.source s ON s.id = d.source_id "
        f"WHERE d.retracted_at IS NULL AND s.retracted_at IS NULL AND {vis_sql} "
        "AND d.lifecycle_state <> 'reverted' AND d.standing_rule_id IS NULL "
        f"ORDER BY {_STATEMENT_KEY}, d.decided_at NULLS LAST, d.created_at, d.id) d"
    )


def exception_rollup(
    conn: Any, employee_id: str | None, months: int = 12
) -> dict[str, Any]:
    """Exceptions and overrides by function and month (EST), C1 plan.

    The reader's visibility filter is applied in WHERE, before any count, so a
    hidden record never enters a total, and quoted copies of one statement
    count once. Each cell carries its population (all
    visible records for that function and month) as the denominator. Records
    with no decision date are counted apart as missing, never placed in a month.
    Counts are of records, not orders: records carry no order link.
    Date-only decisions keep their written date; future ones are left out.
    Repetition never implies a policy.
    """
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    base = (
        f"FROM {distinct_decisions_sql(vis_sql)} "
        "LEFT JOIN cmap.function f ON f.id = d.function_id WHERE true "
    )
    rows = conn.execute(
        "SELECT d.function_id::text, f.name, "
        f"to_char({DECISION_DAY_SQL}, 'YYYY-MM'), "
        "count(*) FILTER (WHERE d.kind = ANY(%s)), count(*) "
        + base
        + f"AND d.decided_at >= now() - make_interval(months => %s) AND {_NOT_FUTURE_SQL} "
        "GROUP BY 1, 2, 3 ORDER BY 3 DESC, 2 NULLS LAST",
        (list(ROLLUP_KINDS), *vis_params, months),
    ).fetchall()
    undated = conn.execute(
        "SELECT count(*) FILTER (WHERE d.kind = ANY(%s)) "
        + base
        + "AND d.decided_at IS NULL",
        (list(ROLLUP_KINDS), *vis_params),
    ).fetchone()[0]
    return {
        "months": months,
        "cells": [
            {
                "function_id": fid,
                "function": name or "unassigned",
                "month": month,
                "exceptions": int(exc),
                "population": int(pop),
            }
            for fid, name, month, exc, pop in rows
        ],
        "undated_exceptions": int(undated or 0),
    }


@router.get("/decisions/exception-rollup")
def get_exception_rollup(
    user: Annotated[User, Depends(current_user)],
    months: Annotated[int, Query(ge=1, le=36)] = 12,
) -> dict[str, Any]:
    """Exception and override counts by function and month for this reader."""
    with get_pool().connection() as conn:
        return exception_rollup(conn, user.employee_id, months)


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
            "UPDATE cmap.decision_record d SET lifecycle_state = %s, superseded_by = %s "
            f"WHERE id = %s AND NOT {standing_rules.REPLACED_SQL} "
            "RETURNING id::text, lifecycle_state, superseded_by::text",
            (
                body.lifecycle_state,
                str(body.superseded_by) if body.superseded_by else None,
                str(decision_id),
            ),
        ).fetchone()
        if row is None:
            if conn.execute(
                "SELECT 1 FROM cmap.decision_record WHERE id = %s", (str(decision_id),)
            ).fetchone():
                raise HTTPException(
                    status_code=409,
                    detail="Restore this standing rule copy before changing its lifecycle.",
                )
            raise HTTPException(status_code=404, detail="decision not found")
        conn.commit()
    return {"id": row[0], "lifecycle_state": row[1], "superseded_by": row[2]}
