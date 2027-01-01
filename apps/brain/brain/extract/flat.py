"""Passage classification and flat extraction (plan step 4).

Every chunk of a source is classified first with the configured OpenRouter
Decisions model (``BRAIN_DECISION_MODEL``, e.g. ``liquid/d1.3-ultra``) when
enabled, and extracted on the ``flat`` seat (or frontier fallback) with
``prompts/flat_extract.md`` unless skipped as high-confidence chatter (>= 0.8).
Model ids come from the environment or ``cmap.model_seat`` only and never
from this code.

Each raw response is recorded in ``cmap.extraction(stage='flat')``; mentions
with confidence >= 0.5 become ``cmap.mention`` rows whose quote is the sentence
that contains the extracted span.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from psycopg.types.json import Json
from psycopg_pool import PoolTimeout

from brain import reuse
from brain.config import Settings, get_settings
from brain.db import enqueue_job, get_pool, lock_entity_writes
from brain.decisions import decision_model, decisions_available, post_decision
from brain.embed import embed_texts, vector_literal
from brain.extract.normalize import is_picture_code, normalize_mention
from brain.extract.structured import (
    extract_clickup_header,
    map_tabular_source,
    parse_clickup_header,
)
from brain.extract.tables import save_plan, source_plan, without_blank_columns
from brain.function_assign import load_functions, sort_passage
from brain.intake import email_files, held_files
from brain.intake.private_papers import closed_as_private
from brain.job_usage import record_job_usage
from brain.llm import (
    is_billing_refusal,
    is_non_retryable_exception,
    mark_non_retryable,
    model_now,
    parse_json_reply,
)
from brain.read.cleanup import drop_orphaned
from brain.read.state import (
    clear_chunk_failure,
    record_chunk_failure,
    reopen_failed_source,
    with_retries,
)
from brain.resolve.waiting import warn_of_many_names
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.text_util import sentence_spans
from brain.versions import skip_if_replaced

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "flat_extract.md"

CONCURRENCY = 8
# Keep a long source from owning the job indefinitely. Drain is checked
# before each wave, independently of this per-claim limit.
CLAIM_CHUNKS = 64
CLAIM_SECONDS = 120
CHATTER_SKIP_SCORE = 0.8
MIN_MENTION_CONFIDENCE = 0.5

CLASSIFY_LABELS: list[dict[str, str]] = [
    {
        "name": "process",
        "rubric": (
            "Describes how work moves: ordered steps, approvals, hand-offs, "
            "submissions, reviews or status changes, even when told "
            "conversationally."
        ),
    },
    {
        "name": "responsibility",
        "rubric": (
            "States who owns, performs, approves, or is the go-to person or team "
            "for something."
        ),
    },
    {
        "name": "rule",
        "rubric": (
            "States a requirement, policy, condition, prohibition, deadline, "
            "threshold, minimum, or an exception to the usual way."
        ),
    },
    {
        "name": "reference",
        "rubric": (
            "Lists or explains systems, files, codes, accounts, brands, products or "
            "definitions, including someone describing what a tool holds or is used "
            "for."
        ),
    },
    {
        "name": "problem",
        "rubric": (
            "Describes something going wrong: a delay, error, rework, missing "
            "information, workaround, frustration or pain point."
        ),
    },
    {
        "name": "decision",
        "rubric": (
            "Records a decision made or pending, an agreement on what to do, or a "
            "disagreement about it."
        ),
    },
    {
        "name": "chatter",
        "rubric": (
            "Only greetings, small talk, scheduling or jokes. NOT chatter if it "
            "names any system, document, brand, customer, team, rule or work step."
        ),
    },
]

ENTITY_TYPES: dict[str, str] = {
    "Person": "A named individual employee or contact (first name, full name or initials).",
    "Role": "A job title or role, e.g. Licensing Manager, buyer, QA.",
    "Department": "An internal team or department.",
    "Process": "A named business process or workflow, e.g. licensing approval, sample room review.",
    "Step": "A single action or stage inside a process.",
    "System": "Software, tool, spreadsheet, email box or portal used to do work.",
    "Artifact": "A document, form, report, file or record that is produced or needed.",
    "Rule": "A requirement, threshold, deadline or condition.",
    "Exception": "A case where the normal process does not apply.",
    "Issue": "A problem, delay, bottleneck, complaint or workaround.",
    "Decision": "A choice made or pending.",
    "Metric": "A number, KPI, quantity, time or cost.",
    "Customer": "A customer or retailer account.",
    "Vendor": "A supplier or factory.",
    "Licensor": "A brand or IP licensor.",
    "Product": "A product, SKU family or product class.",
}

# Mirrored from prompts/flat_extract.md: names and quotes are never translated.
SOURCE_LANGUAGE_RULE = (
    "Names and quotes are extracted verbatim in the language they appear in; "
    "never translate a name or a quote."
)


class FlatError(RuntimeError):
    """Raised when the flat stage cannot classify or extract a chunk."""


class FlatCapReached(FlatError):
    """The per-job model-call cap was hit; the job resumes where it stopped."""


@dataclass
class ModelRecord:
    """One raw model response destined for ``cmap.extraction(stage='flat')``."""

    model: str
    prompt_hash: str
    payload: dict[str, Any]


@dataclass
class Mention:
    """One ``cmap.mention`` row to insert."""

    entity_type: str
    surface_name: str
    normalized_name: str
    quote: str
    embed_text: str
    vector: list[float] | None = None


@dataclass
class ChunkOutcome:
    """What one chunk contributed to the flat stage."""

    chunk_id: str
    passage_kind: str | None = None
    mentions: list[Mention] = field(default_factory=list)
    records: list[ModelRecord] = field(default_factory=list)
    skipped_chatter: bool = False
    extract_done: bool = False
    # Answers of an earlier version used here, by instruction (brain.reuse).
    donors: dict[str, reuse.Donor] = field(default_factory=dict)


@dataclass(frozen=True)
class FlatProgress:
    """Durable worker transition after a bounded classification claim."""

    usage: dict[str, int]
    checkpoint: dict[str, Any] | None = None
    relations_source_id: str | None = None
    generation: str | None = None
    claimed_at: datetime | None = None
    did_work: bool = False
    skipped: bool = False  # the source was replaced: nothing to hand on (#2239)


def load_flat_prompt() -> str:
    """Return the frontier prompt, its label rubrics rendered from ``CLASSIFY_LABELS``.

    Decision and flat-seat classify paths therefore use the same rubric text,
    and changing a rubric changes ``frontier_prompt_hash``.
    """
    labels = "\n".join(
        f"- {label['name']}: {label['rubric']}" for label in CLASSIFY_LABELS
    )
    return PROMPT_PATH.read_text(encoding="utf-8").replace(
        "{{classify_labels}}", labels
    )


def _spec_hash(prefix: str, spec: Any) -> str:
    """Return a stable hash of one call specification (plan §8 prompt hashing)."""
    canonical = json.dumps(spec, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256((prefix + canonical).encode("utf-8")).hexdigest()


def classify_prompt_hash() -> str:
    """Prompt hash of the flat classify call (shared by every path)."""
    return _spec_hash("flat-classify:", {"labels": CLASSIFY_LABELS})


def extract_prompt_hash() -> str:
    """Historical extract-call hash kept to recognize previously extracted rows."""
    return _spec_hash(
        "flat-extract:",
        {"entities": ENTITY_TYPES, "rule": SOURCE_LANGUAGE_RULE},
    )


def frontier_prompt_hash() -> str:
    """Prompt hash of the frontier fallback call (prompt file participates)."""
    prompt_sha = hashlib.sha256(load_flat_prompt().encode("utf-8")).hexdigest()
    return _spec_hash(
        "flat-frontier:",
        {
            "labels": CLASSIFY_LABELS,
            "entities": ENTITY_TYPES,
            "prompt_sha256": prompt_sha,
        },
    )


def classify_questions() -> dict[str, Any]:
    """Return the OpenRouter Decisions payload questions for passage classification."""
    return {
        "passage_kind": {
            "type": "choice",
            "instructions": "Classify this workplace passage into one category.",
            "criteria": {label["name"]: label["rubric"] for label in CLASSIFY_LABELS},
        }
    }


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    """POST one frontier chat-completions request and return the response body."""
    model = stage_model(settings, "flat")
    if model is None:
        raise FlatError("BRAIN_FRONTIER_MODEL is not set")
    return stage_chat(
        "flat",
        messages,
        settings,
        model=model,
        temperature=0,
        max_tokens=8000,
        response_format={"type": "json_object"},
        reasoning={"effort": "low", "exclude": True},
        timeout=120.0,
        error_cls=FlatError,
        label="frontier flat",
    )


def parse_model_json(content: str) -> dict[str, Any]:
    """Parse the extraction object, including replies wrapped in prose or fences."""
    try:
        value = parse_json_reply(content)
    except ValueError as exc:
        raise FlatError("model response is not valid JSON") from exc
    if not isinstance(value, dict):
        raise FlatError("model response is not a JSON object")
    return value


def sentence_containing(text: str, start: int, end: int) -> str | None:
    """Return the sentence of ``text`` that contains ``[start, end)``."""
    if start < 0 or end > len(text) or start >= end:
        return None
    spans = sentence_spans(text)
    for left, right in spans:
        if left <= start and end <= right:
            sentence = text[left:right].strip()
            if sentence:
                return sentence
    for left, right in spans:
        if left <= start < right:
            sentence = text[left:right].strip()
            if sentence:
                return sentence
    return None


def _locate_span(chunk_text: str, item: dict[str, Any]) -> tuple[int, int] | None:
    """Return ``[start, end)`` of one entity in the chunk, repairing bad spans."""
    surface = str(item.get("text") or "")
    if not surface:
        return None
    start = item.get("start")
    end = item.get("end")
    if isinstance(start, int) and isinstance(end, int):
        if 0 <= start < end <= len(chunk_text) and chunk_text[start:end] == surface:
            return start, end
    at = chunk_text.find(surface)
    if at >= 0:
        return at, at + len(surface)
    folded = chunk_text.casefold().find(surface.casefold())
    if folded >= 0:
        return folded, folded + len(surface)
    return None


def mentions_from_entities(
    chunk_text: str,
    entities: Sequence[dict[str, Any]],
) -> list[Mention]:
    """Turn validated ``entities[]`` items into mention rows (plan step 4, 2)."""
    mentions: list[Mention] = []
    for item in entities:
        if not isinstance(item, dict):
            continue
        entity_type = str(item.get("type") or "")
        if entity_type not in ENTITY_TYPES:
            continue
        try:
            confidence = float(item.get("confidence"))
        except (TypeError, ValueError):
            continue
        if confidence < MIN_MENTION_CONFIDENCE:
            continue
        if is_picture_code(str(item.get("text") or "")):
            continue
        span = _locate_span(chunk_text, item)
        if span is None:
            continue
        start, end = span
        quote = sentence_containing(chunk_text, start, end)
        if quote is None:
            continue
        surface = str(item.get("text") or "")
        mentions.append(
            Mention(
                entity_type=entity_type,
                surface_name=surface,
                normalized_name=normalize_mention(surface, entity_type, quote),
                quote=quote,
                embed_text=f"{surface} — {quote}",
            )
        )
    return mentions


def _classify_half(payload: dict[str, Any]) -> tuple[str | None, dict[str, float]]:
    """Return ``(top_label, scores)`` from a classify-shaped payload."""
    top_label = payload.get("top_label")
    scores_raw = payload.get("scores")
    scores: dict[str, float] = {}
    if isinstance(scores_raw, dict):
        for key, value in scores_raw.items():
            try:
                scores[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
    if isinstance(top_label, str):
        return top_label, scores
    return None, scores


def _extract_half(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the ``entities[]`` list from an extract-shaped payload."""
    entities = payload.get("entities")
    if isinstance(entities, list):
        return [item for item in entities if isinstance(item, dict)]
    return []


