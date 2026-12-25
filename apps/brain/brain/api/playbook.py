"""How a job works here (#520 I6)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, current_user
from brain.db import get_pool
from brain.playbook import build_playbook, list_jobs

router = APIRouter()


@router.get("/playbook")
def get_jobs(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """Roles and people with work in a repeated process, the busiest first."""
    with get_pool().connection() as conn:
        return {"jobs": list_jobs(conn, user.employee_id)}


@router.get("/playbook/{entity_id}")
def get_playbook(
    entity_id: UUID, user: Annotated[User, Depends(current_user)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        page = build_playbook(conn, str(entity_id), user.employee_id)
    if page is None:
        raise HTTPException(status_code=404, detail="no such role or person")
    return page
