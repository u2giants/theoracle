"""Conversation memory, the question log and unanswered questions (#520 H2, H4).

The server keeps each conversation, so a follow-up is understood whatever the
browser remembers, and every question is on record with whether it was answered.

A question the Oracle could not answer becomes a gap of its own kind. Nobody is
sent it. The daily pass asks a few of them again, each as the person who asked
and in their conversation; once theirs can be answered, that person is told so
on the Ask page and asks it afresh. The new answer itself is not stored.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain.answer import lexical
from brain.answer.answer import HISTORY_TURNS, answer_question
from brain.config import get_settings
from brain.db import get_pool, question_connections
from brain.feedback import cited_facts
from brain.llm import message_content, parse_json_reply
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

UNANSWERED = "unanswered_question"
# Each costs one full answer, so a day's pass is small and goes round in turn.
RECHECKS_PER_DAY = 5
RECHECK_SECONDS = 180.0
QUESTION_WEIGHT = 40
NOTED = (
    "Oracle has kept your question and will show here when it can answer it. "
    "You do not need to ask it again."
)
# An answer cut short by time or budget says nothing about what is known.
_CUT_SHORT = ("skipped_", "answer_budget")
# The same words the web Ask page shows.
CUT_SHORT_WARNING = (
    "Some evidence could not be checked in time, so this answer rests on less "
    "evidence than usual. Ask again later for a fuller answer."
)
LOG_DAYS = 90
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "full_question.md"
# A person is waiting, and the words as typed still get an answer.
REWRITE_SECONDS = 8.0
LOG_TURNS = 1000
SAME_QUESTION = 0.6

# Every source an answer rests on is still there and not retracted.
_SOURCES_LIVE = (
    "(SELECT count(*) FROM cmap.source s WHERE s.id = ANY(t.source_ids) "
    "AND s.retracted_at IS NULL) = cardinality(t.source_ids)"
)
_WAITING = "t.answerable_at IS NULL AND t.seen_at IS NULL"


def _uuid(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def cut_short(result: dict[str, Any]) -> bool:
    """True when some searches were skipped for time or budget."""
    fired = result.get("strategies_fired") or []
    return any(s.startswith(_CUT_SHORT) or s.endswith("_timeout") for s in fired)


def is_unknown(result: dict[str, Any]) -> bool:
    """True when the Oracle does not know, not when it merely ran out of time."""
    return not result.get("answered", True) and not cut_short(result)


def open_conversation(conversation_id: str | None, employee_id: str) -> str:
    """The employee's own conversation; anything else starts a new one."""
    with question_connections(), get_pool().connection() as conn:
        row = conn.execute(
            "SELECT id::text FROM cmap.conversation WHERE id = %s AND employee_id = %s",
            (_uuid(conversation_id), employee_id),
        ).fetchone() or conn.execute(
            "INSERT INTO cmap.conversation (employee_id) VALUES (%s) RETURNING id::text",
            (employee_id,),
        ).fetchone()
        conn.commit()
    return row[0]


def history_of(
    conn: Any, conversation_id: str, employee_id: str, before_turn: str | None = None
) -> list[dict[str, str]]:
    """The latest turns, oldest first, without answers this employee may no longer read."""
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        "SELECT t.question, CASE WHEN (SELECT count(*) FROM cmap.source s "
        f"  WHERE s.id = ANY(t.source_ids) AND {vis_sql}) = cardinality(t.source_ids) "
        "  THEN t.answer_md ELSE '' END "
        "FROM cmap.conversation_turn t WHERE t.conversation_id = %s "
        "AND (%s::uuid IS NULL OR t.created_at < "
        "  (SELECT created_at FROM cmap.conversation_turn WHERE id = %s::uuid)) "
        "ORDER BY t.created_at DESC, t.id LIMIT %s",
        (*vis_params, conversation_id, before_turn, before_turn, HISTORY_TURNS // 2),
    ).fetchall()
    turns: list[dict[str, str]] = []
    for question, answer_md in reversed(rows):
        turns.append({"role": "user", "content": question})
        if answer_md:
            turns.append({"role": "assistant", "content": answer_md})
    return turns