def is_chatter(top_label: str | None, scores: dict[str, float]) -> bool:
    """True when the chunk is chatter with score >= 0.8 (plan step 4, 1)."""
    if top_label != "chatter":
        return False
    return scores.get("chatter", 0.0) >= CHATTER_SKIP_SCORE


class _CallCounters:
    """Thread-safe call counters shared by the chunk workers."""

    def __init__(self, settings: Settings, prior_frontier_calls: int = 0) -> None:
        self.settings = settings
        self.lock = threading.Lock()
        self.usage: dict[str, int] = {}
        self.prior_frontier_calls = prior_frontier_calls
        # The model whose names a later version may use (``llm.model_now``), read once.
        self.names_by = ""
        # (instruction, passage) -> the answer an earlier version already has.
        self.donors: dict[tuple[str, str], reuse.Donor] = {}

    def bump(self, key: str, amount: int = 1) -> None:
        with self.lock:
            self.usage[key] = self.usage.get(key, 0) + amount

    def frontier_allowed(self) -> None:
        """Raise once the per-job frontier cap is reached (plan §11)."""
        cap = self.settings.brain_max_frontier_calls_per_job
        if cap is None:
            return
        with self.lock:
            used = self.usage.get("frontier_calls", 0)
            if self.prior_frontier_calls + used >= cap:
                raise FlatCapReached(
                    f"BRAIN_MAX_FRONTIER_CALLS_PER_JOB cap of {cap} reached; "
                    "the job can be resumed once the cap is raised"
                )
            self.usage["frontier_calls"] = used + 1


