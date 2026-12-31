"""Admin list of Teams meeting transcripts, their summaries and the open to-dos."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query

from brain.api.deps import User, require_admin
from brain.db import get_pool
from brain.meetings.commitments import list_commitments

router = APIRouter()

KEYS = (
    "id",
    "title",
    "call_kind",
    "meeting_at",
    "ended_at",
    "organizer_name",
    "participants",
    "summary",
    "summary_error",
    "state",
    "error",
)


@router.get("/meetings")
def list_meetings(
    user: Annotated[User, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
) -> list[dict[str, Any]]:
    """Newest first. Never returns transcript text, nor a summary of private talk."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT id::text, title, call_kind, meeting_at, ended_at, organizer_name, "
            "participants, CASE WHEN state = 'ingested' THEN summary END, summary_error, "
            "state, error "
            "FROM cmap.transcript_candidate ORDER BY meeting_at DESC NULLS LAST LIMIT %s",
            (limit,),
        ).fetchall()
    return [dict(zip(KEYS, r, strict=True)) for r in rows]


@router.get("/meetings/commitments")
def open_commitments(user: Annotated[User, Depends(require_admin)]) -> list[dict[str, Any]]:
    """To-dos people took on in a call that no later call reported finished."""
    with get_pool().connection() as conn:
        today = datetime.now(ZoneInfo("America/New_York")).date()
        return list_commitments(conn, today, user.employee_id)
