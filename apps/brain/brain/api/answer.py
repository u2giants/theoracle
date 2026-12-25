"""Question answering endpoint (plan step 9).

``POST /answer`` answers one question in ``auto``, ``local`` or ``global``
mode. Any logged-in employee may ask; there is no approval gate. The server
keeps the conversation (#520 H4): a caller sends back ``conversation_id``, and
``history`` on the request is used only to start a new one.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from brain.answer.answer import HISTORY_TURNS, AnswerError, answer_question
from brain.answer.lenses import lens_keys
from brain.api.deps import User, current_user, require_admin
from brain.conversations import (
    full_question,
    history_of,
    open_conversation,
    record_turn,
)
from brain.db import enqueue_job, get_pool, question_connections
from brain.feedback import record_feedback
from brain.intake.mail_copies import safe_mail_freshness
from brain.mail_privacy import again_if_rights_moved
from brain.questions import answering

logger = logging.getLogger(__name__)
router = APIRouter()


class HistoryTurn(BaseModel):
    """One conversation turn sent with the question."""

    role: str
    content: str


class AnswerBody(BaseModel):
    """A question with its mode and the last conversation turns."""

    question: str
    mode: str = "auto"
    history: list[HistoryTurn] = []
    lens: str | None = None
    conversation_id: str | None = None


@router.post("/answer")
def post_answer(
    body: AnswerBody,
    user: Annotated[User, Depends(current_user)],
    x_viewing_as: Annotated[str, Header()] = "",
) -> dict[str, Any]:
    """Answer one question with citations back to sources.

    An admin viewing as an employee is not that employee asking, so nothing is
    added to the employee's conversations or unanswered questions.
    """
    question = (body.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    if body.mode not in {"auto", "local", "global"}:
        raise HTTPException(
            status_code=400, detail="mode must be auto, local or global"
        )
    if body.lens is not None and body.lens not in lens_keys():
        raise HTTPException(
            status_code=400, detail="lens must be one of " + ", ".join(lens_keys())
        )
    history = [{"role": turn.role, "content": turn.content} for turn in body.history][
        -HISTORY_TURNS:
    ]
    conversation_id = None
    if not x_viewing_as:
        conversation_id = open_conversation(body.conversation_id, user.employee_id)

    def ask() -> tuple[str, dict[str, Any]]:
        turns = history
        if conversation_id is not None:
            with question_connections(), get_pool().connection() as conn:
                turns = history_of(conn, conversation_id, user.employee_id) or history
        asked = full_question(question, turns)
        try:
            result = answer_question(
                asked,
                body.mode,
                turns,
                lens=body.lens,
                surface="web",
                employee_id=user.employee_id,
            )
        except AnswerError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 — never a bare 500 to the user
            logger.exception("answer failed with an unexpected error")
            raise HTTPException(
                status_code=502,
                detail="The answer could not be completed right now; please try again.",
            ) from exc
        # C2/B1: every answer states how current the mail is (#768).
        result["records_freshness"] = safe_mail_freshness()
        return asked, result

    with answering():
        asked, result = again_if_rights_moved(ask)
    if conversation_id is None:
        return result
    result["conversation_id"] = conversation_id
    try:
        result.update(record_turn(conversation_id, question, result, asked))
    except Exception:  # noqa: BLE001 — a lost log line never costs the answer
        logger.exception("question log failed")
    return result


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