def _parse_full(content: str) -> str:
    reply = parse_json_reply(content)
    text = reply.get("question") if isinstance(reply, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("no question in the reply")
    return text.strip()


def full_question(question: str, history: list[dict[str, str]]) -> str:
    """A follow-up in words that stand alone, so the search knows what "those" are.

    Sources are found with the question alone; the conversation only reaches the
    model that writes the answer. Any failure returns the words as typed.
    """
    if not history:
        return question
    said = "\n".join(f"{turn['role']}: {turn['content'][:1500]}" for turn in history)
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    # Substitute only in the template, never inside either inserted value.
    values = {"history": said, "question": question}
    prompt = re.sub(r"\{\{(history|question)\}\}", lambda m: values[m[1]], prompt)
    try:
        body = stage_chat(
            "flat",
            [{"role": "user", "content": prompt}],
            get_settings(),
            max_tokens=1000,
            reasoning={"effort": "low"},
            response_format={"type": "json_object"},
            timeout=REWRITE_SECONDS,
            error_cls=ValueError,
            label="full question",
        )
        return _parse_full(message_content(body))
    except Exception as exc:  # noqa: BLE001 - never costs the person their answer
        logger.warning("follow-up searched as typed: %s", type(exc).__name__)
        return question


def _note_gap(conn: Any, question: str, function_id: str | None, asked: str | None) -> str:
    """The gap for this question; a dismissed one stays dismissed."""
    # Distinguish unrelated follow-ups like "Why?" without showing admins
    # details from earlier answers that only the asker may read.
    same = " ".join((asked or question).casefold().split()).rstrip("?？!. ")
    digest = hashlib.sha256(same.encode()).hexdigest()
    row = conn.execute(
        "INSERT INTO cmap.gap AS old (key, kind, question, why, function_id, value_score, "
        "signature) VALUES (%s, %s, %s, 'Asked, and Oracle could not answer.', "
        "(SELECT id FROM cmap.function WHERE id = %s::uuid), %s, 'none') "
        "ON CONFLICT (key) DO UPDATE SET "
        "state = CASE WHEN old.state = 'dismissed' THEN 'dismissed' ELSE 'open' END, "
        "closed_at = CASE WHEN old.state = 'dismissed' THEN old.closed_at END, "
        "value_score = old.value_score + 10 RETURNING id::text",
        (f"{UNANSWERED}:{digest}", UNANSWERED, question, function_id, QUESTION_WEIGHT),
    ).fetchone()
    return row[0]


def record_turn(
    conversation_id: str, question: str, result: dict[str, Any], asked: str | None = None
) -> dict[str, str]:
    """Log one question with its answer; an unanswered one becomes a gap.

    The full follow-up (``asked``) is used only for grouping gaps.
    """
    citations = [
        {**c, "chunk_id": _uuid(c.get("chunk_id"))} for c in result.get("citations") or []
    ]
    calculations = result.get("calculations") or []
    used = [*citations, *(s for c in calculations for s in c.get("input_sources") or [])]
    sources = sorted({i for item in used if (i := _uuid(item.get("source_id")))})
    # Without the full list of sources nothing could later withdraw the answer.
    whole = not any(c.get("input_sources_truncated") for c in calculations)
    found = (_uuid(f.get("id")) for f in result.get("functions_consulted") or [])
    functions = [f for f in found if f]
    with question_connections(), get_pool().connection() as conn:
        gap_id = None
        if is_unknown(result):
            only = functions[0] if len(functions) == 1 else None
            gap_id = _note_gap(conn, question, only, asked)
        row = conn.execute(
            "INSERT INTO cmap.conversation_turn (conversation_id, question, answer_md, answered, "
            "source_ids, cited_facts, function_ids, supported_share, trace_id, gap_id) VALUES "
            "(%s, %s, %s, %s, %s::uuid[], %s, %s::uuid[], %s, %s, %s) RETURNING id::text",
            (conversation_id, question, result["answer_md"] if whole else "",
             bool(result.get("answered", True)),
             sources, Json(cited_facts(conn, citations)), functions, result.get("supported_share"),
             _uuid(result.get("trace_id")), gap_id),
        ).fetchone()
        conn.commit()
    return {"turn_id": row[0], **({"noted": NOTED} if gap_id else {})}


def refresh_unanswered() -> dict[str, int]:
    """Clear withdrawn answers and recheck waiting questions while GraphRAG is active."""
    with get_pool().connection() as conn:
        # An answer resting on a source that is gone is not kept either.
        conn.execute(
            "UPDATE cmap.conversation_turn t SET answer_md = '' "
            f"WHERE t.answer_md <> '' AND NOT {_SOURCES_LIVE}"
        )
        conn.commit()
        if get_settings().brain_legacy_graphrag_frozen:
            return {"asked_again": 0, "answered": 0}
        due = conn.execute(
            "SELECT * FROM (SELECT DISTINCT ON (g.id, c.id) g.id::text, "
            "  COALESCE(t.rechecked_at, t.created_at) AS waiting_since, t.id::text, "
            "  t.question, c.id::text, c.employee_id::text FROM cmap.gap g "
            f"  JOIN cmap.conversation_turn t ON t.gap_id = g.id AND {_WAITING} "
            "  JOIN cmap.conversation c ON c.id = t.conversation_id "
            "  WHERE g.kind = %s AND g.state = 'open' "
            "  ORDER BY g.id, c.id, t.created_at DESC) q "
            "WHERE waiting_since < now() - interval '20 hours' ORDER BY waiting_since "
            # A retry of a failed pass gets only what is left of the day's few.
            "LIMIT GREATEST(0, %s - (SELECT count(DISTINCT (gap_id, conversation_id)) "
            "FROM cmap.conversation_turn WHERE rechecked_at > now() - interval '20 hours'))",
            (UNANSWERED, RECHECKS_PER_DAY),
        ).fetchall()
        asked = [(*row, history_of(conn, row[4], row[5], row[2])) for row in due]
        conn.commit()
    filled = 0
    done = 0
    deadline = time.monotonic() + RECHECK_SECONDS
    for gap_id, _, _, question, conversation_id, employee_id, history in asked:
        if time.monotonic() >= deadline:
            break  # the longest-waiting go first again tomorrow
        done += 1
        with get_pool().connection() as conn:
            # Marked before asking, so a question that fails also waits its turn.
            conn.execute(
                "UPDATE cmap.conversation_turn SET rechecked_at = now() "
                "WHERE gap_id = %s AND conversation_id = %s AND answerable_at IS NULL",
                (gap_id, conversation_id),
            )
            conn.commit()
        # Not "web": nobody is waiting, so other jobs and live questions go on.
        result = answer_question(
            full_question(question, history), "auto", history,
            surface="recheck", employee_id=employee_id,
        )
        known = bool(result.get("answered", True))
        filled += known
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.conversation_turn SET "
                "answerable_at = CASE WHEN %s THEN now() END "
                "WHERE gap_id = %s AND conversation_id = %s AND answerable_at IS NULL",
                (known, gap_id, conversation_id),
            )
            conn.commit()
    with get_pool().connection() as conn:
        # Closed only once nobody who asked is still waiting.
        conn.execute(
            "UPDATE cmap.gap g SET state = 'filled', closed_at = now() "
            "WHERE g.kind = %s AND g.state = 'open' AND NOT EXISTS "
            f"(SELECT 1 FROM cmap.conversation_turn t WHERE t.gap_id = g.id AND {_WAITING})",
            (UNANSWERED,),
        )
        conn.commit()
    return {"asked_again": done, "answered": filled}


