"""Decision, approval & exception precedent extractor (#768 Step 4.1).

Job ``decisions`` runs after relations and function assignment, with chain
heal picking up sources still awaiting assignment at the relations hook.
For each map-eligible chunk labelled ``process`` / ``responsibility`` /
``rule`` (or naming a decision or exception) it asks the non-frontier seat
(``relations_messages`` for message sources, ``relations`` otherwise) for
decisions, approvals, exceptions and overrides, then:

* keeps a record only when its quote is found verbatim in the persisted chunk
  (``find_quote``), counting drops in ``read_notes['decisions']``;
* empties a decider or subject the passage does not bear out
  (``decision_check``);
* keeps a copy of a standing notice as a repeat of its rule (``standing_rules``);
* never names a decider for routine approvals, automated senders, portal
  templates or the literal ``ClickUp`` author;
* builds ``context_snapshot`` in Python/SQL with zero model tokens, from state
  dated at or before ``decided_at`` only; anything else is
  ``unknown_at_decision_time``;
* dates a decision by the message that first said its quote, not by the first
  message of the passage (#2764);
* embeds ``summary + condition + outcome``;
* is idempotent per ``(chunk_id, prompt_hash)`` through ``cmap.extraction``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import httpx
from psycopg.types.json import Json

from brain import ai_cost, reuse
from brain.config import Settings, get_settings
from brain.db import PASSAGE_KIND_SQL, get_pool
from brain.embed import EmbedError, embed_texts, vector_literal
from brain.extract import decision_check, standing_rules
from brain.extract.normalize import normalize_name
from brain.extract.relations import _QUOTE_FOLD, _normalize_quote, find_quote
from brain.intake import email_files
from brain.intake.ingest import speaker_of
from brain.intake.private_papers import CHECKED_ORIGINS, closed_as_private
from brain.llm import (
    is_account_or_route_error,
    is_billing_refusal,
    is_non_retryable_exception,
    mark_non_retryable,
    message_content,
    model_now,
    parse_json_reply,
)
from brain.read.transcript import EASTERN
from brain.read.writer import certain_locator, earlier_passages
from brain.seats import stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "decision_extract.md"

KINDS = ("decision", "approval", "exception", "override")
ELIGIBLE_PASSAGE_KINDS = ("process", "responsibility", "rule")
# Use the same PostgreSQL predicate for extraction and chain healing.
_ELIGIBLE_CHUNK_SQL = f"({PASSAGE_KIND_SQL} = ANY(%s) OR c.text ~* %s)"
_MENTION_PATTERN = (
    r"\m(decid\w*|decisions?|approv\w*|exceptions?|overrid\w*|waiv(e\w*|ing)|"
    r"sign(ed)?[- ]?off)\M"
)
# The source rollup must have committed after the per-chunk classifier writes.
# A classifier marker also covers chunks that received zero direct labels.
_FUNCTIONS_READY_SQL = (
    "EXISTS (SELECT 1 FROM cmap.source_function sf WHERE sf.source_id = s.id) "
    "AND NOT EXISTS (SELECT 1 FROM cmap.chunk fc WHERE fc.source_id = s.id "
    "AND NOT EXISTS (SELECT 1 FROM cmap.extraction fe WHERE fe.chunk_id = fc.id "
    "AND fe.stage = 'function' AND fe.created_at <= "
    "(SELECT max(fj.finished_at) FROM cmap.job fj "
    "WHERE fj.kind = 'function_assign' AND fj.state = 'done')))"
)
PENDING_PAGE = 500
NAME_FILL_BATCH = 500
REDATE_BATCH = 200
# A shorter quote ("Approved.") can stand in several messages by chance.
MIN_FIRST_SAID_CHARS = 30
# The curly quote marks and the plain ones they become, for SQL translate().
_FOLD_SQL = (
    "".join(chr(int(mark)) for mark in _QUOTE_FOLD),
    "".join(chr(p) if isinstance(p, int) else str(p) for p in _QUOTE_FOLD.values()),
)
MIN_CONFIDENCE = 0.5
MAX_TOKENS = 4000
UNKNOWN = "unknown_at_decision_time"
DROP_REASONS = (
    "quote_not_found",
    "bad_kind",
    "low_confidence",
    "missing_fields",
)
# Authors that never decide anything: the ClickUp header speaker and the
# generic labels the intake renderer and portals use.
SYSTEM_AUTHORS = frozenset(
    {"clickup", "unknown", "system", "noreply", "no-reply", "notifications"}
)


class DecisionsError(RuntimeError):
    """Raised when the decisions stage cannot run."""


def load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def prompt_hash() -> str:
    """Hash of the prompt text; a prompt change re-runs every chunk once."""
    sha = hashlib.sha256(load_prompt().encode("utf-8")).hexdigest()
    return hashlib.sha256(f"decisions:{sha}".encode()).hexdigest()


def build_prompt(chunk_text: str) -> str:
    return load_prompt().replace("{{chunk_text}}", chunk_text)


def seat_for(origin: str | None) -> str:
    """Message sources use the non-frontier message seat (#607 L9)."""
    return "relations_messages" if origin else "relations"


# ------------------------------------------------------------------ model call


def _post_chat(
    messages: list[dict[str, Any]], settings: Settings, stage: str
) -> dict[str, Any]:
    model = stage_model(settings, stage)
    if model is None:
        raise DecisionsError(f"no model configured for seat {stage}")
    with ai_cost.counted_as("decisions"):
        return stage_chat(
            stage,
            messages,
            settings,
            model=model,
            temperature=0,
            max_tokens=MAX_TOKENS,
            response_format={"type": "json_object"},
            timeout=180.0,
            error_cls=DecisionsError,
            label="decisions",
        )


def call_model(
    chunk_text: str,
    settings: Settings,
    stage: str,
    reply: dict[str, Any] | None = None,
    now: str = "",
) -> tuple[list[Any], str]:
    """Return the raw ``decisions`` list and the model id used.

    ``reply`` gets what a later version needs to use a whole answer of ``now`` again.
    """
    messages = [{"role": "user", "content": build_prompt(chunk_text)}]
    body = _post_chat(messages, settings, stage)
    try:
        parsed = parse_json_reply(message_content(body))
    except ValueError as exc:
        raise DecisionsError(f"decisions reply not JSON: {exc}") from exc
    items = parsed.get("decisions") if isinstance(parsed, dict) else None
    model = stage_model(settings, stage) or ""
    if reply is not None and isinstance(items, list) and reuse.is_whole(body, model, now):
        reply.update(question=reuse.question(now, messages), answer=items)
    return (items if isinstance(items, list) else []), str(body.get("model") or stage_model(settings, stage))


# ------------------------------------------------------------------ validation


@dataclass
class Candidate:
    kind: str
    title: str
    summary: str
    quote: str
    confidence: float
    condition: str = ""
    rationale: str = ""
    outcome: str = ""
    decider: str = ""
    decider_role: str = ""
    subject: str = ""
    routine: bool = False
    # What the passage did not bear out, kept in the stored reply only.
    emptied: dict[str, str] = field(default_factory=dict)


@dataclass
class Validated:
    kept: list[Candidate] = field(default_factory=list)
    drops: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(DROP_REASONS, 0)
    )


