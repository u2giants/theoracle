"""Eval question drafts from applied correction notes (#768 Step 5.5).

``draft_from_corrections(conn, settings)`` turns each ``cmap.correction_note``
with ``status='applied'`` that has no draft yet into ONE unapproved
``cmap.eval_question``: ``draft_origin='correction_note'``,
``draft_source_id`` = the note, ``function_id`` from the note and
``expected_source_titles`` pointing at the authoritative source the note was
applied as. The correction text is DATA inside ``<<<...>>>``
(``prompts/eval_draft.md``).

Drafts are never approved here; approval belongs to the department's
designated approver. Approved questions are never removed or edited here.

Job ``eval_draft`` runs on demand and weekly on the non-frontier
``intake_gate`` seat, capped by ``BRAIN_INTAKE_MAX_USD`` and 30 minutes.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from brain.config import Settings, get_settings, intake_spend_cap
from brain.constitution import sanitize
from brain.db import get_pool
from brain.llm import message_content, parse_json_reply
from brain.seats import frontier_model, stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "eval_draft.md"
DRAFT_INTERVAL_SECONDS = 7 * 24 * 3600
MAX_RUN_SECONDS = 30 * 60
EST_USD_PER_DRAFT = 0.005
MAX_NOTE_CHARS = 2000
MAX_TOKENS = 600
MIN_POINTS = 3
MAX_POINTS = 6
DRAFT_AUTHOR = "correction_note"


class DraftError(RuntimeError):
    """Raised when the draft stage cannot run."""


def draft_model(settings: Settings) -> str | None:
    """The ``intake_gate`` seat, refused when it falls back to the frontier model."""
    model = (stage_model(settings, "intake_gate") or "").strip()
    frontier = (frontier_model(settings) or "").strip()
    if not model or model == frontier:
        return None
    return model


def build_prompt(note: dict[str, Any]) -> str:
    return (
        PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{department}}", sanitize(note.get("department") or "", 120))
        .replace("{{what_is_wrong}}", sanitize(note["what_is_wrong"], MAX_NOTE_CHARS))
        .replace(
            "{{correction_text}}", sanitize(note["correction_text"], MAX_NOTE_CHARS)
        )
    )


def parse_draft(content: str) -> dict[str, Any]:
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise DraftError("draft reply is not JSON") from exc
    if not isinstance(payload, dict):
        raise DraftError("draft reply is not an object")
    return payload


def _ask(prompt: str, model: str, settings: Settings) -> dict[str, Any]:
    body = stage_chat(
        "intake_gate",
        [{"role": "user", "content": prompt}],
        settings,
        model=model,
        temperature=0,
        max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=120.0,
        error_cls=DraftError,
        never_model=frontier_model(settings),
        label="eval draft",
        parse=parse_draft,
    )
    return parse_draft(message_content(body))


def pending_notes(conn: Any) -> list[dict[str, Any]]:
    """Applied correction notes that have no eval draft yet, oldest first."""
    rows = conn.execute(
        "SELECT n.id::text, n.function_id::text, n.what_is_wrong, "
        "n.correction_text, s.title, f.name "
        "FROM cmap.correction_note n "
        "LEFT JOIN cmap.source s ON s.id = n.source_id "
        "LEFT JOIN cmap.function f ON f.id = n.function_id "
        "WHERE n.status = 'applied' AND NOT EXISTS ("
        "  SELECT 1 FROM cmap.eval_question q WHERE q.draft_source_id = n.id) "
        "ORDER BY n.reviewed_at NULLS LAST, n.created_at"
    ).fetchall()
    return [
        {
            "id": r[0],
            "function_id": r[1],
            "what_is_wrong": r[2] or "",
            "correction_text": r[3] or "",
            "source_title": r[4],
            "department": r[5],
        }
        for r in rows
    ]


def clean_draft(raw: dict[str, Any]) -> tuple[str, list[str]] | None:
    """Validated (question, points) or None when the reply holds no test."""
    question = sanitize(str(raw.get("question") or ""), 300).strip()
    points = [
        sanitize(str(p), 300).strip()
        for p in raw.get("expected_points") or []
        if isinstance(p, str) and p.strip()
    ][:MAX_POINTS]
    if not question or len(points) < MIN_POINTS:
        return None
    return question, points


def store_draft(
    conn: Any, note: dict[str, Any], question: str, points: list[str]
) -> bool:
    """Insert one unapproved draft for ``note``; False when one already exists."""
    titles = [note["source_title"]] if note.get("source_title") else []
    row = conn.execute(
        "INSERT INTO cmap.eval_question (question, expected_points, "
        "expected_source_titles, author, function_id, draft_origin, "
        "draft_source_id) "
        "VALUES (%s, %s, %s, %s, %s, 'correction_note', %s) "
        "ON CONFLICT DO NOTHING RETURNING id",
        (question, points, titles, DRAFT_AUTHOR, note["function_id"], note["id"]),
    ).fetchone()
    return row is not None


def draft_from_corrections(conn: Any, settings: Settings) -> dict[str, Any]:
    """Write one unapproved draft per applied correction note without one."""
    model = draft_model(settings)
    if model is None:
        raise DraftError("no non-frontier model on the intake_gate seat")
    cap = intake_spend_cap(settings)
    started = time.monotonic()
    stats: dict[str, Any] = {
        "model": model,
        "drafted": 0,
        "skipped": 0,
        "failed": 0,
        "stopped": None,
        "estimated_usd": 0.0,
    }
    for note in pending_notes(conn):
        if time.monotonic() - started > MAX_RUN_SECONDS:
            stats["stopped"] = "time cap"
            break
        if stats["estimated_usd"] + EST_USD_PER_DRAFT > cap:
            stats["stopped"] = "spend cap"
            break
        stats["estimated_usd"] = round(stats["estimated_usd"] + EST_USD_PER_DRAFT, 4)
        try:
            raw = _ask(build_prompt(note), model, settings)
        except DraftError as exc:
            logger.warning("eval draft failed for one note: %s", exc)
            stats["failed"] += 1
            continue
        draft = clean_draft(raw)
        if draft is None:
            stats["skipped"] += 1
            continue
        if store_draft(conn, note, *draft):
            stats["drafted"] += 1
        else:
            stats["skipped"] += 1
        conn.commit()
    return stats


def handle_eval_draft(job: dict[str, Any]) -> None:
    del job
    cfg = get_settings()
    with get_pool(cfg).connection() as conn:
        logger.info("eval_draft: %s", draft_from_corrections(conn, cfg))


def draft_queue_problem(settings: Settings) -> str | None:
    if not (settings.brain_intake_max_usd or 0) > 0:
        return "BRAIN_INTAKE_MAX_USD must be positive to queue drafts"
    if draft_model(settings) is None:
        return "drafts require a non-frontier model on the intake_gate seat"
    return None


def maybe_queue_eval_draft(settings: Settings | None = None) -> bool:
    """Queue one ``eval_draft`` a week (none while one waits or runs)."""
    cfg = settings if settings is not None else get_settings()
    if draft_queue_problem(cfg):
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'eval_draft', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'eval_draft' "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (DRAFT_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None