def load_answerable(conn: Any, employee_id: str) -> list[dict[str, str]]:
    """This person's own questions that can be answered by now, not yet shown."""
    return [
        {"turn_id": r[0], "question": r[1], "conversation_id": r[2]}
        for r in conn.execute(
            "SELECT * FROM (SELECT DISTINCT ON (t.gap_id, c.id) t.id::text, t.question, "
            "  c.id::text, t.answerable_at, t.seen_at FROM cmap.conversation_turn t "
            "  JOIN cmap.conversation c ON c.id = t.conversation_id AND c.employee_id = %s "
            "  WHERE t.gap_id IS NOT NULL ORDER BY t.gap_id, c.id, t.created_at DESC) q "
            "WHERE answerable_at IS NOT NULL AND seen_at IS NULL "
            "ORDER BY answerable_at DESC LIMIT 10",
            (employee_id,),
        ).fetchall()
    ]


def mark_seen(conn: Any, turn_id: str, employee_id: str) -> bool:
    """The asker saw it: that question is settled in that conversation."""
    return conn.execute(
        "UPDATE cmap.conversation_turn t SET seen_at = now() FROM cmap.conversation c "
        "WHERE c.id = t.conversation_id AND c.employee_id = %s AND (t.gap_id, c.id) = "
        "(SELECT gap_id, conversation_id FROM cmap.conversation_turn WHERE id = %s)",
        (employee_id, turn_id),
    ).rowcount > 0


def clear_history(conn: Any, employee_id: str) -> int:
    """Delete one person's conversations, and gaps that only they had raised."""
    deleted = conn.execute(
        "DELETE FROM cmap.conversation WHERE employee_id = %s", (employee_id,)
    ).rowcount
    conn.execute(
        "DELETE FROM cmap.gap g WHERE g.kind = %s AND NOT EXISTS "
        "(SELECT 1 FROM cmap.conversation_turn t WHERE t.gap_id = g.id)",
        (UNANSWERED,),
    )
    return deleted


def load_asked(conn: Any, limit: int = 20) -> list[dict[str, Any]]:
    """What the company keeps asking: the same question in other words is one."""
    groups: list[dict[str, Any]] = []
    for question, answered, employee_id in conn.execute(
        "SELECT t.question, t.answered, c.employee_id::text FROM cmap.conversation_turn t "
        "JOIN cmap.conversation c ON c.id = t.conversation_id "
        "WHERE t.created_at > now() - make_interval(days => %s) "
        "ORDER BY t.created_at DESC, t.id LIMIT %s",
        (LOG_DAYS, LOG_TURNS),
    ).fetchall():
        words = set(lexical.question_terms(question)) or {question.casefold().strip()}
        for group in groups:
            if len(words & group["words"]) / len(words | group["words"]) >= SAME_QUESTION:
                break
        else:
            group = {"question": question, "words": words, "times": 0, "answered": 0,
                     "people": set()}
            groups.append(group)
        group["times"] += 1
        group["answered"] += bool(answered)
        group["people"].add(employee_id)
    groups.sort(key=lambda g: -g["times"])
    return [
        {"question": g["question"], "times": g["times"], "answered": g["answered"],
         "people": len(g["people"])}
        for g in groups[:limit]
        if g["times"] > 1
    ]
