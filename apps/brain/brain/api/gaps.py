"""What the Oracle does not know yet (#520 F1, F6)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, current_user, require_admin
from brain.db import get_pool
from brain.flow_understanding import load_main_flows
from brain.gaps import load_coverage, load_gaps, process_scores

router = APIRouter()


@router.get("/coverage")
def get_coverage(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """Every function's and process's score with its reasons, and the open gaps by value.

    Only an admin sees what colleagues asked.
    """
    with get_pool().connection() as conn:
        gaps = load_gaps(conn, user.employee_id, asked=user.is_admin)
        return {
            "functions": load_coverage(conn),
            "processes": process_scores(load_main_flows(conn, user.employee_id), gaps),
            "gaps": gaps,
        }


@router.post("/gaps/{gap_id}/dismiss")
def dismiss_gap(
    gap_id: UUID, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    """Drop a gap that does not matter; it returns only if what is missing changes."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "UPDATE cmap.gap SET state = 'dismissed', dismissed_by = %s, closed_at = now() "
            "WHERE id = %s AND state = 'open' RETURNING id::text",
            (user.employee_id, gap_id),
        ).fetchone()
        conn.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="no such open gap")
    return {"id": row[0], "state": "dismissed"}
