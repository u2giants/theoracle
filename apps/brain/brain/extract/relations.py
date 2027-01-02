"""Relationship extraction with the frontier model (plan step 5).

Job ``relations`` runs per source. Every non-chatter chunk goes to the
frontier model once with ``prompts/relations.md``, together with the mentions
step 4 already found in the window (so the model links known things rather
than inventing names) and the previous one or two passages **in full** as
quotable context (plan E1: a relation may span neighbouring passages — the
question and its reply, or two sides of a page break). The call uses JSON
mode, ``temperature=0`` and ``max_tokens=8000``; a reply still cut off at that
limit is retried once at ``max_tokens=16000`` (issue #365: dense chunks
truncated at 2,000). The model id comes from the environment only.

Validation drops a relation whose quote is not in the window (whitespace and
quote-mark normalised matching is tried first), whose type is outside the
ontology, or whose keys do not resolve. Accepted relations become
``cmap.relation`` rows with the quote's true chunk id (not the window's
anchor), accepted ``new_mentions`` become ``cmap.mention`` rows, and the raw
response is stored in ``cmap.extraction(stage='relations')``. Relations and
mentions found by two overlapping windows are stored once. Dropped items are
counted per source under ``cmap.source.read_notes->'drop_reasons'``. Each
anchor chunk is written in its own transaction, so a job stopped by
``BRAIN_MAX_FRONTIER_CALLS_PER_JOB`` resumes by skipping chunks that already
have a row for the current prompt hash.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import httpx
from psycopg.types.json import Json

from brain import heartbeat, reuse
from brain.config import Settings, get_settings
from brain.db import PASSAGE_KIND_SQL, current_lane, get_pool
from brain.embed import embed_texts, vector_literal
from brain.extract.flat import ENTITY_TYPES
from brain.extract.normalize import is_picture_code, normalize_mention
from brain.extract.structured import deterministic_relation_ids_sql
from brain.extract.tables import plan_table
from brain.intake import email_files
from brain.intake.private_papers import CHECKED_ORIGINS, closed_as_private
from brain.intake.retract import SHARED_SOURCE_SQL
from brain.interview.conversation import awaits_reply, source_chain_ended
from brain.job_usage import record_job_usage
from brain.llm import (
    OPENAI_BASE_URL,
    credit_breaker_open,
    has_credit_fallback,
    is_billing_refusal,
    is_credit_exhausted,
    is_non_retryable_exception,
    mark_non_retryable,
    model_now,
)
from brain.llm_batch import (
    DEFAULT_POLL_DEADLINE_SECONDS,
    FLEX_CONCURRENCY,
    FLEX_DEADLINE_ERROR,
    BatchError,
    BatchItem,
    BatchResult,
    is_openai_batch_model,
    openai_batch_key,
    run_flex,
    submit_and_wait_batch,
)
from brain.read import pdf as pdf_read
from brain.read import state as read_state
from brain.read import transcript as transcript_read
from brain.read.state import (
    SKIPPED_SUPERSEDED,
    clear_chunk_failure,
    finish_source,
    lock_source_generation,
    note_skipped,
    record_chunk_failure,
    reopen_failed_source,
    with_retries,
)
from brain.route_guard import _norm_model
from brain.seats import message_relations_chosen, stage_model
from brain.stage_chat import stage_chat
from brain.versions import skip_if_replaced

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "relations.md"
MESSAGE_PROMPT_PATH = (
    Path(__file__).resolve().parents[1] / "prompts" / "relations_messages.md"
)
MESSAGE_AUDIT_PROMPT_PATH = (
    Path(__file__).resolve().parents[1] / "prompts" / "relations_messages_audit.md"
)
MESSAGE_GATE_PROMPT_PATH = (
    Path(__file__).resolve().parents[1] / "prompts" / "relations_messages_gate.md"
)
_ACTIVE_RELATIONS_STAGE: ContextVar[str] = ContextVar(
    "relations_stage", default="relations"
)

CONCURRENCY = 8
MAX_TOKENS = 8000
# One retry with this budget when a reply stops at MAX_TOKENS (issue #365).
TRUNCATION_RETRY_MAX_TOKENS = 16000
DEFAULT_MAX_FRONTIER_CALLS = 5000
INFERENCE_MAX_CONFIDENCE = 0.6
CALL_ATTEMPTS = 3
# Plan E1: the window is the anchor passage plus this many previous passages
# in full. Measured on the frozen fixture corpus (see the E1 PR): a window of
# two passages found every cross-boundary relation the corpus holds (a
# question/answer pair, a page-break pair) and a third passage added none, so
# the smaller window wins. Transcript windows are exchange pairs regardless
# (transcript_read.exchange_windows).
WINDOW_PREVIOUS = 1
# Drop reasons counted per source in ``read_notes`` (plan E1).
DROP_REASONS: tuple[str, ...] = ("quote_mismatch", "unknown_type", "truncation")
# Issue #415: hold the resolve→project→communities chain until sources stop
# arriving, so one burst pays for one chain run.
DEBOUNCE_SECONDS = 300.0
MAX_DELAY_SECONDS = 900.0

REL_TYPES: tuple[str, ...] = (
    "PERFORMS",
    "OWNS",
    "PART_OF",
    "PRECEDES",
    "HANDS_OFF_TO",
    "DEPENDS_ON",
    "USES",
    "PRODUCES",
    "APPLIES_TO",
    "EXCEPT_WHEN",
    "CAUSES",
    "BLOCKED_BY",
    "CONTRADICTS",
    "MENTIONS",
)
STANCES: tuple[str, ...] = ("policy", "practice", "report", "inference")

_QUOTE_FOLD = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\uff02": '"',
    }
)


class RelationsError(RuntimeError):
    """Raised when the relations stage cannot finish a chunk."""


class FrontierCapReached(RelationsError):
    """Raised when ``BRAIN_MAX_FRONTIER_CALLS_PER_JOB`` is used up."""


# On top of the credit wording ``is_billing_refusal`` already knows.
_BILLING_MARKERS = (
    "insufficient credits",
    "requires more credits",
    "http 402",
)


def _is_billing_error(exc: BaseException) -> bool:
    """True when a provider refused for credit or key-limit reasons (#992).

    Such a failure is not the chunk's fault: the job must be retried later,
    never finished ``done`` with the chunk marked as failed.
    """
    seen: BaseException | None = exc
    while seen is not None:
        response = getattr(seen, "response", None)
        status = getattr(response, "status_code", None)
        if status == 402 or is_billing_refusal(seen):
            return True
        text = str(seen)
        if response is not None:
            try:
                text += " " + response.text
            except Exception:  # noqa: BLE001 - best effort
                pass
        if is_credit_exhausted(text) or any(m in text.lower() for m in _BILLING_MARKERS):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _raise_if_billing_error(exc: BaseException) -> None:
    """Abort the job for retry when a provider refuses for credit/key limits (#992)."""
    if _is_billing_error(exc):
        raise RelationsError(
            f"provider credit or key-limit error; job will retry: {exc}"
        ) from exc


def _raise_if_batch_billing_error(
    res: BatchResult,
    *,
    model: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Abort before fallback on billing errors unless a credit fallback provider exists (#992, #1365)."""
    if res.status != "error" or not res.error:
        return
    if (
        model is not None
        and settings is not None
        and is_credit_exhausted(res.error)
        and has_credit_fallback(model, settings)
    ):
        return
    _raise_if_billing_error(RelationsError(res.error))


@dataclass
class KnownMention:
    """One mention handed to the model under a short key."""

    key: str
    mention_id: str | None
    entity_type: str
    name: str
    normalized_name: str


@dataclass
class NewMention:
    """One ``new_mentions`` item accepted for insertion."""

    key: str
    entity_type: str
    surface_name: str
    normalized_name: str
    quote: str
    quote_chunk_id: str = ""
    vector: list[float] | None = None
    mention_id: str | None = None


@dataclass
class Relation:
    """One validated relation, keyed by prompt keys until written."""

    from_key: str
    to_key: str
    rel_type: str
    description: str
    stance: str
    confidence: float
    quote: str
    quote_chunk_id: str = ""
    description_en: str = ""


@dataclass
class ChunkResult:
    """What one window contributed to the relations stage."""

    chunk_id: str
    known: dict[str, KnownMention]
    payload: dict[str, Any]
    relations: list[Relation] = field(default_factory=list)
    new_mentions: list[NewMention] = field(default_factory=list)
    covered_chunk_ids: tuple[str, ...] = ()
    model: str = ""  # who answered; empty: the seat's own model
    # What a later version needs to use the answer again (``brain.reuse``).
    reply: dict[str, Any] = field(default_factory=dict)
    # Set when the answer is an earlier version's: checked once more before the commit.
    confirm: Callable[[Any], None] | None = None


# One entry of a window: ``(chunk_id, text, mentions)`` in reading order; the
# anchor chunk is last. ``mentions`` holds
# ``(mention_id, entity_type, surface_name, normalized_name)``.
WindowEntry = tuple[str, str, list[tuple[str, str, str, str]]]


def load_relations_prompt() -> str:
    """Return the runtime prompt text (plan §8: prompts live in Markdown)."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def relations_prompt_hash() -> str:
    """Hash of the prompt file, recorded on every extraction row."""
    prompt_sha = hashlib.sha256(load_relations_prompt().encode("utf-8")).hexdigest()
    return hashlib.sha256(f"relations:{prompt_sha}".encode()).hexdigest()


def load_message_relations_prompt() -> str:
    """Return the message-intake relations prompt text (#607 step 2.3)."""
    return MESSAGE_PROMPT_PATH.read_text(encoding="utf-8")


def load_message_relations_audit_prompt() -> str:
    """Return the message-intake precision audit prompt text (#607 step 2.3)."""
    return MESSAGE_AUDIT_PROMPT_PATH.read_text(encoding="utf-8")


def load_message_relations_gate_prompt() -> str:
    """Return the message-intake Pass 3 gatekeeper prompt text (#607 step 2.3)."""
    return MESSAGE_GATE_PROMPT_PATH.read_text(encoding="utf-8")


def message_relations_prompt_hash() -> str:
    """Combined hash of all three message-intake relation prompts (#607)."""
    combined = (
        load_message_relations_prompt()
        + "\n---\n"
        + load_message_relations_audit_prompt()
        + "\n---\n"
        + load_message_relations_gate_prompt()
    )
    prompt_sha = hashlib.sha256(combined.encode("utf-8")).hexdigest()
    return hashlib.sha256(f"relations_messages:{prompt_sha}".encode()).hexdigest()


def window_indices(source_kind: str, anchor: int) -> tuple[int, ...]:
    """Indices (ascending) of the passages in ``anchor``'s window (plan E1).

    Transcripts window consecutive speaker turns of one exchange (question +
    reply), overlapping by one turn. Every other source windows the anchor
    plus the previous ``WINDOW_PREVIOUS`` passages in full; for PDFs the
    window may span a page break (the page chunks come from ``read_pdf``).
    """
    if source_kind == "transcript":
        return transcript_read.exchange_windows(anchor)
    return pdf_read.passage_windows(anchor, WINDOW_PREVIOUS)


MESSAGE_INTACT_MAX_CHUNKS = 18
MESSAGE_INTACT_MAX_CHARS = 12000
MESSAGE_SPLIT_MAX_CHUNKS = 16
MESSAGE_SPLIT_MAX_CHARS = 8000


def message_windows(
    chunks: list[tuple[str, str, str | None]],
    mentions: dict[str, list[tuple[str, str, str, str]]],
    done: set[str],
) -> list[tuple[str, list[WindowEntry]]]:
    """Group message-source chunks into qualified w3000 windows (#607 steps 2.3–2.4).

    Threads up to 12,000 characters and <= 18 chunks run as one intact window so
    multi-turn conversational context is never chopped mid-thought; oversized
    chains split on chunk boundaries at <= 8,000 characters (<= 16 chunks).
    ``find_quote`` still resolves every accepted quote back to its true 400-token
    ``cmap.chunk.id``.
    """
    entries: list[WindowEntry] = [
        (chunk_id, text, mentions.get(chunk_id, []))
        for chunk_id, text, _kind in chunks
        if text.strip()
    ]
    if not entries:
        return []
    total_chars = sum(len(text) for _cid, text, _m in entries)
    if (
        len(entries) <= MESSAGE_INTACT_MAX_CHUNKS
        and total_chars <= MESSAGE_INTACT_MAX_CHARS
    ):
        groups = [entries]
    else:
        groups = []
        current: list[WindowEntry] = []
        current_chars = 0
        for entry in entries:
            entry_chars = len(entry[1])
            if current and (
                current_chars + entry_chars > MESSAGE_SPLIT_MAX_CHARS
                or len(current) >= MESSAGE_SPLIT_MAX_CHUNKS
            ):
                groups.append(current)
                current = [entry]
                current_chars = entry_chars
            else:
                current.append(entry)
                current_chars += entry_chars
        if current:
            groups.append(current)

    pending: list[tuple[str, list[WindowEntry]]] = []
    for group in groups:
        if all(cid in done for cid, _txt, _m in group):
            continue
        pending.append((group[-1][0], group))
    return pending


PRIOR_CONTEXT_HEADER = (
    "EXISTING MAP CONTEXT (reference only — NEVER copy or quote this block)"
)
PRIOR_CONTEXT_MAX_LINES = 30


def _prior_block(prior_context: str) -> str:
    """The end-of-turn reference block; empty when there is no prior context."""
    if not prior_context.strip():
        return ""
    return f"\n\n{PRIOR_CONTEXT_HEADER}\n{prior_context.strip()}\n"


def _prior_map_contexts(
    windows: dict[str, list[KnownMention]], settings: Any
) -> dict[str, str]:
    """Fetch a snapshot of reference context for all windows in one query."""
    if not settings.brain_relations_prior_context_enabled:
        return {}
    inputs = [
        (window_id, item.mention_id)
        for window_id, known in windows.items()
        for item in known
        if item.mention_id
    ]
    if not inputs:
        return {}
    window_ids, mention_ids = zip(*inputs, strict=True)
    with get_pool(settings).connection() as conn:
        rows = conn.execute(
            "WITH ents AS ("
            "SELECT DISTINCT w.window_id, m.entity_id "
            "FROM unnest(%s::text[], %s::uuid[]) AS w(window_id, mention_id) "
            "JOIN cmap.mention m ON m.id = w.mention_id WHERE m.entity_id IS NOT NULL"
            "), edges AS ("
            "SELECT DISTINCT f.window_id, fe.canonical_name AS source_name, "
            "r.rel_type, te.canonical_name AS target_name "
            "FROM ents f JOIN cmap.mention fm ON fm.entity_id = f.entity_id "
            "JOIN cmap.relation r ON r.from_mention_id = fm.id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "JOIN ents t ON t.window_id = f.window_id AND t.entity_id = tm.entity_id "
            "JOIN cmap.entity fe ON fe.id = fm.entity_id "
            "JOIN cmap.entity te ON te.id = tm.entity_id "
            "JOIN cmap.chunk c ON c.id = r.chunk_id "
            "JOIN cmap.source s ON s.id = c.source_id "
            "WHERE r.status = 'current' AND r.valid_to IS NULL "
            f"AND r.retracted_at IS NULL AND {SHARED_SOURCE_SQL}"
            "), ranked AS ("
            "SELECT *, row_number() OVER (PARTITION BY window_id "
            "ORDER BY source_name, rel_type, target_name) AS position FROM edges"
            ") SELECT window_id, source_name, rel_type, target_name "
            "FROM ranked WHERE position <= %s ORDER BY window_id, position",
            (list(window_ids), list(mention_ids), PRIOR_CONTEXT_MAX_LINES),
        ).fetchall()
    lines: dict[str, list[str]] = {}
    for window_id, a, rel, b in rows:
        lines.setdefault(window_id, []).append(f"- {a} {rel} {b}")
    return {window_id: "\n".join(items) for window_id, items in lines.items()}


def build_prompt(
    chunk_text: str,
    known: list[KnownMention],
    previous_context: str,
    prior_context: str = "",
) -> str:
    """Fill ``prompts/relations.md`` for one window's anchor passage."""
    mentions_json = json.dumps(
        [
            {"key": item.key, "type": item.entity_type, "name": item.name}
            for item in known
        ],
        ensure_ascii=False,
    )
    return (
        load_relations_prompt()
        .replace("{{mentions_json}}", mentions_json)
        .replace("{{previous_context}}", previous_context)
        .replace("{{chunk_text}}", chunk_text)
    ) + _prior_block(prior_context)


def build_message_prompt(
    chunk_text: str,
    known: list[KnownMention],
    previous_context: str,
    prior_context: str = "",
    people_context: str = "",
) -> str:
    """Fill ``prompts/relations_messages.md`` for a message-source window (#607).

    ``people_context`` lists the people of the window's own conversation.
    """
    mentions_json = json.dumps(
        [
            {"key": item.key, "type": item.entity_type, "name": item.name}
            for item in known
        ],
        ensure_ascii=False,
    )
    return (
        load_message_relations_prompt()
        .replace("{{mentions_json}}", mentions_json)
        .replace("{{previous_context}}", previous_context)
        .replace("{{people_context}}", people_context or "(not known)")
        .replace("{{chunk_text}}", chunk_text)
    ) + _prior_block(prior_context)


def build_message_audit_prompt(
    chunk_text: str,
    previous_context: str,
    candidate_payload: dict[str, Any],
) -> str:
    """Fill ``prompts/relations_messages_audit.md`` for Pass 2 verification (#607)."""
    return (
        load_message_relations_audit_prompt()
        .replace("{{previous_context}}", previous_context)
        .replace("{{chunk_text}}", chunk_text)
        .replace(
            "{{candidate_json}}",
            json.dumps(candidate_payload, ensure_ascii=False),
        )
    )


def build_message_gate_prompt(
    chunk_text: str,
    previous_context: str,
    audited_payload: dict[str, Any],
) -> str:
    """Fill ``prompts/relations_messages_gate.md`` for Pass 3 gatekeeping (#607)."""
    return (
        load_message_relations_gate_prompt()
        .replace("{{previous_context}}", previous_context)
        .replace("{{chunk_text}}", chunk_text)
        .replace(
            "{{audited_json}}",
            json.dumps(audited_payload, ensure_ascii=False),
        )
    )


def _post_chat(
    messages: list[dict[str, Any]], settings: Settings, max_tokens: int = MAX_TOKENS
) -> dict[str, Any]:
    """POST one frontier chat-completions request in JSON mode."""
    stage = _ACTIVE_RELATIONS_STAGE.get()
    model = stage_model(settings, stage)
    if model is None:
        raise RelationsError("BRAIN_FRONTIER_MODEL is not set")
    effective_max = (
        TRUNCATION_RETRY_MAX_TOKENS
        if stage == "relations_messages" and max_tokens == MAX_TOKENS
        else max_tokens
    )
    return stage_chat(
        stage,
        messages,
        settings,
        model=model,
        temperature=0,
        max_tokens=effective_max,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=RelationsError,
        label="frontier relations",
    )


def _confidence(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return min(1.0, max(0.0, number))


def _normalize_quote(text: str) -> str:
    """Fold whitespace runs and curly quote marks before quote matching."""
    return re.sub(r"\s+", " ", text.translate(_QUOTE_FOLD)).strip()


def find_quote(window: list[tuple[str, str]], quote: str) -> str | None:
    """Return the id of the chunk holding ``quote``, or None if it is absent.

    An exact substring match is tried first; whitespace/quote-mark-normalised
    matching is tried before declaring a mismatch (plan E1). A quote that only
    matches the joined window (it straddles a chunk boundary) is attributed to
    the chunk where it starts.
    """
    if not quote:
        return None
    for chunk_id, text in window:
        if quote in text:
            return chunk_id
    normalized = _normalize_quote(quote)
    if not normalized:
        return None
    parts = [(chunk_id, _normalize_quote(text)) for chunk_id, text in window]
    for chunk_id, text in parts:
        if normalized in text:
            return chunk_id
    joined = " ".join(text for _chunk_id, text in parts)
    at = joined.find(normalized)
    if at < 0:
        return None
    cursor = 0
    for chunk_id, text in parts:
        if at < cursor + len(text):
            return chunk_id
        cursor += len(text) + 1
    return window[-1][0]


def validate_response(
    window: list[tuple[str, str]],
    known: dict[str, KnownMention],
    payload: dict[str, Any],
) -> tuple[list[Relation], list[NewMention], dict[str, int]]:
    """Keep only relations and new mentions the plan's rules allow.

    ``window`` is ``(chunk_id, text)`` in reading order. A dropped item is
    counted under one reason: ``unknown_type`` (outside the ontology),
    ``truncation`` (a required field is missing — the signature of a reply cut
    off mid-item) or ``quote_mismatch`` (the quote is not in the window).
    """
    drops = dict.fromkeys(DROP_REASONS, 0)
    new_mentions: list[NewMention] = []
    keys = set(known)
    for item in payload.get("new_mentions") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        entity_type = str(item.get("type") or "")
        name = str(item.get("name") or "").strip()
        quote = str(item.get("quote") or "")
        if not key or key in keys:
            continue
        if entity_type not in ENTITY_TYPES:
            drops["unknown_type"] += 1
            continue
        if not name or not quote:
            drops["truncation"] += 1
            continue
        if is_picture_code(name):  # its links go with it: their key is unknown
            continue
        quote_chunk = find_quote(window, quote)
        if quote_chunk is None:
            drops["quote_mismatch"] += 1
            continue
        keys.add(key)
        new_mentions.append(
            NewMention(
                key=key,
                entity_type=entity_type,
                surface_name=name,
                normalized_name=normalize_mention(name, entity_type, quote),
                quote=quote,
                quote_chunk_id=quote_chunk,
            )
        )

    # Reserve all known keys above, but never link to a previously stored picture code.
    keys.difference_update(k for k, m in known.items() if is_picture_code(m.name))
    relations: list[Relation] = []
    for item in payload.get("relations") or []:
        if not isinstance(item, dict):
            continue
        from_key = str(item.get("from") or "")
        to_key = str(item.get("to") or "")
        rel_type = str(item.get("type") or "")
        stance = str(item.get("stance") or "")
        quote = str(item.get("quote") or "")
        description = str(item.get("description") or "").strip()
        description_en = str(item.get("description_en") or "").strip()
        confidence = _confidence(item.get("confidence"))
        if rel_type not in REL_TYPES or stance not in STANCES:
            drops["unknown_type"] += 1
            continue
        if from_key not in keys or to_key not in keys or from_key == to_key:
            continue
        if not quote or confidence is None or not description:
            drops["truncation"] += 1
            continue
        quote_chunk = find_quote(window, quote)
        if quote_chunk is None:
            drops["quote_mismatch"] += 1
            continue
        if stance == "inference":
            confidence = min(confidence, INFERENCE_MAX_CONFIDENCE)
        relations.append(
            Relation(
                from_key=from_key,
                to_key=to_key,
                rel_type=rel_type,
                description=description,
                stance=stance,
                confidence=confidence,
                quote=quote,
                quote_chunk_id=quote_chunk,
                description_en=description_en,
            )
        )
    return relations, new_mentions, drops


class _Counters:
    """Thread-safe usage counters and the per-job frontier cap (plan §11)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.lock = threading.Lock()
        self.usage: dict[str, int] = {}
        self.drops: dict[str, int] = dict.fromkeys(DROP_REASONS, 0)
        # The model whose answers a later version may use (``llm.model_now``).
        self.answers_now = ""

    def bump(self, key: str, amount: int = 1) -> None:
        with self.lock:
            self.usage[key] = self.usage.get(key, 0) + amount

    def drop(self, reason: str, amount: int = 1) -> None:
        with self.lock:
            self.drops[reason] = self.drops.get(reason, 0) + amount

    def take_frontier_call(self) -> None:
        cap = self.settings.brain_max_frontier_calls_per_job
        if cap is None:
            cap = DEFAULT_MAX_FRONTIER_CALLS
        with self.lock:
            used = self.usage.get("frontier_calls", 0)
            if used >= cap:
                raise FrontierCapReached(
                    f"BRAIN_MAX_FRONTIER_CALLS_PER_JOB cap of {cap} reached; "
                    "rerun the relations job to resume (finished chunks are skipped)"
                )
            self.usage["frontier_calls"] = used + 1


class _IdentityIndex:
    """Identities already written, so overlapping windows never duplicate.

    Seeded from the database at job start (a resumed job must not re-find what
    an earlier run stored) and then claimed under a lock per write.
    """

    def __init__(
        self, seen: set[tuple], stale: dict[str, list[str]] | None = None
    ) -> None:
        self._lock = threading.Lock()
        self._seen = seen
        # Relation ids an earlier prompt left on each chunk. They stay until
        # the chunk's replacement is saved (#1962).
        self.stale = stale or {}

    def claim(self, identity: tuple) -> bool:
        with self._lock:
            if identity in self._seen:
                return False
            self._seen.add(identity)
            return True

    def release(self, identities: list[tuple]) -> None:
        """Take back claims whose rows were never committed."""
        with self._lock:
            self._seen.difference_update(identities)


def _call_model(prompt: str, counters: _Counters) -> dict[str, Any]:
    """Run one relations prompt and return the parsed JSON object."""
    messages = [{"role": "user", "content": prompt}]
    counters.take_frontier_call()
    body = _post_chat(messages, counters.settings)
    if (
        _finish_reason(body) == "length"
        and _ACTIVE_RELATIONS_STAGE.get() != "relations_messages"
    ):
        # Dense chunks can need more than MAX_TOKENS; retry once with a larger
        # budget before falling back to item-wise salvage (issue #365).
        # relations_messages already sends TRUNCATION_RETRY_MAX_TOKENS on call 1.
        counters.bump("frontier_truncation_retries")
        counters.take_frontier_call()
        _bump_usage(body, counters)
        body = _post_chat(messages, counters.settings, TRUNCATION_RETRY_MAX_TOKENS)
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RelationsError(
            "frontier relations response has no message content"
        ) from exc
    if isinstance(content, list):
        # Some providers return content as a list of text blocks.
        content = "".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str) or not content:
        raise RelationsError("frontier relations message content is not text")
    if _finish_reason(body) == "length":
        counters.bump("frontier_truncated")
    _bump_usage(body, counters)
    parsed = parse_relations_json(content)
    if not counters.answers_now:  # only message answers are used again
        return parsed
    seat = stage_model(counters.settings, _ACTIVE_RELATIONS_STAGE.get()) or ""
    return reuse.Reply(
        parsed,
        reuse.answered_by(body, seat),
        "truncated" not in parsed and reuse.is_whole(body, seat, counters.answers_now),
    )


def _finish_reason(body: dict[str, Any]) -> Any:
    choices = body.get("choices") or [{}]
    first = choices[0] if isinstance(choices[0], dict) else {}
    return first.get("finish_reason")


def _bump_usage(body: dict[str, Any], counters: _Counters) -> None:
    reported = body.get("usage") or {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = reported.get(name)
        if isinstance(value, int):
            counters.bump(
                f"frontier_{name}" if name != "total_tokens" else "frontier_tokens",
                value,
            )


def parse_relations_json(content: str) -> dict[str, Any]:
    """Parse the model's JSON object, tolerating prose, a fence or truncation.

    A response cut off at ``max_tokens`` keeps every relation and new mention
    that arrived complete; the cut-off tail is dropped.
    """
    start, end = content.find("{"), content.rfind("}")
    if 0 <= start < end:
        try:
            # strict=False: quotes copied from spreadsheets carry raw tabs.
            value = json.loads(content[start : end + 1], strict=False)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict):
            return value
    salvaged = {
        "relations": _complete_items(content, "relations"),
        "new_mentions": _complete_items(content, "new_mentions"),
        "truncated": True,
    }
    if not salvaged["relations"] and not salvaged["new_mentions"]:
        raise RelationsError(f"relations response is not JSON: {content[:300]!r}")
    return salvaged


def _complete_items(content: str, name: str) -> list[Any]:
    """Return the complete values of array ``name`` in possibly cut-off JSON."""
    match = re.search(rf'"{name}"\s*:\s*\[', content)
    if match is None:
        return []
    decoder = json.JSONDecoder(strict=False)
    items: list[Any] = []
    index = match.end()
    while True:
        while index < len(content) and content[index] in " \t\r\n,":
            index += 1
        if index >= len(content):
            return items
        try:
            item, index = decoder.raw_decode(content, index)
        except json.JSONDecodeError:
            return items
        items.append(item)


def known_mentions(window: list[WindowEntry]) -> list[KnownMention]:
    """Key a window's mentions ``m1..mN`` for the prompt.

    The anchor chunk (the window's last entry) is keyed first in reading order
    within its text, then the earlier chunks in reading order — so the anchor's
    own keys match a single-passage extraction and the earlier chunks' keys let
    both relation ends come from anywhere in the window. One key per distinct
    ``(entity_type, surface)``: the earliest entry in that key order keeps its
    mention row. ``mentions`` holds
    ``(mention_id, entity_type, surface_name, normalized_name)``.
    """
    result: list[KnownMention] = []
    seen: set[tuple[str, str]] = set()
    for chunk_id, text, mentions in [window[-1], *window[:-1]]:
        del chunk_id
        folded = text.casefold()
        positioned: list[tuple[int, str, str, str, str]] = []
        for mention_id, entity_type, surface, normalized in mentions:
            marker = (entity_type, surface.casefold())
            if marker in seen:
                continue
            at = folded.find(surface.casefold())
            positioned.append(
                (
                    at if at >= 0 else len(text),
                    entity_type,
                    surface,
                    normalized,
                    mention_id,
                )
            )
        positioned.sort()
        for _at, entity_type, surface, normalized, mention_id in positioned:
            marker = (entity_type, surface.casefold())
            if marker in seen:
                continue
            seen.add(marker)
            result.append(
                KnownMention(
                    key=f"m{len(result) + 1}",
                    mention_id=mention_id,
                    entity_type=entity_type,
                    name=surface,
                    normalized_name=normalized,
                )
            )
    return result


def _load_chunks(source_id: str) -> tuple[str, list[tuple[str, str, str | None]]]:
    """Return ``(source kind, (chunk_id, text, passage_kind) rows in order)``."""
    with get_pool().connection() as conn:
        source_row = conn.execute(
            "SELECT kind FROM cmap.source WHERE id = %s", (source_id,)
        ).fetchone()
        rows = conn.execute(
            f"SELECT id, text, {PASSAGE_KIND_SQL}, locator FROM cmap.chunk c "
            "WHERE source_id = %s ORDER BY ordinal",
            (source_id,),
        ).fetchall()
    # The passages of a large table the map does not read (#1922).
    skip = plan_table([(str(row[0]), str(row[1]), row[3]) for row in rows]).skip
    rows = [row for row in rows if str(row[0]) not in skip]
    kind = str(source_row[0]) if source_row else ""
    return kind, [(str(row[0]), str(row[1]), row[2]) for row in rows]


def _load_mentions(source_id: str) -> dict[str, list[tuple[str, str, str, str]]]:
    """Each chunk's mentions as ``(mention_id, entity_type, surface, normalized)``."""
    # Match the complementary partial indexes in 074 and 082. Only long
    # names need a heap read. All three text columns are NOT NULL.
    select = (
        "SELECT m.chunk_id, m.id, m.entity_type, m.surface_name, m.normalized_name "
        "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE c.source_id = %s AND octet_length(m.entity_type) + "
        "octet_length(m.surface_name) + octet_length(m.normalized_name) "
    )
    with get_pool().connection() as conn:
        rows = conn.execute(
            select + "<= 2400 UNION ALL " + select + "> 2400",
            (source_id, source_id),
        ).fetchall()
    by_chunk: dict[str, list[tuple[str, str, str, str]]] = {}
    for chunk_id, mention_id, entity_type, surface, normalized in rows:
        by_chunk.setdefault(str(chunk_id), []).append(
            (str(mention_id), str(entity_type), str(surface), str(normalized))
        )
    return by_chunk


def _load_done(source_id: str, prompt_hash: str) -> set[str]:
    """Chunks that already have a relations row for the current prompt hash."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT e.chunk_id FROM cmap.extraction e "
            "JOIN cmap.chunk c ON c.id = e.chunk_id "
            "WHERE c.source_id = %s AND e.stage = 'relations' AND e.prompt_hash = %s",
            (source_id, prompt_hash),
        ).fetchall()
    return {str(row[0]) for row in rows}


def _relation_identity(by_key: dict[str, Any], relation: Relation) -> tuple:
    """Stable identity of one relation finding, shared by overlapping windows.

    Two windows find the same relation when the same named things are linked
    with the same type and the same verbatim quote — regardless of which
    mention rows (the anchor's or a neighbour's) the keys resolved to.
    """
    frm = by_key[relation.from_key]
    to = by_key[relation.to_key]
    return (
        frm.entity_type,
        frm.normalized_name,
        to.entity_type,
        to.normalized_name,
        relation.rel_type,
        relation.quote,
    )


def _mention_identity(mention: NewMention) -> tuple:
    return (
        mention.quote_chunk_id,
        mention.entity_type,
        mention.normalized_name,
        mention.quote,
    )


def _load_identity_index(
    source_id: str, done: set[str], prompt_hash: str
) -> _IdentityIndex:
    """Seed the dedupe index with what this source holds under the current prompt.

    Relations an earlier prompt left on chunks still to be read are listed as
    stale instead, so the fresh finding is stored even when it is identical.
    """
    seen: set[tuple] = set()
    stale: dict[str, list[str]] = {}
    with get_pool().connection() as conn:
        # A finished window can keep its finding on a neighbouring chunk that is
        # not finished itself; the window's row names it by id, or in rows from
        # before ids were kept, by the type and quote in the stored answer.
        current_ids = {
            row[0]
            for row in conn.execute(
                "SELECT jsonb_array_elements_text(e.payload->'relation_ids') "
                "FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
                "WHERE c.source_id = %s AND e.stage = 'relations' AND e.prompt_hash = %s",
                (source_id, prompt_hash),
            ).fetchall()
        }
        current = {
            (str(row[0]), str(row[1]))
            for row in conn.execute(
                "SELECT item->>'type', item->>'quote' FROM cmap.extraction e "
                "JOIN cmap.chunk c ON c.id = e.chunk_id "
                "CROSS JOIN LATERAL jsonb_array_elements("
                " CASE WHEN jsonb_typeof(e.payload->'relations') = 'array' "
                " THEN e.payload->'relations' ELSE '[]'::jsonb END) item "
                "WHERE c.source_id = %s AND e.stage = 'relations' AND e.prompt_hash = %s "
                "AND NOT e.payload ? 'relation_ids'",
                (source_id, prompt_hash),
            ).fetchall()
        }
        rows = conn.execute(
            "SELECT fm.entity_type, fm.normalized_name, tm.entity_type, tm.normalized_name, "
            "cmap.relation.rel_type, cmap.relation.quote, "
            "cmap.relation.id::text, cmap.relation.chunk_id::text, "
            # Step 2.1: deterministic structured relations are not model output;
            # their own mapper replaces them, a new relations prompt never does.
            f"{deterministic_relation_ids_sql()} "
            "FROM cmap.relation JOIN cmap.chunk c ON c.id = cmap.relation.chunk_id "
            "JOIN cmap.mention fm ON fm.id = cmap.relation.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = cmap.relation.to_mention_id "
            "WHERE c.source_id = %s",
            (source_id,),
        ).fetchall()
        for *identity, relation_id, chunk_id, from_model in rows:
            if (
                from_model
                and chunk_id not in done
                and relation_id not in current_ids
                and tuple(identity[4:]) not in current
            ):
                stale.setdefault(chunk_id, []).append(relation_id)
            else:
                seen.add(tuple(str(value) for value in identity))
        rows = conn.execute(
            "SELECT m.chunk_id, m.entity_type, m.normalized_name, m.quote "
            "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
            "WHERE c.source_id = %s",
            (source_id,),
        ).fetchall()
        for row in rows:
            seen.add(tuple(str(value) for value in row))
    return _IdentityIndex(seen, stale)


def _still_current(source_id: str, generation: tuple[str | None]) -> bool:
    """False once a reread or retraction has replaced the chunks this job loaded."""
    with get_pool().connection() as conn:
        return lock_source_generation(conn, source_id, generation[0])


def _drop_stale(claimed: _IdentityIndex | None) -> None:
    """Drop what an earlier prompt left once every chunk has its replacement (#1962)."""
    ids = [rid for left in claimed.stale.values() for rid in left] if claimed else []
    if not ids:
        return
    with get_pool().connection() as conn:
        conn.execute("DELETE FROM cmap.relation WHERE id = ANY(%s::uuid[])", (ids,))
        conn.commit()


def _write_result(
    result: ChunkResult, prompt_hash: str, model: str, claimed: _IdentityIndex
) -> None:
    """Write one window's new mentions, relations and raw response together.

    Every relation row carries the quote's true chunk id. Identities already
    claimed (this job or a previous run) are skipped, so overlapping windows
    store one finding once. The covered chunks' relations from an earlier
    prompt go in the same transaction, never before (#1962).
    """
    mine: list[tuple] = []

    def claim(identity: tuple) -> bool:
        if claimed.claim(identity):
            mine.append(identity)
            return True
        return False

    try:
        _write_claimed(result, prompt_hash, model, claimed, claim)
    except reuse.DonorGoneError:
        claimed.release(mine)  # the fresh answer may find the same
        raise


def _write_claimed(
    result: ChunkResult,
    prompt_hash: str,
    model: str,
    claimed: _IdentityIndex,
    claim: Callable[[tuple], bool],
) -> None:
    """``_write_result`` with the claims it makes counted by ``claim``."""
    ids = {key: item.mention_id for key, item in result.known.items()}
    by_key: dict[str, Any] = dict(result.known)
    with get_pool().connection() as conn:
        covered = result.covered_chunk_ids or (result.chunk_id,)
        for cid in covered:
            conn.execute(
                "DELETE FROM cmap.extraction WHERE chunk_id = %s AND stage = 'relations' "
                "AND prompt_hash <> %s",
                (cid, prompt_hash),
            )
        old_ids = [rid for cid in covered for rid in claimed.stale.get(cid, ())]
        if old_ids:
            conn.execute(
                "DELETE FROM cmap.relation WHERE id = ANY(%s::uuid[])", (old_ids,)
            )
        for mention in result.new_mentions:
            by_key[mention.key] = mention
            if claim(_mention_identity(mention)):
                row = conn.execute(
                    "INSERT INTO cmap.mention "
                    "(chunk_id, entity_type, surface_name, normalized_name, quote, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s::vector) RETURNING id",
                    (
                        mention.quote_chunk_id,
                        mention.entity_type,
                        mention.surface_name,
                        mention.normalized_name,
                        mention.quote,
                        vector_literal(mention.vector)
                        if mention.vector is not None
                        else None,
                    ),
                ).fetchone()
                assert row is not None
                ids[mention.key] = str(row[0])
            else:
                existing = conn.execute(
                    "SELECT id FROM cmap.mention WHERE chunk_id = %s AND entity_type = %s "
                    "AND normalized_name = %s AND quote = %s",
                    (
                        mention.quote_chunk_id,
                        mention.entity_type,
                        mention.normalized_name,
                        mention.quote,
                    ),
                ).fetchone()
                ids[mention.key] = str(existing[0]) if existing else None
        relation_ids: list[str] = []
        # Every fact and name the answer stands on, also those another window wrote.
        # One that cannot be named (its window is not saved yet) spoils the answer
        # for later versions: nobody could see it was taken back.
        facts: list[str | None] = []
        names = [ids[mention.key] for mention in result.new_mentions]
        for relation in result.relations:
            from_id = ids.get(relation.from_key)
            to_id = ids.get(relation.to_key)
            if from_id is None or to_id is None:
                facts.append(None)
                continue
            identity = _relation_identity(by_key, relation)
            if not claim(identity):
                if result.reply:
                    facts.append(_written_fact(conn, result.chunk_id, identity))
                continue
            stored = conn.execute(
                "INSERT INTO cmap.relation "
                "(chunk_id, from_mention_id, to_mention_id, rel_type, description, "
                "stance, confidence, quote) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id::text",
                (
                    relation.quote_chunk_id,
                    from_id,
                    to_id,
                    relation.rel_type,
                    relation.description,
                    relation.stance,
                    relation.confidence,
                    relation.quote,
                ),
            ).fetchone()
            assert stored is not None
            relation_ids.append(stored[0])
            facts.append(stored[0])
        reply = {}
        if result.reply and None not in [*facts, *names]:
            reply = {**result.reply, "passages": list(covered), "facts": facts, "names": names}
        for cid in covered:
            clear_chunk_failure(conn, cid, "relations")
            marker_payload = (
                {**result.payload, "relation_ids": relation_ids, **reply}
                if cid == result.chunk_id
                else {"grouped_into": result.chunk_id}
            )
            conn.execute(
                "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
                "VALUES (%s, 'relations', %s, %s, %s) "
                "ON CONFLICT (chunk_id, stage, prompt_hash) DO NOTHING",
                (cid, prompt_hash, result.model or model, Json(marker_payload)),
            )
        if result.confirm is not None:
            result.confirm(conn)
        conn.commit()
    for cid in covered:
        claimed.stale.pop(cid, None)


def _written_fact(conn: Any, chunk_id: str, identity: tuple) -> str | None:
    """The id of a fact that this source already holds, or None while it is not saved."""
    row = conn.execute(
        "SELECT r.id::text FROM cmap.chunk n JOIN cmap.chunk c ON c.source_id = n.source_id "
        "JOIN cmap.relation r ON r.chunk_id = c.id "
        "JOIN cmap.mention f ON f.id = r.from_mention_id "
        "JOIN cmap.mention t ON t.id = r.to_mention_id "
        "WHERE n.id = %s AND f.entity_type = %s AND f.normalized_name = %s "
        "AND t.entity_type = %s AND t.normalized_name = %s AND r.rel_type = %s "
        "AND r.quote = %s LIMIT 1",
        (chunk_id, *identity),
    ).fetchone()
    return row[0] if row else None


def _embed_new_mentions(result: ChunkResult, counters: _Counters) -> None:
    """Embed ``surface_name — quote`` for each new mention (as step 4 does)."""
    if not result.new_mentions:
        return
    texts = [f"{item.surface_name} — {item.quote}" for item in result.new_mentions]
    vectors = embed_texts(texts, counters.settings, counters.usage)
    for mention, vector in zip(result.new_mentions, vectors, strict=True):
        mention.vector = vector


def _record_drop_reasons(
    source_id: str,
    drops: dict[str, int],
    resuming: bool,
    *,
    generation: tuple[str | None],
) -> None:
    """Store the run's drop-reason counts under ``read_notes`` (plan E1).

    A resumed run (some anchors were already done) adds to the counts already
    there; a fresh run (a new prompt hash, or a new source) replaces them.
    """
    with get_pool().connection() as conn:
        if not lock_source_generation(conn, source_id, generation[0]):
            return
        row = conn.execute(
            "SELECT read_notes FROM cmap.source WHERE id = %s", (source_id,)
        ).fetchone()
        notes = dict(row[0] or {}) if row else {}
        previous = notes.get("drop_reasons") or {}
        counts: dict[str, int] = {}
        for reason in DROP_REASONS:
            prior = int(previous.get(reason) or 0) if resuming else 0
            counts[reason] = prior + int(drops.get(reason) or 0)
        notes["drop_reasons"] = counts
        conn.execute(
            "UPDATE cmap.source SET read_notes = %s WHERE id = %s",
            (Json(notes), source_id),
        )
        conn.commit()


def _people_context(source_id: str) -> str:
    """R1.1: sender, recipients, their jobs and side for a message source."""
    try:
        from brain.resolve.parties import people_context_for_source

        with get_pool().connection() as conn:
            return people_context_for_source(conn, source_id)
    except Exception as exc:  # noqa: BLE001 - context is help, never a blocker
        logger.warning("people context unavailable for %s: %s", source_id, exc)
        return ""


def _source_origin(source_id: str) -> str | None:
    """Return ``cmap.source.origin`` (set on #607 message-intake sources)."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT origin FROM cmap.source WHERE id = %s",
            (source_id,),
        ).fetchone()
    return str(row[0]) if row and row[0] else None


_NON_SPEAKER_COLON_LABELS = frozenset(
    {
        "task name",
        "list",
        "status",
        "assignee",
        "assignees",
        "due date",
        "dependencies",
        "priority",
        "reminder",
        "note",
        "notes",
        "subject",
        "action",
        "update",
        "summary",
        "warning",
        "blocker",
        "issue",
        "url",
        "link",
        "http",
        "https",
        "re",
        "fw",
        "fwd",
    }
)


def _clean_message_quote(window_pairs: list[tuple[str, str]], quote: str) -> str:
    """Strip an accidental leading ``Speaker: `` prefix and recover exact turn substring."""
    q = (quote or "").strip()
    if not q:
        return ""
    q_in_window = any(q in text for _cid, text in window_pairs)
    first_line = q.split("\n", 1)[0]
    if q_in_window and ":" not in first_line:
        return q
    # Strip leading speaker label only when it opens a turn (or was prepended by the model).
    if ":" in first_line:
        prefix, after = q.split(":", 1)
        body = after.strip()
        speaker = prefix.strip()
        if (
            body
            and "\n" not in prefix
            and 1 <= len(speaker.split()) <= 6
            and speaker.casefold() not in _NON_SPEAKER_COLON_LABELS
        ):
            if q_in_window:
                pat = rf"(?:^|\n){re.escape(speaker)}:\s*{re.escape(body)}"
                if any(re.search(pat, text) for _cid, text in window_pairs):
                    return body
                return q
            if any(body in text for _cid, text in window_pairs):
                return body
    if q_in_window:
        return q
    nq = _normalize_quote(q)
    if nq:
        parts = [re.escape(tok) for tok in nq.split()]
        if parts:
            pat = r"\s+".join(parts)
            for _cid, text in window_pairs:
                m = re.search(pat, text)
                if m:
                    return m.group(0)
    return q


def _merge_message_new_mentions(*groups: Any) -> list[dict[str, Any]]:
    """Carry ``new_mentions`` keys forward across Pass 1 -> Pass 2 -> Pass 3 (#607).

    Later passes often keep relations referencing ``x1``/``x2`` emitted in Pass 1
    while returning ``"new_mentions": []`` when no extra entities were added.
    Later non-empty fields override earlier ones for the same key.
    """
    by_key: dict[str, dict[str, Any]] = {}
    for group in groups:
        for item in group or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            if not key:
                continue
            if key not in by_key:
                by_key[key] = dict(item)
            else:
                merged = dict(by_key[key])
                for field_name, val in item.items():
                    if val not in (None, ""):
                        merged[field_name] = val
                by_key[key] = merged
    return list(by_key.values())


def _sanitize_message_payload(
    window_pairs: list[tuple[str, str]],
    known: dict[str, KnownMention],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Enforce message-intake ontology and single-turn quote rules (#607)."""
    entity_types: dict[str, str] = {k: m.entity_type for k, m in known.items()}
    raw_rels = [r for r in (payload.get("relations") or []) if isinstance(r, dict)]
    fallback_quotes_by_key: dict[str, str] = {}
    for rel in raw_rels:
        rq = _clean_message_quote(window_pairs, str(rel.get("quote") or ""))
        if not rq:
            continue
        for end_key in (str(rel.get("from") or ""), str(rel.get("to") or "")):
            if end_key and end_key not in fallback_quotes_by_key:
                fallback_quotes_by_key[end_key] = rq

    clean_nms: list[dict[str, Any]] = []
    for nm in _merge_message_new_mentions(payload.get("new_mentions")):
        item = dict(nm)
        key = str(item.get("key") or "").strip()
        item["key"] = key
        raw_quote = str(item.get("quote") or "").strip()
        cleaned_q = _clean_message_quote(window_pairs, raw_quote)
        if not cleaned_q and key in fallback_quotes_by_key:
            cleaned_q = fallback_quotes_by_key[key]
        item["quote"] = cleaned_q
        etype = str(item.get("type") or "").strip()
        if etype not in ENTITY_TYPES:
            etype = "Artifact"
        item["type"] = etype
        if key:
            entity_types[key] = etype
        clean_nms.append(item)

    clean_rels: list[dict[str, Any]] = []
    for rel in raw_rels:
        item = dict(rel)
        item["quote"] = _clean_message_quote(window_pairs, str(item.get("quote") or ""))
        rtype = str(item.get("type") or "").strip()
        if rtype == "MENTIONS" or rtype not in REL_TYPES:
            item["type"] = "APPLIES_TO"
            rtype = "APPLIES_TO"
        stance = str(item.get("stance") or "").strip()
        if stance == "inference" or stance not in STANCES:
            item["stance"] = "report"
        if _confidence(item.get("confidence")) is None:
            item["confidence"] = 0.9
        fk = str(item.get("from") or "")
        tk = str(item.get("to") or "")
        if (
            rtype == "APPLIES_TO"
            and entity_types.get(fk) == "Person"
            and entity_types.get(tk) == "Person"
        ):
            continue
        clean_rels.append(item)
    return {"relations": clean_rels, "new_mentions": clean_nms}


def _call_with_retries(
    prompt: str,
    chunk_id: str,
    counters: _Counters,
    call: Callable[[str, _Counters], Any] | None = None,
) -> Any:
    for attempt in range(1, CALL_ATTEMPTS + 1):
        try:
            return (call or _call_model)(prompt, counters)
        except FrontierCapReached:
            raise
        except (RelationsError, httpx.HTTPError) as exc:
            if is_non_retryable_exception(exc) or _is_billing_error(exc):
                raise
            if attempt == CALL_ATTEMPTS:
                raise
            logger.warning(
                "relations call failed (%s); retrying chunk %s", exc, chunk_id
            )
            time.sleep(read_state.BACKOFF_SECONDS * 2 ** (attempt - 1))
    return {}


def _process_window(
    chunk_id: str,
    window: list[WindowEntry],
    counters: _Counters,
    *,
    message_mode: bool = False,
    prior_context: str = "",
    people_context: str = "",
) -> ChunkResult:
    """Ask the model for one window's relations and validate them."""
    known = known_mentions(window)
    window_pairs = [(cid, text) for cid, text, _mentions in window]
    by_key = {item.key: item for item in known}
    if message_mode:
        anchor_text = "\n\n".join(text for _cid, text, _mentions in window)
        previous_context = ""
        prompt = build_message_prompt(
            anchor_text, known, previous_context, prior_context, people_context
        )
        first_payload = _call_with_retries(prompt, chunk_id, counters)
        replies = [first_payload]
        audit_prompt = build_message_audit_prompt(
            anchor_text, previous_context, first_payload
        )
        audited = _call_with_retries(audit_prompt, chunk_id, counters)
        replies.append(audited)
        audited_rels = list(audited.get("relations") or [])
        base_nms = _merge_message_new_mentions(
            first_payload.get("new_mentions"),
            audited.get("new_mentions"),
        )
        if audited_rels:
            gated_rels: list[Any] = []
            slice_nms: list[Any] = []
            for start in range(0, len(audited_rels), 25):
                sub_audited = {
                    "relations": audited_rels[start : start + 25],
                    "new_mentions": base_nms,
                }
                gate_prompt = build_message_gate_prompt(
                    anchor_text, previous_context, sub_audited
                )
                sub_gated = _call_with_retries(gate_prompt, chunk_id, counters)
                replies.append(sub_gated)
                gated_rels.extend(sub_gated.get("relations") or [])
                slice_nms.extend(sub_gated.get("new_mentions") or [])
            gated = {
                "relations": gated_rels,
                "new_mentions": _merge_message_new_mentions(base_nms, slice_nms),
            }
        else:
            gated = {"relations": [], "new_mentions": base_nms}
        return _message_result(
            chunk_id, window_pairs, by_key, gated, counters,
            model=_models(replies), reply=_kept_reply(prompt, gated, replies, counters),
        )
    else:
        anchor_text = window[-1][1]
        previous_context = "\n\n".join(text for _cid, text, _mentions in window[:-1])
        prompt = build_prompt(anchor_text, known, previous_context, prior_context)
        payload = _call_with_retries(prompt, chunk_id, counters)
        covered = (chunk_id,)
    relations, new_mentions, drops = validate_response(window_pairs, by_key, payload)
    for reason, amount in drops.items():
        counters.drop(reason, amount)
    return ChunkResult(
        chunk_id=chunk_id,
        known=by_key,
        payload=payload,
        relations=relations,
        new_mentions=new_mentions,
        covered_chunk_ids=covered,
    )


def _message_result(
    chunk_id: str,
    pairs: list[tuple[str, str]],
    by_key: dict[str, KnownMention],
    answer: dict[str, Any],
    counters: _Counters,
    **kept: Any,
) -> ChunkResult:
    """Check the final answer about one message window, new or stored."""
    payload = _sanitize_message_payload(pairs, by_key, answer)
    relations, new_mentions, drops = validate_response(pairs, by_key, payload)
    for reason, amount in drops.items():
        counters.drop(reason, amount)
    return ChunkResult(
        chunk_id=chunk_id,
        known=by_key,
        payload=payload,
        relations=relations,
        new_mentions=new_mentions,
        covered_chunk_ids=tuple(cid for cid, _text in pairs),
        **kept,
    )


def _message_question(prompt: str, now: str) -> str:
    """The fingerprint of a message window: the first prompt holds all that is sent.

    The later passes add only their instructions and the replies before them.
    """
    return reuse.question(
        now,
        [prompt, load_message_relations_audit_prompt(), load_message_relations_gate_prompt()],
    )


def _models(replies: list[Any]) -> str:
    """Who answered the passes of one window; more than one when a stand-in helped."""
    return " + ".join(dict.fromkeys(by for r in replies if (by := getattr(r, "by", ""))))


def _kept_reply(
    prompt: str, answer: dict[str, Any], replies: list[Any], counters: _Counters
) -> dict[str, Any]:
    """What a later version needs, or nothing when a pass was not whole."""
    if not all(
        getattr(reply, "whole", False) and isinstance(reply.get("relations"), list)
        for reply in replies
    ):
        return {}
    return {"question": _message_question(prompt, counters.answers_now), "answer": answer}


def _bump_batch_usage(usage: dict[str, int], counters: _Counters) -> None:
    if usage.get("prompt_tokens"):
        counters.bump("frontier_prompt_tokens", int(usage["prompt_tokens"]))
    if usage.get("completion_tokens"):
        counters.bump("frontier_completion_tokens", int(usage["completion_tokens"]))
    if usage.get("cached_tokens"):
        counters.bump("frontier_cached_tokens", int(usage["cached_tokens"]))
    if usage.get("total_tokens"):
        counters.bump("frontier_tokens", int(usage["total_tokens"]))


def _bump_round_usage(results: dict[str, BatchResult], counters: _Counters) -> None:
    """Count a whole round's tokens: a refusal on one item aborts the rest (#1302)."""
    for res in results.values():
        _bump_batch_usage(res.usage, counters)


def _skip_slow_window(
    res: BatchResult, cid: str, failed_ids: set[str], round_no: int
) -> bool:
    """Give up a window whose flex call ran past its deadline (#768).

    A call still rate limited after its shared backoff is skipped the same
    way: the inline fallback took 90-180 s per call and stalled bundles.
    Retrying it inline would hold the whole bundle again, so it is recorded
    as a failed passage for the retry sweep and the rest of the bundle lands.
    """
    err = res.error or ""
    rate_limited = err.startswith("flex HTTP 429") and not is_credit_exhausted(err)
    if err != FLEX_DEADLINE_ERROR and not rate_limited:
        return False
    failed_ids.add(cid)
    logger.warning("relations chunk %s skipped in Pass %d: %s", cid, round_no, err[:60])
    record_chunk_failure(cid, "relations", f"skipped: {err[:60]} in Pass {round_no}")
    return True


@dataclass
class _PreparedWindow:
    """One message window as its three prompts need it."""

    anchor_text: str
    known: list[KnownMention]
    pairs: list[tuple[str, str]]
    by_key: dict[str, KnownMention]
    prompt: str = ""
    replies: list[Any] = field(default_factory=list)


@dataclass
class _BundleRun:
    """What the three rounds of one message bundle share."""

    model: str
    settings: Settings
    counters: _Counters
    windows: dict[str, list[WindowEntry]]
    # The people of each window's own conversation: a bundle mixes conversations.
    people: dict[str, str]
    prep: dict[str, _PreparedWindow] = field(default_factory=dict)
    failed_ids: set[str] = field(default_factory=set)
    cap_error: FrontierCapReached | None = None
    # The direct account refused for credit: later rounds go one by one.
    credit_out: bool = False


def _accept_reply(
    run: _BundleRun,
    res: BatchResult | None,
    cid: str,
    round_no: int,
    retry: Callable[[], Any],
) -> Any | None:
    """One passage's usable reply in a round, or None when there is none.

    ``res`` is None when the round skipped the batch, so only the single retry
    is left. Without a reply the passage either joined ``run.failed_ids`` or
    hit the spending limit (``run.cap_error``) and waits for the next run.
    A refusal for credit is looked for first: it ends the job, whatever else is
    wrong with this passage.
    """
    replies = run.prep[cid].replies
    if res is not None:
        if res.status == "ok" and res.payload is not None:
            whole = "truncated" not in res.payload and (
                _norm_model(run.model) == _norm_model(run.counters.answers_now)
            )
            replies.append(reuse.Reply(res.payload, run.model, whole))
            return replies[-1]
        _raise_if_batch_billing_error(res, model=run.model, settings=run.settings)
        if (
            res.error
            and is_credit_exhausted(res.error)
            and has_credit_fallback(run.model, run.settings)
        ):
            run.credit_out = True
        # Only round 3 asks about one passage more than once (its slices).
        if cid in run.failed_ids or _skip_slow_window(
            res, cid, run.failed_ids, round_no
        ):
            return None
    try:
        replies.append(retry())
        return replies[-1]
    except FrontierCapReached as exc:
        run.cap_error = exc
    except Exception as exc:  # noqa: BLE001
        _raise_if_billing_error(exc)
        if cid not in run.failed_ids:
            run.failed_ids.add(cid)
            logger.warning(
                "relations chunk %s failed in Pass %d: %s", cid, round_no, exc
            )
            record_chunk_failure(cid, "relations", str(exc))
    return None


def _start_bundle(run: _BundleRun) -> list[str]:
    """Count the first call of every window that fits the limit; return their ids."""
    active_ids: list[str] = []
    for chunk_id in run.windows:
        try:
            run.counters.take_frontier_call()
        except FrontierCapReached as exc:
            run.cap_error = exc
            break
        active_ids.append(chunk_id)
    for cid in active_ids:
        win = run.windows[cid]
        known = known_mentions(win)
        run.prep[cid] = _PreparedWindow(
            anchor_text="\n\n".join(text for _c, text, _m in win),
            known=known,
            pairs=[(c, text) for c, text, _m in win],
            by_key={item.key: item for item in known},
        )
    return active_ids


def _draft_round(
    run: _BundleRun, active_ids: list[str]
) -> dict[str, dict[str, Any]] | None:
    """Pass 1: draft payloads per window, or None when the whole batch failed."""
    counters = run.counters
    prior = _prior_map_contexts(
        {cid: item.known for cid, item in run.prep.items()}, run.settings
    )
    items = [
        BatchItem(
            custom_id=cid,
            prompt=build_message_prompt(
                run.prep[cid].anchor_text,
                run.prep[cid].known,
                "",
                prior.get(cid, ""),
                run.people[cid],
            ),
            max_output_tokens=TRUNCATION_RETRY_MAX_TOKENS,
            stage="relations_messages",
        )
        for cid in active_ids
    ]
    for item in items:
        run.prep[item.custom_id].prompt = item.prompt
    try:
        out = _message_model_call(run.model, items, settings=run.settings)
        counters.bump("batch_rounds")
        _bump_round_usage(out, counters)
    except BatchError as exc:
        logger.warning(
            "message relations Pass 1 batch failed (%s); falling back to sync", exc
        )
        counters.bump("frontier_calls", -len(active_ids))
        return None

    drafts: dict[str, dict[str, Any]] = {}
    for item in items:
        cid = item.custom_id
        reply = _accept_reply(
            run,
            out[cid],
            cid,
            1,
            partial(_call_with_retries, item.prompt, cid, counters),
        )
        if reply is not None:
            drafts[cid] = reply
    return drafts


def _audit_round(
    run: _BundleRun, drafts: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]] | None:
    """Pass 2: audited payloads per window, or None when the whole batch failed."""
    counters = run.counters
    items: list[BatchItem] = []
    for cid, draft in drafts.items():
        try:
            counters.take_frontier_call()
        except FrontierCapReached as exc:
            run.cap_error = exc
            break
        items.append(
            BatchItem(
                custom_id=cid,
                prompt=build_message_audit_prompt(run.prep[cid].anchor_text, "", draft),
                max_output_tokens=TRUNCATION_RETRY_MAX_TOKENS,
                stage="relations_messages",
            )
        )
    if not items:
        return {}
    out: dict[str, BatchResult] | None = None
    if run.credit_out:
        counters.bump("frontier_calls", -len(items))
    else:
        try:
            out = _message_model_call(run.model, items, settings=run.settings)
            counters.bump("batch_rounds")
            _bump_round_usage(out, counters)
        except BatchError as exc:
            logger.warning(
                "message relations Pass 2 batch failed (%s); falling back to sync", exc
            )
            counters.bump("frontier_calls", -len(items))
            return None

    audits: dict[str, dict[str, Any]] = {}
    for item in items:
        cid = item.custom_id
        reply = _accept_reply(
            run,
            out[cid] if out is not None else None,
            cid,
            2,
            partial(_call_with_retries, item.prompt, cid, counters),
        )
        if reply is not None:
            audits[cid] = reply
    return audits


def _gate_items(
    run: _BundleRun, cid: str, audited: dict[str, Any], base_nms: list[dict[str, Any]]
) -> list[BatchItem] | None:
    """One window's Pass 3 slices of 25 relations, or None at the spending limit."""
    rels = list(audited.get("relations") or [])
    items: list[BatchItem] = []
    for s_idx, start in enumerate(range(0, len(rels), 25)):
        try:
            run.counters.take_frontier_call()
        except FrontierCapReached as exc:
            run.cap_error = exc
            run.counters.bump("frontier_calls", -len(items))
            return None
        sub_aud = {"relations": rels[start : start + 25], "new_mentions": base_nms}
        items.append(
            BatchItem(
                custom_id=f"{cid}__s{s_idx:02d}",
                prompt=build_message_gate_prompt(
                    run.prep[cid].anchor_text, "", sub_aud
                ),
                max_output_tokens=TRUNCATION_RETRY_MAX_TOKENS,
                stage="relations_messages",
            )
        )
    return items


def _gate_round(
    run: _BundleRun,
    drafts: dict[str, dict[str, Any]],
    audits: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]] | None:
    """Pass 3: final payloads per window, or None when the whole batch failed."""
    counters = run.counters
    new_mentions: dict[str, list[dict[str, Any]]] = {}
    slices: dict[str, list[BatchItem]] = {}
    for cid, audited in audits.items():
        base_nms = _merge_message_new_mentions(
            drafts[cid].get("new_mentions"), audited.get("new_mentions")
        )
        window_items = _gate_items(run, cid, audited, base_nms)
        if window_items is None:
            break
        new_mentions[cid] = base_nms
        slices[cid] = window_items
    items = [item for window_items in slices.values() for item in window_items]

    out: dict[str, BatchResult] | None = None
    if run.credit_out:
        counters.bump("frontier_calls", -len(items))
    elif items:
        try:
            out = _message_model_call(run.model, items, settings=run.settings)
            counters.bump("batch_rounds")
            _bump_round_usage(out, counters)
        except BatchError as exc:
            logger.warning(
                "message relations Pass 3 batch failed (%s); falling back to sync", exc
            )
            counters.bump("frontier_calls", -len(items))
            return None

    replies: dict[str, dict[str, Any]] = {}
    for item in items:
        scid = item.custom_id
        parent_cid = scid.split("__s", 1)[0]
        reply = _accept_reply(
            run,
            out[scid] if out is not None else None,
            parent_cid,
            3,
            partial(_call_with_retries, item.prompt, parent_cid, counters),
        )
        if reply is not None:
            replies[scid] = reply

    gated: dict[str, dict[str, Any]] = {}
    for cid, window_items in slices.items():
        if cid in run.failed_ids or any(
            item.custom_id not in replies for item in window_items
        ):
            continue
        parts = [replies[item.custom_id] for item in window_items]
        gated[cid] = {
            "relations": [r for part in parts for r in part.get("relations") or []],
            "new_mentions": _merge_message_new_mentions(
                new_mentions[cid],
                [m for part in parts for m in part.get("new_mentions") or []],
            ),
        }
    return gated


def _write_bundle(
    run: _BundleRun,
    gated: dict[str, dict[str, Any]],
    prompt_hash: str,
    claimed: _IdentityIndex | dict[str, _IdentityIndex],
    drops_by_chunk: dict[str, dict[str, int]] | None,
) -> tuple[int, int]:
    """Validate and save one window at a time; return ``(written, relations)``."""
    counters = run.counters
    written = 0
    relation_count = 0
    for cid, payload in gated.items():
        prep = run.prep[cid]
        dropped = _Counters(counters.settings)
        result = _message_result(
            cid, prep.pairs, prep.by_key, payload, dropped,
            model=_models(prep.replies),
            reply=_kept_reply(prep.prompt, payload, prep.replies, counters),
        )
        for reason, amount in dropped.drops.items():
            counters.drop(reason, amount)
            if drops_by_chunk is not None and cid in drops_by_chunk:
                drops_by_chunk[cid][reason] = (
                    drops_by_chunk[cid].get(reason, 0) + amount
                )
        target_claimed = claimed[cid] if isinstance(claimed, dict) else claimed
        try:
            with_retries(
                partial(_embed_new_mentions, result, counters),
                f"embedding new mentions of chunk {cid}",
            )
            _write_result(result, prompt_hash, run.model, target_claimed)
        except Exception as exc:  # noqa: BLE001
            _raise_if_billing_error(exc)
            run.failed_ids.add(cid)
            logger.warning("relations chunk %s failed on write: %s", cid, exc)
            record_chunk_failure(cid, "relations", str(exc))
            continue
        written += 1
        relation_count += len(result.relations)
    return written, relation_count


def _run_message_batch(
    pending: list[tuple[str, list[WindowEntry]]],
    model: str,
    prompt_hash: str,
    counters: _Counters,
    claimed: _IdentityIndex | dict[str, _IdentityIndex],
    *,
    people: dict[str, str],
    drops_by_chunk: dict[str, dict[str, int]] | None = None,
) -> tuple[
    list[tuple[str, list[WindowEntry]]], int, int, int, FrontierCapReached | None
]:
    """Run 3-round OpenAI native batch across ``pending`` message windows (#607 step 2.4).

    Returns ``(remaining_for_sync, written, failed, relation_count, cap_error)``.
    Any batch-level failure returns unfinished windows so ``handle_relations`` falls
    back cleanly to synchronous ``_process_window``; any per-item error inside a
    completed batch retries synchronously on that window alone.
    """
    run = _BundleRun(model, counters.settings, counters, dict(pending), people)
    active_ids = _start_bundle(run)
    if not active_ids:
        return [], 0, 0, 0, run.cap_error

    token = _ACTIVE_RELATIONS_STAGE.set("relations_messages")
    try:
        drafts = _draft_round(run, active_ids)
        if drafts is None:
            return pending, 0, 0, 0, None
        audits = _audit_round(run, drafts)
        gated = _gate_round(run, drafts, audits) if audits is not None else None
        if gated is None:
            unfinished = [item for item in pending if item[0] not in run.failed_ids]
            return unfinished, 0, len(run.failed_ids), 0, run.cap_error
        written, relation_count = _write_bundle(
            run, gated, prompt_hash, claimed, drops_by_chunk
        )
    finally:
        _ACTIVE_RELATIONS_STAGE.reset(token)

    return [], written, len(run.failed_ids), relation_count, run.cap_error


MAX_COALESCED_MESSAGE_JOBS = 400
# #993: on flex every round runs inside the job at FLEX_CONCURRENCY, and no
# row is written until a bundle's three rounds finish. A 400-job bundle took
# hours and a release restart lost it, so flex bundles stay small and land
# results minutes after a job starts. The batch path keeps 400.
FLEX_COALESCED_MESSAGE_JOBS = 15
# A flex bundle also stops at this many windows. On 2026-12-09 each 16-job
# bundle carried one 465-970 chunk thread, so the 15 small siblings stayed
# 'running' for over an hour, nothing was marked read and every release drain
# timed out (#768). A larger thread runs alone; a sibling that would overflow
# the bundle goes straight back to the queue. One wave of FLEX_CONCURRENCY:
# at 48 windows (six waves x three rounds of multi-minute flex calls) bundles
# ran 28-39 minutes with eight relations workers and wrote nothing until the
# end, so every crash lost them (2026-12-09 9:30 PM EST, #768).
# 2026-12-14 (#768): the cap tracks FLEX_CONCURRENCY so a bundle is still one
# wave per round (~25 minutes), now carrying three times the windows.
FLEX_BUNDLE_MAX_WINDOWS = FLEX_CONCURRENCY
# Owner ruling 2026-12-03 7:20 PM EST (#768): email/Teams relations keep the
# batch discount. OpenAI flex is billed at the batch rate (owner ruling
# 2026-12-08, #768), so after 30 minutes the batch is cancelled and its
# unfinished requests run on flex instead of waiting up to 24 hours (#993:
# no thread results landed for 11+ hours on 2026-12-08).
MESSAGE_BATCH_WAIT: dict[str, Any] = {
    "poll_deadline_seconds": DEFAULT_POLL_DEADLINE_SECONDS,
    "salvage_with_flex": True,
}


def _message_model_call(
    model: str, items: list[BatchItem], *, settings: Settings
) -> dict[str, BatchResult]:
    """One round of message-relations calls: OpenAI flex, else batch (#993).

    Flex costs the batch price without the batch queue, so a round finishes
    inside the job and a brain restart no longer strands three batch rounds.
    """
    if settings.brain_relations_flex:
        return run_flex(
            model, items, settings=settings, parse=parse_relations_json, cache=True
        )
    return submit_and_wait_batch(
        model,
        items,
        settings=settings,
        parse=parse_relations_json,
        **MESSAGE_BATCH_WAIT,
    )


def _sibling_claim_limit(settings: Settings) -> int:
    """How many queued sibling jobs to bundle with this one (#993)."""
    if settings.brain_relations_flex:
        return FLEX_COALESCED_MESSAGE_JOBS
    return MAX_COALESCED_MESSAGE_JOBS


def _claim_sibling_message_jobs(
    limit: int = MAX_COALESCED_MESSAGE_JOBS,
) -> list[tuple[Any, str, str | None]]:
    """Atomically claim queued message-source ``relations`` jobs to batch together."""
    if limit <= 0:
        return []
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT j.id, j.payload->>'source_id', generation.id "
            "FROM cmap.job j "
            "JOIN cmap.source s ON s.id::text = j.payload->>'source_id' "
            "LEFT JOIN LATERAL (SELECT c.id::text FROM cmap.chunk c "
            " WHERE c.source_id = s.id ORDER BY c.ordinal LIMIT 1) generation ON true "
            "WHERE j.kind = 'relations' AND j.state = 'queued' AND j.run_after <= now() "
            "  AND j.lane = %s "
            "  AND s.origin IS NOT NULL AND NOT COALESCE(s.colab_offload, false) "
            # A drained worker claims nothing new, siblings included.
            "  AND NOT COALESCE((SELECT draining FROM cmap.worker_setting WHERE id), false) "
            "  AND (NOT (j.payload ? 'generation') OR j.payload->>'generation' "
            "       IS NOT DISTINCT FROM generation.id) "
            "ORDER BY j.created_at "
            "FOR UPDATE OF j SKIP LOCKED "
            "LIMIT %s",
            (current_lane.get(), limit),
        ).fetchall()
        claimed_jobs: list[tuple[Any, str, str | None]] = []
        for jid, sid, first_chunk in rows:
            if not sid:
                continue
            conn.execute(
                "UPDATE cmap.job SET state = 'running', attempts = attempts + 1, "
                "started_at = now(), worker_id = %s, "
                "payload = (payload - 'skipped') "
                "|| jsonb_build_object('generation', %s::text) "
                "WHERE id = %s",
                (heartbeat.PROCESS_ID, first_chunk, jid),
            )
            claimed_jobs.append((jid, str(sid), first_chunk))
        conn.commit()
    return claimed_jobs


@dataclass
class _SiblingJob:
    """One borrowed sibling job whose windows ride in the primary batch."""

    job_id: Any
    source_id: str
    resuming: bool
    chunk_ids: list[str]
    drops: dict[str, int]
    generation: tuple[str | None]
    claimed: _IdentityIndex


def _finish_sibling_job(job_id: Any, *, requeue: bool = False) -> None:
    with get_pool().connection() as conn:
        if requeue:
            conn.execute(
                "UPDATE cmap.job SET state = 'queued', started_at = NULL, "
                "attempts = GREATEST(attempts - 1, 0) WHERE id = %s",
                (job_id,),
            )
        else:
            conn.execute(
                "UPDATE cmap.job SET state = 'done', error = NULL, finished_at = now() "
                "WHERE id = %s",
                (job_id,),
            )
        conn.commit()


def _settle_sibling(
    open_siblings: dict[str, Any], job_id: Any, *, requeue: bool
) -> None:
    """Finish or requeue a borrowed job and take it off the open list."""
    _finish_sibling_job(job_id, requeue=requeue)
    open_siblings.pop(str(job_id), None)


def _failed_last(
    pending: list[tuple[str, list[WindowEntry]]],
) -> list[tuple[str, list[WindowEntry]]]:
    """Order windows so ones that failed before never hold up unread ones (#1223)."""
    with get_pool().connection() as conn:
        failed = {
            row[0]
            for row in conn.execute(
                "SELECT chunk_id::text FROM cmap.extraction WHERE chunk_id = ANY(%s::uuid[]) "
                "AND stage = 'relations' AND error IS NOT NULL",
                ([cid for cid, _window in pending],),
            ).fetchall()
        }
    return sorted(pending, key=lambda item: item[0] in failed)


def _queue_next_slice(job_id: Any) -> None:
    """Queue the thread's next slice in this job's place, and end this job with it.

    One transaction, so a restart in between cannot run the thread twice (#1223).
    """
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane, created_at) "
            "SELECT kind, payload, lane, created_at FROM cmap.job WHERE id = %s",
            (job_id,),
        )
        conn.execute(
            "UPDATE cmap.job SET state = 'done', error = NULL, finished_at = now() "
            "WHERE id = %s",
            (job_id,),
        )
        conn.commit()


def _is_colab_offload(source_id: str) -> bool:
    """True when ``cmap.source.colab_offload`` is enabled for ``source_id``."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT colab_offload FROM cmap.source WHERE id = %s",
            (source_id,),
        ).fetchone()
    return bool(row and row[0])


@dataclass(frozen=True)
class _RelationsJob:
    """The facts of one relations job that never change while it runs."""

    job_id: Any
    source_id: str
    source_kind: str
    # The first passage's id: a reread replaces it, which ends this job quietly.
    generation: tuple[str | None]
    settings: Settings
    mode: str  # "messages" | "pairs" | "plain"
    stage: str
    model: str | None
    prompt_hash: str
    defer_to_colab: bool
    # The model whose answers a later version may use, read once for the whole job.
    answers_now: str
    people: str  # the people of this conversation, as every message prompt lists them


@dataclass
class _Tally:
    """What a relations job has achieved so far, and why it must stop."""

    written: int = 0
    failed: int = 0
    non_retryable_failed: int = 0
    relation_count: int = 0
    any_sibling_succeeded: bool = False
    cap_error: FrontierCapReached | None = None
    billing_error: Exception | None = None


def _describe_job(
    job: dict[str, Any],
    source_id: str,
    source_kind: str,
    generation: tuple[str | None],
    origin: str | None,
    defer_to_colab: bool,
) -> _RelationsJob:
    """Choose how this source is read, and the fingerprint that goes with it."""
    # Imported late: pair_relations builds on this module.
    from brain.extract import pair_relations  # noqa: PLC0415

    settings = get_settings()
    if origin and message_relations_chosen(settings):
        mode, prompt_hash = "messages", message_relations_prompt_hash()
    elif not origin and not defer_to_colab and pair_relations.enabled(settings):
        mode, prompt_hash = "pairs", pair_relations.prompt_hash()
    else:
        mode, prompt_hash = "plain", relations_prompt_hash()
    stage = "relations_messages" if mode == "messages" else "relations"
    model = stage_model(settings, stage)
    return _RelationsJob(
        job_id=job.get("id"),
        source_id=source_id,
        source_kind=source_kind,
        generation=generation,
        settings=settings,
        mode=mode,
        stage=stage,
        model=model,
        prompt_hash=prompt_hash,
        defer_to_colab=defer_to_colab,
        answers_now=model_now(settings, stage, model) if model and mode == "messages" else "",
        people=_people_context(source_id) if mode == "messages" else "",
    )


def _pending_windows(
    this: _RelationsJob,
    chunks: list[tuple[str, str, str | None]],
    mentions: dict[str, list[tuple[str, str, str, str]]],
    done: set[str],
) -> list[tuple[str, list[WindowEntry]]]:
    """The windows of this source that still need reading, in reading order."""
    if this.mode == "messages":
        return message_windows(chunks, mentions, done)
    pending: list[tuple[str, list[WindowEntry]]] = []
    for index, (chunk_id, _text, passage_kind) in enumerate(chunks):
        chunk_mentions = mentions.get(chunk_id, [])
        if chunk_id in done or (passage_kind == "chatter" and not chunk_mentions):
            continue
        window: list[WindowEntry] = []
        for at in window_indices(this.source_kind, index):
            other_id, other_text, _kind = chunks[at]
            window.append((other_id, other_text, mentions.get(other_id, [])))
        pending.append((chunk_id, window))
    return pending


def _leaves_early(
    this: _RelationsJob,
    pending: list[tuple[str, list[WindowEntry]]],
    done: set[str],
) -> bool:
    """True when nothing may be read here: no model, a reread, or set aside."""
    if this.model is None and not this.defer_to_colab and pending:
        # The retry sweep needs both a partial source and a failed passage
        # whose marker the next successful extraction will clear.
        reason = f"skipped: no model seat for stage {this.stage}"
        logger.warning("relations source=%s %s", this.source_id, reason)
        record_chunk_failure(pending[0][0], "relations", reason)
        if finish_source(this.source_id, generation=this.generation) is not None:
            source_chain_ended(
                this.source_id, failed=True, generation=this.generation
            )
        return True
    if not done and this.mode != "pairs":
        # A fresh extraction (first run, or a new prompt hash) replaces the
        # source's old relations (repair plan A8), each as its new one is saved.
        if not _still_current(this.source_id, this.generation):
            note_skipped(this.job_id, SKIPPED_SUPERSEDED)
            return True
    if this.defer_to_colab and pending:
        logger.info(
            "relations source=%s deferred %d pending chunks to /colab/lease",
            this.source_id,
            len(pending),
        )
        return True
    return False


def _bundle_route(
    this: _RelationsJob, pending: list[tuple[str, list[WindowEntry]]]
) -> str:
    """How message windows are read: ``bundle``, ``sync`` (credit is out) or ``""``."""
    settings = this.settings
    if not (
        this.mode == "messages"
        and pending
        and settings.brain_relations_batch_enabled
        and is_openai_batch_model(this.model)
    ):
        return ""
    if openai_batch_key(settings) is None:
        logger.warning(
            "OPENAI_API_KEY is not set; falling back to synchronous relations "
            "path for source %s (model %s)",
            this.source_id,
            this.model,
        )
        return ""
    if credit_breaker_open(OPENAI_BASE_URL) and has_credit_fallback(
        this.model, settings
    ):
        # Keep the primary slice on sync fallback without touching siblings.
        return "sync"
    return "bundle"


@dataclass
class _Bundle:
    """The windows read together: this job's own, then its siblings'."""

    windows: list[tuple[str, list[WindowEntry]]]
    claimed: dict[str, _IdentityIndex]
    drops: dict[str, dict[str, int]]
    people: dict[str, str]
    siblings: list[_SiblingJob] = field(default_factory=list)


def _add_siblings(
    this: _RelationsJob,
    bundle: _Bundle,
    sibling_jobs: list[tuple[Any, str, str | None]],
    unsettled: dict[str, Any],
    window_cap: int | None,
) -> None:
    """Load each borrowed job into the bundle, or settle it when it cannot join."""
    for job_id, source_id, first_chunk in sibling_jobs:
        _kind, chunks = _load_chunks(source_id)
        generation = (chunks[0][0] if chunks else None,)
        if generation[0] != first_chunk:
            note_skipped(job_id, SKIPPED_SUPERSEDED)
            _settle_sibling(unsettled, job_id, requeue=False)
            continue
        if email_files.skip_unless_allowed(source_id):
            _settle_sibling(unsettled, job_id, requeue=False)
            continue
        if skip_if_replaced(source_id):
            note_skipped(job_id, SKIPPED_SUPERSEDED)
            _settle_sibling(unsettled, job_id, requeue=False)
            continue
        reopen_failed_source(source_id, first_chunk)
        mentions = _load_mentions(source_id)
        done = _load_done(source_id, this.prompt_hash)
        pending = message_windows(chunks, mentions, done)
        if window_cap is not None and len(bundle.windows) + len(pending) > window_cap:
            _settle_sibling(unsettled, job_id, requeue=True)
            continue
        if not done and not _still_current(source_id, generation):
            note_skipped(job_id, SKIPPED_SUPERSEDED)
            _settle_sibling(unsettled, job_id, requeue=False)
            continue
        sibling = _SiblingJob(
            job_id=job_id,
            source_id=source_id,
            resuming=bool(done),
            chunk_ids=[cid for cid, _window in pending],
            drops=dict.fromkeys(DROP_REASONS, 0),
            generation=generation,
            claimed=_load_identity_index(source_id, done, this.prompt_hash),
        )
        bundle.windows.extend(pending)
        people = _people_context(source_id)
        for cid in sibling.chunk_ids:
            bundle.people[cid] = people
            bundle.claimed[cid] = sibling.claimed
            bundle.drops[cid] = sibling.drops
        bundle.siblings.append(sibling)


def _finish_siblings(
    siblings: list[_SiblingJob],
    unread: set[str],
    unsettled: dict[str, Any],
    tally: _Tally,
) -> None:
    """Finish the source of every sibling that was read; requeue the others."""
    for sib in siblings:
        if any(cid in unread for cid in sib.chunk_ids):
            _settle_sibling(unsettled, sib.job_id, requeue=True)
            continue
        _record_drop_reasons(
            sib.source_id, sib.drops, resuming=sib.resuming, generation=sib.generation
        )
        state = finish_source(sib.source_id, generation=sib.generation)
        if state is None:
            note_skipped(sib.job_id, SKIPPED_SUPERSEDED)
            _settle_sibling(unsettled, sib.job_id, requeue=False)
            continue
        if state == "read":
            _drop_stale(sib.claimed)
        source_chain_ended(
            sib.source_id,
            failed=(state == "failed"),
            resolve=_resolve_interview_answer(sib.source_id),
            generation=sib.generation,
        )
        if state != "failed":
            tally.any_sibling_succeeded = True
            _after_decisions(sib.source_id)
        _settle_sibling(unsettled, sib.job_id, requeue=False)


def _read_bundle(
    this: _RelationsJob,
    pending: list[tuple[str, list[WindowEntry]]],
    claimed: _IdentityIndex,
    counters: _Counters,
    tally: _Tally,
) -> list[tuple[str, list[WindowEntry]]]:
    """Read this job's windows together with waiting jobs of other sources.

    Returns this job's windows that must still be read one by one. Every
    borrowed job ends finished or back in the queue, whatever happens.
    """
    assert this.model is not None
    window_cap = FLEX_BUNDLE_MAX_WINDOWS if this.settings.brain_relations_flex else None
    sibling_limit = _sibling_claim_limit(this.settings)
    if window_cap is not None and len(pending) >= window_cap:
        sibling_limit = 0
    sibling_jobs = _claim_sibling_message_jobs(sibling_limit)
    unsettled: dict[str, Any] = {
        str(job_id): job_id for job_id, _source_id, _first_chunk in sibling_jobs
    }
    try:
        own_drops = dict(counters.drops)  # those of the reused windows so far
        bundle = _Bundle(
            windows=list(pending),
            claimed={cid: claimed for cid, _w in pending},
            drops={cid: own_drops for cid, _w in pending},
            people={cid: this.people for cid, _w in pending},
        )
        _add_siblings(this, bundle, sibling_jobs, unsettled, window_cap)
        remaining, written, failed, relation_count, cap_error = _run_message_batch(
            bundle.windows,
            this.model,
            this.prompt_hash,
            counters,
            bundle.claimed,
            people=bundle.people,
            drops_by_chunk=bundle.drops,
        )
        unread = {cid for cid, _w in remaining}
        counters.drops = own_drops
        tally.written += written
        tally.failed += failed
        tally.relation_count += relation_count
        if cap_error is not None:
            tally.cap_error = cap_error
        _finish_siblings(bundle.siblings, unread, unsettled, tally)
    except Exception:
        # Tokens already spent are recorded even when a refusal ends the job.
        record_job_usage(this.job_id, counters.usage)
        raise
    finally:
        for sib_jid in unsettled.values():
            try:
                _finish_sibling_job(sib_jid, requeue=True)
            except Exception:
                logger.exception("failed to requeue unsettled sibling job %s", sib_jid)
    return [item for item in pending if item[0] in unread]


def _reuse_answers(
    this: _RelationsJob,
    pending: list[tuple[str, list[WindowEntry]]],
    claimed: _IdentityIndex,
    counters: _Counters,
) -> list[tuple[str, list[WindowEntry]]]:
    """Write the windows an earlier version has the whole answer for (#3085).

    Returns the windows that must be asked about, with their words as they are now.
    """
    if not pending or not counters.answers_now:
        return pending
    known = {cid: known_mentions(window) for cid, window in pending}
    prior = _prior_map_contexts(known, this.settings)
    pairs = {cid: [(c, text) for c, text, _m in window] for cid, window in pending}
    asked = {
        cid: (
            window[-1][1],
            _message_question(
                build_message_prompt(
                    "\n\n".join(text for _c, text in pairs[cid]),
                    known[cid],
                    "",
                    prior.get(cid, ""),
                    this.people,
                ),
                counters.answers_now,
            ),
        )
        for cid, window in pending
    }

    # Windows with the same question have the same words, names and results.
    window_of = {question: cid for cid, (_text, question) in asked.items()}

    def checked(cid: str, donor: reuse.Donor, drops: _Counters) -> ChunkResult:
        return _message_result(
            cid, pairs[cid], {item.key: item for item in known[cid]}, donor.answer, drops,
            model=donor.model, reply=donor.reply(),
        )

    def stands_on(donor: reuse.Donor) -> set[str]:
        """The words, names and facts of the answer, as ``brain.reuse`` finds them stored."""
        cid = window_of[donor.payload["question"]]
        result = checked(cid, donor, _Counters(this.settings))
        by_key: dict[str, Any] = {**result.known, **{m.key: m for m in result.new_mentions}}
        return {
            "|".join(parts)
            for parts in (
                *(("words", str(n), text) for n, (_c, text) in enumerate(pairs[cid], 1)),
                *(("name", *_mention_identity(m)[1:]) for m in result.new_mentions),
                *(("fact", *_relation_identity(by_key, r)) for r in result.relations),
            )
        }

    with get_pool().connection() as conn:
        donors = reuse.find(
            conn, "relations", this.prompt_hash, counters.answers_now, asked, stands_on
        )
    lost: list[str] = []
    for cid, donor in donors.items():
        dropped = _Counters(this.settings)
        result = checked(cid, donor, dropped)
        result.confirm = partial(
            reuse.confirm, stage="relations", prompt_hash=this.prompt_hash, chunk_id=cid,
            donor=donor, results=stands_on, passages=dict(pairs[cid]),
        )
        with_retries(
            partial(_embed_new_mentions, result, counters), f"embedding new mentions of chunk {cid}"
        )
        try:
            _write_result(result, this.prompt_hash, donor.model, claimed)
        except reuse.DonorGoneError:
            lost += [c for c, _text in pairs[cid]]
            continue
        counters.bump("windows_reused")
        for reason, amount in dropped.drops.items():
            counters.drop(reason, amount)
    if not lost:
        return [item for item in pending if item[0] not in donors]
    # The words at hand may just have lost a password: wait for whoever is changing
    # them, then load everything again.
    with get_pool().connection() as conn:
        for chunk_id in lost:
            reuse.words_now(conn, chunk_id)
    _kind, chunks = _load_chunks(this.source_id)
    return _pending_windows(
        this, chunks, _load_mentions(this.source_id), _load_done(this.source_id, this.prompt_hash)
    )


class _LazyIndex:
    """The dedupe index, loaded with the first result when it is not given.

    A fresh upload checks for a reread again when its first result is in hand.
    """

    def __init__(
        self, this: _RelationsJob, done: set[str], index: _IdentityIndex | None
    ) -> None:
        self._this = this
        self._done = done
        self._lock = threading.Lock()
        self.index = index
        self.superseded = False

    def get(self) -> _IdentityIndex | None:
        """The index; None if the source was re-read since."""
        this = self._this
        with self._lock:
            if self.index is None and not self.superseded:
                if _still_current(this.source_id, this.generation):
                    self.index = _load_identity_index(
                        this.source_id, self._done, this.prompt_hash
                    )
                else:
                    self.superseded = True
            return self.index


def _read_window(
    this: _RelationsJob,
    item: tuple[str, list[WindowEntry]],
    counters: _Counters,
    index: _LazyIndex,
    prior_context: str,
) -> ChunkResult:
    """Extract, embed and store one window's relations."""
    from brain.extract import pair_relations  # noqa: PLC0415

    chunk_id, window = item
    token = _ACTIVE_RELATIONS_STAGE.set(this.stage)
    try:
        if this.mode == "pairs":
            result = pair_relations.extract_window(chunk_id, window, counters)
        else:
            result = _process_window(
                chunk_id,
                window,
                counters,
                message_mode=this.mode == "messages",
                prior_context=prior_context,
                people_context=this.people,
            )
    finally:
        _ACTIVE_RELATIONS_STAGE.reset(token)
    with_retries(
        lambda: _embed_new_mentions(result, counters),
        f"embedding new mentions of chunk {chunk_id}",
    )
    claimed = index.get()
    if claimed is not None:
        # Without a model every call above has already failed.
        assert this.model is not None
        _write_result(result, this.prompt_hash, this.model, claimed)
    return result


def _read_one_by_one(
    this: _RelationsJob,
    pending: list[tuple[str, list[WindowEntry]]],
    counters: _Counters,
    index: _LazyIndex,
    tally: _Tally,
) -> None:
    """Read windows with one call each, several at a time, and save as they land."""
    prior = (
        _prior_map_contexts(
            {cid: known_mentions(window) for cid, window in pending}, this.settings
        )
        if this.settings.brain_relations_prior_context_enabled
        else {}
    )
    if not pending:
        return
    with ThreadPoolExecutor(
        thread_name_prefix="brain-job", max_workers=CONCURRENCY
    ) as pool:
        futures = {
            # Helper threads keep the job's pricing tier (#891).
            pool.submit(
                copy_context().run,
                _read_window,
                this,
                item,
                counters,
                index,
                prior.get(item[0], ""),
            ): item[0]
            for item in pending
        }
        for future in as_completed(futures):
            try:
                result = future.result()
            except FrontierCapReached as exc:
                # Not the chunk's fault: the job is resumed once the cap allows.
                tally.cap_error = exc
                continue
            except Exception as exc:
                if _is_billing_error(exc):
                    # Out of credit: retry the whole job later (#992).
                    tally.billing_error = exc
                    continue
                # Keep every finished chunk; note this one and carry on, so a
                # single bad call never stops the chain (repair plan A2).
                tally.failed += 1
                if is_non_retryable_exception(exc):
                    tally.non_retryable_failed += 1
                logger.warning(
                    "relations chunk %s failed for good: %s", futures[future], exc
                )
                record_chunk_failure(futures[future], "relations", str(exc))
                continue
            tally.written += 1
            tally.relation_count += len(result.relations)


def _raise_if_unfinished(tally: _Tally) -> None:
    """Raise the error that sends this job back for another try, if there is one."""
    if tally.cap_error is not None:
        raise tally.cap_error
    if tally.billing_error is not None:
        raise RelationsError(
            f"provider credit or key-limit error; job will retry: {tally.billing_error}"
        ) from tally.billing_error
    failed = tally.failed
    if failed and not tally.written and tally.non_retryable_failed == failed:
        raise mark_non_retryable(
            RelationsError(
                f"all {failed} relations chunks failed with non-retryable errors"
            )
        )
    if failed and not tally.written:
        # Every chunk failed: never finish done with nothing written (#992).
        raise RelationsError(f"all {failed} relations chunks failed; job will retry")


def _finish_job_source(
    this: _RelationsJob, claimed: _IdentityIndex | None, tally: _Tally
) -> None:
    """Mark the source finished and start the steps that follow it."""
    state = finish_source(this.source_id, generation=this.generation)
    if state is None:
        note_skipped(this.job_id, SKIPPED_SUPERSEDED)
        return
    if state == "read":
        _drop_stale(claimed)
    logger.info(
        "relations source=%s finished as %s (failed chunks=%d)",
        this.source_id,
        state,
        tally.failed,
    )
    # An interview answer is now processed: compose the reply (#604) first,
    # so the employee never waits on the global steps below.
    source_chain_ended(
        this.source_id,
        failed=(state == "failed"),
        resolve=_resolve_interview_answer(this.source_id),
        generation=this.generation,
    )
    if state != "failed" or tally.any_sibling_succeeded:
        _enqueue_resolve()
    if state != "failed":
        _after_decisions(this.source_id)


def handle_relations(job: dict[str, Any]) -> None:
    """Extract relations for every non-chatter chunk of one source."""
    payload = job.get("payload") or {}
    source_id = str(payload.get("source_id") or "")
    if not source_id:
        raise ValueError("relations job has no source_id")
    source_kind, chunks = _load_chunks(source_id)
    generation = (chunks[0][0] if chunks else None,)
    if "generation" in payload and payload["generation"] != generation[0]:
        note_skipped(job.get("id"), SKIPPED_SUPERSEDED)
        return
    defer_to_colab = (
        get_settings().brain_colab_lease_enabled
        and _is_colab_offload(source_id)
        and not awaits_reply(source_id)
    )
    origin = _source_origin(source_id)
    if origin == "email" and email_files.skip_unless_allowed(source_id):
        return
    if origin in CHECKED_ORIGINS and closed_as_private(source_id):
        return
    if skip_if_replaced(source_id):
        note_skipped(job.get("id"), SKIPPED_SUPERSEDED)
        return
    if "skipped" in payload:
        note_skipped(job.get("id"), None)
    reopen_failed_source(source_id, generation[0])
    this = _describe_job(
        job, source_id, source_kind, generation, origin, defer_to_colab
    )
    mentions = _load_mentions(source_id)
    done = _load_done(source_id, this.prompt_hash)
    pending = _pending_windows(this, chunks, mentions, done)
    if _leaves_early(this, pending, done):
        return

    counters = _Counters(this.settings)
    tally = _Tally()
    claimed = (
        None
        if this.mode == "pairs" and not done
        else _load_identity_index(source_id, done, this.prompt_hash)
    )
    index = _LazyIndex(this, done, claimed)
    counters.answers_now = this.answers_now
    if claimed is not None:
        pending = _reuse_answers(this, pending, claimed, counters)
    route = _bundle_route(this, pending)
    # A long thread runs one bundle-sized slice per job and queues the rest, so
    # its finished windows are saved every few minutes and a restart loses one
    # slice, not hours (#768). Without a job row there is nowhere to queue the
    # rest, so it runs whole.
    more_left = (
        bool(route)
        and this.settings.brain_relations_flex
        and this.job_id is not None
        and len(pending) > FLEX_BUNDLE_MAX_WINDOWS
    )
    if more_left:
        pending = _failed_last(pending)[:FLEX_BUNDLE_MAX_WINDOWS]
    one_by_one = pending
    if route == "bundle":
        # Only pair reading starts without an index, and it never bundles.
        assert claimed is not None
        one_by_one = _read_bundle(this, pending, claimed, counters, tally)
    _read_one_by_one(this, one_by_one, counters, index, tally)

    record_job_usage(this.job_id, counters.usage)
    if index.superseded:
        note_skipped(this.job_id, SKIPPED_SUPERSEDED)
        return
    _record_drop_reasons(
        source_id, counters.drops, resuming=bool(done), generation=generation
    )
    logger.info(
        "relations source=%s chunks=%d pending=%d written=%d relations=%d drops=%s usage=%s",
        source_id,
        len(chunks),
        len(pending),
        tally.written,
        tally.relation_count,
        counters.drops,
        counters.usage,
    )
    _raise_if_unfinished(tally)
    if more_left:
        _queue_next_slice(this.job_id)
        return
    _finish_job_source(this, index.index, tally)


def _after_decisions(source_id: str) -> None:
    """Queue decision extraction (#768 Step 4.1); imported late to avoid a cycle."""
    from brain.extract.decisions import (  # noqa: PLC0415
        after_source_relations as queue_decisions,
    )

    queue_decisions(source_id)


def _enqueue_resolve() -> None:
    """Queue one whole-corpus ``resolve`` job (step 6), debounced (issue #415).

    A burst of sources must run resolve→project→communities once: the job is
    held until no source has finished relations for ``DEBOUNCE_SECONDS``, and
    never past ``MAX_DELAY_SECONDS`` from its first source, so the Map always
    updates within that bound.
    """
    with get_pool().connection() as conn:
        held = conn.execute(
            "UPDATE cmap.job SET run_after = LEAST("
            "now() + make_interval(secs => %s), created_at + make_interval(secs => %s)) "
            "WHERE kind = 'resolve' AND state = 'queued' AND run_after > now() "
            "AND payload->>'mode' IS DISTINCT FROM 'count_repairs'",
            (DEBOUNCE_SECONDS, MAX_DELAY_SECONDS),
        ).rowcount
        if not held:
            conn.execute(
                "INSERT INTO cmap.job (kind, payload, run_after) SELECT 'resolve', '{}'::jsonb, "
                "now() + make_interval(secs => %s) "
                "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'resolve' "
                "AND state = 'queued' AND payload->>'mode' IS DISTINCT FROM 'count_repairs')",
                (DEBOUNCE_SECONDS,),
            )
        conn.commit()


def _resolve_interview_answer(source_id: str) -> str | None:
    """Resolve an interview answer's mentions before the reply (#604 L4).

    ``None`` for sources that are not an answer awaiting a reply; otherwise
    ``"done"``, ``"skipped"`` (lock busy past the wait) or ``"failed"``. The
    reply goes out either way.
    """
    if not awaits_reply(source_id):
        return None
    from brain.resolve.resolve import resolve_source

    try:
        stats = resolve_source(source_id)
    except Exception:
        logger.exception("resolve before reply failed for source %s", source_id)
        return "failed"
    logger.info("resolve before reply source=%s stats=%s", source_id, stats)
    return "skipped" if stats is None else "done"
