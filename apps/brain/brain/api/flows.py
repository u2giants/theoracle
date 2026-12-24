"""Ordered process flows (#520 E5): how the company does its repeated work.

``GET /flows`` lists the processes, ``GET /flows/{id}`` returns one with its
steps in order, and ``GET /flows/company`` chains them from idea to customer.
All read ``load_main_flows``: single jobs are not processes and are only
counted. Any signed-in employee may read; a step shows only when at least one
of its sources is visible to that employee.
"""

from __future__ import annotations

import re
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, current_user
from brain.db import get_pool
from brain.flow_understanding import CURRENT_FLOW_SQL, load_main_flows
from brain.item_journey import STAGES

router = APIRouter()


def _summary(flow: dict[str, Any]) -> dict[str, Any]:
    steps = flow["steps"]
    return {
        **{k: flow[k] for k in ("id", "title", "trigger", "outcome", "function")},
        "step_count": len(steps),
        "steps_without_performer": sum(1 for s in steps if s["performer"] is None),
        "source_count": len({src["id"] for s in steps for src in s["sources"]}),
    }


def _python_pattern(pattern: str) -> re.Pattern[str]:
    """Stage patterns are written for Postgres; ``\\m`` and ``\\M`` are word edges."""
    return re.compile(re.sub(r"\\[mM]", r"\\b", pattern), re.IGNORECASE)


_STAGE_PATTERNS = {stage.key: _python_pattern(stage.pattern) for stage in STAGES}


def company_chain(flows: list[dict[str, Any]]) -> dict[str, Any]:
    """Stages in order, each with the processes that cover it.

    A process belongs to the stage its title names. A stage no process covers,
    and a hand-off nobody's steps describe, is said to be unknown.
    """
    stages: list[dict[str, Any]] = []
    for stage in STAGES:
        matched = [f for f in flows if _STAGE_PATTERNS[stage.key].search(f["title"])]
        matched.sort(key=lambda f: (-_summary(f)["source_count"], f["title"]))
        stages.append({"key": stage.key, "name": stage.name, "flows": matched})
    links: list[dict[str, Any]] = []
    for left, right in zip(stages, stages[1:], strict=False):
        receives = _STAGE_PATTERNS[right["key"]]
        # Known when a process of this stage says it ends in the next one's work,
        # or a process of the next stage says this one's work starts it.
        known = any(receives.search(f["outcome"]) for f in left["flows"]) or any(
            _STAGE_PATTERNS[left["key"]].search(f["trigger"]) for f in right["flows"]
        )
        links.append({"from": left["key"], "to": right["key"], "known": known})
    return {
        "stages": [{**s, "flows": [_summary(f) for f in s["flows"]]} for s in stages],
        "links": links,
    }


@router.get("/flows")
def list_flows(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        flows = load_main_flows(conn, user.employee_id)
        cases, unread = conn.execute(
            "SELECT count(*) FILTER (WHERE f.scope = 'case'), "
            "count(*) FILTER (WHERE f.scope IS NULL) "
            f"FROM cmap.process_flow f WHERE {CURRENT_FLOW_SQL}"
        ).fetchone()
    return {
        "flows": [_summary(f) for f in flows],
        "single_jobs": int(cases),
        "not_read_yet": int(unread),
    }


@router.get("/flows/company")
def get_company_chain(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        return company_chain(load_main_flows(conn, user.employee_id))


@router.get("/flows/{flow_id}")
def get_flow(flow_id: UUID, user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        flows = load_main_flows(conn, user.employee_id, str(flow_id))
    if not flows:
        raise HTTPException(status_code=404, detail="no such process")
    return {"flow": flows[0]}
