"""An employee's own questions, and what the company keeps asking (#520 H2, H4)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, current_user, require_admin
from brain.conversations import clear_history, load_answerable, load_asked, mark_seen
from brain.db import get_pool

router = APIRouter()


@router.get("/conversations/answerable")
def get_answerable(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """The caller's own questions that Oracle could not answer then and can now."""
    with get_pool().connection() as conn:
        return {"questions": load_answerable(conn, user.employee_id)}


@router.post("/conversations/turns/{turn_id}/seen")
def post_seen(turn_id: UUID, user: Annotated[User, Depends(current_user)]) -> dict[str, bool]:
    with get_pool().connection() as conn:
        seen = mark_seen(conn, str(turn_id), user.employee_id)
        conn.commit()
    if not seen:
        raise HTTPException(status_code=404, detail="no such question of yours")
    return {"seen": True}


@router.delete("/conversations")
def delete_conversations(user: Annotated[User, Depends(current_user)]) -> dict[str, int]:
    """Clear the caller's own history."""
    with get_pool().connection() as conn:
        deleted = clear_history(conn, user.employee_id)
        conn.commit()
    return {"deleted": deleted}


@router.get("/conversations/asked")
def get_asked(_admin: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Admin only: questions asked more than once in the last 90 days."""
    with get_pool().connection() as conn:
        return {"asked": load_asked(conn)}
