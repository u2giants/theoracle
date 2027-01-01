"""Operational answer alias and access to historical feedback and traces."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from brain.api.deps import User, current_user, require_admin
from brain.db import enqueue_job, get_pool
from brain.feedback import record_feedback
from ops.api.routes import ask as ask_ops

logger = logging.getLogger(__name__)
router = APIRouter()


router.add_api_route("/answer", ask_ops, methods=["POST"], include_in_schema=False)


class FeedbackBody(BaseModel):
    """What is wrong with an answer, in the employee's own words."""

    kind: Literal["wrong", "out_of_date", "incomplete"]
    note: str = Field(max_length=4000)
    # The number of the citation it is about, when the employee pointed at one.
    citation: int | None = Field(default=None, ge=1)


@router.post("/answer/turns/{turn_id}/feedback")
def post_feedback(
    turn_id: uuid.UUID,
    body: FeedbackBody,
    user: Annotated[User, Depends(current_user)],
) -> dict[str, str]:
    """#520 G4: any employee may say their answer is wrong; an admin reviews it."""
    note = body.note.strip()
    if not note:
        raise HTTPException(status_code=400, detail="say what is right")
    with get_pool().connection() as conn:
        note_id = record_feedback(
            conn, str(turn_id), user.employee_id, body.kind, note, body.citation
        )
        conn.commit()
    if note_id is None:
        raise HTTPException(status_code=404, detail="no such answer of yours")
    enqueue_job("triage_correction_note", {"note_id": note_id})
    return {"note_id": note_id}


_TRACE_COLUMNS = (
    "id::text, created_at, surface, employee_id::text, mode_used, lens, "
    "functions_consulted, strategies_fired, candidates_retrieved, "
    "items_kept_in_budget, items_dropped_by_budget, context_tokens, "
    "supported_share, latency_ms, text_cleared_at"
)


def _trace_row(row: Any, full: bool) -> dict[str, Any]:
    candidates, kept, dropped = row[8] or [], row[9] or [], row[10] or []
    out: dict[str, Any] = {
        "id": row[0],
        "created_at": row[1].isoformat() if row[1] else None,
        "surface": row[2],
        "employee_id": row[3],
        "mode_used": row[4],
        "lens": row[5],
        "functions_consulted": row[6] or [],
        "strategies_fired": list(row[7] or []),
        "candidates_count": len(candidates),
        "kept_count": len(kept),
        "dropped_count": len(dropped),
        "context_tokens": row[11],
        "supported_share": row[12],
        "latency_ms": row[13],
        # Set once a document it names was withdrawn: ids stay, titles are gone.
        "text_cleared_at": row[14].isoformat() if row[14] else None,
    }
    if full:
        out.update(
            candidates_retrieved=candidates,
            items_kept_in_budget=kept,
            items_dropped_by_budget=dropped,
        )
    return out


@router.get("/answer/traces")
def list_traces(_admin: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Admin only: the last 100 answer retrieval traces (counts, no item lists)."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT {_TRACE_COLUMNS} FROM cmap.answer_trace "
            "ORDER BY created_at DESC, id LIMIT 100"
        ).fetchall()
    return {"traces": [_trace_row(row, full=False) for row in rows]}


@router.get("/answer/traces/{trace_id}")
def get_trace(
    trace_id: str, _admin: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    """Admin only: one trace with its retrieved, kept and dropped items."""
    try:
        parsed = str(uuid.UUID(trace_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="trace not found") from exc
    with get_pool().connection() as conn:
        row = conn.execute(
            f"SELECT {_TRACE_COLUMNS} FROM cmap.answer_trace WHERE id = %s",
            (parsed,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return _trace_row(row, full=True)