def _text(value: Any, limit: int = 2000) -> str:
    return " ".join(str(value or "").split())[:limit]


def validate(
    chunk_id: str, chunk_text: str, items: list[Any], notices: Collection[str] = ()
) -> Validated:
    """Keep only well-formed items whose quote is verbatim in this chunk."""
    out = Validated()
    for raw in items:
        if not isinstance(raw, dict):
            out.drops["missing_fields"] += 1
            continue
        kind = _text(raw.get("kind")).lower()
        if kind not in KINDS:
            out.drops["bad_kind"] += 1
            continue
        quote = str(raw.get("quote") or "").strip()
        title = _text(raw.get("title"), 300)
        summary = _text(raw.get("summary"))
        if not quote or not title or not summary:
            out.drops["missing_fields"] += 1
            continue
        try:
            confidence = min(1.0, max(0.0, float(raw.get("confidence"))))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < MIN_CONFIDENCE:
            out.drops["low_confidence"] += 1
            continue
        # The quote must be in THIS persisted chunk (not merely in the prompt).
        if find_quote([(chunk_id, chunk_text)], quote) != chunk_id:
            out.drops["quote_not_found"] += 1
            continue
        out.kept.append(
            _borne_out(chunk_text, notices, Candidate(
                kind=kind,
                title=title,
                summary=summary,
                quote=quote,
                confidence=confidence,
                condition=_text(raw.get("condition")),
                rationale=_text(raw.get("rationale")),
                outcome=_text(raw.get("outcome")),
                decider=_text(raw.get("decider"), 200),
                decider_role=_text(raw.get("decider_role"), 200),
                subject=_text(raw.get("subject"), 300),
                routine=bool(raw.get("routine")),
            ))
        )
    return out


def _borne_out(
    chunk_text: str, notices: Collection[str], cand: Candidate
) -> Candidate:
    """Empty a decider or subject the passage does not bear out; keep the decision."""
    if cand.decider and not decision_check.decider_borne_out(
        cand.decider, chunk_text, cand.quote, notices
    ):
        cand.emptied["decider"] = cand.decider
        # A summary that still names this person would repeat the claim.
        for name in ("title", "summary"):
            if decision_check.names(getattr(cand, name), cand.decider):
                cand.emptied[name] = getattr(cand, name)
                setattr(cand, name, _text(cand.quote, 300 if name == "title" else 2000))
        cand.decider = cand.decider_role = ""
    if cand.subject and not decision_check.subject_borne_out(cand.subject, chunk_text):
        cand.emptied["subject"] = cand.subject
        cand.subject = ""
    return cand


# ------------------------------------------------------------------ decider rules


def is_system_author(name: str) -> bool:
    folded = " ".join(name.lower().split())
    return (
        not folded or folded in SYSTEM_AUTHORS or "noreply" in folded.replace("-", "")
    )


def decider_allowed(
    cand: Candidate, *, speaker: str | None, portal_template: bool
) -> bool:
    """Whether a decider may be named for this record.

    Routine approvals, licensor-portal templates and system authors (the
    ClickUp header speaker) never name a decider.
    """
    if cand.routine or portal_template:
        return False
    if not cand.decider or is_system_author(cand.decider):
        return False
    if speaker is not None and is_system_author(speaker):
        # The passage itself is a system/template turn: whoever it names did
        # not make a decision in it.
        return False
    return True


# ------------------------------------------------------------------ time & snapshot


_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


def chunk_time(locator: dict[str, Any], text: str) -> datetime | None:
    """A timestamp the chunk itself carries (message turn time), if any."""
    for key in ("timestamp", "sent_at", "t0"):
        value = locator.get(key)
        if isinstance(value, str) and _TS_RE.match(value):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    del text
    return None


def decided_at_for(
    locator: dict[str, Any], text: str, effective_date: date | None
) -> tuple[datetime | None, str]:
    """``(decided_at, precision)``: a turn timestamp, else the source date."""
    stamp = chunk_time(locator, text)
    if stamp is not None:
        return stamp, "timestamp"
    if effective_date is not None:
        return datetime.combine(effective_date, time(0, 0), tzinfo=UTC), "date_only"
    return None, "date_only"


