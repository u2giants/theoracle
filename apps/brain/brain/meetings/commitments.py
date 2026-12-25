"""What people agreed to do on a Teams call, and whether a later call closed it (#520 I7).

Calls are read oldest first, once each, from the passages Oracle kept after the
private-talk filter (``private.py``). One model call per meeting returns the new
to-dos and the earlier ones this call says are finished. Each needs a quote that
is in the call, or it is dropped. Decisions made on a call are already collected
by ``extract/decisions.py``, as for every other source.

The list says who has not finished something, so only admins see it.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from brain.config import Settings
from brain.db import get_pool
from brain.extract.decisions import _entity_by_name
from brain.extract.relations import find_quote
from brain.llm import message_content, parse_json_reply
from brain.meetings.private import ORIGIN
from brain.seats import stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "meeting_commitments.md"
SEAT = "flat"
MAX_CALLS_PER_RUN = 10
# Older promises than this are still listed, but a new call is not asked about them.
MAX_OPEN_SHOWN = 80
# A promise without a day is "quiet" when no call closed it in this many days.
QUIET_DAYS = 14


class CommitmentError(RuntimeError):
    """The model's reply could not be used."""


def _parse(reply: str) -> dict[str, list[dict[str, Any]]]:
    try:
        body = parse_json_reply(reply)
        out = {key: list(body[key]) for key in ("todos", "closed")}
    except (ValueError, KeyError, TypeError) as exc:
        raise CommitmentError("the to-do reading gave no usable reply") from exc
    if not all(isinstance(item, dict) for items in out.values() for item in items):
        raise CommitmentError("the to-do reading gave an item that is not an object")
    return out


def _due(value: Any, said_on: date) -> date | None:
    """The promised day, or None when it is missing or cannot be right."""
    try:
        due = date.fromisoformat(str(value))
    except ValueError:
        return None
    return due if said_on <= due <= said_on + timedelta(days=366) else None


def build_prompt(
    passages: list[tuple[str, str]], said_on: date, open_items: list[tuple[str, str, date, str]]
) -> str:
    listed = "\n".join(
        f"{n}. ({when.isoformat()}) {owner or 'nobody named'}: {what}"
        for n, (_id, owner, when, what) in enumerate(open_items, 1)
    )
    # The transcript goes in last: its words must never be taken for a slot.
    return (
        PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{date}}", said_on.isoformat())
        .replace("{{weekday}}", said_on.strftime("%A"))
        .replace("{{open}}", listed or "none")
        .replace("{{transcript}}", "\n".join(text for _id, text in passages))
    )


def _ask(prompt: str, cfg: Settings) -> dict[str, list[dict[str, Any]]]:
    body = stage_chat(
        SEAT,
        [{"role": "user", "content": prompt}],
        cfg,
        max_tokens=8000,
        reasoning={"effort": "low"},
        response_format={"type": "json_object"},
        timeout=240.0,
        error_cls=CommitmentError,
        label="meeting to-dos",
        parse=_parse,
    )
    return _parse(message_content(body))


def _open_before(conn: Any, said_on: date) -> list[tuple[str, str, date, str]]:
    rows = conn.execute(
        "SELECT k.id::text, k.owner_name, k.said_on, k.what FROM cmap.commitment k "
        "JOIN cmap.source s ON s.id = k.source_id AND s.retracted_at IS NULL "
        "WHERE k.closed_source_id IS NULL AND k.said_on <= %s "
        "ORDER BY k.said_on DESC, k.created_at DESC LIMIT %s",
        (said_on, MAX_OPEN_SHOWN),
    ).fetchall()
    return list(reversed(rows))