def _call_decision_classify(
    text: str, counters: _CallCounters
) -> tuple[dict[str, Any], str] | None:
    """Classify one chunk with OpenRouter Decisions; return None to fall back."""
    if not decisions_available(counters.settings):
        return None
    counters.bump("decision_classify_calls")
    try:
        raw = post_decision(
            text,
            classify_questions(),
            settings=counters.settings,
            error_cls=FlatError,
            label="flat classify",
        )
    except FlatError as exc:
        logger.warning("decision classify failed (%s); falling back to flat model", exc)
        return None
    ans = (raw.get("answers") or {}).get("passage_kind")
    if not isinstance(ans, dict):
        return None
    top_label = ans.get("choice")
    probs = ans.get("probabilities")
    if not isinstance(top_label, str) or not isinstance(probs, dict):
        return None
    used = decision_model(counters.settings) or "decision"
    asked = reuse.question(used, [text, classify_questions()])
    return {"top_label": top_label, "scores": probs, "question": asked}, used


def _frontier_messages(text: str, positions: list[int]) -> list[dict[str, Any]]:
    """All the reading model sees: the instruction and the passage."""
    prompt = load_flat_prompt().replace("{{chunk_text}}", without_blank_columns(text, positions))
    return [{"role": "user", "content": prompt}]