def build_snapshot(
    conn: Any,
    *,
    source_id: str,
    origin: str | None,
    external_ref: str | None,
    decided_at: datetime | None,
    precision: str,
    function_id: str | None,
) -> tuple[dict[str, Any], str, str | None, str | None]:
    """Point-in-time context (zero LLM tokens).

    Returns ``(snapshot, snapshot_timing, policy_source_id, policy_chunk_id)``.
    Only state timestamped at or before ``decided_at`` is used; every field
    that has no such evidence is ``unknown_at_decision_time``.
    """
    snapshot: dict[str, Any] = {
        "decided_at": decided_at.isoformat() if decided_at else None,
        "decided_at_precision": precision,
    }
    if decided_at is None:
        snapshot.update(
            thread_turns=UNKNOWN,
            process_events=UNKNOWN,
            policy=UNKNOWN,
        )
        return snapshot, "post_hoc_backfill", None, None
    # A date-only decision is stored at the day's start, so state from later
    # that same day is never treated as known before it.
    cutoff = decided_at

    # 1. Contemporaneous message turns of the same thread.
    turns: Any = UNKNOWN
    if origin and external_ref:
        rows = conn.execute(
            "SELECT id::text, sent_at FROM cmap.intake_item "
            "WHERE origin = %s AND thread_key = %s AND sent_at IS NOT NULL "
            "AND sent_at <= %s AND retracted_at IS NULL "
            "ORDER BY sent_at DESC LIMIT 20",
            (origin, external_ref, cutoff),
        ).fetchall()
        if rows:
            turns = [
                {"intake_item_id": r[0], "sent_at": r[1].isoformat()} for r in rows
            ]
    snapshot["thread_turns"] = turns

    # 2. Process events that had already happened (047, when present).
    events: Any = UNKNOWN
    has_events = conn.execute(
        "SELECT to_regclass('cmap.process_event') IS NOT NULL"
    ).fetchone()[0]
    if has_events and function_id:
        rows = conn.execute(
            "SELECT id::text, activity, occurred_at, source_id::text, chunk_id::text "
            "FROM cmap.process_event WHERE occurred_at <= %s AND retracted_at IS NULL "
            "AND function_id = %s::uuid "
            "ORDER BY occurred_at DESC LIMIT 20",
            (cutoff, function_id),
        ).fetchall()
        if rows:
            events = [
                {
                    "event_id": r[0],
                    "activity": r[1],
                    "occurred_at": r[2].isoformat(),
                    "source_id": r[3],
                    "chunk_id": r[4],
                }
                for r in rows
            ]
    snapshot["process_events"] = events

    # 3. The ideal-policy source version in force at decision time, for the
    # same function: dated on or before the decision and not yet superseded
    # by a version decided on or before it.
    policy: Any = UNKNOWN
    policy_source_id: str | None = None
    policy_chunk_id: str | None = None
    if function_id:
        row = conn.execute(
            "SELECT s.id::text, s.effective_date, "
            " (SELECT c.id::text FROM cmap.chunk c WHERE c.source_id = s.id "
            "  ORDER BY c.ordinal LIMIT 1) "
            "FROM cmap.source s JOIN cmap.source_function sf ON sf.source_id = s.id "
            "WHERE sf.function_id = %s AND s.source_role = 'ideal_policy' "
            "AND s.retracted_at IS NULL AND s.id <> %s "
            "AND s.effective_date IS NOT NULL AND s.effective_date <= %s::date "
            "AND NOT EXISTS (SELECT 1 FROM cmap.source_version v "
            "  WHERE v.supersedes_source_id = s.id "
            "  AND v.decided_at <= %s) "
            "ORDER BY s.effective_date DESC, sf.weight DESC LIMIT 1",
            (function_id, source_id, cutoff, cutoff),
        ).fetchone()
        if row:
            policy_source_id, policy_chunk_id = row[0], row[2]
            policy = {
                "source_id": row[0],
                "chunk_id": row[2],
                "effective_date": row[1].isoformat(),
            }
    snapshot["policy"] = policy

    known = [
        k
        for k in ("thread_turns", "process_events", "policy")
        if snapshot[k] != UNKNOWN
    ]
    if precision == "timestamp" and known:
        timing = "at_decision_time"
    elif origin == "csv_export":
        timing = "contemporaneous_export"
    else:
        timing = "post_hoc_backfill"
    return snapshot, timing, policy_source_id, policy_chunk_id


# ------------------------------------------------------------------ lookups


def _entity_by_name(conn: Any, name: str, types: tuple[str, ...]) -> str | None:
    if not name:
        return None
    for entity_type in types:
        row = conn.execute(
            "SELECT entity_id::text FROM cmap.entity_alias "
            "WHERE entity_type = %s AND normalized_name = %s",
            (entity_type, normalize_name(name, entity_type)),
        ).fetchone()
        if row:
            return str(row[0])
    return None


def _role_for_person(conn: Any, person_id: str | None) -> str | None:
    if not person_id:
        return None
    if not conn.execute(
        "SELECT to_regclass('cmap.person_role_map') IS NOT NULL"
    ).fetchone()[0]:
        return None
    row = conn.execute(
        "SELECT role_entity_id::text FROM cmap.person_role_map WHERE person_entity_id = %s",
        (person_id,),
    ).fetchone()
    return str(row[0]) if row else None


def _function_for_chunk(conn: Any, chunk_id: str, source_id: str) -> str | None:
    row = conn.execute(
        "SELECT function_id::text FROM ("
        "  SELECT function_id, weight, 0 AS pri FROM cmap.chunk_function WHERE chunk_id = %s "
        "  UNION ALL "
        "  SELECT function_id, weight, 1 FROM cmap.source_function WHERE source_id = %s"
        ") f ORDER BY pri, weight DESC LIMIT 1",
        (chunk_id, source_id),
    ).fetchone()
    return str(row[0]) if row else None


# ------------------------------------------------------------------ chunk selection


@dataclass
class ChunkRow:
    chunk_id: str
    text: str
    locator: dict[str, Any]
    passage_kind: str | None