def _save(
    conn: Any,
    source_id: str,
    said_on: date,
    passages: list[tuple[str, str]],
    open_items: list[tuple[str, str, date, str]],
    found: dict[str, list[dict[str, Any]]],
) -> tuple[int, int]:
    """Store what a quote in the call proves; return how many opened and closed."""
    opened = closed = 0
    for item in found["todos"]:
        what = str(item.get("what") or "").strip()[:500]
        quote = str(item.get("quote") or "").strip()
        if not what or find_quote(passages, quote) is None:
            continue
        owner = str(item.get("owner") or "").strip()[:120]
        opened += conn.execute(
            "INSERT INTO cmap.commitment "
            "(source_id, owner_name, owner_entity_id, what, due_on, quote, said_on) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                source_id,
                owner,
                _entity_by_name(conn, owner, ("Person",)),
                what,
                _due(item.get("due"), said_on),
                quote,
                said_on,
            ),
        ).rowcount
    for item in found["closed"]:
        number, outcome = item.get("number"), item.get("outcome")
        quote = str(item.get("quote") or "").strip()
        if (
            not isinstance(number, int)
            or not 1 <= number <= len(open_items)
            or outcome not in ("done", "dropped")
            or find_quote(passages, quote) is None
        ):
            continue
        closed += conn.execute(
            "UPDATE cmap.commitment SET closed_source_id = %s, outcome = %s, closed_quote = %s, "
            "closed_on = %s WHERE id = %s AND closed_source_id IS NULL",
            (source_id, outcome, quote, said_on, open_items[number - 1][0]),
        ).rowcount
    return opened, closed


def follow_pending(cfg: Settings) -> dict[str, int]:
    """Read the to-dos of each call Oracle has finished reading, oldest call first."""
    counts = {"todos_opened": 0, "todos_closed": 0, "todos_failed": 0}
    if not stage_model(cfg, SEAT):
        return counts
    pool = get_pool(cfg)
    with pool.connection() as conn:
        calls = conn.execute(
            "SELECT t.id, s.id::text, s.effective_date FROM cmap.transcript_candidate t "
            "JOIN cmap.source s ON s.id = t.source_id "
            "WHERE s.origin = %s AND s.retracted_at IS NULL AND s.effective_date IS NOT NULL "
            # A call stored again after the private-talk check is a new copy: read it too.
            "AND (t.todos_read_at IS NULL OR t.todos_read_at < s.created_at) "
            "AND EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id) "
            "ORDER BY t.meeting_at LIMIT %s",
            (ORIGIN, MAX_CALLS_PER_RUN),
        ).fetchall()
    for row_id, source_id, said_on in calls:
        with pool.connection() as conn:
            passages = conn.execute(
                "SELECT id::text, text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
                (source_id,),
            ).fetchall()
            open_items = _open_before(conn, said_on)
        try:
            found = _ask(build_prompt(passages, said_on, open_items), cfg)
        except Exception as exc:  # the next sweep tries this call again
            counts["todos_failed"] += 1
            logger.warning("meeting source %s to-dos not read: %s", source_id, exc)
            continue
        with pool.connection() as conn:
            opened, closed = _save(conn, source_id, said_on, passages, open_items, found)
            conn.execute(
                "UPDATE cmap.transcript_candidate SET todos_read_at = now() WHERE id = %s",
                (row_id,),
            )
            conn.commit()
        counts["todos_opened"] += opened
        counts["todos_closed"] += closed
    return counts


def list_commitments(conn: Any, today: date) -> list[dict[str, Any]]:
    """Open promises, the late and quiet ones first. Never the words of the call.

    Only calls are checked, so "overdue" and "quiet" mean no call said it was done.
    """
    rows = conn.execute(
        "SELECT k.id::text, k.what, coalesce(e.canonical_name, nullif(k.owner_name, '')), "
        "k.due_on, k.said_on FROM cmap.commitment k "
        "JOIN cmap.source s ON s.id = k.source_id AND s.retracted_at IS NULL "
        "LEFT JOIN cmap.entity e ON e.id = k.owner_entity_id "
        "WHERE k.closed_source_id IS NULL"
    ).fetchall()
    out = []
    for key, what, owner, due_on, said_on in rows:
        if due_on is not None:
            state = "overdue" if due_on < today else "open"
        else:
            state = "quiet" if (today - said_on).days >= QUIET_DAYS else "open"
        out.append(
            {"id": key, "what": what, "owner": owner, "due_on": due_on,
             "said_on": said_on, "state": state}
        )
    order = {"overdue": 0, "quiet": 1, "open": 2}
    return sorted(out, key=lambda r: (order[r["state"]], r["due_on"] or r["said_on"], r["id"]))