def _frontier_flat(text: str, counters: _CallCounters) -> dict[str, Any]:
    """Run the frontier fallback prompt over one chunk."""
    counters.frontier_allowed()
    positions: list[int] = []
    messages = _frontier_messages(text, positions)
    try:
        body = _post_chat(messages, counters.settings)
    except Exception as exc:
        if is_billing_refusal(exc) and counters.usage.get("frontier_calls"):
            counters.bump("frontier_calls", -1)  # it read nothing and cost nothing (#1922)
        raise
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise FlatError("frontier flat response has no message content") from exc
    if not isinstance(content, str):
        raise FlatError("frontier flat message content is not text")
    reported = body.get("usage") or {}
    tokens = reported.get("total_tokens")
    if isinstance(tokens, int):
        counters.bump("frontier_tokens", tokens)
    payload = parse_model_json(content)
    if positions:
        model_text = without_blank_columns(text, [])
        for item in _extract_half(payload):
            span = _locate_span(model_text, item)
            if span is not None:
                start, end = span
                if end <= len(positions):
                    item["start"], item["end"] = positions[start], positions[end - 1] + 1
    payload.pop("question", None)
    model = stage_model(counters.settings, "flat") or ""
    if isinstance(payload.get("entities"), list) and reuse.is_whole(
        body, model, counters.names_by
    ):
        payload["question"] = reuse.question(counters.names_by, messages)
    return reuse.Reply(payload, reuse.answered_by(body, model))


def _names_left(donor: reuse.Donor) -> set[str]:
    return {
        f"{m.entity_type} {m.surface_name}"
        for m in mentions_from_entities(donor.text, _extract_half(donor.payload))
    }


def _find_donors(
    pending: Sequence[tuple[str, str, int, dict[str, Any] | None]],
    settings: Settings,
    names_by: str,
) -> dict[tuple[str, str], reuse.Donor]:
    """The answers earlier versions of the conversation have for these passages."""
    label_model = decision_model(settings) if decisions_available(settings) else None
    asked_labels = {
        chunk_id: (text, reuse.question(label_model, [text, classify_questions()]))
        for chunk_id, text, _, classify_done in pending
        if label_model and classify_done is None
    }
    asked_names = {
        chunk_id: (text, reuse.question(names_by, _frontier_messages(text, [])))
        for chunk_id, text, _, _ in pending
        if names_by
    }
    labels, names = classify_prompt_hash(), frontier_prompt_hash()
    with get_pool().connection() as conn:
        found = {
            labels: reuse.find(conn, "flat", labels, label_model or "", asked_labels, lambda _: set()),
            names: reuse.find(conn, "flat", names, names_by, asked_names, _names_left),
        }
    return {(p, chunk_id): donor for p, by_id in found.items() for chunk_id, donor in by_id.items()}