@dataclass
class SourceInfo:
    source_id: str
    origin: str | None
    external_ref: str | None
    effective_date: date | None
    authority_tier: str
    portal_template: bool


def _load_source(conn: Any, source_id: str) -> SourceInfo | None:
    row = conn.execute(
        "SELECT s.origin, s.external_ref, s.effective_date, s.authority_tier, "
        " s.map_eligible AND s.visibility_scope = 'workspace', s.retracted_at, "
        " (SELECT t.gate_scores->>'portal_template_domain' FROM cmap.intake_thread t "
        "  WHERE t.source_id = s.id LIMIT 1) "
        "FROM cmap.source s WHERE s.id = %s",
        (source_id,),
    ).fetchone()
    if row is None or not row[4] or row[5] is not None:
        return None
    return SourceInfo(
        source_id=source_id,
        origin=row[0],
        external_ref=row[1],
        effective_date=row[2],
        authority_tier=row[3] or "standard",
        portal_template=bool(row[6]),
    )


def eligible_chunks(conn: Any, source_id: str, p_hash: str) -> list[ChunkRow]:
    """Map-eligible chunks worth asking, not yet done under this prompt."""
    rows = conn.execute(
        f"SELECT c.id::text, c.text, c.locator, {PASSAGE_KIND_SQL} FROM cmap.chunk c "
        f"WHERE c.source_id = %s AND {_ELIGIBLE_CHUNK_SQL} "
        "AND NOT EXISTS (SELECT 1 FROM cmap.extraction e "
        "  WHERE e.chunk_id = c.id AND e.stage = 'decision' AND e.prompt_hash = %s) "
        "ORDER BY c.ordinal",
        (source_id, list(ELIGIBLE_PASSAGE_KINDS), _MENTION_PATTERN, p_hash),
    ).fetchall()
    return [
        ChunkRow(chunk_id, text, dict(locator or {}), passage_kind)
        for chunk_id, text, locator, passage_kind in rows
    ]


# ------------------------------------------------------------------ write


def _speaker(locator: dict[str, Any], text: str) -> str | None:
    speaker = locator.get("speaker")
    if isinstance(speaker, str) and speaker:
        return speaker
    head = text.split(":", 1)
    if len(head) == 2 and 0 < len(head[0]) <= 60 and "\n" not in head[0]:
        return head[0].strip()
    return None


def _as_written(text: str, quote: str) -> tuple[str, str]:
    """``text`` with plain quote marks, and ``quote`` with the spaces it has there."""
    text = text.translate(_QUOTE_FOLD)
    words = map(re.escape, _normalize_quote(quote).split())
    found = re.search(r"\s+".join(words), text)
    return text, found[0] if found else quote


# The start of a dated note in a running log, month first: "10.24.25 Bo: ..." or
# "10.24.25 Bo - LIC Status: ...". In the saved decisions of 2026-12-30 nearly every
# such note has one word before the colon; a sentence that names a date has more.
_NOTE_DAY = re.compile(
    r"[\s*•\[(-]*(\d{1,2})\s?[./-]\s?(\d{1,2})\s?[./-]\s?(\d{4}|\d{2})(?!\d)"
    r"[\s-]*(?:[^\W\d_]+(?:[\s-]+lic\.?\s+status)?)?\s*[:：]",
    re.IGNORECASE,
)


def _note_day(text: str, quote: str) -> date | None:
    """The day written at the start of the line that says ``quote``, if it is a dated note."""
    at = text.find(quote)
    # The quote may hold the heading itself, so the match runs to the quote's end.
    note = (
        _NOTE_DAY.match(text[text.rfind("\n", 0, at) + 1 : at + len(quote)]) if at >= 0 else None
    )
    if note is None:
        return None
    month, day, year = map(int, note.groups())
    try:
        return date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        return None


def said_when(
    conn: Any, src: SourceInfo, chunk: ChunkRow, before: Sequence[str], quote: str
) -> tuple[str | None, datetime | None, str]:
    """``(speaker, decided_at, precision)`` of the message that first said ``quote``.

    A passage stores the sender and time of its first message only, and a reply
    repeats the mail it answers (#2764). So the message is looked up in the
    conversation; when it is not found, the passage's own first message counts.
    Words that message may itself be quoting keep only its day, or the earlier day
    written before them: mails carry a log of dated notes along for months.
    """
    speaker, locator, text = _speaker(chunk.locator, chunk.text), chunk.locator, chunk.text
    if src.origin and src.external_ref:
        folded = _normalize_quote(quote)
        rows = conn.execute(
            "SELECT author_ref, raw, LEAST(sent_at, now()), body_text FROM cmap.intake_item "
            "WHERE origin = %s AND thread_key = %s AND sent_at IS NOT NULL "
            "AND retracted_at IS NULL "
            "AND strpos(regexp_replace(translate(body_text, %s, %s), '\\s+', ' ', 'g'), %s) > 0 "
            "ORDER BY sent_at, id LIMIT 2",
            (src.origin, src.external_ref, *_FOLD_SQL, folded),
        ).fetchall()
        if rows and (len(rows) == 1 or len(folded) >= MIN_FIRST_SAID_CHARS):
            author, raw, sent_at, text = rows[0]
            speaker, before = speaker_of(src.origin, author, raw or {}), ()
            locator = {"speaker": speaker, "t0": sent_at.isoformat()}
    at = chunk_time(locator, text)
    day = at.astimezone(EASTERN).date() if at else src.effective_date
    text, quote = _as_written(text, quote)
    noted = _note_day(text, quote)
    if noted and day and noted < day:
        return speaker, *decided_at_for({}, text, noted)
    return speaker, *decided_at_for(certain_locator(locator, text, quote, before), text, day)


def write_chunk(
    conn: Any,
    src: SourceInfo,
    chunk: ChunkRow,
    kept: list[Candidate],
    vectors: list[list[float]],
    p_hash: str,
    model: str,
    copies: Sequence[tuple[str, Candidate]] = (),
    reply: Mapping[str, Any] | None = None,
) -> int:
    """Replace this chunk's generated active records and mark it done.

    ``copies`` are ``(standing rule, candidate)``: noted as repeats, never as decisions.
    ``reply`` is the model's own answer, kept for a later version (``brain.reuse``).
    """
    # Serialize concurrent writes for a source and avoid reviving retracted data.
    if conn.execute(
        "SELECT 1 FROM cmap.source WHERE id = %s AND retracted_at IS NULL FOR UPDATE",
        (src.source_id,),
    ).fetchone() is None:
        return 0
    conn.execute(
        "DELETE FROM cmap.decision_record WHERE chunk_id = %s AND prompt_hash <> '' "
        "AND lifecycle_state = 'active' AND retracted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM cmap.decision_record history "
        "WHERE history.superseded_by = cmap.decision_record.id)",
        (chunk.chunk_id,),
    )
    conn.execute(
        "DELETE FROM cmap.extraction WHERE chunk_id = %s AND stage = 'decision' "
        "AND prompt_hash <> %s",
        (chunk.chunk_id, p_hash),
    )
    # Keep reviewed history and the records it links to. Re-extraction of the
    # same evidence must not create another active copy beside those records.
    preserved = set(
        conn.execute(
            "SELECT kind, quote FROM cmap.decision_record WHERE chunk_id = %s",
            (chunk.chunk_id,),
        ).fetchall()
    )
    function_id = _function_for_chunk(conn, chunk.chunk_id, src.source_id)
    before = (
        earlier_passages(conn, [chunk.chunk_id]).get(chunk.chunk_id, [])
        if kept or copies
        else []
    )
    conn.execute("DELETE FROM cmap.decision_repeat WHERE chunk_id = %s", (chunk.chunk_id,))
    for rule_id, cand in copies:
        _, seen_at, precision = said_when(conn, src, chunk, before, cand.quote)
        standing_rules.record_repeat(
            conn, rule_id, chunk.chunk_id, src.source_id, cand.quote, seen_at, precision
        )
    written = 0
    for cand, vector in zip(kept, vectors, strict=True):
        if (cand.kind, cand.quote) in preserved:
            continue
        speaker, decided_at, precision = said_when(conn, src, chunk, before, cand.quote)
        subject_id = _entity_by_name(
            conn,
            cand.subject,
            (
                "Product",
                "Customer",
                "Licensor",
                "Process",
                "Rule",
                "Vendor",
                "Artifact",
            ),
        )
        person_id = None
        role_id = None
        named = decider_allowed(
            cand, speaker=speaker, portal_template=src.portal_template
        )
        if named:
            person_id = _entity_by_name(conn, cand.decider, ("Person",))
            role_id = _role_for_person(conn, person_id) or _entity_by_name(
                conn, cand.decider_role, ("Role",)
            )
        snapshot, timing, policy_source_id, policy_chunk_id = build_snapshot(
            conn,
            source_id=src.source_id,
            origin=src.origin,
            external_ref=src.external_ref,
            decided_at=decided_at,
            precision=precision,
            function_id=function_id,
        )
        snapshot["evidence"] = {"source_id": src.source_id, "chunk_id": chunk.chunk_id}
        conn.execute(
            "INSERT INTO cmap.decision_record (kind, title, summary, subject_entity_id, "
            "policy_source_id, policy_chunk_id, decider_role_entity_id, "
            "decider_person_entity_id, function_id, condition_text, rationale_text, "
            "outcome_text, decided_at, decided_at_precision, source_id, chunk_id, quote, "
            "confidence, authority_tier, context_snapshot, snapshot_timing, embedding, "
            "prompt_hash, subject_text, decider_text, routine) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s, %s, %s)",
            (
                cand.kind,
                cand.title,
                cand.summary,
                subject_id,
                policy_source_id,
                policy_chunk_id,
                role_id,
                person_id,
                function_id,
                cand.condition or None,
                cand.rationale or None,
                cand.outcome or None,
                decided_at,
                precision,
                src.source_id,
                chunk.chunk_id,
                cand.quote,
                cand.confidence,
                src.authority_tier,
                Json(snapshot),
                timing,
                vector_literal(vector) if vector else None,
                p_hash,
                cand.subject,
                cand.decider if named else "",
                cand.routine,
            ),
        )
        written += 1
    conn.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'decision', %s, %s, %s) "
        "ON CONFLICT (chunk_id, stage, prompt_hash) DO UPDATE SET payload = EXCLUDED.payload, "
        "model = EXCLUDED.model, error = NULL, created_at = now()",
        (
            chunk.chunk_id,
            p_hash,
            model,
            Json(
                {
                    "decisions": [c.__dict__ for c in (*kept, *(c for _, c in copies))],
                    **(reply or {}),
                }
            ),
        ),
    )
    return written