def _process_chunk(
    chunk_id: str,
    text: str,
    counters: _CallCounters,
    classify_done: dict[str, Any] | None,
) -> ChunkOutcome:
    """Classify and extract one chunk, with the frontier fallback per call."""
    outcome = ChunkOutcome(chunk_id=chunk_id)
    frontier_cache: dict[str, Any] | None = None

    def reused(prompt_hash: str) -> dict[str, Any] | None:
        donor = counters.donors.get((prompt_hash, chunk_id))
        if donor is None:
            return None
        outcome.donors[prompt_hash] = donor
        return reuse.Reply({**donor.payload, "reused_from": donor.extraction_id}, donor.model)

    def frontier() -> dict[str, Any]:
        nonlocal frontier_cache
        if frontier_cache is None:
            frontier_cache = reused(frontier_prompt_hash()) or _frontier_flat(text, counters)
        return frontier_cache

    def named_by() -> str:
        seat = stage_model(counters.settings, "flat") or "frontier"
        return getattr(frontier(), "by", "") or seat

    if classify_done is not None:
        top_label, scores = _classify_half(classify_done)
    else:
        top_label, scores = None, {}
        labelled = reused(classify_prompt_hash())
        if labelled is not None:
            decision_res = labelled, outcome.donors[classify_prompt_hash()].model
        else:
            decision_res = _call_decision_classify(text, counters)
        if decision_res is not None:
            response, used_model = decision_res
            top_label, scores = _classify_half(response)
            outcome.records.append(
                ModelRecord(
                    model=used_model,
                    prompt_hash=classify_prompt_hash(),
                    payload=response,
                )
            )
        else:
            fallback = frontier()
            top_label, scores = _classify_half(fallback)
            outcome.records.append(
                ModelRecord(
                    model=named_by(),
                    prompt_hash=frontier_prompt_hash(),
                    payload=fallback,
                )
            )
    outcome.passage_kind = top_label

    if is_chatter(top_label, scores):
        outcome.skipped_chatter = True
        return outcome

    fallback = frontier()
    if not any(
        record.prompt_hash == frontier_prompt_hash() for record in outcome.records
    ):
        outcome.records.append(
            ModelRecord(
                model=named_by(),
                prompt_hash=frontier_prompt_hash(),
                payload=fallback,
            )
        )
    entities = _extract_half(fallback)
    outcome.mentions = mentions_from_entities(text, entities)
    outcome.extract_done = True
    return outcome


def _load_chunks(
    source_id: str, after: int = -1, limit: int | None = None,
    skip: set[str] | frozenset[str] = frozenset(),
) -> list[tuple[str, str, int]]:
    """Read a bounded page in source order (direct callers may read all)."""
    pool = get_pool()
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, text, ordinal FROM cmap.chunk WHERE source_id = %s "
            "AND ordinal > %s AND id <> ALL(%s::uuid[]) ORDER BY ordinal LIMIT %s",
            (source_id, after, list(skip), limit),
        ).fetchall()
    return [(str(chunk_id), text, ordinal) for chunk_id, text, ordinal in rows]


def _load_done_state(
    chunk_ids: list[str],
) -> tuple[set[str], dict[str, dict[str, Any]]]:
    """Return chunks already extracted and the classify payloads already stored."""
    classify_hash = classify_prompt_hash()
    frontier_hash = frontier_prompt_hash()
    extract_hash = extract_prompt_hash()
    pool = get_pool()
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT e.chunk_id, e.prompt_hash, e.payload FROM cmap.extraction e "
            "WHERE e.chunk_id = ANY(%s::uuid[]) AND e.stage = 'flat'",
            (chunk_ids,),
        ).fetchall()
    done: set[str] = set()
    classify_payloads: dict[str, dict[str, Any]] = {}
    for chunk_id, prompt_hash, payload in rows:
        chunk_id = str(chunk_id)
        if prompt_hash in (extract_hash, frontier_hash):
            done.add(chunk_id)
        elif prompt_hash == classify_hash and isinstance(payload, dict):
            classify_payloads[chunk_id] = payload
    return done, classify_payloads


def _replace_previous(conn: Any, outcome: ChunkOutcome) -> None:
    """Remove what an earlier extraction of this chunk left (repair plan A8).

    A chunk is extracted again only when the prompt changed. Its old mentions
    (and the relations hanging off them) are replaced, never added to; the
    chunk's relations are then extracted afresh from the new mentions.
    """
    if conn.execute(
        "SELECT 1 FROM cmap.mention WHERE chunk_id = %s AND entity_id IS NOT NULL LIMIT 1",
        (outcome.chunk_id,),
    ).fetchone():
        lock_entity_writes(conn)  # before the deletes: no deadlock with resolve (#604)
    touched = {
        str(row[0])
        for row in conn.execute(
            "DELETE FROM cmap.mention WHERE chunk_id = %s RETURNING entity_id",
            (outcome.chunk_id,),
        ).fetchall()
        if row[0] is not None
    }
    conn.execute(
        "DELETE FROM cmap.extraction WHERE chunk_id = %s AND "
        "(stage = 'relations' OR (stage = 'flat' AND prompt_hash <> ALL(%s)))",
        (
            outcome.chunk_id,
            [classify_prompt_hash(), *(r.prompt_hash for r in outcome.records)],
        ),
    )
    drop_orphaned(conn, touched)