def fill_names(conn: Any, limit: int = NAME_FILL_BATCH) -> int:
    """Fill subject, decider and routine on records saved before 096.

    Reads the stored extractor reply, so nothing is asked again. A record with
    no stored reply gets an empty subject and is not looked at twice.
    """
    rows = conn.execute(
        "SELECT d.id, c.locator, c.text, x.item, "
        " (SELECT t.gate_scores->>'portal_template_domain' FROM cmap.intake_thread t "
        "  WHERE t.source_id = d.source_id LIMIT 1) "
        "FROM (SELECT * FROM cmap.decision_record WHERE subject_text IS NULL "
        "  LIMIT %s FOR UPDATE SKIP LOCKED) d "
        "JOIN cmap.chunk c ON c.id = d.chunk_id "
        "LEFT JOIN LATERAL (SELECT i.item FROM cmap.extraction e "
        "  CROSS JOIN LATERAL jsonb_array_elements(e.payload->'decisions') AS i(item) "
        "  WHERE e.chunk_id = d.chunk_id AND e.stage = 'decision' "
        "  AND e.prompt_hash = d.prompt_hash AND i.item->>'kind' = d.kind "
        "  AND i.item->>'quote' = d.quote AND i.item->>'title' = d.title "
        "  LIMIT 1) x ON true",
        (limit,),
    ).fetchall()
    for record_id, locator, text, item, portal in rows:
        raw = item or {}
        cand = Candidate(
            kind="",
            title="",
            summary="",
            quote="",
            confidence=0.0,
            decider=_text(raw.get("decider"), 200),
            subject=_text(raw.get("subject"), 300),
            routine=bool(raw.get("routine")),
        )
        named = decider_allowed(
            cand,
            speaker=_speaker(dict(locator or {}), text),
            portal_template=bool(portal),
        )
        conn.execute(
            "UPDATE cmap.decision_record SET subject_text = %s, decider_text = %s, "
            "routine = %s WHERE id = %s",
            (cand.subject, cand.decider if named else "", cand.routine, record_id),
        )
    return len(rows)


def redate(conn: Any, after: str, limit: int) -> str | None:
    """Date the next saved records by ``said_when``; the last id seen, None at the end.

    No model is asked. A changed record gets the state known at its new time and
    keeps its old date in ``context_snapshot.redated_from``. A decider goes, and is
    kept there too, when a system message said the words.
    """
    rows = conn.execute(
        "SELECT d.id::text, d.quote, d.decided_at, d.decided_at_precision, "
        " d.context_snapshot, d.function_id::text, "
        " c.id::text, c.text, c.locator, s.id::text, s.origin, s.external_ref, s.effective_date, "
        " d.decider_text, d.decider_person_entity_id::text, d.decider_role_entity_id::text "
        "FROM cmap.decision_record d JOIN cmap.chunk c ON c.id = d.chunk_id "
        "JOIN cmap.source s ON s.id = d.source_id "
        "WHERE d.id > %s::uuid AND d.retracted_at IS NULL AND d.kind <> 'rule' "
        "ORDER BY d.id LIMIT %s FOR UPDATE OF d",
        (after, limit),
    ).fetchall()
    earlier = earlier_passages(conn, [row[6] for row in rows]) if rows else {}
    for row in rows:
        record_id, quote, old_at, old_precision, old, function_id = row[:6]
        chunk = ChunkRow(row[6], row[7], dict(row[8] or {}), None)
        src = SourceInfo(row[9], row[10], row[11], row[12], "", False)
        speaker, at, precision = said_when(
            conn, src, chunk, earlier.get(chunk.chunk_id, []), quote
        )
        decider = row[13:]
        unnamed = any(decider) and speaker is not None and is_system_author(speaker)
        if (at, precision) == (old_at, old_precision) and not unnamed:
            continue
        snapshot, timing, policy_source_id, policy_chunk_id = build_snapshot(
            conn,
            source_id=src.source_id,
            origin=src.origin,
            external_ref=src.external_ref,
            decided_at=at,
            precision=precision,
            function_id=function_id,
        )
        first = {
            "decided_at": old_at.astimezone(UTC).isoformat() if old_at else None,
            "decided_at_precision": old_precision,
            **({"decider": decider} if unnamed else {}),
        }
        conn.execute(
            "UPDATE cmap.decision_record SET decided_at = %s, decided_at_precision = %s, "
            "context_snapshot = %s, snapshot_timing = %s, policy_source_id = %s, "
            "policy_chunk_id = %s, decider_text = %s, decider_person_entity_id = %s, "
            "decider_role_entity_id = %s WHERE id = %s",
            (
                at,
                precision,
                Json({"redated_from": first, **(old or {}), **snapshot}),
                timing,
                policy_source_id,
                policy_chunk_id,
                *(("", None, None) if unnamed else decider),
                record_id,
            ),
        )
    return rows[-1][0] if len(rows) == limit else None


def _record_drops(
    conn: Any, source_id: str, drops: dict[str, int], written: int
) -> None:
    row = conn.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    notes = dict(row[0] or {}) if row else {}
    notes["decisions"] = {"drop_reasons": drops, "written": written}
    conn.execute(
        "UPDATE cmap.source SET read_notes = %s WHERE id = %s", (Json(notes), source_id)
    )


def record_embed_text(summary: str, condition: str | None, outcome: str | None) -> str:
    return " ".join(p for p in (summary, condition, outcome) if p)


def embed_text(c: Candidate) -> str:
    return record_embed_text(c.summary, c.condition, c.outcome)


# ------------------------------------------------------------------ run