def _write_outcome(outcome: ChunkOutcome) -> None:
    """Write one chunk's records and mentions in a single transaction."""
    pool = get_pool()
    with pool.connection() as conn:
        if outcome.passage_kind is not None:
            conn.execute(
                # #1920: its own narrow table, so the wide passage row and
                # its indexes are not rewritten (sql/105).
                "INSERT INTO cmap.chunk_kind (chunk_id, passage_kind) "
                "VALUES (%s, %s) ON CONFLICT (chunk_id) "
                "DO UPDATE SET passage_kind = EXCLUDED.passage_kind "
                "WHERE cmap.chunk_kind.passage_kind IS DISTINCT FROM "
                "EXCLUDED.passage_kind",
                (outcome.chunk_id, outcome.passage_kind),
            )
        for record in outcome.records:
            conn.execute(
                "INSERT INTO cmap.extraction "
                "(chunk_id, stage, prompt_hash, model, payload) "
                "VALUES (%s, 'flat', %s, %s, %s) "
                "ON CONFLICT (chunk_id, stage, prompt_hash) DO NOTHING",
                (
                    outcome.chunk_id,
                    record.prompt_hash,
                    record.model,
                    Json(record.payload),
                ),
            )
        clear_chunk_failure(conn, outcome.chunk_id, "flat")
        if outcome.extract_done:
            _replace_previous(conn, outcome)
        for mention in outcome.mentions:
            conn.execute(
                "INSERT INTO cmap.mention "
                "(chunk_id, entity_type, surface_name, normalized_name, quote, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s::vector)",
                (
                    outcome.chunk_id,
                    mention.entity_type,
                    mention.surface_name,
                    mention.normalized_name,
                    mention.quote,
                    vector_literal(mention.vector)
                    if mention.vector is not None
                    else None,
                ),
            )
        names = frontier_prompt_hash()
        for prompt_hash, donor in outcome.donors.items():
            reuse.confirm(
                conn, "flat", prompt_hash, outcome.chunk_id, donor,
                _names_left if prompt_hash == names else lambda _: set(),
            )
        conn.commit()


def _clickup_header_chunk(source_id: str) -> tuple[str, str, str] | None:
    """``(chunk_id, residual text, full text)`` of a ClickUp source's header chunk.

    ``None`` unless the source came from ClickUp intake and its first chunk
    (``ordinal = 0``) carries the structured header lines (Step 2.1).
    """
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT c.id, c.text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            "WHERE c.source_id = %s AND s.origin = 'clickup' AND c.ordinal = 0",
            (source_id,),
        ).fetchone()
    if row is None:
        return None
    parsed = parse_clickup_header(str(row[1]))
    if parsed is None:
        return None
    return str(row[0]), parsed.residual, str(row[1])


def _map_clickup_header(source_id: str, chunk_id: str, text: str) -> None:
    """Write the deterministic header mentions/relations in one transaction."""
    with get_pool().connection() as conn:
        counts = extract_clickup_header(conn, source_id, chunk_id, text)
        conn.commit()
    logger.info("clickup header source=%s chunk=%s: %s", source_id, chunk_id, counts)


def _source_generation(source_id: str) -> tuple[str | None] | None:
    """A reread replaces the source's first chunk along with the remainder."""
    with get_pool().connection() as conn:
        return conn.execute(
            "SELECT (SELECT c.id::text FROM cmap.chunk c WHERE c.source_id = s.id "
            "ORDER BY c.ordinal LIMIT 1) FROM cmap.source s "
            "WHERE s.id = %s AND s.retracted_at IS NULL",
            (source_id,),
        ).fetchone()


def _no_passage_read(source_id: str) -> bool:
    """True when every passage tried in this source failed (#1922)."""
    with get_pool().connection() as conn:
        return conn.execute(
            "SELECT bool_and(failed) FROM ("
            " SELECT bool_or(e.error IS NOT NULL) AS failed FROM cmap.chunk c "
            " JOIN cmap.extraction e ON e.chunk_id = c.id AND e.stage = 'flat' "
            " WHERE c.source_id = %s GROUP BY c.id) tried",
            (source_id,),
        ).fetchone()[0] is True