def extract_source(source_id: str, settings: Settings | None = None) -> dict[str, Any]:
    """Extract decisions for one source; returns counts."""
    cfg = settings if settings is not None else get_settings()
    p_hash = prompt_hash()
    pool = get_pool()
    with pool.connection() as conn:
        src = _load_source(conn, source_id)
        if src is None:
            return {"skipped": True}
    if src.origin == "email" and not email_files.may_read(source_id):
        return {"skipped": True}
    if src.origin in CHECKED_ORIGINS and closed_as_private(source_id):
        return {"skipped": True}
    with pool.connection() as conn:
        chunks = eligible_chunks(conn, source_id, p_hash)
        rules = standing_rules.load(conn) if chunks else {}
    notices = frozenset(map(decision_check.wording, rules))
    stage = seat_for(src.origin)

    def made(donor: reuse.Donor) -> set[str]:
        """The decisions this answer makes; a repeat of a rule is none."""
        return {
            f"{c.kind} {c.quote}"
            for c in validate("", donor.text, donor.answer, notices).kept
            if standing_rules.rule_of(c.kind, c.quote, donor.text, rules) is None
        }

    donors: dict[str, reuse.Donor] = {}
    seat = stage_model(cfg, stage)
    now = model_now(cfg, stage, seat) if seat else ""  # once for the whole source
    if seat and src.external_ref:
        asked_now = {
            c.chunk_id: (
                c.text, reuse.question(now, [{"role": "user", "content": build_prompt(c.text)}])
            )
            for c in chunks
        }
        with pool.connection() as conn:
            donors = reuse.find(conn, "decision", p_hash, now, asked_now, made)
    drops = dict.fromkeys(DROP_REASONS, 0)
    written = 0
    repeated = 0
    asked = 0
    reused = 0
    failed = 0
    non_retryable_failed = 0
    embed_failed = 0
    for chunk in chunks:
        donor = donors.get(chunk.chunk_id)
        reply: dict[str, Any] = {}
        try:
            if donor is None:
                items, model = call_model(chunk.text, cfg, stage, reply, now)
            else:
                items, model, reply = donor.answer, donor.model, donor.reply()
        except (DecisionsError, httpx.HTTPError) as exc:
            if is_billing_refusal(exc):
                # Every later call would be refused too; the job is tried again.
                raise DecisionsError(f"provider refuses calls over billing: {exc}") from exc
            # One bad call never stops the source; the chunk stays not-done
            # and the next run (or chain heal) asks again.
            failed += 1
            # An account or route outage passes, so it never counts as permanent.
            if is_non_retryable_exception(exc) and not is_account_or_route_error(exc):
                non_retryable_failed += 1
                with pool.connection() as conn:
                    conn.execute(
                        "INSERT INTO cmap.extraction AS existing (chunk_id, stage, prompt_hash, model, payload, error) "
                        "VALUES (%s, 'decision', %s, '-', '{}'::jsonb, %s) "
                        "ON CONFLICT (chunk_id, stage, prompt_hash) DO UPDATE SET "
                        "model = EXCLUDED.model, payload = EXCLUDED.payload, error = EXCLUDED.error, created_at = now() "
                        "WHERE existing.error IS NOT NULL",
                        (chunk.chunk_id, p_hash, str(exc)[:1000]),
                    )
                    conn.commit()
            logger.warning("decisions chunk %s failed: %s", chunk.chunk_id, exc)
            continue
        gone = False
        while True:
            notices = frozenset(map(decision_check.wording, rules))
            failed_vectors = 0
            result = validate(chunk.chunk_id, chunk.text, items, notices)
            kept: list[Candidate] = []
            copies: list[tuple[str, Candidate]] = []
            for cand in result.kept:
                rule_id = standing_rules.rule_of(cand.kind, cand.quote, chunk.text, rules)
                if rule_id is None:
                    kept.append(cand)
                else:
                    copies.append((rule_id, cand))
            vectors: list[list[float]] = []
            if kept:
                try:
                    vectors = embed_texts([embed_text(c) for c in kept], cfg)
                except (EmbedError, ValueError) as exc:
                    # Keep the quoted record without a vector: it is still listed
                    # and audited; vector retrieval simply skips it.
                    logger.warning("decisions embed failed for %s: %s", chunk.chunk_id, exc)
                    failed_vectors = len(kept)
                    vectors = [[] for _ in kept]
            try:
                with pool.connection() as conn:
                    # Approvals take the exclusive lock. Recheck after slow model calls,
                    # then keep the shared lock through the write, never across a call.
                    conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('cmap.standing_rule'))")
                    current = standing_rules.load(conn)
                    if current != rules:
                        rules = current
                        continue
                    saved = write_chunk(
                        conn, src, chunk, kept, vectors, p_hash, model, copies, reply=reply
                    )
                    if donor is not None:
                        reuse.confirm(conn, "decision", p_hash, chunk.chunk_id, donor, made)
                    conn.commit()
            except reuse.DonorGoneError:
                gone = True
            break
        if gone:
            del donors[chunk.chunk_id]
            with pool.connection() as conn:
                words = reuse.words_now(conn, chunk.chunk_id)
            chunks.append(replace(chunk, text=words))  # asked at the end of this loop
            continue
        written += saved
        asked += donor is None
        reused += donor is not None
        for reason, count in result.drops.items():
            drops[reason] += count
        embed_failed += failed_vectors
        repeated += len(copies)
    with pool.connection() as conn:
        _record_drops(conn, source_id, drops, written)
        conn.commit()
    stats = {
        "asked": asked,
        "reused": reused,
        "written": written,
        "repeated": repeated,
        "failed": failed,
        "retryable_failed": failed - non_retryable_failed,
        "embed_failed": embed_failed,
        "drops": drops,
        "seat": stage,
    }
    if failed and not asked and non_retryable_failed == failed:
        raise mark_non_retryable(DecisionsError(f"every decisions call failed for source {source_id} with non-retryable errors"))
    if failed and not asked:
        raise DecisionsError(f"every decisions call failed for source {source_id}")
    logger.info("decisions source=%s %s", source_id, json.dumps(stats))
    return stats


def function_sources(conn: Any, function_id: str, limit: int) -> list[str]:
    """Read, map-eligible sources assigned to one function (pilot backfill)."""
    rows = conn.execute(
        "SELECT s.id::text FROM cmap.source s "
        "JOIN cmap.source_function sf ON sf.source_id = s.id "
        "WHERE sf.function_id = %s AND s.read_state = 'read' AND s.map_eligible "
        f"AND {email_files.NOT_REFUSED_SQL} "
        "AND s.retracted_at IS NULL ORDER BY sf.weight DESC, s.created_at DESC LIMIT %s",
        (function_id, limit),
    ).fetchall()
    return [r[0] for r in rows]


def handle_decisions(job: dict[str, Any]) -> None:
    """Worker job ``decisions``.

    ``{"source_id": ...}`` extracts one source (queued after relations).
    ``{"function_id": ..., "limit": N}`` is the single-function pilot backfill
    Step 4.2 samples before decisions may reach answers.
    ``{"redate": true}`` corrects the dates of all saved records, without a model.
    ``{"standing_rule": {"records": [ids]}}`` makes the words of these records one
    rule; with ``"rule"`` they are added to that rule, with ``"decline": true`` they
    are no rule and are not proposed again.
    ``{"standing_rule": {"replace": N}}`` lets the rules stand for up to N old copies;
    ``{"standing_rule": {"restore": true}}`` undoes that, with ``"rule"`` for one rule.
    """
    payload = job.get("payload") or {}
    chosen = payload.get("standing_rule") or {}
    if chosen.get("replace") or chosen.get("restore"):
        with get_pool().connection() as conn:
            if chosen.get("restore"):
                standing_rules.restore_copies(conn, get_settings(), chosen.get("rule"))
            else:
                standing_rules.replace_copies(conn, int(chosen["replace"]))
        return
    with get_pool().connection() as conn:
        fill_names(conn)
        if chosen:
            standing_rules.decide(
                conn,
                [str(r) for r in chosen.get("records") or []],
                rule_id=chosen.get("rule"),
                decline=bool(chosen.get("decline")),
            )
        standing_rules.settle(conn)
        conn.commit()
        standing_rules.embed_missing(conn, get_settings())
        conn.commit()
    if chosen:
        return
    if payload.get("redate"):
        after: str | None = "00000000-0000-0000-0000-000000000000"
        while after:
            with get_pool().connection() as conn:
                after = redate(conn, after, REDATE_BATCH)
                conn.commit()
        return
    source_id = str(payload.get("source_id") or "")
    function_id = str(payload.get("function_id") or "")
    if source_id:
        with get_pool().connection() as conn:
            ready = conn.execute(
                f"SELECT 1 FROM cmap.source s WHERE s.id = %s AND {_FUNCTIONS_READY_SQL}",
                (source_id,),
            ).fetchone()
        if ready:
            extract_source(source_id)
        return
    if function_id:
        limit = int(payload.get("limit") or 200)
        with get_pool().connection() as conn:
            ids = function_sources(conn, function_id, limit)
        failures: list[DecisionsError] = []
        for sid in ids:
            try:
                missed = extract_source(sid).get("retryable_failed", 0)
                if missed:
                    failures.append(DecisionsError(f"{missed} decisions calls failed for source {sid}"))
            except DecisionsError as exc:
                failures.append(exc)  # one source never stops the rest
        if failures:
            # Retry while any failure can pass; finished passages are skipped.
            raise next((e for e in failures if not is_non_retryable_exception(e)), failures[0])
        return
    raise ValueError("decisions job has no source_id or function_id")


def queue_for_source(conn: Any, source_id: str) -> None:
    """Queue one ``decisions`` job for a source unless one already waits."""
    conn.execute(
        "INSERT INTO cmap.job (kind, payload) "
        "SELECT 'decisions', jsonb_build_object('source_id', s.id::text) "
        f"FROM cmap.source s WHERE s.id = %s AND {_FUNCTIONS_READY_SQL} "
        "AND NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'decisions' "
        "AND state IN ('queued','running') AND payload->>'source_id' = s.id::text)",
        (source_id,),
    )


def after_source_relations(source_id: str) -> None:
    """Relations hook: queue decision extraction for a finished source."""
    try:
        with get_pool().connection() as conn:
            queue_for_source(conn, source_id)
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - never break the relations stage
        logger.warning("decisions not queued for %s: %s", source_id, exc)


def pending_sources(conn: Any, limit: int = 50) -> list[str]:
    """Chain heal: recently finished sources whose decisions hook was lost.

    Only sources whose relations finished in the last 7 days; the older corpus
    is backfilled one function at a time (``function_id`` jobs), never all at
    once.
    """
    # Start from the finished relations jobs, newest first: scanning every
    # source against them ran into the statement timeout (#1921).
    recent = [
        row[0]
        for row in conn.execute(
            "SELECT r.payload->>'source_id' FROM cmap.job r "
            "WHERE r.kind = 'relations' AND r.state = 'done' "
            "AND r.finished_at > now() - interval '7 days' "
            "AND r.payload->>'source_id' IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM cmap.job j WHERE j.kind = 'decisions' "
            "  AND j.payload->>'source_id' = r.payload->>'source_id' "
            "  AND (j.state IN ('queued','running') "
            "  OR (j.state = 'failed' AND j.finished_at > now() - interval '6 hours'))) "
            "GROUP BY 1 ORDER BY max(r.finished_at) DESC, 1"
        ).fetchall()
    ]
    found: list[str] = []
    for start in range(0, len(recent), PENDING_PAGE):
        rows = conn.execute(
            "SELECT s.id::text FROM unnest(%s::uuid[]) WITH ORDINALITY AS p(id, n) "
            "JOIN cmap.source s ON s.id = p.id "
            "WHERE s.read_state = 'read' AND s.map_eligible AND s.retracted_at IS NULL "
            f"AND {email_files.NOT_REFUSED_SQL} "
            f"AND {_FUNCTIONS_READY_SQL} "
            "AND EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id "
            f"  AND {_ELIGIBLE_CHUNK_SQL} "
            "  AND NOT EXISTS (SELECT 1 FROM cmap.extraction e WHERE e.chunk_id = c.id "
            "  AND e.stage = 'decision' AND e.prompt_hash = %s)) "
            "ORDER BY p.n LIMIT %s",
            (
                recent[start : start + PENDING_PAGE],
                list(ELIGIBLE_PASSAGE_KINDS),
                _MENTION_PATTERN,
                prompt_hash(),
                limit - len(found),
            ),
        ).fetchall()
        found += [r[0] for r in rows]
        if len(found) >= limit:
            break
    return found