def handle_classify_extract(  # noqa: C901 - over the limit before the check existed
    job: dict[str, Any], *, should_pause: Callable[[], bool] | None = None
) -> FlatProgress | None:
    """Classify every chunk of one source and extract its flat mentions."""
    payload = job.get("payload") or {}
    source_id = str(payload.get("source_id") or "")
    if not source_id:
        raise ValueError("classify_extract job has no source_id")
    settings = get_settings()
    sliced = should_pause is not None
    if (
        email_files.skip_unless_allowed(source_id)
        or closed_as_private(source_id)
        or held_files.hold(source_id)
    ):
        return FlatProgress({}) if sliced else None
    if skip_if_replaced(source_id):
        return FlatProgress({}, skipped=True) if sliced else None
    checkpoint = (payload.get("flat_checkpoint") or {}) if sliced else {}
    generation = _source_generation(source_id) if sliced else None
    if sliced and (
        generation is None
        or ("generation" in checkpoint and checkpoint["generation"] != generation[0])
    ):
        # Retraction ends this claim. Rereads replace chunk IDs and enqueue the
        # new chain, which must not inherit an older chain's ordinal.
        return FlatProgress({}, skipped=True)
    if generation is not None:
        reopen_failed_source(source_id, generation[0])
    prompts = [classify_prompt_hash(), extract_prompt_hash(), frontier_prompt_hash()]
    after = (
        checkpoint.get("ordinal", -1) if checkpoint.get("prompts") == prompts else -1
    )
    prior_calls = int(checkpoint.get("frontier_calls", 0))
    counters = _CallCounters(settings, prior_calls)

    with get_pool().connection() as conn:
        functions = load_functions(conn)
    header = _clickup_header_chunk(source_id)
    read = generation if sliced else _source_generation(source_id)
    table = source_plan(source_id, read[0] if read else None)
    while True:
        chunks = _load_chunks(
            source_id, after, CLAIM_CHUNKS + 1 if sliced else None, table.skip if table else set()
        )
        has_more = sliced and len(chunks) > CLAIM_CHUNKS
        if has_more:
            chunks = chunks[:CLAIM_CHUNKS]
        done_ids, classify_payloads = _load_done_state(
            [chunk_id for chunk_id, _, _ in chunks]
        )
        pending: list[tuple[str, str, int, dict[str, Any] | None]] = []
        for chunk_id, text, ordinal in chunks:
            if chunk_id in done_ids:
                continue
            if header is not None and chunk_id == header[0]:
                # The structured header is mapped without a model.
                if not header[1]:
                    continue
                text = header[1]
            classify_done = classify_payloads.get(chunk_id)
            if classify_done is not None:
                top_label, scores = _classify_half(classify_done)
                if is_chatter(top_label, scores):
                    continue
            pending.append((chunk_id, text, ordinal, classify_done))
        if pending or not has_more or (should_pause is not None and should_pause()):
            break
        # Replaying a frontier cap retry may start with many completed pages.
        # Traverse them without waiting for new job claims or repeating calls.
        after = chunks[-1][2]

    if pending:
        seat = stage_model(settings, "flat")
        counters.names_by = model_now(settings, "flat", seat) if seat else ""
        counters.donors = _find_donors(pending, settings, counters.names_by)
    outcomes: list[ChunkOutcome] = []
    failed = 0
    last_error: Exception | None = None
    retryable = False
    cap_error: FlatCapReached | None = None
    pool_error: PoolTimeout | None = None

    def _one(
        chunk_id: str, text: str, classify_done: dict[str, Any] | None
    ) -> ChunkOutcome:
        """Sort, extract, embed and store one chunk; its result is safe at once."""
        sort_passage(chunk_id, functions, settings)
        outcome = with_retries(
            lambda: _process_chunk(chunk_id, text, counters, classify_done),
            f"flat extraction of chunk {chunk_id}",
            fatal=(FlatCapReached,),
        )
        _embed_outcomes([outcome], counters)
        try:
            _write_outcome(outcome)
        except reuse.DonorGoneError:
            for prompt_hash in outcome.donors:
                counters.donors.pop((prompt_hash, chunk_id), None)
            with get_pool().connection() as conn:
                text = reuse.words_now(conn, chunk_id)
            return _one(chunk_id, text, classify_done)
        for prompt_hash in outcome.donors:
            names = prompt_hash == frontier_prompt_hash()
            counters.bump("names_reused" if names else "labels_reused")
        return outcome

    last_ordinal = after
    paused = False
    deadline = time.monotonic() + CLAIM_SECONDS
    with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=CONCURRENCY) as pool:
        for start in range(0, len(pending), CONCURRENCY):
            if should_pause is not None and (
                should_pause() or (start > 0 and time.monotonic() >= deadline)
            ):
                paused = True
                break
            wave = pending[start : start + CONCURRENCY]
            futures = {
                # Helper threads keep the job's pricing tier (#891).
                pool.submit(copy_context().run, _one, chunk_id, text, classify_done): chunk_id
                for chunk_id, text, _, classify_done in wave
            }
            for future in as_completed(futures):
                try:
                    outcomes.append(future.result())
                except FlatCapReached as exc:
                    # Cap-deferred work remains eligible on a retry.
                    cap_error = exc
                except PoolTimeout as exc:
                    # Nothing is wrong with the passage: the job goes back and
                    # reads it again, never recorded as unreadable (#1922).
                    pool_error = exc
                except Exception as exc:
                    # One bad chunk never costs the source its other chunks.
                    failed += 1
                    last_error = exc
                    retryable = retryable or not is_non_retryable_exception(exc)
                    logger.warning(
                        "flat chunk %s failed for good: %s", futures[future], exc
                    )
                    record_chunk_failure(futures[future], "flat", str(exc))
            if cap_error is not None or pool_error is not None:
                break
            last_ordinal = wave[-1][2]

    if cap_error is not None:
        record_job_usage(job.get("id"), counters.usage, add=sliced)
        raise cap_error
    if pool_error is not None:
        if not (sliced and outcomes):
            raise pool_error
        paused = True  # keep what was read, and count what it cost
    if paused or has_more:
        if not paused:
            last_ordinal = chunks[-1][2]
        assert generation is not None
        return FlatProgress(
            counters.usage,
            {
                "generation": generation[0],
                "ordinal": last_ordinal,
                "prompts": prompts,
                "frontier_calls": prior_calls + counters.usage.get("frontier_calls", 0),
            },
            did_work=bool(outcomes or failed),
        )

    if sliced and _source_generation(source_id) != generation:
        return FlatProgress(counters.usage, skipped=True)

    if header is not None:
        _map_clickup_header(source_id, header[0], header[2])
    if table is not None:
        save_plan(source_id, table)
    try:
        with get_pool().connection() as conn:
            tabular = map_tabular_source(conn, source_id)
    except Exception as exc:  # noqa: BLE001 - mapping never strands the source
        logger.warning("structured mapping source=%s failed: %s", source_id, exc)
        tabular = {"chunks": 0}
    try:
        warn_of_many_names(source_id)
    except Exception as exc:  # noqa: BLE001 - a warning never strands the source
        logger.warning("new names of source=%s not counted: %s", source_id, exc)
    if tabular["chunks"]:
        logger.info("structured mapping source=%s: %s", source_id, tabular)
    logger.info(
        "classify_extract source=%s chunks=%d mentions=%d failed=%d usage=%s",
        source_id,
        len(chunks),
        sum(len(outcome.mentions) for outcome in outcomes),
        failed,
        counters.usage,
    )
    if (failed or checkpoint) and not outcomes and _no_passage_read(source_id):
        # Never finish done with nothing read (#1922).
        record_job_usage(job.get("id"), counters.usage, add=sliced)
        error = FlatError(f"no passage could be read: {last_error}")
        error.non_retryable = False
        # An earlier slice may have failed for a reason that passes, so only a
        # job that ran in one piece can be given up on at once.
        if last_error is not None and not retryable and not checkpoint:
            mark_non_retryable(error)
        raise error from last_error
    if sliced:
        assert generation is not None
        return FlatProgress(
            counters.usage, relations_source_id=source_id, generation=generation[0]
        )
    record_job_usage(job.get("id"), counters.usage)
    if job.get("id") is not None:
        enqueue_job("relations", {"source_id": source_id})
    return None


def _embed_outcomes(outcomes: list[ChunkOutcome], counters: _CallCounters) -> None:
    """Embed every mention text and attach the vectors to the mentions."""
    texts: list[str] = []
    for outcome in outcomes:
        for mention in outcome.mentions:
            texts.append(mention.embed_text)
    if not texts:
        return
    vectors = embed_texts(texts, counters.settings, counters.usage)
    cursor = 0
    for outcome in outcomes:
        for mention in outcome.mentions:
            mention.vector = vectors[cursor]
            cursor += 1
