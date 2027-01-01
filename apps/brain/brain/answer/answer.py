"""Question answering over the company map (plan step 9; C4 scoped answering).

``POST /answer`` asks one question in one of three modes:

- ``auto`` — route first (C4): the question and its conversation history are
  classified to 0–3 functions with the C2 classifier (``prompts/function_assign.md``).
  No function ⇒ company-wide mode. A confident top function (weight ≥ 0.5) ⇒
  scoped mode on the routed functions. Low confidence ⇒ one hybrid prompt with
  the top function's scope plus the company report (never two answers
  concatenated).
- ``local`` — scoped mode forced: the same classifier routes the question and
  retrieval is restricted to the routed functions' material; with no routed
  function the scope is the whole map (the forced-mode contract). Candidates
  are entities and chunks assigned to the routed functions
  (``cmap.*_function.weight`` ≥ 0.2) plus entities one hand-off/sequence hop
  across the function boundary. A similarity floor (0.25 cosine) drops
  "nearest of nothing" hits; when nothing survives and no report or flow is in
  scope the answer is an honest don't-know. Expansion around the seeds is
  ranked by similarity to the question × relation-kind weight (never global
  popularity). Alias seeding matches on word boundaries and ignores aliases
  under 3 characters.
- ``global`` — company-wide mode: the company report plus the function
  reports, the function reports always selected by relevance through the map
  step (``prompts/answer_map.md``), citing finding source_ids resolved to
  titles and the prompt's own evidence text.

Both modes assemble their context under a hard token ceiling
(``BRAIN_ANSWER_CONTEXT_TOKENS``, default 12,000) in priority order — function
report → ordered process flow (E2) → relations → quotes → passages — and never
exceed it. Every answer returns ``functions_consulted`` and ``context_tokens``.

Citations require substantial verbatim text from the prompt. Company-wide
citations identify an exact finding and one of that finding's sources.
After drafting, each cited sentence is checked against its evidence. A failed
sentence gets one rewrite attempt. The answer keeps verified sentences and
lists unverified topics as unknowns. History is supplied by the caller.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import json
import logging
import math
import re
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from itertools import combinations
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import Any

import httpx
from psycopg import Error as PostgresError
from psycopg.errors import QueryCanceled
from psycopg_pool import PoolTimeout

from brain import entity_vector, passage_index
from brain.answer import calc, check_backup, lexical, tidy
from brain.answer.impact import scenario_subject, trace_impact
from brain.answer.lenses import apply_prior, default_lens_trace, lens_block, lens_keys
from brain.answer.numbers import (
    late_sample_items,
    offered_sentences,
    stored_number_items,
)
from brain.authority import load_active_rules, rules_for
from brain.clickup_durations import clickup_duration_items
from brain.config import Settings, get_settings
from brain.constitution import framing_block, framing_used, say_in_pop_words
from brain.contradictions import disagreement_evidence, disagreement_lines
from brain.corrections import (
    _RENAME_ALIAS_SOURCE,
    apply_edge_edit,
    entity_key,
    entity_key_sets,
    load_corrections,
)
from brain.db import get_pool, page_connections
from brain.embed import embed_texts, vector_literal
from brain.extract.relations import DEFAULT_MAX_FRONTIER_CALLS, _complete_items
from brain.feedback import disputed_statements, same_statement
from brain.flow_understanding import (
    STALE_DAYS,
    closed_steps,
    flow_named_by_open,
    load_main_flows,
    main_flow_lines,
)
from brain.function_assign import (
    _call_decision_classify,
    load_functions,
    scores_to_weights,
)
from brain.function_assign import (
    build_prompt as build_function_prompt,
)
from brain.function_assign import (
    validate_response as validate_function_response,
)
from brain.graph.communities import EDGE_KIND_WEIGHTS, _tokens, edge_rank
from brain.graph.project import connect as connect_graph
from brain.intake.business_rules import rule_tag
from brain.intake.retract import CLEAR_TRACE_SQL, permanently_gone
from brain.item_journey import (
    add_designflow_citations,
    is_journey_question,
    item_trace_items,
    journey_items,
)
from brain.learnings import apply_learning_tiebreaker, authority_group
from brain.llm import resolve_provider
from brain.own_words import Texts, codes, copies, folded, withheld_texts
from brain.questions import answering
from brain.read.writer import MAX_BEFORE, certain_locator, messages_of
from brain.scoring import (
    effective_authority_multiplier,
    format_source_tag,
    recency_multiplier,
    rule_matches_source,
)
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.text_util import count_units, fold_key, sentence_slices, sentence_spans
from brain.versions import superseded_source_ids
from brain.visibility import (
    alias_visible_sql,
    shown_descriptions,
    source_visible_sql,
    visible_names,
)

_EMPLOYEE_ID: ContextVar[str | None] = ContextVar("_EMPLOYEE_ID", default=None)
_ASK_FAILURES: ContextVar[list[str] | None] = ContextVar("_ASK_FAILURES", default=None)

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
LOCAL_PROMPT_PATH = PROMPTS_DIR / "answer_local.md"
GLOBAL_PROMPT_PATH = PROMPTS_DIR / "answer_global.md"
MAP_PROMPT_PATH = PROMPTS_DIR / "answer_map.md"
SUPPORT_CHECK_PROMPT_PATH = PROMPTS_DIR / "support_check.md"
SUPPORT_REWRITE_PROMPT_PATH = PROMPTS_DIR / "support_rewrite.md"
NUMBER_PICK_PROMPT_PATH = PROMPTS_DIR / "number_pick.md"

TOP_ENTITIES = 8
# #1920: entities the compact (binary) vector index hands to the exact ranking and
# the word match. 1000 keeps about 98% of the exact nearest eight.
ENTITY_CANDIDATE_POOL = 1000
# #1920: from this many scoped assignments, the nearest search loads the scope
# once instead of testing each candidate (an index read apiece, about 1 ms cold).
# Smaller scopes keep the per-row test so Postgres can read the scope first.
LARGE_ENTITY_SCOPE = 30_000
GRAPH_NODE_CAP = 60
# #1920: the graph step reaches up to about 12,000 entities, and each stored vector
# is a disk page. Their cached signatures choose this many for the exact score. On
# 18 real questions the lowest of the 60 kept sat at place 188 in that order.
GRAPH_EXACT_POOL = 600
GRAPH_EDGE_CAP = 150
CHUNKS_RESTRICTED = 20
CHUNKS_UNRESTRICTED = 25
COMPRESS_MIN_TOKENS = 6000
MAP_BATCH = 10
HISTORY_TURNS = 6
# #768: thinking tokens count against this cap. Live 2026-12-09 the answer
# seat used ~7,000 of 8,000 on a normal answer and hit the cap on a rerun of
# the same question, cutting the JSON so 14 of 20 citations were lost.
MAX_TOKENS = 16000
ASK_ATTEMPTS = 3

# C4 function scoping (tune on the approved set; plan §9 C4).
# A chunk/entity assignment below this weight does not put its function's
# material in scope.
FUNCTION_WEIGHT_FLOOR = 0.2
# Cosine floor on retrieval: "nearest of nothing" is not evidence.
SIMILARITY_FLOOR = 0.25
# Below this top function weight, routing confidence is low and the answer
# runs the top function's scope plus the company report in ONE prompt.
ROUTE_MIN_WEIGHT = 0.5
# Bound on the nearest-entity query; on timeout the answer degrades.
NEAREST_ENTITY_TIMEOUT_MS = 12000
# #1920: every search statement has its own bound, and each stage stops
# starting work before its caller's hard cap, so finished results are kept.
SEARCH_QUERY_TIMEOUT_MS = 8000
ENTITY_SEARCH_S = 27.0
CHUNK_SEARCH_S = 17.0
# #1920: a common word matches hundreds of thousands of passages, too many to
# rank. Word matching ranks only this many matches, nearest to the question.
LEXICAL_CANDIDATE_POOL = 60
# Per-query bound on the graph store (ms); on failure the answer degrades.
GRAPH_QUERY_TIMEOUT_MS = 15000
_LENS: ContextVar[str | None] = ContextVar("answer_lens", default=None)
_ANSWER_STAGE: ContextVar[str] = ContextVar("answer_stage", default="answer")
# C2/#768: one end-to-end answer budget, well under the web's 300 s cap. Every
# stage checks the time left, stops adding work and answers from what it has;
# each stop is recorded in strategies_fired so the screen flags less evidence.
ANSWER_BUDGET_S = 150.0
# Time kept back for the final answer call once evidence gathering stops.
FINAL_CALL_RESERVE_S = 60.0
_DEADLINE: ContextVar[float | None] = ContextVar("answer_deadline", default=None)
_RESERVE_MAP_CALL: ContextVar[Callable[[bool], None] | None] = ContextVar(
    "reserve_map_call", default=None
)
_BUDGET_STOPS: ContextVar[list[str] | None] = ContextVar(
    "answer_budget_stops", default=None
)


@contextlib.contextmanager
def _timed(stage: str) -> Any:
    """Log one timing line per answer stage (C2/#768: find where the budget goes)."""
    t0 = time.monotonic()
    try:
        yield
    finally:
        logger.info(
            "answer stage %s took %.1fs (%.0fs left)",
            stage,
            time.monotonic() - t0,
            _time_left(),
        )


def _time_left() -> float:
    """Seconds left in this answer's budget (infinite outside an answer)."""
    deadline = _DEADLINE.get()
    if deadline is None:
        return float("inf")
    if _RESERVE_MAP_CALL.get() is not None:
        deadline -= FINAL_CALL_RESERVE_S
    return deadline - time.monotonic()


def _note_budget_stop(name: str) -> None:
    stops = _BUDGET_STOPS.get()
    if stops is not None and name not in stops:
        stops.append(name)


# Evaluations credit the configured model, so neither retry layer may replace it.
_ALLOW_MODEL_FALLBACK: ContextVar[bool] = ContextVar("answer_allow_fallback", default=True)
# Set while the answer seat's provider is down: an already-seated model on
# another provider answers instead (2026-12-13 outage: provider 503s).
_MODEL_OVERRIDE: ContextVar[str | None] = ContextVar(
    "answer_model_override", default=None
)
# Seats tried, in order, when the answer seat's provider fails. Only models
# POP Admin already seats are used; this never seats a new model.
FALLBACK_STAGES = ("reports", "recommend", "converse")
_OUTAGE = re.compile(r"returned HTTP 5\d\d\b")
# Alias seeding: word-boundary matches only, and never for short aliases.
ALIAS_MIN_CHARS = 3
_ALIAS_EDGE = r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])"

# H1 sentence support checks (plan Phase H): one flat-seat call per sentence,
# run in parallel. Above SUPPORT_PARALLEL_MAX checked sentences the staged
# path checks sentences carrying numbers, names or negations first.
MIN_CITATION_UNITS = 6
GLOBAL_CITATIONS_PER_SENTENCE = 3
SUPPORT_ATTEMPTS = 3
SUPPORT_MAX_TOKENS = 800
SUPPORT_PARALLEL = 8
SUPPORT_PARALLEL_MAX = 24
SUPPORT_BUDGET_S = 12.0
# At most this many extra checks per answer, for sentences without a source number.
SUPPORT_BESIDE_MAX = 6
SUPPORT_VERDICTS = ("supported", "partly", "not")
UNCITED_TAG = "(uncited)"
UNSUPPORTED_TAG = "(unsupported — my inference)"
VERIFYING_TAG = "(verifying)"
SUPPORT_TAGS = (UNSUPPORTED_TAG, UNCITED_TAG, VERIFYING_TAG)
_NEGATION = re.compile(
    r"\b(no|not|never|without|nobody|nothing|none|neither|nor|cannot|"
    r"can't|don't|doesn't|isn't|aren't|wasn't|weren't|won't|shouldn't|"
    r"wouldn't|couldn't)\b",
    re.IGNORECASE,
)
_CJK_NEGATION = re.compile(r"[未不无没非勿]")
_NAME = re.compile(r"\b[A-Z][a-z]{2,}\b")

_MARKER = re.compile(r"\[(\d+)\]")
# A trailing [n] or support-mark run belongs to the sentence before it:
# _renumber writes "text. [1]" and the marks land the same way.
_RUN_PIECE = (
    r"(?:\[\d+\]|"
    + re.escape(UNSUPPORTED_TAG)
    + "|"
    + re.escape(UNCITED_TAG)
    + "|"
    + re.escape(VERIFYING_TAG)
    + r")"
)
_LEADING_MARKER_RUN = re.compile(rf"^(?:\s*{_RUN_PIECE})+")

# D2 history-reach seam: a question explicitly about the past may surface
# superseded facts (labelled as history); anything else is current-only.
_HISTORY_MARKERS = (
    "until",
    "before ",
    "back when",
    "back then",
    "used to",
    "formerly",
    "previously",
    "old version",
    "older version",
    "previous version",
    "old rule",
    "earlier rule",
    "earlier version",
    "history",
    "historical",
    "no longer",
    "in those days",
    "at the time",
    "prior to",
    "as it was",
    "what changed",
    "how did it work",
)
_HISTORY_PREFIX = (
    "[SUPERSEDED VERSION — shown because this question is about the past]\n"
)


def is_history_question(question: str) -> bool:
    """True when the question explicitly asks about how things used to be."""
    folded = " " + question.casefold()
    return any(marker in folded for marker in _HISTORY_MARKERS)


class AnswerError(RuntimeError):
    """Raised when a question cannot be answered."""


class AnswerCapReached(AnswerError):
    """Raised when ``BRAIN_MAX_FRONTIER_CALLS_PER_JOB`` is used up."""


# ------------------------------------------------------------------ model IO


class _DeadlineReached(AnswerError):
    """No time remains for another provider request."""


def _check_deadline(_payload: dict[str, Any] | None = None) -> None:
    if _time_left() <= 0:
        raise _DeadlineReached("answer deadline reached")


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    """POST one frontier chat-completions request in JSON mode."""
    model = _MODEL_OVERRIDE.get() or stage_model(settings, _ANSWER_STAGE.get())
    if model is None:
        raise AnswerError("BRAIN_CHAT_MODEL or BRAIN_FRONTIER_MODEL is not set")
    _check_deadline()
    return stage_chat(
        _ANSWER_STAGE.get(),
        messages,
        settings,
        model=model,
        temperature=0,
        max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=min(120.0, _time_left()),
        before_send=_check_deadline,
        error_cls=AnswerError,
        label="frontier answer",
        _allow_model_fallback=_ALLOW_MODEL_FALLBACK.get(),
    )


def parse_model_json(content: str, list_fields: tuple[str, ...]) -> dict[str, Any]:
    """Parse one model JSON object, salvaging fields out of cut-off output.

    Same robustness chain as steps 5-8: tolerate a code fence, trailing
    commas and content returned as text blocks; salvage the known fields when
    the closing brace never arrived.
    """
    text = content.strip()
    fenced = re.fullmatch(r"```[a-zA-Z]*\n(.*?)\n?```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        body = re.sub(r",(\s*[}\]])", r"\1", text[start : end + 1])
        try:
            value = json.loads(body, strict=False)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict):
            return value
    salvaged: dict[str, Any] = {}
    match = re.search(r'"answer_md"\s*:\s*("(?:[^"\\]|\\.)*")', text)
    if match is not None:
        try:
            salvaged["answer_md"] = json.loads(match.group(1))
        except json.JSONDecodeError:
            salvaged["answer_md"] = match.group(1).strip('"')
    for name in list_fields:
        items = _complete_items(text, name)
        if items:
            salvaged[name] = items
    if salvaged:
        salvaged["truncated"] = True
        return salvaged
    raise AnswerError(f"answer response is not JSON: {content[:300]!r}")


def _is_provider_outage(exc: BaseException) -> bool:
    """A 5xx or a timeout from the provider: worth another provider, not a retry."""
    if isinstance(exc, httpx.TimeoutException | httpx.TransportError):
        return True
    cause = exc.__cause__
    if isinstance(cause, httpx.TimeoutException | httpx.TransportError):
        return True
    return bool(_OUTAGE.search(str(exc)))


def _failure_class(exc: Exception) -> str:
    """A text-free label for one failed answer attempt: type and HTTP status."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    cause = exc.__cause__
    if status is None and cause is not None:
        status = getattr(getattr(cause, "response", None), "status_code", None)
    if status is None and isinstance(exc, AnswerError):
        # The provider embeds the status and private response body in the message.
        match = re.search(r"returned HTTP ([1-5][0-9]{2})\b", str(exc))
        if match:
            status = int(match.group(1))
    kind = type(cause or exc).__name__
    return (
        f"answer_attempt_failed:{kind}:{status}"
        if status
        else f"answer_attempt_failed:{kind}"
    )


def _fallback_answer_model(settings: Settings) -> str | None:
    """The first already-seated model on another, keyed provider; None if none."""
    primary = stage_model(settings, _ANSWER_STAGE.get())
    if not primary:
        return None
    primary_base = resolve_provider(primary, settings)[0]
    for stage in FALLBACK_STAGES:
        candidate = stage_model(settings, stage)
        if not candidate or candidate == primary:
            continue
        base, key = resolve_provider(candidate, settings)
        if key and base != primary_base:
            return candidate
    return None


def _ask(prompt: str, settings: Settings, usage: dict[str, int]) -> dict[str, Any]:
    """One frontier JSON answer, with a timing line (see ``_ask_inner``)."""
    with _timed("model_call"):
        return _ask_inner(prompt, settings, usage)


def _ask_inner(
    prompt: str, settings: Settings, usage: dict[str, int]
) -> dict[str, Any]:
    """One JSON answer from the frontier model, retrying transient failures.

    Retry an answer cut off at the output cap while attempts and budget remain.
    Return the best salvaged answer when no complete response is available.
    When the answer seat's provider is down (5xx or timeout), the remaining
    attempts go to an already-seated model on another provider.
    """
    last_error: Exception | None = None
    salvaged: dict[str, Any] | None = None
    reserve_call = _RESERVE_MAP_CALL.get()
    override_token = None
    try:
        for attempt in range(ASK_ATTEMPTS):
            try:
                _check_deadline()
                if reserve_call is not None:
                    reserve_call(attempt > 0)
                result = _ask_once(prompt, settings, usage)
            except (AnswerCapReached, _DeadlineReached):
                if salvaged is not None:
                    return salvaged
                raise
            except (AnswerError, httpx.HTTPError) as exc:
                logger.warning("answer call failed: %s", exc)
                last_error = exc
                failures = _ASK_FAILURES.get()
                if failures is not None:
                    failures.append(_failure_class(exc))
                if (
                    _ALLOW_MODEL_FALLBACK.get()
                    and override_token is None
                    and _is_provider_outage(exc)
                ):
                    fallback = _fallback_answer_model(settings)
                    if fallback:
                        logger.warning(
                            "answer seat provider unavailable; answering with seated model %s",
                            fallback,
                        )
                        override_token = _MODEL_OVERRIDE.set(fallback)
                        usage["answer_fallback"] = usage.get("answer_fallback", 0) + 1
                continue
            if not result.get("truncated"):
                return result
            logger.warning("answer cut off at the output cap; asking again")
            if salvaged is None or len(result.get("citations") or []) > len(
                salvaged.get("citations") or []
            ):
                salvaged = result
    finally:
        if override_token is not None:
            _MODEL_OVERRIDE.reset(override_token)
    if salvaged is not None:
        return salvaged
    raise AnswerError("frontier answer failed after retries") from last_error


def _ask_once(prompt: str, settings: Settings, usage: dict[str, int]) -> dict[str, Any]:
    cap = settings.brain_max_frontier_calls_per_job
    if cap is None:
        cap = DEFAULT_MAX_FRONTIER_CALLS
    used = usage.get("frontier_calls", 0)
    if used >= cap:
        raise AnswerCapReached(
            f"BRAIN_MAX_FRONTIER_CALLS_PER_JOB cap of {cap} reached while answering"
        )
    usage["frontier_calls"] = used + 1
    messages = [{"role": "user", "content": prompt}]
    if _DEADLINE.get() is None or _RESERVE_MAP_CALL.get() is not None:
        body = _post_chat(messages, settings)
    else:
        # Transport timeouts do not bound provider backoff or internal retries.
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(
                contextvars.copy_context().run, _post_chat, messages, settings
            )
            body = future.result(timeout=max(0.0, _time_left()))
        except FuturesTimeout as exc:
            raise _DeadlineReached("answer deadline reached") from exc
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    tokens = (body.get("usage") or {}).get("total_tokens")
    if isinstance(tokens, int):
        usage["frontier_tokens"] = usage.get("frontier_tokens", 0) + tokens
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AnswerError("frontier answer response has no message content") from exc
    cut_off = body["choices"][0].get("finish_reason") in ("length", "max_tokens")
    if isinstance(content, list):
        content = "".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    if content is None:
        raise AnswerError("frontier answer response has no message content")
    if not isinstance(content, str):
        raise AnswerError("frontier answer response has no message content")
    parsed = parse_model_json(content, ("citations", "unknowns", "points"))
    if cut_off:
        parsed["truncated"] = True
    return parsed


# ------------------------------------------------------- flat support checks


def _post_flat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    """POST one flat-seat JSON request (H1's sentence checks and rewrites)."""
    model = stage_model(settings, "flat")
    if model is None:
        raise AnswerError("BRAIN_FLAT_MODEL or BRAIN_FRONTIER_MODEL is not set")
    _check_deadline()
    return stage_chat(
        "flat",
        messages,
        settings,
        model=model,
        temperature=0,
        max_tokens=SUPPORT_MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=min(60.0, _time_left()),
        before_send=_check_deadline,
        error_cls=AnswerError,
        label="flat support",
        _allow_model_fallback=_ALLOW_MODEL_FALLBACK.get(),
    )


def _flat_json_field(content: str, field: str) -> str | None:
    """One string field out of a flat-seat JSON reply, salvaging like step 9."""
    text = content.strip()
    fenced = re.fullmatch(r"```[a-zA-Z]*\n(.*?)\n?```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        body = re.sub(r",(\s*[}\]])", r"\1", text[start : end + 1])
        try:
            value = json.loads(body, strict=False)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict) and isinstance(value.get(field), str):
            return str(value[field])
    match = re.search(rf'"{field}"\s*:\s*"([^"]*)"', text)
    if match is not None:
        return match.group(1)
    return None


# Prompts whose reply came back without a usable value, for the check's log.
_EMPTY_REPLIES: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "empty_replies", default=None
)


def _flat_ask(
    prompt: str, settings: Settings, field: str, *, stop_on_failure: bool = False
) -> tuple[str | None, int]:
    """One flat-seat JSON reply after retries; ``(value, tokens)``, value None on failure.

    ``stop_on_failure`` gives up at the first failed call, for a caller with a backup.
    """
    total = 0
    empty = _EMPTY_REPLIES.get()
    for _attempt in range(SUPPORT_ATTEMPTS):
        if _time_left() <= 0:
            break
        try:
            body = _post_flat([{"role": "user", "content": prompt}], settings)
        except (AnswerError, httpx.HTTPError) as exc:
            logger.warning("flat support call failed: %s", exc)
            if stop_on_failure:
                break
            continue
        tokens = (body.get("usage") or {}).get("total_tokens")
        if isinstance(tokens, int):
            total += tokens
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            content = None
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        value = _flat_json_field(content, field) if isinstance(content, str) else None
        if value is not None:
            return value, total
        if empty is not None:
            empty.append(prompt)
    return None, total


def _render_support(template: str, sentence: str, quotes: list[str]) -> str:
    """Fill a support prompt's sentence and evidence slots."""
    return template.replace("{{sentence}}", sentence).replace(
        "{{evidence}}", "\n\n".join(quote for quote in quotes if quote)
    )


def _with_source(
    cite: dict[str, Any], *, titled: bool = True, authority: bool = True
) -> str:
    """A cited quote under its source's title and rule status.

    Without them the check cannot see whose rule it is or whether it is approved.
    A rule's authority can be a whole story, which the rewrite step would retell:
    it gets the status alone. The rule's section heading names what a short quote
    such as "me or sales decides" is about.
    """
    locator = cite.get("locator")
    if not authority and isinstance(locator, dict):
        locator = {**locator, "authority": None, "effective_date": None}
    title = " ".join(str(cite.get("title") or "").split()) if titled else ""
    if title and isinstance(locator, dict) and rule_tag(locator):
        title = " › ".join([title, *map(str, (locator.get("heading_path") or [])[1:])])
    label = " ".join(
        part for part in (title and f"[Source: {title}]", rule_tag(locator)) if part
    )
    return f"{label}\n{cite['quote']}" if label else str(cite["quote"])


# A rewrite that talks about its evidence tells the reader nothing about the work.
_ABOUT_EVIDENCE = re.compile(
    r"\b(?:cited|quoted|quotation|evidence|excerpt|passage|fragment|sentence|question"
    r"|inquiry|the speaker)\b",
    re.I,
)
# A draft sentence saying the material lacks something: a gap, not a failed claim.
_GAP = re.compile(
    r"[\s*_-]*(?:(?:the|this|these)\s+(?:\w+\s+)?(?:data|records?|sources?|passages?)\s+"
    r"(?:(?:do|does|did|is|are)(?:\s+not|n['’]t)|(?:contains?|gives?|shows?|has|have)\s+no)\b"
    r"|I\s+(?:can(?:not|['’]t)|could(?:\s+not|n['’]t))"
    r"\s+(?:determine|tell|say|verify|confirm|answer)\b)",
    re.I,
)
# Speaks about the material itself, such as what it lacks: a remark, not a fact about the work.
_ABOUT_MATERIAL = re.compile(
    r"\bDATA\b|\b(?:the|this|these|those|no)\s+(?:\w+\s+)?(?:data|records?|sources?|passages?|excerpts?)\b"
    r"|\bI\s+(?:can(?:not|['’]t)|could(?:\s+not|n['’]t))\b",
    re.I,
)
# What narrows a sentence, and the words a rewrite may say it with instead.
_LIMITS = tuple(
    (re.compile(rf"\b(?:{said})\b", re.I), re.compile(rf"\b(?:{kept})\b", re.I))
    for said, kept in (
        (r"if|when(?:ever)?|provided that|as long as",
         r"if|unless|provided|when(?:ever)?|once|as long as"),
        (r"once",
         r"if|unless|provided|when\w*|once|as long as|after|following|upon"),
        (r"unless|except(?:ions?)?|excluding|(?:aside|apart) from|other than",
         r"unless|except\w*|exclud\w*|(?:aside|apart) from|other than|only|solely|alone|without|until|if"),
        (r"only|solely|alone|exclusively",
         r"only|solely|alone|exclusively|just|sole|nobody|no one|other than|(?:aside|apart) from"
         r"|unless|itself|(?:not|cannot) .*\b(?:until|before)"),
        (r"until|before|prior to",
         r"until|till|before\w*|prior|ahead|advance|earlier|pending|wait\w* (?:on|for)|unless|without|first"),
        (r"after", r"after\w*|once|following|upon|when|later|since|then"),
        (_NEGATION.pattern,
         _NEGATION.pattern + r"|unable|barred?|bars|prohibit\w*|forbid\w*|absent|lacks?|ended"
         r"|expired|instead|rather|un[a-z]{5,}"),
    )
)
_PROPOSED = re.compile(r"\b(?:propos\w*|(?:not|un)(?: yet)?[ -]?approved)\b", re.I)
_SAYS = r"(?:said|says|wrote|writes|asked|answered|replied|told|describe[sd]|confirmed)"
_SPEAKER = re.compile(
    rf"\b(?:(?:[Hh]e|[Ss]he|[Tt]hey|message|reply|e-?mail)\b[^.;]{{0,40}}?|[A-Z]\w+\s+){_SAYS}\b"
)
_NAMES = re.compile(r"\b[A-Z][\w'’&]*(?:[ -][A-Z][\w'’&]*)*")
# A label counts only with its colon: "**Only sourcing** sees it" is no lead-in.
# One that limits the sentence ("Except for Ross:") stays; ", not measured" does not.
_LEAD_IN = re.compile(
    r"\s*(?:[-*+]\s+)?(?:(?![^:]*(?<!, )\b(?i:only|except\w*|unless|if|not|before|after|until|when|once|without)\b[^:]*:)"
    r"(?:\*\*[^*]+(?:\*\*:|:\*\*)|[A-Z][\w -]{1,30}:)\s*)?"
)


def _lost_limit(
    original: str, rewritten: str, quotes: list[str], supported: bool = False
) -> str | None:
    """What a rewrite left out so that it says more than the sentence did, in one word.

    A condition, exception, name, number, date or speaker counts as lost when the
    rewrite has no word for it. When the quote itself has it, the check has seen
    it and judges the rewrite; what only the sentence says, nobody else misses.
    A lost "proposed" always counts, as does a name that only the title gives.
    Codes of up to three capitals (PO, FOB) are not taken for names.
    A ``supported`` sentence is rewritten only for its wording: its quotes hold all
    it says, so the second check misses nothing, and only a lost "proposed" counts.
    """
    before = _LEAD_IN.sub("", _MARKER.sub("", original), count=1).replace("**", "")
    after = _MARKER.sub("", rewritten)
    if _PROPOSED.search(original) and not _PROPOSED.search(after):
        return "proposed"
    if supported:
        return None
    titles = " ".join(q.partition("\n")[0] for q in quotes if q.startswith("["))
    seen = "\n".join(q.partition("\n")[2] if q.startswith("[") else q for q in quotes)
    speaker = _SPEAKER.search(before)
    if speaker and not re.search(rf"\b(?:{_SAYS}|reply|message|e-?mail|according)\b", after):
        return "speaker"
    # A closing contrast only stresses what was said ("per line, not the whole order"),
    # unless it takes something out ("all samples, not ..."; "not those on hold").
    # There "except" can stand for "not".
    contrast = re.search(r",(?: and)? (?:not|rather than)\b[^,;]*$", before, re.I)
    if contrast:
        takes_out = re.search(r"\b(?:all|every|any|each)\b", before[:contrast.start()], re.I) or re.search(
            r"\b(?:not|than) (?:those|the ones|any|if|when)\b", contrast[0], re.I
        )
        if takes_out and not re.search(
            r"\b(?:not|rather than|except\w*|exclud\w*|other than|without|instead of)\b",
            f"{after}\n{seen}", re.I,
        ):
            return "contrast"
        before = before[:contrast.start()]
    if any(
        said.search(before) and not kept.search(after) and not kept.search(seen)
        for said, kept in _LIMITS
    ):
        return "condition"
    numbers = [set(re.findall(r"\d+(?:[.,]\d+)*", text)) for text in (before, after, seen)]
    if numbers[0] - numbers[1] - numbers[2]:
        return "number"
    # A capital that opens a sentence or a quotation need not be a name.
    names = [
        name[0].removeprefix("A ")
        for name in _NAMES.finditer(before)
        if name[0].startswith("A ") or not re.search(r"(?:^|[.!?:\"“])\s*$", before[: name.start()])
    ]
    first = re.match(r"[A-Z]\w+", before)
    if first and re.search(rf"[\w:]\s{first[0]}\b", f"{titles}\n{seen}"):
        names.append(first[0])
    known = set(re.findall(r"\w+", f"{after}\n{seen}".casefold()))
    lost = any(
        words and not any(word in known for word in words)
        for name in names
        if (words := re.findall(r"\w{2,}", re.sub(r"\b(?:[A-Z]{1,3}|DATA)\b", "", name).casefold()))
    )
    return "name" if lost else None


def _loses_a_limit(
    original: str, rewritten: str, quotes: list[str], supported: bool = False
) -> bool:
    return _lost_limit(original, rewritten, quotes, supported) is not None


# Opens by pointing at the sentence before it.
_POINTS_BACK = re.compile(r"\s*(?:That|This|These|Those|They|It|The same)\b")
_FILLER = frozenset(
    "the an and or of to in on for from by with at as is are was were be been being it its "
    "this that these those then than there also both only solely just so such which who whom "
    "whose what when where while has have had do does did can could may will would about "
    "once per".split()
)


def _content_words(text: str) -> list[str]:
    """Words that carry meaning, cut to five letters so "billing" meets "bills"."""
    words = re.findall(r"[^\W_]+", _MARKER.sub("", text).casefold())
    return [word[:5] for word in words if word not in _FILLER]


def _says_the_same(short: str, full: str, quotes: list[str]) -> bool:
    """True when ``full`` already tells the reader everything ``short`` does.

    A word only ``short`` has must be its own wording: one its evidence uses, a
    name, a number or a negation is a fact ``full`` does not state. Shared words
    must come in the same order: who pays whom is told by order alone.
    """
    marks, told, full_told = (
        set(_MARKER.findall(short)), _content_words(short), _content_words(full)
    )
    words = set(told)
    if not marks or not quotes or not marks <= set(_MARKER.findall(full)) or len(words) < 4:
        return False
    if bool(_NEGATION.search(short)) != bool(_NEGATION.search(full)):
        return False
    if not _codes(short) <= _codes(full):
        return False
    if bool(re.search(r"\bby\b", short, re.I)) != bool(re.search(r"\bby\b", full, re.I)):
        return False
    alone = words - set(full_told)
    rest = iter(full_told)
    if not all(word in rest for word in told if word not in alone):
        return False
    named = set(
        _content_words(" ".join(re.findall(r"\b[A-Z]\w*|\w*\d\w*", _MARKER.sub("", short))))
    )
    return len(alone) * 5 <= len(words) * 2 and not alone & (
        named | set(_content_words(" ".join(quotes)))
    )


def _repeats(
    texts: dict[int, str], quotes: dict[int, list[str]], reworded: set[int]
) -> set[int]:
    """Kept sentences to drop because another kept one says the same.

    Sentences are reworded one by one from shared evidence, so two can end up
    alike. A sentence with a heading or a list number stays: it holds its place.
    """
    gone: set[int] = set()
    for first, second in combinations(sorted(texts), 2):
        if first in gone or second in gone or not {first, second} & reworded:
            continue
        for short, full in ((second, first), (first, second)):
            text = texts[short]
            if re.match(r"\s*\d+[.)]", text) or "**" in text:
                continue
            if _says_the_same(text, texts[full], quotes[short]):
                gone.add(short)
                break
    return gone


def _support_verdict(
    sentence: str, quotes: list[str], settings: Settings
) -> tuple[str | None, int]:
    """``supported`` / ``partly`` / ``not`` for one sentence; None when unverifiable."""
    prompt = _render_support(
        SUPPORT_CHECK_PROMPT_PATH.read_text(encoding="utf-8"), sentence, quotes
    )
    used = 0
    if _ALLOW_MODEL_FALLBACK.get() and check_backup.available(settings):
        # Q168: the flat model first, then the decision model, then the usual backup.
        token = _ALLOW_MODEL_FALLBACK.set(False)
        try:
            raw, used = _flat_ask(prompt, settings, "support", stop_on_failure=True)
        finally:
            _ALLOW_MODEL_FALLBACK.reset(token)
        verdict = (raw or "").strip().casefold()
        if verdict in SUPPORT_VERDICTS:
            return verdict, used
        backup, tokens = check_backup.ask(sentence, quotes, settings, time_left=_time_left())
        used += tokens
        if backup:
            return backup, used
    raw, tokens = _flat_ask(prompt, settings, "support")
    verdict = (raw or "").strip().casefold()
    return (verdict if verdict in SUPPORT_VERDICTS else None), used + tokens


def _rewrite_sentence(
    sentence: str, quotes: list[str], settings: Settings
) -> tuple[str | None, int]:
    """One rewrite attempt of a sentence against its evidence; None on failure."""
    prompt = _render_support(
        SUPPORT_REWRITE_PROMPT_PATH.read_text(encoding="utf-8"), sentence, quotes
    )
    return _flat_ask(prompt, settings, "sentence")


_LIST_MARKER = r"[ \t]*(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]+|(?=\r?$))"
_LIST_PREFIX = re.compile(_LIST_MARKER, re.MULTILINE)
# "**1. Title**", "## 1. Title", "- **1. Title**" and "**Step 1. Title**": the stop
# after the number ends no sentence.
_HEADING_NUMBER = (
    r"[ \t]*(?:[-+*][ \t]+)?(?:#{1,6}[ \t]+(?:\*\*)?|\*\*)"
    r"(?:[^\W\d_]+[ \t]+)?[0-9]{1,9}[.)][ \t]+"
)
_BLOCK_PREFIX = re.compile(rf"{_HEADING_NUMBER}|{_LIST_MARKER}", re.MULTILINE)
# The break before a table row; _rejoined takes it back under a header's divider line.
_ROW_BREAK = rf"\r?\n(?=[ \t]*\|)(?!{tidy.TABLE_DIVIDER}\r?$)"
_MARKDOWN_BOUNDARY = re.compile(
    rf"(\r?\n(?:[ \t]*\r?\n)+|\r?\n(?={_HEADING_NUMBER}|{_LIST_MARKER})|{_ROW_BREAK})",
    re.MULTILINE,
)
# "| 10." at the start of a table cell is its number, not a sentence.
_CELL_NUMBER = re.compile(r"\|[ \t]*(?:\*\*)?\d{1,3}\.$")
# A table's divider line: the header above it stays with the first row under it.
_DIVIDER_END = re.compile(rf"(?:^|\n){tidy.TABLE_DIVIDER}$")


def _has_factual_content(text: str) -> bool:
    """Count words and numbers, excluding bare list and citation markers."""
    text = text.strip()
    marker = _LIST_PREFIX.match(text)
    if marker:
        text = text[marker.end() :]
    return any(ch.isalnum() for ch in _MARKER.sub("", text))


def _is_heading(text: str) -> bool:
    """A heading, a lead-in ending in a colon or a bare list number: it claims nothing."""
    text = text.removesuffix(UNCITED_TAG).strip()
    bare = text.strip("*_# \t")
    if not _has_factual_content(bare) or text.startswith("#") or bare.endswith((":", "：")):
        return True
    # Bold alone is ambiguous. Only treat short, nonnumeric labels as headings.
    label = re.fullmatch(
        rf"(?:{_LIST_MARKER})?\*\*(?:[0-9]{{1,9}}[.)][ \t]+)?([^*\d.!?。！？]+)\*\*", text
    )
    if not label or len(label[1].split()) > 3:
        return False
    return not re.search(
        r"\b(?:is|are|was|were|has|have|must|will|can)\b", label[1], re.I
    )


def _needs_priority(sentence: str) -> bool:
    """Numbers, names or negations: the sentences checked first on the staged path."""
    bare = _MARKER.sub("", sentence)
    if re.search(r"\d", bare):
        return True
    if _NEGATION.search(bare) or _CJK_NEGATION.search(bare):
        return True
    words = _NAME.findall(bare)
    return any(words[1:])


def supported_share_of(answer_md: str, citations: list[dict[str, Any]]) -> float:
    """Share of sentences H1 found supported — the number returned and scored.

    A sentence counts as supported when it carries a kept ``[n]`` marker and
    none of H1's marks (``(unsupported — my inference)`` after the rewrite
    attempt, ``(uncited)`` when it has no citation, ``(verifying)`` when the
    check did not run). Bare list and citation markers stay out of the count.
    This is what B2's ``supported_sentence_share`` seam reads.
    """
    sentences = [s for s, _sep in _support_slices(answer_md) if _has_factual_content(s)]
    if not sentences:
        return 0.0
    kept = len(citations)
    supported = 0
    for sentence in sentences:
        if any(tag in sentence for tag in SUPPORT_TAGS):
            continue
        if calc.CALC_TAG in sentence or any(
            1 <= int(value) <= kept for value in _MARKER.findall(sentence)
        ):
            supported += 1
    return round(supported / len(sentences), 4)


# What to do with a sentence as soon as its first check is in (#1920); run by the
# worker that checked it, so no more calls run at once than before.
_AFTER_CHECK: contextvars.ContextVar[Callable[[int, str | None, int], None] | None] = (
    contextvars.ContextVar("after_check", default=None)
)


def _checked_then_followed(
    index: int, sentence: str, quotes: list[str], settings: Settings
) -> tuple[str | None, int]:
    verdict, tokens = _support_verdict(sentence, quotes, settings)
    follow = _AFTER_CHECK.get()
    if follow is not None:
        follow(index, verdict, tokens)
    return verdict, tokens


def _check_wave(
    items: list[tuple[int, str, list[str]]], settings: Settings, *, rewrite: bool = False
) -> tuple[dict[int, str | None], int]:
    """Run one wave of checks or rewrites within the answer deadline."""
    verdicts: dict[int, str | None] = {}
    tokens = 0
    if not items:
        return verdicts, tokens
    if _time_left() <= 0:
        _note_budget_stop("answer_budget_verify")
        return verdicts, tokens
    pool = ThreadPoolExecutor(max_workers=min(SUPPORT_PARALLEL, len(items)))
    try:
        futures = {
            pool.submit(
                contextvars.copy_context().run,
                *(
                    (_rewrite_sentence, sentence, quotes, settings)
                    if rewrite
                    else (_checked_then_followed, index, sentence, quotes, settings)
                ),
            ): index
            for index, sentence, quotes in items
        }
        timeout = None if _DEADLINE.get() is None else max(0.0, _time_left())
        for future in as_completed(futures, timeout=timeout):
            verdict, used = future.result()
            verdicts[futures[future]] = verdict
            tokens += used
    except FuturesTimeout:
        _note_budget_stop("answer_budget_verify")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return verdicts, tokens


def _run_checks(
    items: list[tuple[int, str, list[str]]], settings: Settings
) -> tuple[dict[int, str | None], int]:
    """Parallel checks; staged priority-first above the cap (plan §13 latency).

    The simple parallel path ships for up to ``SUPPORT_PARALLEL_MAX`` checked
    sentences. Above that, sentences carrying numbers, names or negations are
    checked first and the rest only while the p95 budget holds.
    """
    if len(items) <= SUPPORT_PARALLEL_MAX:
        return _check_wave(items, settings)
    priority = [item for item in items if _needs_priority(item[1])]
    rest = [item for item in items if not _needs_priority(item[1])]
    started = time.monotonic()
    verdicts, tokens = _check_wave(priority, settings)
    if time.monotonic() - started < SUPPORT_BUDGET_S:
        more, more_tokens = _check_wave(rest, settings)
        verdicts.update(more)
        return verdicts, tokens + more_tokens
    for index, _sentence, _quotes in rest:
        verdicts[index] = None
    return verdicts, tokens


def _check_calculations(
    slices: list[tuple[str, str]], usage: dict[str, int]
) -> tuple[set[int], set[int]]:
    """C1 computed claims: recompute each ``[calc:id]`` under current rights.

    A sentence passes only when every calculation it names reproduces the
    stated result, population, denominator and units from inputs the reader
    can still see; a quoted part of the same sentence is checked separately.
    """
    ok: set[int] = set()
    failed: set[int] = set()
    known = calc.registered()
    visible = calc.visible_source_ids(_EMPLOYEE_ID.get())
    rejected = 0
    for index, (sentence, _separator) in enumerate(slices):
        ids = calc.CALC_MARKER.findall(sentence)
        if not ids:
            continue
        reasons = [
            calc.check_computed_claim(sentence, known[cid], visible)
            if cid in known
            else "unknown calculation"
            for cid in ids
        ]
        if any(reasons):
            logger.warning(
                "calculation check failed: %s",
                "; ".join(r for r in reasons if r),
            )
            failed.add(index)
            rejected += 1
        else:
            ok.add(index)
    usage["calc_checked"] = usage.get("calc_checked", 0) + len(ok) + len(failed)
    usage["calc_rejected"] = usage.get("calc_rejected", 0) + rejected
    return ok, failed


LEFT_OUT = "A detail was left out: it could only be given in a private message's own words."


def _copied(sentence: str, withheld: Texts, shown: Texts) -> bool:
    return copies(_MARKER.sub("", sentence), withheld, shown)


def _codes(sentence: str) -> set[str]:
    return codes(_MARKER.sub("", sentence))


def _read_texts(result: dict[str, Any], citations: list[dict[str, Any]]) -> tuple[Texts, Texts]:
    """Folded raw text of the withheld sources, and the quotes of open ones.

    A cited source counts whole, not only its quote; of the others, the passages
    the prompt showed, since the model may copy what it does not cite. Which
    sources are withheld is ``mail_privacy``'s decision (#2053).
    """
    passages = {
        str(item["id"])
        for item in (result.get("_trace") or {}).get("items_kept_in_budget") or []
    }
    ids: set[str] = set()
    for cite in citations:
        with contextlib.suppress(ValueError):
            ids.add(str(uuid.UUID(str(cite.get("source_id") or ""))))
    if not ids and not passages:
        return (), ()
    with get_pool().connection() as conn:
        withheld, hidden = withheld_texts(conn, ids, passages)
    # The rewrite step may only name a source whose title readers may see.
    result["_open_sources"] = ids - hidden
    shown = [
        str(c.get("quote") or "") for c in citations if str(c.get("source_id")) not in hidden
    ]
    return tuple(withheld), tuple(map(folded, shown))


def _in_full(cites: list[dict[str, Any]], passage_of: dict[str, str]) -> list[dict[str, Any]]:
    """The citations with their whole passage in place of the quote."""
    return [
        {**cite, "quote": passage_of.get(str(cite.get("chunk_id")), cite["quote"])}
        for cite in cites
    ]


def _supported_in_full(
    items: dict[int, tuple[str, list[dict[str, Any]]]],
    passage_of: dict[str, str],
    settings: Settings,
) -> tuple[dict[int, str | None], int]:
    """The sentences that their whole passages support, and the tokens used."""
    wave = [
        (key, text, [_with_source(cite) for cite in full])
        for key, (text, cites) in items.items()
        if (full := _in_full(cites, passage_of)) != cites
    ]
    verdicts, tokens = _check_wave(wave, settings)
    return {key: verdict for key, verdict in verdicts.items() if verdict == "supported"}, tokens


def _passage_texts(citations: list[dict[str, Any]]) -> dict[str, str]:
    """The whole passage behind each citation that quotes one."""
    ids = {str(cite["chunk_id"]) for cite in citations if cite.get("chunk_id")}
    if not ids:
        return {}
    predicate, params = source_visible_sql("s", _EMPLOYEE_ID.get())
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT c.id::text, c.text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            f"WHERE c.id = ANY(%s::uuid[]) AND {predicate}",
            [sorted(ids), *params],
        ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


NOT_VERIFIED = "I couldn't verify an answer. Ask your manager who can confirm it."
PARTLY_VERIFIED = (
    "I couldn't verify a complete answer. Ask your manager who can confirm "
    "the remaining details.\n\n"
)
NOT_FULLY_ANSWERED = "The records do not fully answer this question.\n\n"
SEARCH_CUT = (
    "Part of the search did not finish, so this answer may be missing something. "
    "Please ask again.\n\n"
)
GAP_PREFIX = "Not answered: "


def _unknown_line(topic: str) -> str:
    """What was left out, as one line: a gap in the records or a failed claim."""
    if _GAP.match(topic):
        return GAP_PREFIX + topic.replace("DATA", "data")
    return f"Could not verify: {topic}"


def _opens_with_gap(slices: list[tuple[str, str]]) -> bool:
    """True when the draft's first statement says the records lack the answer."""
    first = next(
        (s for s, _ in slices if _has_factual_content(s) and not _is_heading(s)), ""
    )
    return UNCITED_TAG in first and bool(_GAP.match(first))


def _state_offered_numbers(
    question: str,
    history: list[dict[str, str]],
    result: dict[str, Any],
    settings: Settings,
    usage: dict[str, int],
) -> dict[str, Any]:
    """Give an answer that failed its check the stored numbers that answer it.

    The draft may state a stored number in its own words, which the check never
    lets through. The model then only chooses among the offered sentences: the
    reader gets them as stored, after the same check, before what else passed it.
    """
    offered = offered_sentences()
    if result.get("answered", True) or not offered:
        return result
    prompt = (
        NUMBER_PICK_PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{history}}", _render_history(history))
        .replace("{{question}}", question)
        .replace("{{sentences}}", "\n".join(f"{i}. {s}" for i, s in enumerate(offered, 1)))
    )
    picked, tokens = _flat_ask(prompt, settings, "numbers")
    usage["support_calls"] = usage.get("support_calls", 0) + 1
    usage["support_tokens"] = usage.get("support_tokens", 0) + tokens
    chosen = {int(n) for n in re.findall(r"\d+", picked or "")}
    sentences = [s for i, s in enumerate(offered, 1) if i in chosen]
    if not sentences:
        return result
    stated = _verify_support(
        {
            **result,
            "answer_md": "\n\n".join(sentences),
            "citations": [],
            "answered": True,
            "unknowns": [
                item
                for item in result["unknowns"]
                if not str(item).startswith(("Could not verify", GAP_PREFIX))
            ],
        },
        settings,
        usage,
    )
    if not stated["answered"]:
        return result
    checked = str(result["answer_md"])
    if checked.startswith(PARTLY_VERIFIED):
        others = "".join(
            sentence + separator
            for sentence, separator in _support_slices(checked.removeprefix(PARTLY_VERIFIED))
            if _LIST_PREFIX.sub("", sentence.strip()) not in stated["answer_md"]
        ).strip()
        stated["answer_md"], stated["citations"] = _keep_referenced_citations(
            f"{stated['answer_md']}\n\n{others}".strip(), result["citations"]
        )
        known = {item["id"] for item in stated["calculations"]}
        stated["calculations"] += [c for c in result["calculations"] if c["id"] not in known]
        stated["supported_share"] = supported_share_of(
            stated["answer_md"], stated["citations"]
        )
    return stated


def _verify_support(
    result: dict[str, Any], settings: Settings, usage: dict[str, int]
) -> dict[str, Any]:
    """Keep verified sentences and move unresolved topics to unknowns."""
    token = _EMPTY_REPLIES.set([])
    try:
        with _timed("verify_support"):
            return _verify_support_inner(result, settings, usage)
    finally:
        _EMPTY_REPLIES.reset(token)


def _log_checks(
    planned: list[tuple[int, str, list[str]]],
    verdicts: dict[int, str | None],
    copied: set[int],
    adopted: dict[int, str],
    rechecked: dict[int, str],
) -> None:
    """One line per checked sentence, numbers and outcomes only, never its text."""
    empty = _EMPTY_REPLIES.get() or []
    for index, sentence, quotes in planned:
        asked = {sentence, rechecked.get(index, sentence)}
        if index in adopted:
            outcome = "reworded"
        elif index in copied:
            outcome = "left_out_private_wording"
        elif verdicts.get(index) == "supported":
            outcome = "kept"
        else:
            outcome = "left_out" if verdicts.get(index) else "left_out_unchecked"
        logger.info(
            "sentence check: verdict=%s private_wording=%s quote_chars=%d rechecked=%s "
            "empty_replies=%d outcome=%s",
            verdicts.get(index) or "none", index in copied, sum(map(len, quotes)),
            index in rechecked,
            sum(f"SENTENCE:\n{text}\n" in prompt for prompt in empty for text in asked),
            outcome,
        )


def _fit_rewrite(original: str, rewritten: str) -> str:
    """A rewrite in its original's place: same bullet or number, whole bold, one stop."""
    if rewritten.count("**") % 2:
        rewritten = rewritten.replace("**", "")
    rewritten = re.sub(r"\s*[;,:]((?:\s*\[\d+\])+)\.?\s*$", r".\1", rewritten)
    marker = _LIST_PREFIX.match(original)
    if marker:
        if prefix := _LIST_PREFIX.match(rewritten):
            rewritten = rewritten[prefix.end() :]
        rewritten = marker[0] + rewritten.lstrip()
    return rewritten


def _sources_beside(
    slices: list[tuple[str, str]], numbers: dict[int, list[int]], skip: set[int]
) -> list[tuple[int, str, list[int]]]:
    """(slice, its text with the neighbour's markers, those numbers) for uncited sentences.

    The writer often puts one source number behind the last of two sentences that
    both rest on it. Such a sentence is checked against the cited one next to it in
    its paragraph or list item, the following one first. Remarks about what the
    material lacks, and headings, state nothing that could be checked; one that
    opens with "This" or "They" does not say what it is about.
    """
    out: list[tuple[int, str, list[int]]] = []
    for index, (sentence, separator) in enumerate(slices):
        if index in skip or not sentence.endswith(UNCITED_TAG) or _is_heading(sentence):
            continue
        text = sentence.removesuffix(UNCITED_TAG).rstrip()
        if _ABOUT_MATERIAL.search(text) or _POINTS_BACK.match(text):
            continue
        beside = []
        if "\n" not in separator:
            beside.append(index + 1)
        if index and "\n" not in slices[index - 1][1]:
            beside.append(index - 1)
        for other in beside:
            if found := numbers.get(other):
                out.append((index, text + "".join(f" [{n}]" for n in found), found))
    return out


def _log_refusals(refusals: Iterable[tuple[str | None, str | None]], attempt: str = "") -> None:
    """A line for each rewrite a guard refused: the verdict and the guard, never text."""
    for verdict, guard in refusals:
        if guard:
            logger.info("rewrite refused: verdict=%s guard=%s%s", verdict, guard, attempt)


def _check_and_rewrite(
    planned: list[tuple[int, str, list[str]]],
    rewrite_from: dict[int, list[str]],
    copied: set[int],
    calc_ok: set[int],
    withheld: Texts,
    shown: Texts,
    settings: Settings,
    passages: dict[int, tuple[list[str], list[str]]] | None = None,
    supported_by_passage: set[int] | None = None,
) -> tuple[
    dict[int, str | None], dict[int, str], int, list[int], list[tuple[int, str, list[str]]]
]:
    """Check each sentence, rewrite the ones that fail and check the rewrites.

    Returns the first verdicts, the adopted rewrites, the tokens used, the
    sentences sent to rewrite and the rewrites sent to a second check.
    ``rewrite_from`` is the evidence as the rewrite step may see it.

    ``passages`` holds, for the check and for the rewrite, the whole passages
    behind a sentence's quotes. A rewrite often loses a limit only because the
    quote is too short: then the passage decides whether the sentence itself is
    right, else a rewrite from the passage gets one more chance (#520).
    """
    quotes_by_index = {index: quotes for index, _sentence, quotes in planned}
    sentence_by_index = {index: sentence for index, sentence, _quotes in planned}

    def needs_rewrite(index: int, verdict: str | None) -> bool:
        return (verdict in ("partly", "not") or index in copied) and index not in calc_ok

    def refusal(
        index: int, verdict: str | None, rewritten: str | None, quotes: list[str]
    ) -> str | None:
        """The guard that refuses a rewrite, as one word; None when none does."""
        original = sentence_by_index[index]
        if rewritten is None:
            return "empty"
        if sorted(_MARKER.findall(rewritten)) != sorted(_MARKER.findall(original)):
            return "markers"
        if _copied(rewritten, withheld, shown):
            return "wording"
        if lost := _lost_limit(original, rewritten, quotes, verdict == "supported"):
            return lost
        if _ABOUT_EVIDENCE.search(rewritten) and not _ABOUT_EVIDENCE.search(original):
            return "evidence"
        # Only its wording was wrong, so every number and code must survive.
        if verdict == "supported" and not _codes(original) <= _codes(rewritten):
            return "code"
        return None

    def worth_rechecking(
        index: int, verdict: str | None, rewritten: str | None, quotes: list[str]
    ) -> bool:
        return refusal(index, verdict, rewritten, quotes) is None

    # #1920: each sentence goes check, rewrite, re-check on its own, so the step
    # lasts as long as its slowest sentence and not as long as three waves. What
    # is rewritten and adopted is decided by the same two rules either way.
    firsts: dict[int, tuple[str | None, int]] = {}
    early_rewrites: dict[int, tuple[str | None, int]] = {}
    early_rechecks: dict[int, tuple[str | None, int]] = {}

    def follow(index: int, verdict: str | None, used: int) -> None:
        firsts[index] = (verdict, used)
        if not needs_rewrite(index, verdict):
            return
        quotes = quotes_by_index[index]
        answer = _rewrite_sentence(sentence_by_index[index], rewrite_from[index], settings)
        # A call the deadline stopped is left to its wave below, which records that.
        if answer[0] is None and _time_left() <= 0:
            return
        early_rewrites[index] = answer
        if worth_rechecking(index, verdict, answer[0], quotes):
            again = _support_verdict(answer[0], quotes, settings)
            if again[0] is not None or _time_left() > 0:
                early_rechecks[index] = again

    verdicts: dict[int, str | None] = {}
    tokens = 0
    if planned:
        # Above the cap the checks are staged by time, which a follow-up in the
        # same worker would stretch; that path keeps its waves.
        token = _AFTER_CHECK.set(follow if len(planned) <= SUPPORT_PARALLEL_MAX else None)
        try:
            verdicts, tokens = _run_checks(planned, settings)
        finally:
            _AFTER_CHECK.reset(token)
        # A deadline during a follow-up does not take back a finished check.
        for index, (verdict, used) in list(firsts.items()):
            if index not in verdicts:
                verdicts[index] = verdict
                tokens += used
    failed = [
        index
        for index, _sentence, _quotes in planned
        if needs_rewrite(index, verdicts.get(index))
    ]
    adopted: dict[int, str] = {}
    rechecks: list[tuple[int, str, list[str]]] = []
    if failed:
        rewrites = {i: early_rewrites[i][0] for i in failed if i in early_rewrites}
        tokens += sum(early_rewrites[i][1] for i in rewrites)
        more, more_tokens = _check_wave(
            [
                (i, sentence_by_index[i], rewrite_from[i])
                for i in failed
                if i not in rewrites
            ],
            settings,
            rewrite=True,
        )
        rewrites.update(more)
        tokens += more_tokens
        _log_refusals(
            (verdicts.get(i), refusal(i, verdicts.get(i), rewrites.get(i), quotes_by_index[i]))
            for i in failed
        )
        rechecks = [
            (index, rewrites[index], quotes_by_index[index])
            for index in failed
            if worth_rechecking(
                index, verdicts.get(index), rewrites.get(index), quotes_by_index[index]
            )
        ]
        wider = [
            i
            for i, text in rewrites.items()
            if text is not None
            and _loses_a_limit(
                sentence_by_index[i], text, quotes_by_index[i], verdicts.get(i) == "supported"
            )
        ]
        if rechecks:
            recheck_verdicts = {
                i: early_rechecks[i][0] for i, *_ in rechecks if i in early_rechecks
            }
            tokens += sum(early_rechecks[i][1] for i in recheck_verdicts)
            more, more_tokens = _check_wave(
                [item for item in rechecks if item[0] not in recheck_verdicts], settings
            )
            recheck_verdicts.update(more)
            tokens += more_tokens
            for index, rewritten, _quotes in rechecks:
                if recheck_verdicts.get(index) == "supported":
                    adopted[index] = _fit_rewrite(sentence_by_index[index], rewritten)
        looks = {i: passages[i] for i in wider if passages and i in passages}
        whole = [(i, sentence_by_index[i], looks[i][0]) for i in looks if i not in copied]
        more, more_tokens = _check_wave(whole, settings)
        tokens += more_tokens
        right = {i: sentence_by_index[i] for i, verdict in more.items() if verdict == "supported"}
        adopted.update(right)
        again, more_tokens = _check_wave(
            [(i, sentence_by_index[i], look[1]) for i, look in looks.items() if i not in right],
            settings,
            rewrite=True,
        )
        tokens += more_tokens
        _log_refusals(
            (
                (verdicts.get(i), refusal(i, verdicts.get(i), text, looks[i][0]))
                for i, text in again.items()
            ),
            " attempt=2",
        )
        whole = [
            (i, text, looks[i][0])
            for i, text in again.items()
            if text is not None and worth_rechecking(i, verdicts.get(i), text, looks[i][0])
        ]
        more, more_tokens = _check_wave(whole, settings)
        tokens += more_tokens
        reworded = {
            i: _fit_rewrite(sentence_by_index[i], text)
            for i, text, _quotes in whole
            if more.get(i) == "supported"
        }
        adopted.update(reworded)
        if supported_by_passage is not None:
            supported_by_passage.update(right, reworded)
        logger.info(
            "rewrites: made=%d lost_a_limit=%d right_by_passage=%d reworded_from_passage=%d",
            len(rewrites), len(wider), len(right), len(reworded),
        )
    return verdicts, adopted, tokens, failed, rechecks


def _shown_calculations(
    slices: list[tuple[str, str]],
    calc_ok: set[int],
    calc_failed: set[int],
    verified_at: str,
) -> tuple[dict[str, dict[str, Any]], dict[int, str], list[str], set[int]]:
    """The references to show, the sentences worked out again, and their ids.

    The last value holds the places that would only say one of them a second time.

    A source hidden while the answer is checked takes its calculation with it. That
    calculation is worked out again from what the reader may still see (#1921); the
    new sentence passes the same check and reference build, or stays out. Indexes
    move between ``calc_ok`` and ``calc_failed``.
    """

    def build(ids: list[str]) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        visible = calc.visible_source_ids(_EMPLOYEE_ID.get())
        shown = _build_calculation_references(ids, verified_at, visible)
        return {item["id"]: item for item in shown}

    # A calculation whose sources cannot be shown takes its sentence with it.
    calc_ids = {index: calc.CALC_MARKER.findall(slices[index][0]) for index in sorted(calc_ok)}
    references = build([cid for ids in calc_ids.values() for cid in ids])
    unshown = {index for index, ids in calc_ids.items() if not references.keys() >= set(ids)}
    calc_ok -= unshown
    calc_failed |= unshown
    reworked: dict[int, str] = {}
    ids_again: list[str] = []
    done: set[str] = set()  # the lost calculations already said again
    said_again: set[int] = set()
    for index in sorted(calc_failed):
        named = calc.CALC_MARKER.findall(slices[index][0])
        if len(named) == 1 and named[0] in done:
            said_again.add(index)
            continue
        try:
            again = _reworked_sentence(slices[index][0])
            if again is None:
                continue
            sentence, calc_id = again
            shown = build([calc_id])
        except Exception as exc:  # noqa: BLE001 - the sentence stays out, as before
            logger.warning("a calculation could not be worked out again: %s", type(exc).__name__)
            break  # a slow database must not be waited for once per calculation
        if calc_id in shown:
            references |= shown
            reworked[index] = calc.CALC_MARKER.sub(calc.CALC_TAG, sentence)
            ids_again.append(calc_id)
            done.add(named[0])
    calc_failed.difference_update(reworked.keys() | said_again)
    calc_ok.update(reworked)
    if reworked:
        logger.info("calculations worked out again: %d", len(reworked))
    return references, reworked, ids_again, said_again


def _reworked_sentence(sentence: str) -> tuple[str, str] | None:
    """The sentence and id of a calculation that lost a source, worked out again.

    ``None`` when it stated no single calculation, lost no source, or cannot be
    worked out from what the reader may see.
    """
    ids = calc.CALC_MARKER.findall(sentence)
    old = calc.registered().get(ids[0]) if len(ids) == 1 else None
    if old is None or old.rework is None:
        return None
    visible = calc.visible_source_ids(_EMPLOYEE_ID.get())
    if visible(old.source_ids()) == old.source_ids():
        return None  # it failed for another reason
    new = old.rework()
    if new is None:
        return None
    marker = calc.register(new)
    lead = re.match(r"(?:[-*+] |[0-9]+[.)] )?", sentence)
    again = f"{lead[0] if lead else ''}{calc.claim(new)} {marker}."
    if calc.check_computed_claim(again, new, visible) is not None:
        return None
    return again, new.id


def _verify_support_inner(
    result: dict[str, Any], settings: Settings, usage: dict[str, int]
) -> dict[str, Any]:
    """The support check behind ``_verify_support``."""
    answer_md = str(result.get("answer_md") or "")
    citations = [
        item for item in (result.get("citations") or []) if isinstance(item, dict)
    ]
    slices = _support_slices(answer_md)
    withheld, shown = _read_texts(result, citations)
    open_sources = result.pop("_open_sources", set())
    copied = {
        index
        for index, (sentence, _separator) in enumerate(slices)
        if _copied(sentence, withheld, shown)
    }
    calc_ok, calc_failed = _check_calculations(slices, usage)
    verified_at = datetime.now(UTC).isoformat()
    planned: list[tuple[int, str, list[str]]] = []
    quotes_of: dict[int, list[str]] = {}
    numbers: dict[int, list[int]] = {}
    rewrite_from: dict[int, list[str]] = {}
    # A longer quote must survive the same prompt budget as the original (#768).
    prompt = result.pop("_prompt_evidence", None)
    passage_of = {
        key: text for key, text in _passage_texts(citations).items()
        if prompt is None or text in prompt
    }
    supported_by_passage: set[int] = set()
    passages: dict[int, tuple[list[str], list[str]]] = {}

    def for_rewrite(cites: list[dict[str, Any]]) -> list[str]:
        return [
            _with_source(
                cite, titled=str(cite.get("source_id")) in open_sources, authority=False
            )
            for cite in cites
        ]

    for index, (sentence, _separator) in enumerate(slices):
        if not _has_factual_content(sentence) or index in calc_failed:
            continue
        found = [
            value
            for value in map(int, _MARKER.findall(sentence))
            if 1 <= value <= len(citations) and citations[value - 1].get("quote")
        ]
        cited = [citations[value - 1] for value in found]
        if not cited:
            continue
        planned.append((index, sentence, [_with_source(cite) for cite in cited]))
        quotes_of[index] = [str(cite["quote"]) for cite in cited]
        numbers[index] = list(dict.fromkeys(found))
        rewrite_from[index] = for_rewrite(cited)
        full = _in_full(cited, passage_of)
        if full != cited:
            passages[index] = ([_with_source(cite) for cite in full], for_rewrite(full))
    sentence_by_index = {index: sentence for index, sentence, _quotes in planned}
    # They share the wave of the other checks, and never push it over its cap.
    room = max(0, min(SUPPORT_BESIDE_MAX, SUPPORT_PARALLEL_MAX - len(planned)))
    beside = {
        len(slices) + key: item
        for key, item in enumerate(_sources_beside(slices, numbers, copied | calc_failed)[:room])
    }
    extra = [
        (key, text, [_with_source(citations[n - 1]) for n in found])
        for key, (_index, text, found) in beside.items()
    ]
    # Like a verified calculation, one of these is never reworded.
    verdicts, adopted, tokens, failed, rechecks = _check_and_rewrite(
        planned + extra, rewrite_from, copied, calc_ok | set(beside), withheld, shown, settings,
        passages, supported_by_passage,
    )
    # A quote that holds only part of such a sentence: the whole passage decides.
    half = {
        key: (text, [citations[n - 1] for n in found])
        for key, (_index, text, found) in beside.items()
        if verdicts.get(key) == "partly"
    }
    more, more_tokens = _supported_in_full(half, passage_of, settings)
    verdicts.update(more)
    tokens += more_tokens
    found_beside: dict[int, str] = {}
    for key, (index, text, found) in beside.items():
        if verdicts.get(key) == "supported" and index not in found_beside:
            found_beside[index] = text
            if key in more:
                supported_by_passage.add(index)
                numbers[index] = found
            quotes_of[index] = [str(citations[n - 1]["quote"]) for n in found]
    out: dict[int, str] = {}  # what is shown of each sentence, by its place
    lost = uncited = 0
    references, reworked, kept_calc_ids, said_again = _shown_calculations(
        slices, calc_ok, calc_failed, verified_at
    )
    adopted = {index: text for index, text in adopted.items() if index not in reworked}
    # Draft unknowns can repeat figures or advice from a withdrawn source.
    unknowns = [] if reworked else list(result.get("unknowns") or [])
    if calc_failed:
        unknowns = ["Could not verify a calculation."]
    abstained = bool(result.pop("_abstained", False))
    result.pop("_abstention", None)
    repeats = _repeats(
        {
            index: adopted.get(index, sentence)
            for index, sentence, _quotes in planned
            if index in adopted
            or (verdicts.get(index) == "supported" and index not in copied | calc_ok)
        }
        | found_beside,
        quotes_of,
        set(adopted),
    )
    # A sentence worked out again takes its place, and is no one's repeat.
    adopted.update(reworked)
    repeats |= said_again
    before_cut = False  # the sentence before this one, in its paragraph, was left out
    for index, (sentence, separator) in enumerate(slices):
        if re.fullmatch(r"[\s.,;:!?]+", sentence):
            # The stop after a citation that closed its sentence already: no sentence.
            before_cut = before_cut and "\n" not in separator
            continue
        # One that fails its own check is left out below, and counted there.
        orphan = (
            before_cut
            and index not in calc_ok
            and (index in adopted or verdicts.get(index) == "supported")
            and _POINTS_BACK.match(sentence)
        )
        if index in repeats or orphan:
            pass
        elif index in adopted:
            out[index] = adopted[index]
        elif index in found_beside:
            out[index] = found_beside[index]
        elif index in calc_failed or index in copied or (
            verdicts.get(index) != "supported"
            and (
                index in sentence_by_index
                or UNCITED_TAG in sentence
                or _MARKER.search(sentence)
            )
        ):
            heading = UNCITED_TAG in sentence and _is_heading(sentence)
            if UNCITED_TAG in sentence:
                uncited += not heading
            else:
                # One the check never reached says nothing about what is known.
                lost += index not in sentence_by_index or verdicts.get(index) is not None
            if not calc_failed and not heading and _has_factual_content(
                sentence.removesuffix(UNCITED_TAG).strip().strip("*_# ")
            ):
                topic = _MARKER.sub("", sentence.removesuffix(UNCITED_TAG)).strip()
                unknowns.append(_unknown_line(tidy.unmarked(topic)))
        elif index in calc_ok:
            kept_calc_ids.extend(calc.CALC_MARKER.findall(sentence))
            out[index] = calc.CALC_MARKER.sub(calc.CALC_TAG, sentence)
        else:
            out[index] = calc.CALC_MARKER.sub("", sentence)
        before_cut = index not in out and index not in repeats and "\n" not in separator
    # A sentence cut without a space gets one back.
    joined = tidy.assemble(slices, out, quotes_of, _is_heading)
    verified_md = re.sub(r"(\[\d+\])(?=[A-Za-z0-9])", r"\1 ", joined).strip()
    # Return the evidence that passed the check, including for a shared marker.
    for number in {n for i in supported_by_passage for n in numbers[i]}:
        cite = citations[number - 1]
        passage = passage_of.get(str(cite.get("chunk_id")))
        if passage and passage != cite["quote"]:
            citations[number - 1] = {
                **cite, "quote": passage, "locator": certain_locator(cite.get("locator"), passage)
            }
    verified_md, result["citations"] = _keep_referenced_citations(
        verified_md, citations
    )
    # #520 H2: a draft that lost most of its statements did not answer the question,
    # nor did one made mostly of statements without a source. The two are counted
    # apart: a few remarks must not tip an answer that lost little.
    kept = sum(1 for p in out.values() if _has_factual_content(p))
    _log_checks(
        [(i, text, quotes_of[i]) for i, text, _ in planned],
        verdicts,
        copied,
        adopted,
        {i: text for i, text, _ in rechecks},
    )
    logger.info(
        "sentence checks: kept=%d lost=%d uncited=%d calculations_failed=%d writer_abstained=%s",
        kept, lost, uncited, len(calc_failed), abstained,
    )
    if beside:
        logger.info("sentences beside a source: checked=%d kept=%d", len(beside), len(found_beside))
    abstained = abstained or max(lost, uncited) > kept
    result["answered"] = (
        result.get("answered", True) and not abstained and _has_factual_content(verified_md)
    )
    if not _has_factual_content(verified_md):
        verified_md = NOT_VERIFIED
    elif abstained:
        verified_md = PARTLY_VERIFIED + verified_md
    result["supported_share"] = supported_share_of(verified_md, result["citations"])
    if result["answered"] and _opens_with_gap(slices):
        verified_md = NOT_FULLY_ANSWERED + verified_md
    result["answer_md"] = verified_md
    result["calculations"] = [references[cid] for cid in dict.fromkeys(kept_calc_ids)]
    result["unknowns"] = list(
        dict.fromkeys(
            LEFT_OUT if _copied(str(item), withheld, shown) else item for item in unknowns
        )
    )
    usage["support_calls"] = (
        usage.get("support_calls", 0) + len(planned) + len(extra) + len(rechecks)
    )
    usage["rewrite_calls"] = usage.get("rewrite_calls", 0) + len(failed)
    usage["support_tokens"] = usage.get("support_tokens", 0) + tokens
    return result


MAX_CALC_INPUT_SOURCES = 20


def _build_calculation_references(
    calc_ids: list[str],
    verified_at: str,
    visible: Callable[[set[str]], set[str]],
) -> list[dict[str, Any]]:
    known = calc.registered()
    unique = list(dict.fromkeys(cid for cid in calc_ids if cid in known))
    calculations = [known[cid] for cid in unique]
    needed = set().union(*(item.source_ids() for item in calculations)) if calculations else set()
    if not needed:
        return [calc.reference_dict(item, verified_at, [], 0) for item in calculations]
    visible_ids = visible(needed)
    titles: dict[str, str] = {}
    if visible_ids:
        try:
            predicate, params = source_visible_sql("s", _EMPLOYEE_ID.get())
            with get_pool().connection() as conn:
                rows = conn.execute(
                    "SELECT s.id::text, s.title FROM cmap.source s "
                    f"WHERE s.id = ANY(%s::uuid[]) AND {predicate} ORDER BY s.title, s.id",
                    [sorted(visible_ids), *params],
                ).fetchall()
            titles = {str(sid): str(title) for sid, title in rows}
        except Exception as exc:  # noqa: BLE001 - a missing title never fails the answer
            # The query also re-checks who may see each source, so without it
            # every calculation that rests on a stored source is left out below.
            logger.warning(
                "calculation source titles could not be read; leaving those "
                "calculations out: %s", type(exc).__name__,
            )
    output: list[dict[str, Any]] = []
    for item in calculations:
        item_sources = item.source_ids()
        if item_sources and not (item_sources <= visible_ids and item_sources <= titles.keys()):
            # The sentence goes without a failed check to show why. Numbers only.
            logger.warning(
                "calculation left out: kind=%s sources=%d not_visible=%d no_title=%d",
                item.kind,
                len(item_sources),
                len(item_sources - visible_ids),
                len((item_sources & visible_ids) - titles.keys()),
            )
            continue
        permitted = sorted(
            (
                {"source_id": sid, "title": titles[sid]}
                for sid in item_sources
            ),
            key=lambda source: (source["title"].casefold(), source["source_id"]),
        )
        output.append(
            calc.reference_dict(
                item,
                verified_at,
                permitted[:MAX_CALC_INPUT_SOURCES],
                len(permitted),
            )
        )
    return output


def _measured_items(question: str) -> tuple[list[str], list[None]]:
    """Numbers an answer may state as measured: ClickUp timings, metrics, late samples."""
    timing, timing_evidence = clickup_duration_items(question)
    try:
        stored, stored_evidence = stored_number_items(question)
    except PostgresError:
        # Numbers missing is a gap in the answer; the ClickUp timings still stand.
        logger.warning("stored numbers could not be read", exc_info=True)
        stored, stored_evidence = [], []
    try:
        late, late_evidence = late_sample_items(question, _EMPLOYEE_ID.get())
    except PostgresError:
        logger.warning("late sample counts could not be read", exc_info=True)
        late, late_evidence = [], []
    return timing + stored + late, timing_evidence + stored_evidence + late_evidence


# ------------------------------------------------------------------- routing

_COMPANY_WIDE_ROUTE = "__company_wide__"


def _route_functions_via_decision(
    passage: str, functions: list[dict[str, Any]], settings: Settings
) -> tuple[dict[str, Any], str] | None:
    """Classify a question against the active functions via OpenRouter Decisions."""
    company_wide = {
        "key": _COMPANY_WIDE_ROUTE,
        "name": "Company-wide",
        "description": "Questions about the company as a whole, such as its biggest "
        "bottlenecks, that need a broad view across business functions.",
    }
    return _call_decision_classify(passage, [*functions, company_wide], settings)


def _route_functions(
    question: str,
    history: list[dict[str, str]],
    settings: Settings,
    usage: dict[str, int],
) -> list[dict[str, Any]] | None:
    """Classify the question and its history. None selects company-wide retrieval.

    Uses the deterministic OpenRouter Decisions classifier when available,
    scaling multi-function softmax weights without changing their order.
    Falls back to the chat classifier otherwise.
    With no active function vocabulary there is nothing to route to, and no
    model call is made.
    """
    with get_pool().connection() as conn:
        functions = load_functions(conn)
    if not functions:
        return []
    passage = f"QUESTION:\n{question}\n\n{_render_history(history)}"
    known = {item["key"]: item["id"] for item in functions}
    usage["route_calls"] = usage.get("route_calls", 0) + 1
    decision_res = _route_functions_via_decision(passage, functions, settings)
    if decision_res is not None:
        scores, _used_model = decision_res
        if _COMPANY_WIDE_ROUTE in scores:
            choices = scores_to_weights(
                scores, {**known, _COMPANY_WIDE_ROUTE: ""}, threshold=0.0
            )
            if max(choices, key=choices.get, default=None) == _COMPANY_WIDE_ROUTE:
                return None
        threshold = getattr(
            settings, "brain_decision_function_threshold", FUNCTION_WEIGHT_FLOOR
        )
        raw_weights = scores_to_weights(
            scores, known, threshold=threshold, max_functions=5
        )
        scale = float(len(raw_weights))
        strongest = max(raw_weights.values(), default=0.0)
        if strongest * scale > 1.0:
            scale = 1.0 / strongest
        weights = {key: val * scale for key, val in raw_weights.items()}
    else:
        prompt = build_function_prompt(passage, functions)
        payload = _ask(prompt, settings, usage)
        weights = validate_function_response(payload, known)
    names = {item["key"]: item["name"] for item in functions}
    routed = [
        {
            "id": known[key],
            "key": key,
            "name": names[key],
            "weight": weight,
        }
        for key, weight in weights.items()
    ]
    routed.sort(key=lambda item: (-item["weight"], item["key"]))
    return routed[:5]


# ---------------------------------------------------------------- citations


# The shared splitter cuts after these. It also cuts stored chunks and the private
# filter's lines, so an answer's sentences are rejoined here.
_ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|vs|approx)\.$", re.I)


def _rejoined(sentences: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """``sentences`` with one cut after an abbreviation made whole again."""
    out: list[tuple[str, str]] = []
    for sentence, separator in sentences:
        kept_on = out and (_ABBREVIATION.search(out[-1][0]) or _CELL_NUMBER.search(out[-1][0]))
        if kept_on and "\n" not in out[-1][1]:
            out[-1] = out[-1][0] + out[-1][1] + sentence, separator
        else:
            out.append((sentence, separator))
    return out


def _sentence_slices(text: str) -> list[tuple[str, str]]:
    """Split paragraphs and list items into sentences, keeping soft wraps intact."""
    out: list[tuple[str, str]] = []
    blocks = _MARKDOWN_BOUNDARY.split(text)
    for index in range(0, len(blocks), 2):
        body = blocks[index]
        boundary = blocks[index + 1] if index + 1 < len(blocks) else ""
        marker = _BLOCK_PREFIX.match(body)
        prefix = marker[0] if marker else body[: len(body) - len(body.lstrip())]
        sentences = _rejoined(sentence_slices(body[len(prefix) :])) or [("", "")]
        first, first_separator = sentences[0]
        sentences[0] = prefix + first, first_separator
        last, last_separator = sentences[-1]
        sentences[-1] = last, last_separator + boundary
        if out and _DIVIDER_END.search(out[-1][0]) and body.lstrip().startswith("|"):
            head, gap = out.pop()
            sentences[0] = head + gap + sentences[0][0], sentences[0][1]
        out.extend(sentences)
    return out


def _support_slices(text: str) -> list[tuple[str, str]]:
    """Sentence slices with trailing ``[n]`` runs folded onto their sentence.

    ``_renumber`` writes kept markers after the sentence's final stop
    ("text. [1]"), which a plain split strands as the next fragment's head
    (and splits the CJK "…。[1]" form outright). This folds each leading
    marker run back onto the sentence it belongs to so checks, marks and the
    supported share see "text. [1]" as one unit. Round-trips exactly.
    """
    out: list[list[str]] = []
    for sentence, separator in _sentence_slices(text):
        match = _LEADING_MARKER_RUN.match(sentence) if out else None
        if match is None:
            out.append([sentence, separator])
            continue
        run = match.group(0)
        rest = sentence[match.end() :]
        previous, previous_separator = out[-1]
        out[-1] = [previous + previous_separator + run, ""]
        if rest.strip():
            # The space or line break between them belongs to neither sentence.
            out[-1][1] = rest[: len(rest) - len(rest.lstrip())]
            out.append([rest.lstrip(), separator])
        elif rest or separator:
            out[-1][1] = rest + separator
    return [(sentence, separator) for sentence, separator in out]


# The stop in 'states "invoice upon shipping;" [3], which differs': the sentence goes on
# after its source, with a comma, semicolon, bracket or joining word.
_STOP_INSIDE = re.compile(
    r"""[.;]+(?=["”’')*_]*(?:[ \t]*\[\d+\])+[ \t]*(?:\r?\n[ \t]*)?(?:[,;:](?![ \t]*\[\d)|\([a-z]|"""
    r"(?:and|or|nor|but|yet|so|which|who|whose|while|whereas|although|though|because)\b))"
)


def _space_citations(text: str) -> str:
    """Part "text.[1]" into "text. [1]", and drop a stop inside a sentence.

    Without the space the stop ends no sentence: the next sentences join this one,
    their markers move to the end, and all but the last are kept unchecked.
    A stop inside a sentence would check its second half alone, against the wrong source.
    """
    text = re.sub(r"(\[\d+\])(?=[A-Za-z])", r"\1 ", text)
    return re.sub(r"(?<=[.!?])(?=\[\d+\])", " ", _STOP_INSIDE.sub("", text))


def _renumber(
    answer_md: str, old_to_new: dict[int, int], *, marker_limit: int | None = None
) -> str:
    """Rewrite [n] markers to the filtered citation numbers.

    A marker whose citation was dropped disappears; a sentence left without
    any citation is flagged for the support pass. Bare list markers pass
    through untouched.
    """
    pieces: list[str] = []
    for sentence, separator in _support_slices(_space_citations(answer_md)):
        has_content = _has_factual_content(sentence)
        found = [int(value) for value in _MARKER.findall(sentence)]
        if not found:
            if has_content and not calc.CALC_MARKER.search(sentence):
                pieces.append(sentence + " " + UNCITED_TAG + separator)
            else:
                pieces.append(sentence + separator)
            continue
        kept = list(
            dict.fromkeys(old_to_new[value] for value in found if value in old_to_new)
        )
        kept = kept[:marker_limit]
        stripped = re.sub(r"\s*\[\d+\]", "", sentence)
        stripped = re.sub(r"\s{2,}", " ", stripped).strip()
        numeric_stop = has_content and re.fullmatch(r"[0-9]{1,9}[.)]", stripped)
        if kept:
            markers = "".join(f" [{value}]" for value in kept)
            if numeric_stop:
                # Keep the citation before the stop so Markdown renders the number as text.
                pieces.append(stripped[:-1] + markers + stripped[-1] + separator)
            else:
                pieces.append(stripped + markers + separator)
        elif calc.CALC_MARKER.search(stripped):
            # #768 C1: a verified calculation carries its own [calc:id] proof;
            # a dropped citation beside it must not tag it "(uncited)", which
            # the calculation check then rejects as reworded.
            pieces.append(stripped + separator)
        else:
            if numeric_stop:
                stripped = stripped[:-1]
            pieces.append(stripped + " " + UNCITED_TAG + separator)
    return "".join(pieces)


def _keep_referenced_citations(
    answer_md: str, citations: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    """Compact citation numbers after a sentence or marker was removed."""
    used = sorted(
        {
            int(marker)
            for marker in _MARKER.findall(answer_md)
            if 1 <= int(marker) <= len(citations)
        }
    )
    old_to_new = {old: f"[{new}]" for new, old in enumerate(used, start=1)}
    return (
        _MARKER.sub(lambda match: old_to_new.get(int(match[1]), ""), answer_md),
        [citations[old - 1] for old in used],
    )


def _shown_finding(finding: str, shown: list[str]) -> str:
    """The shown finding this citation copies, whole; empty when there is none.

    The writer often leaves out a finding's tail, such as its source line. The
    check still reads the whole finding, so nothing left out can hide.
    """
    if finding.strip() and finding in shown:
        return finding
    finding = finding.strip()
    if count_units(" ".join(re.findall(r"[^\W_]+", finding))) < MIN_CITATION_UNITS:
        return ""
    whole = {text for text in shown if finding in text}
    return whole.pop() if len(whole) == 1 else ""


def _name_only_sure_writers(
    conn: Any,
    citations: list[dict[str, Any]],
    chunks: dict[str, dict[str, Any]],
    employee_id: str | None,
) -> None:
    """Leave out of each citation a speaker or time that may not be the quote's (#2764)."""
    named = [
        cite
        for cite in citations
        if isinstance(cite["locator"], dict) and cite["locator"].get("speaker")
    ]
    if not named:
        return
    # A long message is cut into several passages; a mail quoted in an earlier one goes on.
    rows = conn.execute(
        "SELECT c.id::text, array_agg(p.text ORDER BY p.ordinal) FROM cmap.chunk c "
        "JOIN cmap.chunk p ON p.source_id = c.source_id AND p.ordinal < c.ordinal "
        "AND p.ordinal >= c.ordinal - %s AND p.locator->>'turn' = c.locator->>'turn' "
        "WHERE c.id = ANY(%s::uuid[]) GROUP BY c.id",
        (MAX_BEFORE + 1, [cite["chunk_id"] for cite in named]),
    ).fetchall()
    before = {str(row[0]): row[1] for row in rows}
    messages = messages_of(conn, [cite["source_id"] for cite in named], employee_id)
    for cite in named:
        key = cite["chunk_id"]
        cite["locator"] = certain_locator(
            cite["locator"],
            chunks[key]["text"],
            cite["quote"],
            before.get(key, ()),
            messages.get(cite["source_id"]),
        )


def _finalize_citations(
    answer_md: str,
    raw_citations: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
    evidence: list[dict[str, Any]] | None = None,
    *,
    prompt_text: str | None = None,
    employee_id: str | None = None,
    bind_findings: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Validate citations against what the prompt showed; renumber markers.

    A citation with a ``chunk_id`` must quote its chunk verbatim (the locked
    rule). A citation with only a ``source_id`` follows the company-wide rule:
    the source must be present in the prompt's evidence and its quote is that
    evidence text. Global citations also name the exact finding.
    """
    answer_md = calc.GROUPED_CITATION.sub(
        lambda match: " ".join(f"[{value.strip()}]" for value in match[1].split(",")),
        answer_md,
    )
    by_id = {chunk["id"]: chunk for chunk in chunks}
    allowed: set[str] = set()
    texts_by_source: dict[str, list[str]] = {}
    for item in evidence or []:
        text = str(item.get("text") or "")
        for raw_id in item.get("source_ids") or []:
            source_id = str(raw_id)
            if not source_id:
                continue
            allowed.add(source_id)
            texts_by_source.setdefault(source_id, []).append(text)
    # Pre-scan source-level citations so visibility/title lookup happens in one
    # batched query and chunk-only answers skip checking out a DB connection.
    source_candidates: dict[int, tuple[str, str, str]] = {}
    lookup_ids: list[str] = []
    seen_lookup_ids: set[str] = set()
    for index, cite in enumerate(raw_citations, start=1):
        if str(cite.get("chunk_id") or ""):
            continue
        source_id = str(cite.get("source_id") or "")
        if source_id not in allowed:
            continue
        finding = str(cite.get("finding") or "")
        if bind_findings:
            finding = _shown_finding(finding, texts_by_source[source_id])
            if not finding:
                continue
        try:
            normalized_id = str(uuid.UUID(source_id))
        except ValueError:
            # Models sometimes cite a word ("REPORTS") instead of a real id;
            # those citations are dropped like any other invalid one.
            continue
        source_candidates[index] = (source_id, normalized_id, finding)
        if normalized_id not in seen_lookup_ids:
            seen_lookup_ids.add(normalized_id)
            lookup_ids.append(normalized_id)

    visible_titles: dict[str, str] = {}
    if lookup_ids:
        vis_sql, vis_params = source_visible_sql(
            "s", employee_id if employee_id is not None else _EMPLOYEE_ID.get()
        )
        with get_pool().connection() as conn:
            rows = conn.execute(
                f"SELECT s.id::text, s.title FROM cmap.source s "
                f"WHERE s.id = ANY(%s::uuid[]) AND {vis_sql}",
                [lookup_ids, *vis_params],
            ).fetchall()
        visible_titles = {str(r[0]): str(r[1]) for r in rows}

    kept: list[dict[str, Any]] = []
    old_to_new: dict[int, int] = {}
    for index, cite in enumerate(raw_citations, start=1):
        chunk_id = str(cite.get("chunk_id") or "")
        quote = str(cite.get("quote") or "")
        if chunk_id:
            chunk = by_id.get(chunk_id)
            if (
                chunk is None
                or count_units(" ".join(re.findall(r"[^\W_]+", quote)))
                < MIN_CITATION_UNITS
                or quote not in chunk["text"]
            ):
                continue
            # #768 5.4: the quote must also be in the final prompt text. A
            # bad chunk citation never falls back to a source-level one.
            if prompt_text is not None and quote not in prompt_text:
                continue
            kept.append(
                {
                    "source_id": chunk["source_id"],
                    "title": chunk["title"],
                    "chunk_id": chunk_id,
                    "quote": quote,
                    "locator": chunk["locator"],
                }
            )
            old_to_new[index] = len(kept)
            continue
        candidate = source_candidates.get(index)
        if candidate is None:
            continue
        source_id, normalized_id, finding = candidate
        title = visible_titles.get(normalized_id)
        if title is None:
            continue
        marker = f"[{index}]"
        paragraph = answer_md
        for sentence, _separator in _support_slices(_space_citations(answer_md)):
            if marker in sentence:
                paragraph = sentence
                break
        kept.append(
            {
                "source_id": source_id,
                "title": title,
                "chunk_id": None,
                "quote": finding
                if bind_findings
                else _supporting_text(paragraph, texts_by_source[source_id]),
                "locator": None,
            }
        )
        old_to_new[index] = len(kept)
    if any(
        isinstance(cite["locator"], dict) and cite["locator"].get("speaker")
        for cite in kept
    ):
        with get_pool().connection() as conn:
            _name_only_sure_writers(
                conn, kept, by_id, employee_id if employee_id is not None else _EMPLOYEE_ID.get()
            )
    marker_limit = GLOBAL_CITATIONS_PER_SENTENCE if bind_findings else None
    answer_md = _renumber(answer_md, old_to_new, marker_limit=marker_limit)
    if bind_findings:
        answer_md, kept = _keep_referenced_citations(answer_md, kept)
    cited = {str(c.get("source_id")) for c in kept}
    needs_dflow = any(
        item.get("designflow_source_id")
        and item.get("stage_name")
        and item.get("designflow_source_id") not in cited
        for item in (evidence or [])
    )
    with (
        get_pool().connection() if needs_dflow else contextlib.nullcontext()
    ) as conn:
        return add_designflow_citations(
            conn,
            answer_md,
            kept,
            evidence or [],
            one_stage_per_sentence=bind_findings,
        )


def _finalize_local(
    answer_md: str,
    raw_citations: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
    evidence: list[dict[str, Any]] | None = None,
    prompt_text: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Scoped/hybrid finalize: verbatim chunk quotes plus prompt-backed reports.

    #768 Step 5.4: ``chunks`` must be only the chunks that survived into the
    final prompt, and when ``prompt_text`` (the surviving evidence exactly as
    rendered, after trimming and any compression) is given, a chunk quote must
    appear verbatim in it as well as in the stored chunk text.
    """
    return _finalize_citations(
        answer_md, raw_citations, chunks, evidence, prompt_text=prompt_text
    )


def _supporting_text(paragraph: str, candidates: list[str]) -> str:
    """The candidate evidence text that shares the most words with the paragraph."""
    if len(candidates) == 1:
        return candidates[0]
    paragraph_words = set(fold_key(paragraph).split())
    best = candidates[0]
    best_score = -1
    for candidate in candidates:
        score = len(paragraph_words & set(fold_key(candidate).split()))
        if score > best_score:
            best = candidate
            best_score = score
    return best


def _finalize_global(
    answer_md: str,
    raw_citations: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    chunks: list[dict[str, Any]] | None = None,
    prompt_text: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Keep only citations to sources the prompt showed; quote the evidence.

    H1: a company-wide citation may name only a source present in the prompt
    (the ``source_ids`` of the rendered findings or mapped points) and its
    quote is that prompt's supporting evidence text — never the nearest
    chunk of the source, which was never shown to the model. When verbatim
    ``chunks`` from ``_global_passages`` are shown in ``PASSAGES``/``QUOTES``,
    ``chunk_id`` citations are verified against them just like local mode.
    """
    return _finalize_citations(
        answer_md,
        raw_citations,
        chunks or [],
        evidence,
        prompt_text=prompt_text,
        bind_findings=True,
    )


# -------------------------------------------------------------------- local


def _fold_question(question: str) -> str:
    """Casefold and strip punctuation so alias names can appear-match."""
    return fold_key(question)


def _alias_matches(question: str, aliases: list[str]) -> bool:
    """Word-boundary alias seeding: short aliases never substring-match.

    An alias under ``ALIAS_MIN_CHARS`` characters is ignored outright, and a
    longer one matches only at ASCII word edges so "cat" never seeds from
    "concatenate". CJK neighbours are not word edges (Chinese has no spaces).
    """
    folded = _fold_question(question)
    for alias in aliases:
        if len(alias) < ALIAS_MIN_CHARS:
            continue
        if re.search(_ALIAS_EDGE % re.escape(alias), folded):
            return True
    return False


def _bounded_rows(
    conn: Any,
    name: str,
    sql: str,
    params: Any,
    *,
    deadline: float | None = None,
    strategies: list[str] | None = None,
    timeout_ms: int = SEARCH_QUERY_TIMEOUT_MS,
    setup: tuple[str, ...] = (),
) -> list[Any]:
    """Run one search statement under its own timeout; on timeout, no rows.

    The statement runs in a savepoint (or its own transaction), so a cancelled
    or failed one is undone alone and the caller keeps what it already found.
    Past ``deadline`` the statement is not started. Other database errors are
    raised to the caller.
    """
    if deadline is not None:
        timeout_ms = min(timeout_ms, int((deadline - time.monotonic()) * 1000))
    if timeout_ms > 0:
        try:
            with conn.transaction():
                conn.execute(f"SET LOCAL statement_timeout = '{timeout_ms}ms'")
                for statement in setup:
                    conn.execute(statement)
                rows = conn.execute(sql, params).fetchall()
                # A released savepoint keeps SET LOCAL; do not pass this
                # statement's remaining time on to the caller's later queries.
                conn.execute("SET LOCAL statement_timeout TO DEFAULT")
                return rows
        except QueryCanceled:
            pass
    logger.warning("search statement %s timed out; answering without it", name)
    note = f"skipped_{name}_timeout"
    if strategies is not None and note not in strategies:
        strategies.append(note)
    return []


def _in_functions(graph: Any, entity_ids: list[str], function_ids: list[str]) -> set[str]:
    """Which of ``entity_ids`` the routed functions' answer may reach.

    Their own entities, plus one hand-off or sequence step across the boundary.
    Only the ids asked about are looked up (#1920): a function holds about
    90,000 entities, and sending them all to the graph took longer than the step.
    """
    if not entity_ids:
        return set()
    boundary = [
        (str(entity_id), str(other_id))
        for entity_id, other_id in graph.query(
            "MATCH (x:Entity)-[r:HANDS_OFF_TO|PRECEDES]-(a:Entity) "
            "WHERE x.id IN $ids RETURN x.id, a.id",
            {"ids": entity_ids},
            timeout=GRAPH_QUERY_TIMEOUT_MS,
        ).result_set
    ]
    asked = sorted({*entity_ids, *(other_id for _, other_id in boundary)})
    with get_pool().connection() as conn:
        members = {
            str(row[0])
            for row in conn.execute(
                "SELECT entity_id::text FROM cmap.entity_function "
                "WHERE entity_id = ANY(%s::uuid[]) "
                "AND function_id = ANY(%s::uuid[]) AND weight >= %s",
                (asked, function_ids, FUNCTION_WEIGHT_FLOOR),
            ).fetchall()
        }
    return {entity_id for entity_id in entity_ids if entity_id in members} | {
        entity_id for entity_id, other_id in boundary if other_id in members
    }


def _name_lookup_ready(conn: Any) -> bool:
    """True once both name lookup indexes are built (they build after start-up)."""
    row = conn.execute(
        "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE i.indrelid = 'cmap.entity'::regclass AND i.indisvalid "
        "AND c.relname = ANY(%s)",
        (list(lexical.NAME_LOOKUP_INDEXES),),
    ).fetchone()
    return row is not None and int(row[0]) == len(lexical.NAME_LOOKUP_INDEXES)


# Half precision here is intended: do not score from cmap.entity again (11-intentional-quirks.md).
def _pool_distances_sql(conn: Any) -> str:
    """Each candidate's distance to the question; from the narrow copy once full.

    Only the distance comes from it: what may be shown is tested on cmap.entity.
    """
    if entity_vector.ready(conn):
        return (
            "SELECT e.entity_id AS id, e.embedding <=> %s::halfvec(1024) AS distance "
            "FROM cmap.entity_vector e WHERE e.entity_id = ANY(%s::uuid[])"
        )
    return (
        "SELECT e.id, e.embedding <=> %s::vector AS distance "
        "FROM cmap.entity e WHERE e.id = ANY(%s::uuid[])"
    )


def _select_entities(
    question: str,
    vector: list[float],
    include_history: bool = False,
    function_ids: list[str] | None = None,
    strategies: list[str] | None = None,
    *,
    employee_id: str | None = None,
) -> list[dict[str, Any]]:
    """Top-8 entities by embedding cosine above the floor, plus lexical and alias matches.

    C4: candidates are limited to the entities of the routed ``function_ids``
    when given; a candidate below ``SIMILARITY_FLOOR`` is never retrieved
    ("nearest of nothing"). D2: an entity whose only mentions sit in superseded
    sources is history and is left out unless the question is about the past.
    """
    # #768 1.2: an entity backed only by retracted or inaccessible sources is
    # never retrieved, even for history questions.
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    vis_sql, vis_params = source_visible_sql("rs", emp)
    live = (
        " AND EXISTS (SELECT 1 FROM cmap.mention m "
        "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        "JOIN cmap.source rs ON rs.id = ch.source_id "
        f"WHERE m.entity_id = e.id AND {vis_sql}"
        + (
            ""
            if include_history
            else " AND NOT EXISTS (SELECT 1 FROM cmap.source_version sv "
            "WHERE sv.supersedes_source_id = ch.source_id AND sv.decided_at IS NOT NULL)"
        )
        # #1920: OFFSET 0 keeps this a test of one entity at a time. As a join
        # the planner built it from every passage (over 60 s on live).
        + " OFFSET 0)"
    )
    # #1920: the scope is tested per candidate, never sent as a list of ids (a
    # department holds hundreds of thousands), so Postgres can read the vector
    # or word index first for a large scope and the scope first for a small one.
    scope = ""
    scope_params: list[Any] = []
    if function_ids is not None:
        if not function_ids:
            return []
        scope = (
            " AND EXISTS (SELECT 1 FROM cmap.entity_function ef "
            "WHERE ef.entity_id = e.id AND ef.function_id = ANY(%s::uuid[]) "
            "AND ef.weight >= %s)"
        )
        scope_params = [function_ids, FUNCTION_WEIGHT_FLOOR]
    vec = vector_literal(vector)
    deadline = time.monotonic() + ENTITY_SEARCH_S
    with get_pool().connection() as conn:
        # #768: ranking with the live check inline made the planner join every
        # mention first and hit the 2-minute timeout (scoped and unscoped); the
        # nearest entities are taken first, then the floor and live checks apply.
        # C2/#768: a slow nearest-entity query degrades the answer (no entity
        # narrowing, marked in the trace) instead of failing it.
        # #1920: the full-vector index reads tens of thousands of pages per
        # question. The binary index is about 20x smaller and picks candidates;
        # the exact cosine distance then ranks them.
        if entity_vector.signatures_ready(conn):
            # Passed as bits, so no plan works them out again for every row.
            signature = "".join("1" if value > 0 else "0" for value in vector)
            # #1920: every signature is ranked exactly. The index walk below
            # read about 20,000 pages and took 2 to 22 seconds.
            signed_scope = ""
            if scope_params:
                # IS TRUE keeps this a hashed test on one pass over the table.
                signed_scope = (
                    " WHERE (s.entity_id IN (SELECT ef.entity_id "
                    "FROM cmap.entity_function ef "
                    "WHERE ef.function_id = ANY(%s::uuid[]) AND ef.weight >= %s)) IS TRUE"
                )
            pool_ids = [
                str(row[0])
                for row in _bounded_rows(
                    conn,
                    "entity_nearest",
                    "SELECT s.entity_id::text FROM cmap.entity_signature s"
                    + signed_scope
                    + " ORDER BY s.bits <~> %s::bit(1024), s.entity_id LIMIT %s",
                    [*scope_params, signature, ENTITY_CANDIDATE_POOL],
                    deadline=deadline,
                    strategies=strategies,
                    timeout_ms=NEAREST_ENTITY_TIMEOUT_MS,
                )
            ]
        else:
            pool_scope = scope
            if scope_params and _bounded_rows(
                conn,
                "entity_scope",
                "SELECT 1 FROM cmap.entity_function WHERE function_id = ANY(%s::uuid[]) "
                "AND weight >= %s OFFSET %s LIMIT 1",
                [*scope_params, LARGE_ENTITY_SCOPE - 1],
                deadline=deadline,
                strategies=strategies,
            ):
                # IS TRUE keeps this a hashed test on the vector index's own rows.
                pool_scope = (
                    " AND (e.id IN (SELECT ef.entity_id FROM cmap.entity_function ef "
                    "WHERE ef.function_id = ANY(%s::uuid[]) AND ef.weight >= %s)) IS TRUE"
                )
            pool_ids = [
                str(row[0])
                for row in _bounded_rows(
                    conn,
                    "entity_nearest",
                    "SELECT e.id::text FROM cmap.entity e WHERE e.embedding IS NOT NULL"
                    + pool_scope
                    + " ORDER BY binary_quantize(e.embedding)::bit(1024) "
                    "<~> binary_quantize(%s::vector)::bit(1024) LIMIT %s",
                    [*scope_params, vec, ENTITY_CANDIDATE_POOL],
                    deadline=deadline,
                    strategies=strategies,
                    timeout_ms=NEAREST_ENTITY_TIMEOUT_MS,
                    setup=(
                        "SET LOCAL hnsw.iterative_scan = relaxed_order",
                        "SET LOCAL hnsw.ef_search = 1000",
                    ),
                )
            ]
        rows: list[Any] = []
        if pool_ids:
            rows = _bounded_rows(
                conn,
                "entity_nearest",
                "WITH near AS MATERIALIZED ("
                + _pool_distances_sql(conn)
                + " ORDER BY distance"
                ") SELECT e.id::text, e.entity_type, e.canonical_name, e.description, "
                "e.mention_count, e.source_count "
                "FROM (SELECT c.*, near.distance FROM near "
                "JOIN cmap.entity c ON c.id = near.id "
                "WHERE 1 - near.distance >= %s "
                # OFFSET 0 keeps the sort inside, so the evidence check walks
                # every candidate nearest first and stops at the eighth it
                # accepts. About a quarter of entities have no live source
                # (2026-12-24), so a smaller cut could drop a valid one (#1063).
                "ORDER BY near.distance, c.id OFFSET 0) e WHERE true"
                + live
                + " ORDER BY e.distance, e.id LIMIT %s",
                [
                    vec,
                    pool_ids,
                    SIMILARITY_FLOOR,
                    *vis_params,
                    TOP_ENTITIES,
                ],
                deadline=deadline,
                strategies=strategies,
            )
        # #768 5.1: lexical arm on entity names/descriptions ('simple' config,
        # so codes and CJK names match exactly); no cosine floor. #1920: the
        # per-entity evidence check walks the matches best first and stops once it
        # has enough, instead of testing every name that holds a common word.
        lexical_rows: list[Any] = []
        entity_query = lexical.entity_query_sql(question)
        if entity_query is not None:
            # #1920: reading every name that holds a common word takes longer
            # than the whole stage. Words are matched among the nearest
            # candidates and the entities not yet embedded; codes and CJK
            # names are still matched across the whole table.
            # A rename keeps the old vector and may leave no correction alias
            # if resolution already saved the old name. Include exact names too.
            named_sql = lexical.named_in_question_sql(question, _name_lookup_ready(conn))
            candidate_sql = [
                "SELECT unnest(%s::uuid[]) AS id",
                "SELECT id FROM cmap.entity WHERE embedding IS NULL",
                # #1920: the source is written out, so the planner may always use
                # entity_alias_correction_idx instead of reading every spelling.
                f"SELECT entity_id FROM cmap.entity_alias WHERE source = '{_RENAME_ALIAS_SOURCE}'",
                *named_sql,
            ]
            candidate_params: list[Any] = [pool_ids, *[question] * len(named_sql)]
            for query_sql, query_params in lexical.simple_queries(question):
                candidate_sql.append(
                    "SELECT id FROM cmap.entity WHERE fts_simple @@ " + query_sql
                )
                candidate_params.extend(query_params)
            try:
                lexical_rows = _bounded_rows(
                    conn,
                    "entity_lexical",
                    "SELECT e.id::text, e.entity_type, e.canonical_name, "
                    "e.description, e.mention_count, e.source_count "
                    "FROM (SELECT c.*, ts_rank_cd(c.fts_simple, q.query) AS lex_rank "
                    # #1920: each candidate is fetched by key. A plain join let
                    # Postgres read every name holding any question word
                    # (15-25 s); the candidates are a few thousand.
                    "FROM (" + " UNION ".join(candidate_sql) + ") cand "
                    "CROSS JOIN LATERAL (SELECT one.* FROM cmap.entity one "
                    "WHERE one.id = cand.id OFFSET 0) c CROSS JOIN (SELECT "
                    + entity_query[0]
                    + " AS query) q WHERE c.fts_simple @@ q.query "
                    "AND ts_rank_cd(c.fts_simple, q.query) > 0"
                    # OFFSET 0 keeps the sort inside, so the department and
                    # evidence checks below walk best first and stop at the
                    # eighth name both accept.
                    " ORDER BY lex_rank DESC, c.id OFFSET 0) e WHERE true"
                    # #1920: one name at a time here too (OFFSET 0). Asked of
                    # every match before ranking, the planner read all 420,000
                    # department tags (125 MB) for each question.
                    + (scope[:-1] + " OFFSET 0)" if scope else "")
                    + live
                    + " ORDER BY e.lex_rank DESC, e.id LIMIT %s",
                    [
                        *candidate_params,
                        *entity_query[1],
                        *scope_params,
                        *vis_params,
                        TOP_ENTITIES,
                    ],
                    deadline=deadline,
                    strategies=strategies,
                )
            except PostgresError:  # lexical is additive, never fatal
                logger.warning("entity lexical arm failed; continuing with vector only")
        if strategies is not None and lexical_rows:
            strategies.append("entity_lexical")
        selected_ids = {str(row[0]) for row in (*rows, *lexical_rows)}
        # Only an alias that appears in the question can match it, so the
        # database drops the rest before the word-boundary check below.
        spelled_sql, spelled_params = alias_visible_sql("a", _EMPLOYEE_ID.get())
        alias_sql = (
            "SELECT a.entity_id::text, a.normalized_name FROM cmap.entity_alias a "
            "WHERE a.normalized_name <> '' AND length(a.normalized_name) >= %s "
            "AND strpos(%s, a.normalized_name) > 0 "
            f"AND a.source IS DISTINCT FROM 'directory_employee_identity' AND {spelled_sql}"
        )
        alias_params: list[Any] = [ALIAS_MIN_CHARS, _fold_question(question), *spelled_params]
        if function_ids is not None:
            # #1920: tested spelling by spelling (OFFSET 0), on the few that are
            # in the question. As a join the planner walked every name of the
            # department and looked up its spellings: a million pages.
            alias_sql += (
                " AND EXISTS (SELECT 1 FROM cmap.entity_function ef "
                "WHERE ef.entity_id = a.entity_id "
                "AND ef.function_id = ANY(%s::uuid[]) AND ef.weight >= %s OFFSET 0)"
            )
            alias_params.extend(scope_params)
        aliases_by_id: dict[str, list[str]] = {}
        for entity_id, alias in _bounded_rows(
            conn,
            "entity_alias",
            alias_sql,
            alias_params,
            deadline=deadline,
            strategies=strategies,
        ):
            if entity_id not in selected_ids:
                aliases_by_id.setdefault(entity_id, []).append(alias)
        matched_ids = [
            entity_id
            for entity_id, aliases in aliases_by_id.items()
            if _alias_matches(question, aliases)
        ]
        alias_entities: list[Any] = []
        if matched_ids:
            alias_entities = _bounded_rows(
                conn,
                "entity_alias",
                "SELECT e.id::text, e.entity_type, e.canonical_name, "
                "e.description, e.mention_count, e.source_count "
                "FROM cmap.entity e WHERE e.id = ANY(%s::uuid[])"
                + live
                + " ORDER BY e.id",
                (matched_ids, *vis_params),
                deadline=deadline,
                strategies=strategies,
            )
    seen: dict[str, dict[str, Any]] = {}
    for row in (*rows, *lexical_rows, *alias_entities):
        entity_id = str(row[0])
        if entity_id in seen:
            continue
        seen[entity_id] = {
            "id": entity_id,
            "type": str(row[1]),
            "name": str(row[2]),
            "description": str(row[3] or ""),
            "mention_count": int(row[4]),
            "source_count": int(row[5]),
        }
    return list(seen.values())


def _apply_fact_corrections(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """G1: human corrections win in the answer context (plan Phase G).

    A rejected entity or relation never reaches the answer; an ``edit``
    correction replaces the fact's fields; a ``confirm``ed fact ranks first.
    """
    with get_pool().connection() as conn:
        corrections = load_corrections(conn)
        key_sets = entity_key_sets(conn, sorted({str(node["id"]) for node in nodes}))
    keys_by_id: dict[str, set[str]] = {}
    confirmed_nodes: list[dict[str, Any]] = []
    kept_nodes: list[dict[str, Any]] = []
    dropped: set[str] = set()
    for node in nodes:
        node_id = str(node["id"])
        keys = set(key_sets.get(node_id, set()))
        keys.add(entity_key(str(node["name"]), str(node["type"])))
        keys_by_id[node_id] = keys
        verdict = corrections.verdict_for(keys)
        if verdict is not None and verdict.action == "reject":
            dropped.add(node_id)
            continue
        rename = corrections.rename_for(keys)
        if rename is not None:
            node["name"] = str(rename.payload.get("name") or node["name"])
        edit = corrections.edit_for(keys)
        if edit is not None:
            if "name" in edit.payload:
                node["name"] = str(edit.payload["name"])
            if "description" in edit.payload:
                node["description"] = str(edit.payload["description"])
        if verdict is not None and verdict.action == "confirm":
            confirmed_nodes.append(node)
        else:
            kept_nodes.append(node)
    confirmed_edges: list[dict[str, Any]] = []
    kept_edges: list[dict[str, Any]] = []
    for edge in edges:
        if str(edge["from"]) in dropped or str(edge["to"]) in dropped:
            continue
        from_keys = keys_by_id.get(str(edge["from"]), set())
        to_keys = keys_by_id.get(str(edge["to"]), set())
        rel_type = str(edge["rel_type"])
        verdict = corrections.relation_verdict_for(from_keys, to_keys, rel_type)
        if verdict is not None and verdict.action == "reject":
            continue
        edit = corrections.relation_edit_for(from_keys, to_keys, rel_type)
        if edit is not None:
            apply_edge_edit(edge, edit.payload)
        # A person vouching for a line is evidence of that day, and ages like it.
        vouched = [item.at.date() for item in (verdict, edit) if item is not None]
        if vouched:
            seen = edge.get("evidence_date")
            edge["evidence_date"] = max([*vouched, seen] if seen else vouched)
        if verdict is not None and verdict.action == "confirm":
            confirmed_edges.append(edge)
        else:
            kept_edges.append(edge)
    return confirmed_nodes + kept_nodes, confirmed_edges + kept_edges


# C2/#768: optional evidence arms never fail an answer. Each is skipped on any
# error, or once the arm budget is spent, and the skip is recorded in the trace
# so the answer is flagged as resting on less evidence.
OPTIONAL_ARMS_BUDGET_S = 60.0
# Hard cap per arm; an arm past it is abandoned, not waited for.
ARM_TIMEOUT_S = 20.0
# Hard cap on the whole entity-selection stage, connection wait included.
ENTITY_STAGE_TIMEOUT_S = 30.0
_ARM_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="answer-arm")


# The records are the model's reading, right about 86 times in 100, so every count
# says so. It ends in "about": the number check then refuses a count stated as exact.
_ROLLUP_COUNT = "Read by Oracle as exceptions or overrides, not confirmed: about"

_ROLLUP_QUESTION = re.compile(
    r"\b(exceptions?|overrides?|where should we (start|focus)|what should we fix first|"
    r"biggest (problem|bottleneck)s?|prioriti[sz]e)\b",
    re.I,
)


_FIRST_ACTION = ("first_action", "")


def _ranked_actions(found: dict[tuple[str, str], calc.Calculation]) -> list[calc.Action]:
    """The candidate first actions, from the counts alone."""
    return calc.rollup_actions(
        {
            "cells": [
                {"function": name, "exceptions": item.result}
                for (kind, name), item in found.items()
                if kind == "count"
            ],
            "undated_exceptions": int(("undated", "") in found),
        }
    )


def _rollup_calculations(
    rows: list[tuple[Any, ...]], period: str
) -> dict[tuple[str, str], calc.Calculation]:
    """The roll-up's counts, largest first, then the undated one and the first action."""
    from brain.api.decisions import ROLLUP_KINDS  # noqa: PLC0415

    by_function: dict[str, list[calc.Input]] = {}
    undated: list[calc.Input] = []
    for record_id, source_id, name, kind, missing_date in rows:
        if missing_date:
            undated.append(calc.Input(record_id, 1.0, (source_id,)))
            continue
        by_function.setdefault(str(name), []).append(
            calc.Input(record_id, float(kind in ROLLUP_KINDS), (source_id,))
        )
    counts = {
        name: calc.Calculation(
            "count",
            "records",
            f"recorded in {name} {period} among {len(inputs):,} decisions",
            inputs,
            numerator_ids=tuple(item.record_id for item in inputs if item.value),
            label=_ROLLUP_COUNT,
        )
        for name, inputs in by_function.items()
    }
    found = {
        ("count", name): counts[name]
        for name in sorted(counts, key=lambda name: (-(counts[name].result or 0), name))
    }
    if undated:
        found["undated", ""] = calc.Calculation(
            "count", "records", "with no decision date", undated, label=_ROLLUP_COUNT
        )
    actions = _ranked_actions(found)
    if not actions:
        return found
    first = calc.Calculation(
        "first_action",
        "actions",
        f"exception roll-up {period}",
        [item for c in counts.values() for item in c.inputs] + list(undated),
        label=(
            "Recommended first next check, not confirmed"
            if actions[0].next_check
            else "Recommended first action by evidenced count, not confirmed"
        ),
        action_groups=tuple(
            (name, tuple(item.record_id for item in c.inputs if item.value))
            for name, c in sorted(counts.items())
        ),
        undated_ids=tuple(item.record_id for item in undated),
    )
    if first.expected_action:
        found[_FIRST_ACTION] = first
    return found


def _read_again_with(
    read: Callable[[], list[tuple[Any, ...]]], period: str
) -> Callable[[], dict[tuple[str, str], calc.Calculation]]:
    """A roll-up reader whose calculations can check and rework themselves."""

    def wired(rows: list[tuple[Any, ...]]) -> dict[tuple[str, str], calc.Calculation]:
        found = _rollup_calculations(rows, period)
        # One new reading serves every calculation that lost a source.
        reread = functools.cache(lambda: wired(read()))
        for key, item in found.items():
            item.rework = lambda key=key: reread().get(key)
        first = found.get(_FIRST_ACTION)
        if first is not None:
            expected = first.expected_action

            def current() -> bool:
                now = _rollup_calculations(read(), period).get(_FIRST_ACTION)
                return now is not None and now.expected_action == expected

            first.inputs_current = current
        return found

    return wired


def _exception_rollup_lines(
    question: str, function_ids: list[str] | None = None
) -> list[str]:
    """C1: exception counts by function for this reader, as verified calculations.

    Only for exception or priority questions. Each count is registered with its
    decision records as inputs, so the answer can state it and the recheck
    recomputes it under the reader's current rights. Counts show where
    exceptions concentrate, never why.
    """
    if not _ROLLUP_QUESTION.search(question):
        return []
    from brain.api.decisions import (
        DECISION_DAY_SQL,
        ROLLUP_KINDS,
        distinct_decisions_sql,
    )
    from brain.visibility import source_visible_sql

    period = "in the last 12 months"
    start, end = "now() - interval '12 months'", "now()"
    calendar = re.search(
        r"\b(last|previous|this) (week|month|quarter|year)\b", question, re.I
    )
    rolling = re.search(
        r"\b(last|past) (\d+) (days|weeks|months|years)\b", question, re.I
    )
    if calendar:
        when, unit = calendar[1].lower(), calendar[2].lower()
        boundary = f"date_trunc('{unit}', now())"
        period = calendar[0].lower()
        if when == "this":
            start = boundary
        else:
            start, end = f"{boundary} - interval '1 {unit}'", boundary
    elif rolling:
        period = f"in the {rolling[0].lower()}"
        start = f"now() - interval '{int(rolling[2])} {rolling[3].lower()}'"
    elif re.search(
        r"\b(?:today|yesterday|since|before|after|all time|20\d\d|q[1-4]|"
        r"days?|weeks?|months?|quarters?|years?|january|february|march|april|may|june|"
        r"july|august|september|october|november|december)\b",
        question,
        re.I,
    ):
        return []  # Never substitute a default window for an unsupported period.
    vis_sql, vis_params = source_visible_sql("s", _EMPLOYEE_ID.get())
    with get_pool().connection() as conn, conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute("SET LOCAL TIME ZONE 'America/New_York'")
        named = [
            f["id"]
            for f in load_functions(conn)
            if f["key"] != "executive-company-wide"
            and any(
                re.search(rf"(?<!\w){re.escape(label)}(?!\w)", question, re.I)
                for label in (f["name"], f["key"], *f["aliases"])
                if label
            )
        ]
        scope = named or function_ids
        function_sql = " AND d.function_id = ANY(%s::uuid[])" if scope else ""
        rollup_sql = (
            "SELECT d.id::text, d.source_id::text, coalesce(f.name, 'unassigned'), d.kind, "
            "d.decided_at IS NULL "
            f"FROM {distinct_decisions_sql(vis_sql)} "
            "LEFT JOIN cmap.function f ON f.id = d.function_id "
            # The session runs in New York time, so both sides compare local time.
            f"WHERE (({DECISION_DAY_SQL} >= {start} AND {DECISION_DAY_SQL} < {end}) "
            f"OR (d.decided_at IS NULL AND d.kind = ANY(%s))){function_sql}"
        )
        rollup_params = (*vis_params, list(ROLLUP_KINDS), *([scope] if scope else []))
        rows = conn.execute(rollup_sql, rollup_params).fetchall()

    def read_again() -> list[tuple[Any, ...]]:
        with get_pool().connection() as check_conn, check_conn.transaction():
            check_conn.execute("SET LOCAL statement_timeout = '5s'")
            check_conn.execute("SET LOCAL TIME ZONE 'America/New_York'")
            return check_conn.execute(rollup_sql, rollup_params).fetchall()

    found = _read_again_with(read_again, period)(rows)
    if not found:
        return []
    lines = [
        f"Exception roll-up, {period}, records this reader may see. These are counts of "
        "what Oracle read as exceptions or overrides, not confirmed by a person. State "
        "each count as 'about N' and say once that it is not confirmed. Counts show "
        "concentration, not cause:"
    ]
    for item in found.values():
        marker = calc.register(item)
        lines.append(f"VERIFIED CALCULATION {marker}: {calc.claim(item)} {marker}.")
    actions = _ranked_actions(found)
    if actions:
        lines.append(
            "Ranked candidate first actions by evidenced count: "
            + "; ".join(f"{i}. {a.id}" for i, a in enumerate(actions, 1))
        )
    return lines


def _prefetch(fn: Any) -> tuple[Any, float] | None:
    """Start an independent arm now so it runs alongside the others (#768).

    Not started once only the final answer's time is left: its result could not
    be used, and the query would slow other questions (#1675).
    """
    if _time_left() < FINAL_CALL_RESERVE_S:
        return None
    return _ARM_POOL.submit(contextvars.copy_context().run, fn), time.monotonic()


def _optional(
    name: str,
    fn: Any,
    default: Any,
    strategies: list[str],
    started: float,
    prefetched: tuple[Any, float] | None = None,
) -> Any:
    """Run one optional evidence arm under a hard time cap; skip it on error or timeout.

    The arm runs on a worker thread and is abandoned (not waited for) when its
    cap passes, so one slow query can never hold the whole answer. Each arm
    logs one timing line.
    """
    if prefetched is not None and prefetched[0].done():
        # #768: an arm that already finished in parallel is always used.
        try:
            result = prefetched[0].result()
        except Exception:  # noqa: BLE001 — optional evidence never fails an answer
            logger.warning("answer arm %s failed; answering without it", name)
            strategies.append(f"skipped_{name}")
            return default
        logger.info("answer arm %s finished in parallel", name)
        return result
    if (
        time.monotonic() - started > OPTIONAL_ARMS_BUDGET_S
        or _time_left() < FINAL_CALL_RESERVE_S
    ):
        strategies.append(f"skipped_{name}_budget")
        logger.info("answer arm %s skipped: budget", name)
        if prefetched is not None:
            prefetched[0].cancel()
        return default
    if prefetched is None:
        future, arm_started = (
            _ARM_POOL.submit(contextvars.copy_context().run, fn),
            time.monotonic(),
        )
    else:
        future, arm_started = prefetched
    already = time.monotonic() - arm_started
    cap = min(ARM_TIMEOUT_S - already, _time_left() - FINAL_CALL_RESERVE_S)
    try:
        result = future.result(timeout=max(cap, 0.0))
    except FuturesTimeout:
        future.cancel()  # still queued: never run it for a result nobody reads
        logger.warning(
            "answer arm %s timed out after %.1fs; answering without it", name, cap
        )
        strategies.append(f"skipped_{name}_timeout")
        return default
    except Exception:  # noqa: BLE001 — optional evidence never fails an answer
        logger.warning("answer arm %s failed; answering without it", name)
        strategies.append(f"skipped_{name}")
        return default
    logger.info("answer arm %s took %.1fs", name, time.monotonic() - arm_started)
    return result


def _nearest_by_signature(
    conn: Any,
    vector: list[float],
    entity_ids: list[str],
    weights: dict[str, float],
) -> list[str]:
    """The ``GRAPH_EXACT_POOL`` ids whose signatures put them nearest, weighted."""
    signature = "".join("1" if value > 0 else "0" for value in vector)
    apart = {
        str(entity_id): float(bits)
        for entity_id, bits in conn.execute(
            "SELECT entity_id::text, bits <~> %s::bit(1024) FROM cmap.entity_signature "
            "WHERE entity_id = ANY(%s::uuid[])",
            (signature, entity_ids),
        ).fetchall()
    }

    def _estimate(entity_id: str) -> float:
        if entity_id not in apart:
            return 0.0  # no embedding, so the exact score is 0 too
        angle = math.pi * apart[entity_id] / len(signature)
        return math.cos(angle) * weights.get(entity_id, 1.0)

    return sorted(entity_ids, key=lambda i: (-_estimate(i), i))[:GRAPH_EXACT_POOL]


def _graph_context(
    entities: list[dict[str, Any]],
    settings: Settings,
    vector: list[float],
    function_ids: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Neighbourhood of the seeds, ranked by similarity × relation-kind weight.

    C4: the old depth-2-by-global-popularity expansion is gone. Candidates
    reachable in ≤ 2 hops are scored ``cosine(candidate, question) ×
    relation-kind weight`` (hand-off and sequence kinds weigh double — the C3
    cluster weights) and the top nodes are kept. When ``function_ids`` is set
    (scoped mode) only the seeds and what ``_in_functions`` allows may enter —
    never anything else.
    """
    ids = [entity["id"] for entity in entities]
    graph = connect_graph(settings)
    kind_score: dict[str, float] = {entity_id: 1.0 for entity_id in ids}
    frontier = list(ids)
    seen: set[str] = set(ids)
    for _hop in range(2):
        if not frontier:
            break
        rows = graph.query(
            "MATCH (a:Entity)-[r]-(x:Entity) WHERE a.id IN $ids "
            "RETURN a.id, x.id, type(r)",
            {"ids": frontier},
            timeout=GRAPH_QUERY_TIMEOUT_MS,
        ).result_set
        allowed: set[str] | None = None
        if function_ids is not None:
            # The seeds are always in.
            reached = sorted({str(row[1]) for row in rows} - set(ids))
            allowed = set(ids) | _in_functions(graph, reached, function_ids)
        next_frontier: list[str] = []
        for _from_id, to_id, rel_type in rows:
            candidate = str(to_id)
            if allowed is not None and candidate not in allowed:
                continue
            weight = EDGE_KIND_WEIGHTS.get(str(rel_type), 1.0)
            if weight > kind_score.get(candidate, 0.0):
                kind_score[candidate] = weight
            if candidate in seen:
                continue
            seen.add(candidate)
            next_frontier.append(candidate)
        frontier = next_frontier
    sims: dict[str, float] = {}
    scored = seen
    if seen:
        with get_pool().connection() as conn:
            if len(seen) > GRAPH_EXACT_POOL and entity_vector.signatures_ready(conn):
                pool = _nearest_by_signature(conn, vector, sorted(seen), kind_score)
                scored = set(pool) | set(ids)  # the seeds are always scored exactly
            sim_rows = conn.execute(
                # #1920: the narrow copy reads one page per entity.
                "SELECT entity_id::text, 1 - (embedding <=> %s::halfvec(1024)) "
                "FROM cmap.entity_vector WHERE entity_id = ANY(%s::uuid[])"
                if entity_vector.ready(conn)
                else "SELECT id::text, 1 - (embedding <=> %s::vector) FROM cmap.entity "
                "WHERE id = ANY(%s::uuid[])",
                (vector_literal(vector), sorted(scored)),
            ).fetchall()
        for entity_id, sim in sim_rows:
            # An entity without an embedding (a person linked by name) scores 0.
            sims[str(entity_id)] = float(sim) if sim is not None else 0.0

    def _score(entity_id: str) -> float:
        return sims.get(entity_id, 0.0) * kind_score.get(entity_id, 1.0)

    ranked = sorted(scored, key=lambda entity_id: (-_score(entity_id), entity_id))[
        :GRAPH_NODE_CAP
    ]
    ranked_ids = set(ranked)
    nodes: list[dict[str, Any]] = []
    for entity in entities:
        if entity["id"] not in ranked_ids:
            continue
        nodes.append(
            {
                "id": entity["id"],
                "type": entity["type"],
                "name": entity["name"],
                "description": entity["description"],
            }
        )
    by_id = {node["id"] for node in nodes}
    for entity_id in ranked:
        if entity_id in by_id:
            continue
        rows = graph.query(
            "MATCH (x:Entity {id: $id}) RETURN x.type, x.name, x.description",
            {"id": entity_id},
            timeout=GRAPH_QUERY_TIMEOUT_MS,
        ).result_set
        if not rows:
            continue
        node_type, name, description = rows[0]
        nodes.append(
            {
                "id": entity_id,
                "type": str(node_type),
                "name": str(name),
                "description": str(description or ""),
            }
        )
    with get_pool().connection() as conn:
        shown = shown_descriptions(conn, [n["id"] for n in nodes], _EMPLOYEE_ID.get())
        # The graph keeps a name until it is rebuilt after its page closed (#2263).
        named = visible_names(conn, [n["id"] for n in nodes], _EMPLOYEE_ID.get())
    # ... and an old spelling, so the name comes from the database.
    nodes = [{**node, "name": named[node["id"]]} for node in nodes if node["id"] in named]
    for node in nodes:
        if node["id"] not in shown:
            node["description"] = ""
    node_ids = [node["id"] for node in nodes]
    edge_rows = graph.query(
        "MATCH (a:Entity)-[r]->(b:Entity) "
        "WHERE a.id IN $ids AND b.id IN $ids "
        "RETURN a.id, b.id, type(r), r.weight, r.score, "
        "r.authority_sources, r.source_roles, r.descriptions, r.stances, r.source_refs",
        {"ids": node_ids},
        timeout=GRAPH_QUERY_TIMEOUT_MS,
    ).result_set
    edges: list[dict[str, Any]] = []
    for (
        from_id,
        to_id,
        rel_type,
        weight,
        score,
        authority_sources,
        source_roles,
        descriptions,
        stances,
        source_refs,
    ) in edge_rows:
        refs = source_refs
        if isinstance(refs, str):
            try:
                refs = json.loads(refs)
            except json.JSONDecodeError:
                refs = []
        if not isinstance(refs, list):
            refs = []
        edges.append(
            {
                "from": str(from_id),
                "to": str(to_id),
                "rel_type": str(rel_type),
                "weight": int(weight or 0),
                "score": float(score) if score is not None else float(weight or 0),
                "authority_sources": int(authority_sources or 0),
                "source_roles": [str(item) for item in (source_roles or [])],
                "descriptions": [str(item) for item in (descriptions or [])],
                "stances": str(stances or "{}"),
                "source_refs": [
                    {
                        "source_id": str(ref.get("source_id") or ""),
                        "chunk_id": str(ref.get("chunk_id") or ""),
                        "quote": str(ref.get("quote") or ""),
                    }
                    for ref in refs
                    if isinstance(ref, dict)
                ],
            }
        )
    edges = drop_retracted_refs(edges, employee_id=_EMPLOYEE_ID.get())
    edges.sort(key=edge_rank, reverse=True)
    edges = edges[:GRAPH_EDGE_CAP]
    return _apply_fact_corrections(nodes[:GRAPH_NODE_CAP], edges)


def drop_retracted_refs(
    edges: list[dict[str, Any]], *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """#768 1.2 commit-time forgetting & Step 2 visibility: strip every
    projected citation whose source is retracted or invisible to ``employee_id``
    and drop edges left with none. ``evidence_date`` is the newest date of the
    citations that stay."""
    ids = sorted(
        {
            ref["source_id"]
            for edge in edges
            for ref in edge.get("source_refs") or []
            if ref.get("source_id")
        }
    )
    if not ids:
        return edges
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    vis_sql, vis_params = source_visible_sql("s", emp)
    with get_pool().connection() as conn:
        _configure_hnsw_scan(conn)
        # #1920: compare ids as ids; casting the column read every source.
        rows = conn.execute(
            "SELECT s.id::text, s.effective_date FROM cmap.source s "
            "WHERE s.id = ANY(%s::uuid[]) "
            f"AND {vis_sql}",
            [[u for u in map(_parse_uuid, ids) if u], *vis_params],
        ).fetchall()
    # Retracted or hard-deleted (row gone) both count as not live.
    dates = {r[0]: r[1] for r in rows}
    retracted = set(ids) - set(dates)
    kept: list[dict[str, Any]] = []
    for edge in edges:
        refs = edge.get("source_refs") or []
        live = [r for r in refs if r.get("source_id") not in retracted]
        if refs and not live:
            continue
        edge = {**edge, "source_refs": live}
        dated = [day for r in live if (day := dates.get(r.get("source_id")))]
        if dated:
            edge["evidence_date"] = max(dated)
        kept.append(edge)
    return kept


OPERATIONAL_PREFIX = "[OPERATIONAL RECORD — NOT PROCESS RULE]"
OPERATIONAL_CAP = 5
# #1920: a rule can name an origin with a handful of searchable passages among a
# million. The vector index walk then spends its whole budget looking for them
# and is cancelled (55 s on live for 20 passages). Up to this many, the origin's
# passages are read by key and each one is compared. It equals pgvector's default
# hnsw.max_scan_tuples, so this never reads more than the walk could.
OPERATIONAL_EXACT_MAX_PASSAGES = 20_000
# #1920: a code held by more passages than this is a label or a date, not one
# record's number. Ranking all its passages reads them all from disk (22,000
# took 5 s, 146,000 over 45 s).
LEXICAL_COMMON_CODE = 5_000
THREAD_ORIGINS = frozenset({"clickup", "teams_chat", "email"})
EXPAND_TOP_HITS = 5
EVIDENCE_RESERVE_SHARE = 0.50
QUOTE_RESERVE_SHARE = 0.20
OPERATIONAL_PASSAGE_TOKEN_SHARE = 0.30
MAX_CHUNKS_PER_SOURCE_PRIMARY = 4
NEIGHBOR_SHARE_OF_RESERVE = 0.25
# #768 answer quality: a curated uploaded document whose title shares a word
# with the question (the packaging SOP, the meeting transcript, the
# business-process document) joins the candidates even when its text sits
# below the vector and lexical cut-offs. Live 2026-12-09: 19 of 40 expected
# sources were never retrieved; e.g. a named mockup SOP scored 0.54 cosine
# against a 0.67 cut-off set by email threads.
NAMED_DOC_SOURCES = 10
# #768 C1-BR: business-rule passages always offered to the answer.
POLICY_CHUNKS = 4
# #1920: rules taken from their small index before the filters are applied.
RULE_CANDIDATES = 16
NAMED_DOC_CHUNKS_PER_SOURCE = 3
_TITLE_TSV = "to_tsvector('english', regexp_replace(s.title, '[_.-]+', ' ', 'g'))"


def _configure_hnsw_scan(conn: Any) -> None:
    """Enable pgvector HNSW iterative scan for the active transaction (no-op if unsupported)."""
    try:
        conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        # #1920: many passages are copies of each other, and a narrow walk stops
        # among them and misses the closest ones. 400 beat 100 within the live time
        # limit; 1000 cut off more searches than it helped. Stopgap until the
        # search holds one row per distinct text.
        conn.execute("SET LOCAL hnsw.ef_search = 400")
    except PostgresError:
        conn.rollback()


_CHUNK_COLUMNS = (
    "SELECT c.id::text, c.source_id::text, s.title, c.locator, c.text, "
    "{superseded} AS is_superseded, "
    "s.source_role, s.authority_tier, s.effective_date, "
    "s.ingest_tier, s.origin, s.kind, c.ordinal "
    "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
)


# Passage text and mention quotes can repeat a historical assertion. A mixed
# passage is withheld as a whole because its text has no reliable fact offsets.
_CURRENT_CHUNK = (
    " AND NOT EXISTS (SELECT 1 FROM cmap.relation inactive "
    "WHERE inactive.chunk_id = c.id "
    "AND (inactive.valid_to IS NOT NULL OR inactive.retracted_at IS NOT NULL))"
)
# visibility.source_visible_sql's test of a restricted document, and the same
# test reading the list by id: source_listing_idx cannot hold the list, and
# naming the column sends the listing to every document row (#1920).
_ALLOWED = "%s::uuid = ANY(s.allowed_employee_ids)"
_ALLOWED_BY_ID = (
    "(SELECT %s::uuid = ANY(own.allowed_employee_ids) "
    "FROM cmap.source own WHERE own.id = s.id)"
)


def _listing_where(where: str) -> str:
    """``where`` as a passage listing tests it (``passage_index.search``)."""
    return where.replace(_CURRENT_CHUNK, "").replace(_ALLOWED, _ALLOWED_BY_ID)


def _chunk_row(row: Any) -> dict[str, Any]:
    """One chunk row (``_CHUNK_COLUMNS`` order) as the retrieval dict."""
    rag_only = str(row[9] or "full") == "rag_only"
    return {
        "id": str(row[0]),
        "source_id": str(row[1]),
        "title": str(row[2]),
        "locator": row[3],
        "text": str(row[4]),
        "superseded": bool(row[5]),
        "source_role": str(row[6]) if row[6] else "observed_practice",
        "authority_tier": str(row[7]) if row[7] else "standard",
        "effective_date": row[8],
        "rag_only": rag_only,
        "origin": str(row[10]) if row[10] else None,
        "kind": str(row[11]) if row[11] else None,
        "ordinal": int(row[12]) if row[12] is not None else None,
    }


# The department test, tried passage by passage as the planner sees fit, and the
# same test against the department's whole tagged set, read once. The second is
# for linked documents holding more passages than FEW_PASSAGES: the planner
# expected a few dozen from 14 documents, and looked 7,000 up one at a time
# (6 s of 7, #1920). ``IS TRUE`` keeps the set a hashed test, which needs
# work_mem: 128 MB of hash holds about 3 million tagged rows (1.8M in 2026).
_FUNCTION_EXISTS = (
    "EXISTS (SELECT 1 FROM cmap.chunk_function cf "
    "WHERE cf.chunk_id = c.id AND cf.function_id = ANY(%s::uuid[]) "
    "AND cf.weight >= %s)"
)
_FUNCTION_SET = (
    "(c.id IN (SELECT cf.chunk_id FROM cmap.chunk_function cf "
    "WHERE cf.function_id = ANY(%s::uuid[]) AND cf.weight >= %s)) IS TRUE"
)


def _retrieval_filters(
    include_history: bool,
    function_ids: list[str] | None,
    employee_id: str | None = None,
) -> tuple[str, str, list[Any]]:
    """Shared SQL pieces: superseded flag, WHERE filters and their params.

    Every arm keeps the same C4 function scope (weight ≥ the floor), the D2
    supersession rule, #768 1.2 retraction rule, and Step 2 visibility scope.
    """
    superseded_sql = (
        "c.source_id IN (SELECT supersedes_source_id FROM cmap.source_version "
        "WHERE decided_at IS NOT NULL)"
    )
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    vis_sql, vis_params = source_visible_sql("s", emp)
    where = f" AND {vis_sql} AND s.origin IS DISTINCT FROM 'clickup_activity'"
    if not include_history:
        where += f" AND NOT ({superseded_sql})" + _CURRENT_CHUNK
    params: list[Any] = list(vis_params)
    if function_ids is not None:
        # #768 C1-BR: POP business rules are company-wide policy, so the
        # routed-function scope never hides them.
        where += f" AND (s.origin = 'business_rules' OR {_FUNCTION_EXISTS})"
        params.extend([function_ids, FUNCTION_WEIGHT_FLOOR])
    return superseded_sql, where, params


def _code_spread(
    conn: Any,
    codes: list[str],
    where: str,
    params: list[Any],
    *,
    deadline: float | None = None,
) -> tuple[set[str], set[str]]:
    """Which of the question's codes are very common, and which are rare.

    Common is a matter of cost: every passage counts, whoever may see it. Rare
    needs one that passes the search's own filters (``where``), so a passage
    the person may not see never takes a search away from them. A code with
    neither is left out of both, as is one whose statement does not finish.
    """
    common: set[str] = set()
    rare: set[str] = set()
    for code in codes:
        rows = _bounded_rows(
            conn,
            "code_count",
            "SELECT count(*) FROM (SELECT 1 FROM cmap.chunk WHERE fts_simple @@ "
            "plainto_tsquery('simple', %s) LIMIT %s) n",
            [code, LEXICAL_COMMON_CODE + 1],
            deadline=deadline,
        )
        held = int(rows[0][0]) if rows else 0
        if held > LEXICAL_COMMON_CODE:
            common.add(code)
        elif held and _bounded_rows(
            conn,
            "code_seen",
            # The holders first, by the word index: LIMIT 1 over the whole
            # table could be planned as a scan of it.
            "WITH holds AS MATERIALIZED (SELECT id FROM cmap.chunk WHERE "
            "fts_simple @@ plainto_tsquery('simple', %s) LIMIT %s) "
            "SELECT 1 FROM holds h JOIN cmap.chunk c ON c.id = h.id "
            "JOIN cmap.source s ON s.id = c.source_id WHERE TRUE"
            + where
            + " LIMIT 1",
            [code, LEXICAL_COMMON_CODE, *params],
            deadline=deadline,
        ):
            rare.add(code)
    return common, rare


def _lexical_arms(
    conn: Any,
    question: str,
    superseded_sql: str,
    where: str,
    params: list[Any],
    extra_where: str = "",
    limit: int = lexical.LEXICAL_TOP_N,
    *,
    vec: str,
    deadline: float | None = None,
    strategies: list[str] | None = None,
    by_key: bool = False,
    by_text: list[float] | None = None,
    scoped: bool = False,
    held: list[str] | None = None,
    records: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Ranked lexical hits: OR-query on ``fts_en`` and codes/CJK on ``fts_simple``.

    Returns hits in fused lexical order (best rank across the two arms) and
    the names of the arms that matched anything. Only rows with
    ``ts_rank_cd > 0`` are verified lexical hits.

    #1920: at most ``LEXICAL_CANDIDATE_POOL`` matching passages per search are
    ranked, the ones nearest to the question (``vec``). With fewer matches, all
    are. Each code is searched on its own, so a common one (a date) cannot
    crowd an exact order or item number out of the pool. With ``by_key``,
    ``extra_where`` names the passages by id and every match among them is
    compared, never walked to through the vector index. With ``by_text``
    (the question's vector), English and Chinese words are looked for among
    the closest passage texts instead of by walking the vector index (#1920); ``scoped``
    says ``where`` limits them to some functions, and ``held`` is the closest
    permitted texts if the passage search already built them. ``records`` is
    given when system records are searched: the filter ``extra_where`` adds
    besides their tier (their origin, or none).

    A code in more than ``LEXICAL_COMMON_CODE`` passages is not searched on its
    own when the question also names a rarer one the person may see; alone, it
    is looked for among the closest texts like a word (#1920).
    """
    columns = _CHUNK_COLUMNS.format(superseded=superseded_sql)
    select_rest = columns.removeprefix("SELECT ")
    ranks: dict[str, int] = {}
    rows_by_id: dict[str, dict[str, Any]] = {}
    fired: list[str] = []
    arms: list[tuple[str, str, str, list[Any]]] = []
    english = lexical.english_query(question)
    if english:
        arms.append(("lexical_en", "c.fts_en", "to_tsquery('english', %s)", [english]))
    codes = lexical.code_tokens(question)
    # One code with no small index to turn to is searched as it stands.
    weigh = len(codes) > 1 or (bool(codes) and by_text is not None)
    common, rare = _code_spread(
        # ``params`` fills ``extra_where`` as well as ``where``.
        conn, codes if weigh else [], where + extra_where, params, deadline=deadline
    )
    for query_sql, query_params in lexical.simple_queries(question):
        if rare and query_params[0] in common:
            continue
        arms.append(("lexical_simple", "c.fts_simple", query_sql, query_params))
    tier_where = extra_where or " AND s.ingest_tier != 'rag_only'"
    for name, column, query_sql, query_params in arms:
        rank_sql = f"ts_rank_cd({column}, q.query, 1)"
        matched = (
            "FROM cmap.chunk c "
            "JOIN cmap.source s ON s.id = c.source_id "
            f"CROSS JOIN (SELECT {query_sql} AS query) q "
            f"WHERE {column} @@ q.query" + where + tier_where
        )
        near = (
            # OFFSET 0 keeps the distance sort outside, away from the index.
            "SELECT m.near_id FROM (SELECT c.id AS near_id, "
            "c.embedding <=> %s::vector AS distance "
            + matched
            + " OFFSET 0) m ORDER BY m.distance LIMIT %s"
            if by_key
            else "SELECT c.id AS near_id "
            + matched
            + " ORDER BY c.embedding <=> %s::vector LIMIT %s"
        )
        near_params = (
            [vec, *query_params, *params]
            if by_key
            else [*query_params, *params, vec]
        )
        sql = (
            "WITH near AS MATERIALIZED (" + near + ") "
            f"SELECT {rank_sql} AS lex_rank, {select_rest}"
            "JOIN near ON near.near_id = c.id "
            f"CROSS JOIN (SELECT {query_sql} AS query) q "
            f"WHERE {rank_sql} > 0"
            " ORDER BY lex_rank DESC, c.id LIMIT %s"
        )
        sql_params = [
            *near_params,
            LEXICAL_CANDIDATE_POOL,
            *query_params,
            limit,
        ]
        try:
            frequent = name == "lexical_simple" and query_params[0] in common
            # to_tsquery is words (English, or Chinese pairs); a code is plain.
            words = query_sql.startswith("to_tsquery")
            if (
                by_text is not None
                and (words or frequent)
                and not by_key
                and (records is not None or not extra_where)
            ):
                ids = _ids_by_text(
                    conn,
                    by_text,
                    vec=vec,
                    column=column,
                    query_sql=query_sql,
                    query_params=query_params,
                    matched=matched,
                    where=where + (records or ""),
                    params=params,
                    scoped=scoped,
                    held=held,
                    deadline=deadline,
                    strategies=strategies,
                    name=name,
                    every=not frequent,
                    records=records is not None,
                )
                sql = (
                    f"SELECT {rank_sql} AS lex_rank, {select_rest}"
                    f"CROSS JOIN (SELECT {query_sql} AS query) q "
                    f"WHERE c.id = ANY(%s::uuid[]) AND {rank_sql} > 0"
                    " ORDER BY lex_rank DESC, c.id LIMIT %s"
                )
                sql_params = [*query_params, ids, limit]
            found = _bounded_rows(
                conn,
                name,
                sql,
                sql_params,
                deadline=deadline,
                strategies=strategies,
            )
        except PostgresError as exc:
            # Log the diagnostic code without query parameters or source text.
            logger.warning(
                "lexical arm %s failed (%s, SQLSTATE %s); continuing without this arm",
                name,
                type(exc).__name__,
                exc.sqlstate,
            )
            continue
        if found and name not in fired:
            fired.append(name)
        for position, row in enumerate(found, start=1):
            item = _chunk_row(row[1:])
            item["lexical_rank"] = float(row[0])
            chunk_id = item["id"]
            if chunk_id not in ranks or position < ranks[chunk_id]:
                ranks[chunk_id] = position
            rows_by_id.setdefault(chunk_id, item)
    ordered = sorted(
        rows_by_id.values(), key=lambda item: (ranks[item["id"]], item["id"])
    )
    return ordered, fired


def _ids_by_text(
    conn: Any,
    vector: list[float],
    *,
    vec: str,
    column: str,
    query_sql: str,
    query_params: list[Any],
    matched: str,
    where: str,
    params: list[Any],
    scoped: bool,
    held: list[str] | None,
    deadline: float | None,
    strategies: list[str] | None,
    name: str = "lexical_en",
    every: bool = True,
    records: bool = False,
) -> list[str]:
    """The word matches nearest the question, from the passage signatures.

    Words too rare to fill the pool among the closest texts are matched across
    all passages and compared exactly, which is cheap for a rare word. Both
    statements share one statement's time, so a search never takes longer
    than the single one it replaced. Without ``every`` the closest texts are
    all that is read: a word in very many passages costs too much to compare.
    """
    end = time.monotonic() + SEARCH_QUERY_TIMEOUT_MS / 1000
    deadline = end if deadline is None else min(deadline, end)
    sql, sql_params = passage_index.matching(
        vector,
        vec=vec,
        word_column=column.removeprefix("c."),
        word_query=query_sql,
        word_params=query_params,
        where=where,
        where_params=params,
        scoped=scoped,
        limit=LEXICAL_CANDIDATE_POOL,
        held=held,
        listing_where=_listing_where(where),
        records=records,
    )
    found = _bounded_rows(
        conn,
        name,
        sql,
        sql_params,
        deadline=deadline,
        strategies=strategies,
        setup=("SET LOCAL work_mem = '64MB'",),
    )
    if every and len(found) < LEXICAL_CANDIDATE_POOL:
        # Keep one permitted copy per text before limiting the exact matches.
        exact = _bounded_rows(
            conn,
            name,
            "SELECT m.near_id::text FROM (SELECT DISTINCT ON (cmap.passage_key(c.text)) "
            "c.id AS near_id, "
            "c.embedding <=> %s::vector AS distance "
            + matched
            + " ORDER BY cmap.passage_key(c.text), "
            "(s.authority_tier = 'authoritative') DESC NULLS LAST, "
            "s.effective_date DESC NULLS LAST, c.id "
            "OFFSET 0) m ORDER BY m.distance, m.near_id LIMIT %s",
            [vec, *query_params, *params, LEXICAL_CANDIDATE_POOL],
            deadline=deadline,
            strategies=strategies,
        )
        found = exact or found
    return [str(row[0]) for row in found]


def _diversify_by_source(
    items: list[dict[str, Any]],
    max_per_source: int = MAX_CHUNKS_PER_SOURCE_PRIMARY,
) -> list[dict[str, Any]]:
    """Interleave distinct sources round-robin up to ``max_per_source``; place extras after."""
    lanes: list[list[dict[str, Any]]] = []
    lane_by_source: dict[str, list[dict[str, Any]]] = {}
    overflow: list[dict[str, Any]] = []
    for item in items:
        sid = str(item.get("source_id") or "")
        if not sid:
            lanes.append([item])
            continue
        lane = lane_by_source.get(sid)
        if lane is None:
            lane = []
            lane_by_source[sid] = lane
            lanes.append(lane)
        if len(lane) >= max_per_source:
            overflow.append(item)
        else:
            lane.append(item)
    interleaved: list[dict[str, Any]] = []
    for depth in range(max((len(lane) for lane in lanes), default=0)):
        interleaved.extend(lane[depth] for lane in lanes if depth < len(lane))
    return interleaved + overflow


def _named_document_hits(
    conn: Any,
    question: str,
    vec: str,
    include_history: bool,
    function_ids: list[str] | None = None,
    *,
    deadline: float | None = None,
    strategies: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Best chunks of uploaded documents whose title shares a question word.

    Only curated uploads (``origin IS NULL``) qualify, so thread subjects never
    match. The same routed-function scope (C4), visibility, supersession and
    retraction rules apply as on every other arm.
    Sources are ranked by distinct matching title lexemes, then by their
    closest chunk. Each keeps its closest ``NAMED_DOC_CHUNKS_PER_SOURCE`` chunks.
    """
    words = lexical.question_terms(question)
    if not words:
        return []
    superseded_sql, where, params = _retrieval_filters(include_history, function_ids)
    columns = _CHUNK_COLUMNS.format(superseded=superseded_sql).replace(
        " FROM cmap.chunk c",
        ", (c.embedding <=> %s::vector) AS distance, "
        "cardinality(ARRAY("
        f"SELECT unnest(tsvector_to_array({_TITLE_TSV})) INTERSECT "
        "SELECT unnest(tsvector_to_array(to_tsvector('english', %s)))"
        ")) AS title_matches FROM cmap.chunk c",
        1,
    )
    sql = (
        "WITH hit AS ("
        + columns
        + "WHERE c.embedding IS NOT NULL AND s.origin IS NULL"
        + where
        + "), ranked AS (SELECT hit.*, row_number() OVER "
        "(PARTITION BY hit.source_id ORDER BY hit.distance, hit.id) AS rn, "
        "min(hit.distance) OVER (PARTITION BY hit.source_id) AS best "
        "FROM hit WHERE title_matches > 0) "
        "SELECT * FROM ranked WHERE rn <= %s "
        "ORDER BY title_matches DESC, best, source_id, rn"
    )
    try:
        rows = _bounded_rows(
            conn,
            "named_document",
            sql,
            [vec, " ".join(words), *params, NAMED_DOC_CHUNKS_PER_SOURCE],
            deadline=deadline,
            strategies=strategies,
        )
    except PostgresError as exc:
        logger.warning(
            "named-document arm failed (%s, SQLSTATE %s); continuing without it",
            type(exc).__name__,
            exc.sqlstate,
        )
        return []
    hits: list[dict[str, Any]] = []
    sources: list[str] = []
    for row in rows:
        item = _chunk_row(row)
        if item["source_id"] not in sources:
            if len(sources) >= NAMED_DOC_SOURCES:
                break
            sources.append(item["source_id"])
        hits.append(item)
    return hits


def _fuse(
    vector_hits: list[dict[str, Any]],
    lexical_hits: list[dict[str, Any]],
    matching_rules: list[dict[str, Any]] | None = None,
    named_hits: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion scaled by authority and gentle recency, diversified by source.

    ``rrf = 1/(60 + rank_vec) + 1/(60 + rank_lex)``; a chunk found only by a
    verified lexical hit survives even below the cosine floor. Operational
    (``rag_only``) records rank after process sources so they never override
    an authoritative rule, unless a matching authority rule names their source
    as the system of record: those rank inside the process tier, where the
    rule's multiplier competes with process evidence. Ties break on chunk id
    (deterministic).
    """
    vec_rank = {item["id"]: index for index, item in enumerate(vector_hits, start=1)}
    lex_rank = {item["id"]: index for index, item in enumerate(lexical_hits, start=1)}
    named = named_hits or []
    named_rank = {item["id"]: index for index, item in enumerate(named, start=1)}
    merged: dict[str, dict[str, Any]] = {}
    for item in vector_hits + lexical_hits + named:
        merged.setdefault(item["id"], item)
    for chunk_id, item in merged.items():
        arms = []
        if chunk_id in vec_rank:
            arms.append("vector")
        if chunk_id in lex_rank:
            arms.append("lexical")
        if chunk_id in named_rank:
            arms.append("named_document")
        item["arms"] = arms
        authority_score = effective_authority_multiplier(
            item.get("authority_tier"),
            item.get("origin"),
            item.get("source_role"),
            matching_rules,
            source_kind=item.get("kind"),
        )
        item["rule_backed"] = any(
            rule.get("active", True) is not False
            and rule_matches_source(
                rule,
                item.get("origin"),
                item.get("source_role"),
                source_kind=item.get("kind"),
            )
            for rule in matching_rules or []
        )
        recency_factor = 0.85 + 0.15 * recency_multiplier(item.get("effective_date"))
        item["score"] = (
            lexical.rrf(
                [
                    vec_rank.get(chunk_id),
                    lex_rank.get(chunk_id),
                    named_rank.get(chunk_id),
                ]
            )
            * authority_score
            * recency_factor
        )

    return _rank_fused_chunks(list(merged.values()))


def _operational_tier(item: dict[str, Any]) -> bool:
    return bool(item.get("rag_only")) and not item.get("rule_backed")


def _rank_fused_chunks(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = sorted(
        items,
        key=lambda item: (_operational_tier(item), -item["score"], item["id"]),
    )
    return _diversify_tiers(ranked)


def _diversify_tiers(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Interleave sources within the process tier, then within the operational one.

    Applying it again to its own result changes nothing.
    """
    process_hits = [item for item in items if not _operational_tier(item)]
    rag_hits = [item for item in items if _operational_tier(item)]
    return _diversify_by_source(process_hits) + _diversify_by_source(rag_hits)


def _diversify_groups(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Interleave sources within each authority group, which keeps its positions.

    As the usage boost itself does, so ordinary evidence never moves ahead of
    authoritative evidence, nor superseded ahead of current (#2033).
    """
    groups: dict[Any, list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault(authority_group(item), []).append(item)
    spread = {key: iter(_diversify_by_source(found)) for key, found in groups.items()}
    return [next(spread[authority_group(item)]) for item in items]


# Linked documents searched per statement. 270 documents held 18,000 passages
# and one statement over all of them could not finish under load (#1920).
LINKED_BATCH_SOURCES = 40


def _linked_rows(
    conn: Any,
    sql: str,
    params: list[Any],
    *,
    deadline: float,
    strategies: list[str] | None,
) -> list[Any]:
    """The closest passages of the linked documents (``params[1]``), in batches.

    When every batch finishes, the result is what one statement would return.
    All batches together get one statement's time; what finished is kept.
    """
    started = time.monotonic()
    stop = min(deadline, started + SEARCH_QUERY_TIMEOUT_MS / 1000)
    sources = params[1]
    rows: list[Any] = []
    read = 0
    for start in range(0, len(sources), LINKED_BATCH_SOURCES):
        late = time.monotonic() >= stop
        batch = sources[start : start + LINKED_BATCH_SOURCES]
        timed_out: list[str] = []
        rows.extend(
            _bounded_rows(
                conn,
                "passages_linked",
                sql,
                [params[0], batch, *params[2:]],
                deadline=stop,
                strategies=timed_out,
            )
        )
        if not timed_out:
            read += len(batch)
        elif strategies is not None:
            strategies.extend(note for note in timed_out if note not in strategies)
        if late or timed_out:
            break
    # Counts only: how far the time limit reaches into the linked documents.
    logger.info(
        "linked search read %d of %d documents in %.1fs",
        read,
        len(sources),
        time.monotonic() - started,
    )
    return sorted(rows, key=lambda row: (row[13], row[0]))[:CHUNKS_RESTRICTED]


def _ranked_linked_rows(
    conn: Any,
    sources: list[str],
    vector: list[float],
    *,
    columns: str,
    where: str,
    function_params: list[Any],
    deadline: float,
    strategies: list[str] | None,
    also_in: dict[str, list[dict[str, str]]],
) -> list[Any]:
    """The closest passages of the linked documents, by the open search's ranking.

    #1920: reading every linked document took 5-17 s. The same ranking, held to
    those documents by the same filter, finds the same texts in about a second.
    All its statements together get one statement's time.
    """
    started = time.monotonic()
    stop = min(deadline, started + SEARCH_QUERY_TIMEOUT_MS / 1000)
    linked_where = where + " AND c.source_id = ANY(%s::uuid[])"
    listing_where = _listing_where(linked_where)
    rows, others = passage_index.search(
        _open_statements(conn, lambda: stop, strategies, "passages_linked"),
        vector,
        vec=vector_literal(vector),
        columns=columns,
        where=linked_where,
        where_params=[*function_params, sources],
        scoped=True,
        floor=SIMILARITY_FLOOR,
        limit=CHUNKS_RESTRICTED,
        listing_where=listing_where,
        within=sources,
        long_listing_where=listing_where.replace(_FUNCTION_EXISTS, _FUNCTION_SET),
    )
    logger.info(
        "linked search ranked %d documents in %.1fs",
        len(sources),
        time.monotonic() - started,
    )
    # The open search lists copies from every permitted document: keep those.
    for chunk_id, held_by in others.items():
        also_in.setdefault(chunk_id, held_by)
    return rows


@dataclass
class _ChunkRetrieval:
    is_operational_lookup: bool = False


_GraphPart = tuple[list[str], list[dict[str, Any]], float]
BESIDE_SEARCHES = 4
BESIDE_CONNECT_S = 0.5
_BESIDE_POOL = ThreadPoolExecutor(
    max_workers=BESIDE_SEARCHES, thread_name_prefix="answer-beside"
)
_BESIDE_SLOTS = BoundedSemaphore(BESIDE_SEARCHES)


def _second_connection_free() -> bool:
    """A connection for the searches, with one still left for the graph step.

    A pool that cannot say has none.
    """
    stats = getattr(get_pool(), "get_stats", dict)()
    spare = (
        stats.get("pool_available", 0)
        + stats.get("pool_max", 0)
        - stats.get("pool_size", 0)
    )
    return not stats.get("requests_waiting", 0) and spare >= 2


class _SearchBeside:
    """The passage search of one answer, started before the graph step (#1920).

    ``future`` is None when no second connection or worker is free: the search
    then runs after the graph step, as it did.
    """

    def __init__(self, search: Callable[[Future[_GraphPart]], Any]) -> None:
        self.graph: Future[_GraphPart] = Future()
        self.future: Future[Any] | None = None
        if _second_connection_free() and _BESIDE_SLOTS.acquire(blocking=False):
            self.future = _BESIDE_POOL.submit(
                contextvars.copy_context().run, search, self.graph
            )
            self.future.add_done_callback(lambda _: _BESIDE_SLOTS.release())

    def graph_found(self, source_ids: list[str], nodes: list[dict[str, Any]]) -> None:
        self.graph.set_result((source_ids, nodes, time.monotonic()))

    def prefetched(self, started: float) -> tuple[Future[Any], float] | None:
        return None if self.future is None else (self.future, started)

    def __enter__(self) -> _SearchBeside:
        return self

    def __exit__(self, *_: object) -> None:
        # The graph step raised: stop the search instead of leaving it waiting.
        if not self.graph.done():
            self.graph.set_exception(AnswerError("the graph step did not finish"))


def _search_beside(
    graph: Future[_GraphPart],
    vector: list[float],
    include_history: bool,
    function_ids: list[str] | None,
    question: str,
    strategies: list[str],
    retrieval: _ChunkRetrieval,
) -> list[dict[str, Any]]:
    """``_select_chunks`` on its own connection while the graph step runs."""
    try:
        with get_pool().connection(timeout=BESIDE_CONNECT_S) as conn:
            return _select_chunks(
                vector,
                [],
                include_history,
                function_ids,
                question,
                strategies,
                retrieval=retrieval,
                graph=graph,
                conn=conn,
            )
    except PoolTimeout:
        # Taken since the check: one after another, as without this.
        source_ids, nodes, _ = graph.result(timeout=ANSWER_BUDGET_S)
        return _select_chunks(
            vector,
            source_ids,
            include_history,
            function_ids,
            question,
            strategies,
            nodes=nodes,
            retrieval=retrieval,
        )


def _search_deadline(graph: Future[_GraphPart] | None, started: float) -> float:
    """When a passage search must have ended.

    Beside the graph step the time limit counts from when that step ends, as it
    does one after another, so no search gets less than before.
    """
    if graph is None:
        return started + CHUNK_SEARCH_S
    part = graph.result() if graph.done() else None
    return (part[2] if part else time.monotonic()) + CHUNK_SEARCH_S


def _open_statements(
    conn: Any,
    deadline: Callable[[], float],
    strategies: list[str] | None,
    name: str = "passages_open",
) -> Callable[[str, list[Any]], list[Any]]:
    """How the signature search runs each of its statements."""

    def run(sql: str, params: list[Any]) -> list[Any]:
        return _bounded_rows(
            conn,
            name,
            sql,
            params,
            deadline=deadline(),
            strategies=strategies,
            setup=("SET LOCAL work_mem = '64MB'",),
        )

    return run


def _merge_arms(
    arm_rows: dict[str, list[Any]],
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """The passages of the vector arms and their distances, in one order.

    Whenever each statement ran, an earlier arm takes a passage two of them found.
    """
    hits: list[dict[str, Any]] = []
    distances: dict[str, float] = {}
    for name in (
        "passages_authoritative",
        "passages_linked",
        "passages_rules",
        "passages_open",
    ):
        for row in sorted(arm_rows.get(name, []), key=lambda row: (row[13], row[0])):
            item = _chunk_row(row)
            if item["id"] in distances:
                continue
            distances[item["id"]] = float(row[13])
            hits.append(item)
    return hits, distances


def _run_searches(
    steps: list[Callable[[], None]],
    graph: Future[_GraphPart] | None,
    link: Callable[[list[str]], None],
    nodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Run the searches, and the linked one once a graph step beside them ends.

    It goes between two of them as soon as it can, never before the first: left
    to the end it would get only what the others left of the time limit. Returns
    the graph's nodes.
    """
    if graph is None:
        for step in steps:
            step()
        return nodes
    part: _GraphPart | None = None
    for number, step in enumerate([*steps, None]):
        if part is None and (step is None or (number and graph.done())):
            part = graph.result(timeout=ANSWER_BUDGET_S)
            if part[0]:
                link(part[0])
        if step is not None:
            step()
    assert part is not None  # the last turn always takes it
    return part[1]


def _rules_indexed(conn: Any) -> bool:
    """True once the rules' index is built; it is built beside the running app."""
    row = conn.execute(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = "
        "to_regclass('cmap.chunk_rule_embedding_idx')"
    ).fetchone()
    return row == (True,)


def _indexed_rules(
    conn: Any,
    queries: list[tuple[str, str, list[Any]]],
    columns: str,
    where: str,
    vec: str,
    function_params: list[Any],
) -> list[tuple[str, str, list[Any]]]:
    """The rules search from their own index, once it is built.

    The index names the closest rules; status, visibility and withdrawal are
    read from the rows themselves, as before.
    """
    if not _rules_indexed(conn):
        return queries
    rules = (
        "passages_rules",
        "WITH near AS MATERIALIZED (SELECT c.id FROM cmap.chunk c "
        "WHERE c.locator->>'origin' = 'business_rules' AND c.embedding IS NOT NULL "
        "ORDER BY c.embedding::halfvec(1024) <=> %s::halfvec(1024) LIMIT %s), "
        "mine AS MATERIALIZED ("
        + columns
        + "WHERE c.id = ANY(ARRAY(SELECT id FROM near)) AND s.origin = 'business_rules'"
        + where
        + ") SELECT * FROM mine WHERE 1 - distance >= %s ORDER BY distance LIMIT %s",
        [vec, RULE_CANDIDATES, vec] + function_params + [SIMILARITY_FLOOR, POLICY_CHUNKS],
    )
    return [rules if query[0] == "passages_rules" else query for query in queries]


def _select_chunks(
    vector: list[float],
    source_ids: list[str],
    include_history: bool = False,
    function_ids: list[str] | None = None,
    question: str | None = None,
    strategies: list[str] | None = None,
    *,
    nodes: list[dict[str, Any]] | None = None,
    retrieval: _ChunkRetrieval | None = None,
    graph: Future[_GraphPart] | None = None,
    conn: Any = None,
) -> list[dict[str, Any]]:
    """Hybrid lexical + vector chunk retrieval, fused by RRF (#768 Step 5.1).

    Vector arm (unchanged): authoritative top, the edge sources' top and the
    open-corpus top, each above ``SIMILARITY_FLOOR``. Lexical arm (when a
    ``question`` is given): OR-combined English words on ``fts_en`` and codes /
    CJK on ``fts_simple``, no cosine floor. C4: every arm is restricted to the
    routed functions at weight ≥ the floor. D2: superseded sources are left
    out unless ``include_history``; every chunk is flagged ``superseded``.
    Retracted sources never appear. For operational lookups, targeted hits
    join the primary hits under the same authority ranking. Fired arm names
    are appended to ``strategies`` when given.

    With ``graph`` (#1920) the searches that need only the question run while
    the graph step does; ``source_ids`` and ``nodes`` are taken from it for the
    linked search and everything after. The same statements run and their rows
    are merged in the same order, so the result is the same.
    """
    started = time.monotonic()

    deadline = partial(_search_deadline, graph, started)
    superseded_sql, where, function_params = _retrieval_filters(
        include_history, function_ids
    )
    # The cosine distance rides as a trailing column so the three arms can be
    # merged into one similarity order (``_chunk_row`` reads only columns 0–12).
    columns = _CHUNK_COLUMNS.format(superseded=superseded_sql).replace(
        " FROM cmap.chunk c",
        ", (c.embedding <=> %s::vector) AS distance FROM cmap.chunk c",
        1,
    )
    floor_sql = " AND 1 - (c.embedding <=> %s::vector) >= %s"
    tail = " ORDER BY c.embedding <=> %s::vector LIMIT %s"
    vec = vector_literal(vector)

    def linked(sources: list[str]) -> tuple[str, str, list[Any]]:
        return (
            "passages_linked",
            columns
            + "WHERE c.embedding IS NOT NULL AND c.source_id = ANY(%s::uuid[])"
            + where
            + floor_sql
            + tail,
            [vec, sources]
            + function_params
            + [vec, SIMILARITY_FLOOR, vec, CHUNKS_RESTRICTED],
        )

    queries: list[tuple[str, str, list[Any]]] = [
        (
            "passages_authoritative",
            columns
            + "WHERE c.embedding IS NOT NULL AND s.authority_tier = 'authoritative'"
            + where
            + floor_sql
            + tail,
            [vec] + function_params + [vec, SIMILARITY_FLOOR, vec, 10],
        )
    ]
    # #768 C1-BR: the closest POP business rules always get a seat, so
    # thousands of emails cannot crowd the policy out.
    queries.append(
        (
            "passages_rules",
            # #1920: rules are a few thousand passages in over a million. The
            # vector index walk read 144,000 pages to return four, so they are
            # read by their sources and each one is compared.
            "WITH mine AS MATERIALIZED ("
            + columns
            + "WHERE c.embedding IS NOT NULL AND s.origin = 'business_rules'"
            " AND c.source_id = ANY(ARRAY(SELECT r.id FROM cmap.source r"
            " WHERE r.origin = 'business_rules'))"
            + where
            + ") SELECT * FROM mine WHERE 1 - distance >= %s ORDER BY distance LIMIT %s",
            [vec] + function_params + [SIMILARITY_FLOOR, POLICY_CHUNKS],
        )
    )
    if source_ids and graph is None:
        queries.insert(1, linked(source_ids))
    open_tier = " AND s.ingest_tier != 'rag_only'" if question else ""
    queries.append(
        (
            "passages_open",
            columns
            + "WHERE c.embedding IS NOT NULL"
            + open_tier
            + where
            + floor_sql
            + tail,
            [vec] + function_params + [vec, SIMILARITY_FLOOR, vec, CHUNKS_UNRESTRICTED],
        )
    )
    with get_pool().connection() if conn is None else nullcontext(conn) as conn:
        _configure_hnsw_scan(conn)
        queries = _indexed_rules(conn, queries, columns, where, vec, function_params)
        by_text = (
            get_settings().brain_passage_signature_search_enabled
            and bool(question)
            and passage_index.ready(conn)
        )
        also_in: dict[str, list[dict[str, str]]] = {}
        # #1920: a department's closest permitted texts take seconds to list.
        # The passage search builds them once; the word search reuses them.
        held: list[str] = []
        arm_rows: dict[str, list[Any]] = {}

        def run(name: str, sql: str, params: list[Any]) -> None:
            limit = deadline()
            if name == "passages_open" and by_text:
                arm_rows[name], others = passage_index.search(
                    _open_statements(conn, deadline, strategies),
                    vector,
                    vec=vec,
                    columns=columns,
                    where=where,
                    where_params=function_params,
                    scoped=function_ids is not None,
                    floor=SIMILARITY_FLOOR,
                    limit=CHUNKS_UNRESTRICTED,
                    held=held,
                    listing_where=_listing_where(where),
                )
                also_in.update(others)
            elif name == "passages_linked" and by_text:
                arm_rows[name] = _ranked_linked_rows(
                    conn,
                    params[1],
                    vector,
                    columns=columns,
                    where=where,
                    function_params=function_params,
                    deadline=limit,
                    strategies=strategies,
                    also_in=also_in,
                )
            elif name == "passages_linked":
                arm_rows[name] = _linked_rows(
                    conn, sql, params, deadline=limit, strategies=strategies
                )
            else:
                arm_rows[name] = _bounded_rows(
                    conn, name, sql, params, deadline=limit, strategies=strategies
                )

        lexical_hits: list[dict[str, Any]] = []
        fired: list[str] = []
        named_hits: list[dict[str, Any]] = []

        def by_word() -> None:
            nonlocal lexical_hits, fired
            lexical_hits, fired = _lexical_arms(
                conn,
                question,
                superseded_sql,
                where,
                function_params,
                vec=vec,
                deadline=deadline(),
                strategies=strategies,
                by_text=vector if by_text else None,
                scoped=function_ids is not None,
                held=held,
            )

        def by_title() -> None:
            nonlocal named_hits
            named_hits = _named_document_hits(
                conn,
                question,
                vec,
                include_history,
                function_ids,
                deadline=deadline(),
                strategies=strategies,
            )

        steps = [partial(run, *query) for query in queries]
        if question:
            steps += [by_word, by_title]
        nodes = _run_searches(
            steps, graph, lambda sources: run(*linked(sources)), nodes or []
        )
        vector_hits, distances = _merge_arms(arm_rows)
        # After every arm: an earlier one may have taken the passage first.
        for item in vector_hits:
            if item["id"] in also_in:
                item["also_in"] = also_in[item["id"]]
        # #768 Q4: the arms decide membership only; the vector rank fed to RRF
        # is pure similarity. Arm order used to rank every authoritative and
        # edge-source hit above a closer open-corpus chunk, double-counting
        # authority (already applied as a multiplier in ``_fuse``). The sort
        # itself runs just before ``_fuse``, after the vector-only return.
        matching_rules = _matching_rules(conn, function_ids, nodes or [])
        if strategies is not None:
            if vector_hits:
                strategies.append("vector")
            strategies.extend(name for name in fired if name not in strategies)
        if not question:
            return order_by_authority_rules(vector_hits, matching_rules)
        if strategies is not None and named_hits:
            strategies.append("named_document")
        full_count = len(
            {
                chunk["id"]
                for chunk in vector_hits + lexical_hits + named_hits
                if not chunk.get("rag_only") and chunk.get("origin") != "business_rules"
            }
        )
        is_op_lookup = _is_operational_lookup(question, full_count)
        if retrieval is not None:
            retrieval.is_operational_lookup = is_op_lookup
        targeted_rule_origins = sorted(
            {
                (
                    rule.get("authoritative_origin")
                    or rule.get("authoritative_system")
                    or ""
                )
                .strip()
                .lower()
                for rule in matching_rules
                if rule.get("scope_kind") != "function"
            }
            - {"", "document", "transcript"}
        )
        all_rule_origins = sorted(
            {
                (
                    rule.get("authoritative_origin")
                    or rule.get("authoritative_system")
                    or ""
                )
                .strip()
                .lower()
                for rule in matching_rules
            }
            - {"", "document", "transcript"}
        )
        operational_origins = (
            all_rule_origins if is_op_lookup else targeted_rule_origins
        )
        if is_op_lookup or operational_origins:
            operational_vectors, operational_lexical = _select_operational(
                question,
                vec,
                function_ids,
                include_history,
                operational_origins,
                conn,
                include_general=is_op_lookup,
                deadline=deadline(),
                strategies=strategies,
                by_text=vector if by_text else None,
            )
            if operational_vectors or operational_lexical:
                if strategies is not None:
                    strategies.append("rag_only_lookup")
                targeted_ids = {item["id"] for item in operational_lexical}
                targeted_ids.update(item["id"] for item, _ in operational_vectors)
                for item in vector_hits:
                    if item["id"] in targeted_ids:
                        item["operational"] = True
                for item, distance in operational_vectors:
                    if item["id"] not in distances:
                        distances[item["id"]] = distance
                        vector_hits.append(item)
                lexical_hits.extend(operational_lexical)
        # Vector-only callers keep arm order. Hybrid rank uses global distance.
        vector_hits.sort(key=lambda item: (distances[item["id"]], item["id"]))
        fused = _fuse(vector_hits, lexical_hits, matching_rules, named_hits)
        # #768 Step 8.2: bounded usage-learning tie-breaker (no-op while off).
        ranked = apply_learning_tiebreaker(question, fused, conn=conn)
        if ranked is not fused:
            # The boost re-sorted each group by score (#1121).
            ranked = _diversify_groups(ranked)
        # Give the closest rules that cleared the vector floor first use of
        # the passage budget, while preserving exact-code record priority.
        policy_ids = [
            hit["id"] for hit in vector_hits if hit.get("origin") == "business_rules"
        ]
        preferred_ids = set(policy_ids[:POLICY_CHUNKS])
        ranked.sort(key=lambda item: item["id"] not in preferred_ids)
        return _promote_exact_code_records(question, ranked)


def _promote_exact_code_records(
    question: str, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Lead with the operational records whose title names a code the question names.

    Operational (``rag_only``) records rank after process sources, so a
    question about one exact item code could lose that item's own record to
    the passage budget (#768). At most ``OPERATIONAL_CAP`` exact-title matches
    move to the front; everything else keeps its fused order.
    """
    # Bare numbers, dates and numeric quantities are useful lexical terms,
    # but promotion requires an identifier containing both letters and digits.
    codes = {
        code
        for code in lexical.code_tokens(question, limit=None)
        if any(ch.isalpha() for ch in code)
    }
    if not codes:
        return items
    promoted = [
        item
        for item in items
        if item.get("rag_only")
        and codes.intersection(
            lexical.code_tokens(str(item.get("title") or ""), limit=None)
        )
    ][:OPERATIONAL_CAP]
    if not promoted:
        return items
    ids = {item["id"] for item in promoted}
    return promoted + [item for item in items if item["id"] not in ids]


def _matching_rules(
    conn: Any, function_ids: list[str] | None, nodes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Active authority rules for the routed functions and answer entities."""
    rules = load_active_rules(conn)
    if not rules:
        return []
    keys = set()
    if function_ids:
        keys = {
            str(row[0])
            for row in conn.execute(
                "SELECT key FROM cmap.function WHERE id = ANY(%s::uuid[])",
                (function_ids,),
            ).fetchall()
        }
    return rules_for(
        rules,
        function_keys=keys,
        entity_types={node["type"] for node in nodes},
        concepts={node["name"] for node in nodes},
    )


def _is_operational_lookup(question: str, full_chunks: int) -> bool:
    """True when the question names an exact code/SKU/PO/date, or < 2 process chunks survived."""
    return lexical.has_code_or_date(question) or full_chunks < 2


def _origin_passage_ids(
    conn: Any,
    origin: str,
    *,
    deadline: float | None,
    strategies: list[str] | None,
) -> list[str] | None:
    """Every search-only passage of ``origin``; ``None`` when there are too many."""
    rows = _bounded_rows(
        conn,
        "passages_operational",
        # #1920: written as a join, the planner expected a few hundred sources,
        # not thousands, and read the index of every passage (1.4 million rows).
        # The array makes it look each source up (chunk_source_id_id_idx).
        "SELECT c.id::text FROM cmap.chunk c WHERE c.source_id = ANY(ARRAY("
        "SELECT s.id FROM cmap.source s WHERE s.ingest_tier = 'rag_only' "
        "AND lower(btrim(s.origin)) = %s)) LIMIT %s",
        (origin, OPERATIONAL_EXACT_MAX_PASSAGES + 1),
        deadline=deadline,
        strategies=strategies,
    )
    if len(rows) > OPERATIONAL_EXACT_MAX_PASSAGES:
        return None
    return [str(row[0]) for row in rows]


def _select_operational(
    question: str,
    vec: str,
    function_ids: list[str] | None,
    include_history: bool,
    origins: list[str],
    conn: Any,
    *,
    include_general: bool = True,
    deadline: float | None = None,
    strategies: list[str] | None = None,
    by_text: list[float] | None = None,
) -> tuple[list[tuple[dict[str, Any], float]], list[dict[str, Any]]]:
    """Retrieve bounded operational candidates for fusion with primary hits.

    With ``by_text`` (the question's vector) records too many to read by key are
    found through the small passage index, the permitted ones listed first, and
    not by walking the vector index past everything else (#1920).
    """
    superseded_sql, where, function_params = _retrieval_filters(
        include_history, function_ids
    )
    tier = " AND s.ingest_tier = 'rag_only'"
    columns = _CHUNK_COLUMNS.format(superseded=superseded_sql).replace(
        " FROM cmap.chunk c",
        ", (c.embedding <=> %s::vector) AS distance FROM cmap.chunk c",
        1,
    )
    vector_hits: list[tuple[dict[str, Any], float]] = []
    lexical_hits: dict[str, dict[str, Any]] = {}
    targets = ([None] if include_general else []) + list(origins)
    _configure_hnsw_scan(conn)
    for origin in targets:
        # Each designated origin gets its own candidate budget.
        origin_filter = " AND lower(btrim(s.origin)) = %s" if origin else ""
        params = [*function_params, *([origin] if origin else [])]
        own = (
            _origin_passage_ids(
                conn, origin, deadline=deadline, strategies=strategies
            )
            if origin
            else None
        )
        near_texts = by_text if own is None else None
        held: list[str] = []
        if near_texts is not None:
            rows, _ = passage_index.search(
                _open_statements(
                    conn, lambda: deadline, strategies, "passages_operational"
                ),
                near_texts,
                vec=vec,
                columns=columns,
                where=where + origin_filter,
                where_params=params,
                scoped=True,
                floor=SIMILARITY_FLOOR,
                limit=OPERATIONAL_CAP,
                held=held,
                listing_where=where.replace(_CURRENT_CHUNK, "") + origin_filter,
                records=True,
            )
        elif own is None:
            sql = (
                columns
                + "WHERE c.embedding IS NOT NULL"
                + where
                + tier
                + origin_filter
                + " AND 1 - (c.embedding <=> %s::vector) >= %s"
                + " ORDER BY c.embedding <=> %s::vector LIMIT %s"
            )
            sql_params = [vec, *params, vec, SIMILARITY_FLOOR, vec, OPERATIONAL_CAP]
        elif own:
            origin_filter += " AND c.id = ANY(%s::uuid[])"
            params.append(own)
            sql = (
                "WITH mine AS MATERIALIZED ("
                + columns
                + "WHERE c.embedding IS NOT NULL"
                + where
                + tier
                + origin_filter
                + ") SELECT * FROM mine WHERE 1 - distance >= %s"
                + " ORDER BY distance LIMIT %s"
            )
            sql_params = [vec, *params, SIMILARITY_FLOOR, OPERATIONAL_CAP]
        else:
            continue
        if near_texts is None:
            rows = _bounded_rows(
                conn,
                "passages_operational",
                sql,
                sql_params,
                deadline=deadline,
                strategies=strategies,
            )
        for row in rows:
            item = _chunk_row(row)
            item["operational"] = True
            vector_hits.append((item, float(row[13])))
        hits, _ = _lexical_arms(
            conn,
            question,
            superseded_sql,
            where,
            params,
            extra_where=tier + origin_filter,
            limit=OPERATIONAL_CAP if origin is not None else lexical.LEXICAL_TOP_N,
            vec=vec,
            deadline=deadline,
            strategies=strategies,
            by_key=own is not None,
            by_text=near_texts,
            scoped=True,
            held=held,
            records=origin_filter if near_texts is not None else None,
        )
        for item in hits:
            item["operational"] = True
            lexical_hits.setdefault(item["id"], item)
    return vector_hits, list(lexical_hits.values())


def _is_thread_source(chunk: dict[str, Any]) -> bool:
    """Sequential thread sources: ClickUp, Teams chat, email and transcripts."""
    return chunk.get("origin") in THREAD_ORIGINS or chunk.get("kind") == "transcript"


def _expand_parent_threads(
    chunks: list[dict[str, Any]],
    conn: Any,
    reserve_tokens: int,
    include_history: bool = False,
) -> list[dict[str, Any]]:
    """Small-to-big: the ``ordinal ± 1`` siblings of top thread hits.

    Charged against the direct-evidence reserve: neighbours together cost at
    most ``NEIGHBOR_SHARE_OF_RESERVE`` of ``reserve_tokens``, and they are
    placed after every direct hit, so they can never evict one. Each
    neighbour keeps its own chunk id and source id (provenance) and the
    ``rag_only`` tag of its source; retracted sources never expand.
    """
    budget = int(reserve_tokens * NEIGHBOR_SHARE_OF_RESERVE)
    if budget <= 0:
        return []
    have = {chunk["id"] for chunk in chunks}
    wanted: list[tuple[str, int, str]] = []
    for chunk in chunks[:EXPAND_TOP_HITS]:
        if not _is_thread_source(chunk) or chunk.get("ordinal") is None:
            continue
        for ordinal in (chunk["ordinal"] - 1, chunk["ordinal"] + 1):
            if ordinal >= 0:
                wanted.append((chunk["source_id"], ordinal, chunk["id"]))
    if not wanted:
        return []
    superseded_sql, where, vis_params = _retrieval_filters(include_history, None)
    columns = _CHUNK_COLUMNS.format(superseded=superseded_sql)
    out: list[dict[str, Any]] = []
    used = 0
    for source_id, ordinal, parent_id in wanted:
        row = conn.execute(
            columns + "WHERE c.source_id = %s AND c.ordinal = %s" + where,
            [source_id, ordinal, *vis_params],
        ).fetchone()
        if row is None:
            continue
        item = _chunk_row(row)
        if item["id"] in have:
            continue
        cost = _tokens(_passage_text(item)) + 3
        if used + cost > budget:
            continue
        used += cost
        have.add(item["id"])
        item["neighbor_of"] = parent_id
        out.append(item)
    return out


# #520 G4: employees said this statement of the passage is wrong.
DISPUTED_NOTE = "DISPUTED — employees say this is no longer right; say so when you use it"


def _mark_disputed(chunks: list[dict[str, Any]], quotes: list[dict[str, str]]) -> None:
    """Label disputed statements in the passages and in the quotes taken from them."""
    try:
        with get_pool().connection() as conn:
            disputed = disputed_statements(conn, [c["id"] for c in chunks if c.get("id")])
    except PostgresError as exc:  # a missing label never costs the answer
        logger.warning("disputed passages not checked: %s", type(exc).__name__)
        return
    for chunk in chunks:
        if chunk.get("id") in disputed:
            chunk["disputed"] = disputed[chunk["id"]]
    for quote in quotes:
        if any(same_statement(quote["quote"], s) for s in disputed.get(quote["chunk_id"], [])):
            quote["note"] = DISPUTED_NOTE


def _passage_text(chunk: dict[str, Any]) -> str:
    """One passage as shown to the model: chunk_id, source tag, labels, verbatim text."""
    chunk_tag = f"[chunk_id: {chunk['id']}] " if chunk.get("id") else ""
    if chunk.get("disputed"):
        said = "; ".join(f"“{statement}”" for statement in chunk["disputed"])
        chunk_tag += f"[{DISPUTED_NOTE}: {said}] "
    policy = rule_tag(chunk.get("locator"))
    if policy:
        # #768 C1-BR: a library rule carries its own status, never the
        # generic ideal-policy or operational-record tag.
        return f"{chunk_tag}{policy} {chunk['text']}"
    operational = f"{OPERATIONAL_PREFIX} " if chunk.get("rag_only") else ""
    return (
        f"{chunk_tag}{operational}"
        f"{format_source_tag(chunk.get('source_role'), chunk.get('authority_tier'), chunk.get('effective_date'))} "
        f"{_HISTORY_PREFIX if chunk.get('superseded') else ''}"
        f"{chunk['text']}"
        f"{_also_in_line(chunk)}"
    )


# Titles named in the prompt for a passage held by several sources.
ALSO_IN_SHOWN = 8


def _also_in_line(chunk: dict[str, Any]) -> str:
    """Which other sources hold the same passage (the ids stay on the item)."""
    others = chunk.get("also_in") or []
    if not others:
        return ""
    titles = "; ".join(other["title"] for other in others[:ALSO_IN_SHOWN])
    more = len(others) - ALSO_IN_SHOWN
    return f"\n(The same passage also appears in: {titles}{f' and {more} more' if more > 0 else ''})"


def order_by_authority_rules(
    chunks: list[dict[str, Any]], matching_rules: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Designated system-of-record passages first (#768 Step 3.2).

    The answer context keeps passages in order until its budget runs out, so
    ordering is how an authority rule's multiplier reaches the answer. The
    sort is stable: chunks with the same multiplier keep similarity order.
    """
    if not matching_rules:
        return chunks
    return sorted(
        chunks,
        key=lambda chunk: (
            -effective_authority_multiplier(
                chunk.get("authority_tier"),
                chunk.get("origin"),
                chunk.get("source_role"),
                matching_rules,
                source_kind=chunk.get("kind"),
            )
        ),
    )


def _serialize_quote(quote: dict[str, str]) -> str:
    return json.dumps(quote, ensure_ascii=False)


def _quotes_for(
    chunks: list[dict[str, Any]], include_history: bool = False, *, passages_only: bool = False
) -> list[dict[str, str]]:
    """Sentence-level quotes of the selected chunks, one entry per quote."""
    chunk_ids = [chunk["id"] for chunk in chunks]
    if not chunk_ids:
        return []
    by_chunk = {chunk["id"]: chunk for chunk in chunks}
    quotes: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    _, where, vis_params = _retrieval_filters(include_history, None)
    with get_pool().connection() as conn:
        if passages_only:
            # Recheck visibility and validity against the live rows before using
            # their text, including chunks returned from a cached search.
            passage_rows = conn.execute(
                "SELECT c.id::text, c.text FROM cmap.chunk c "
                "JOIN cmap.source s ON s.id = c.source_id "
                "WHERE c.id = ANY(%s::uuid[])" + where,
                [chunk_ids, *vis_params],
            ).fetchall()
            mention_rows = [
                (chunk_id, text[start:end])
                for chunk_id, text in passage_rows
                for start, end in sentence_spans(text)
            ]
            relation_rows: list[Any] = []
        else:
            mention_rows = conn.execute(
                "SELECT c.id::text, m.quote FROM cmap.mention m "
                "JOIN cmap.chunk c ON c.id = m.chunk_id "
                "JOIN cmap.source s ON s.id = c.source_id "
                "WHERE c.id = ANY(%s::uuid[])" + where + " ORDER BY m.quote, m.id",
                [chunk_ids, *vis_params],
            ).fetchall()
            relation_rows = conn.execute(
                "SELECT c.id::text, r.quote FROM cmap.relation r "
                "JOIN cmap.chunk c ON c.id = r.chunk_id "
                "JOIN cmap.source s ON s.id = c.source_id "
                "WHERE c.id = ANY(%s::uuid[])" + where + " ORDER BY r.quote, r.id",
                [chunk_ids, *vis_params],
            ).fetchall()
    per_chunk: dict[str, list[str]] = {}
    for chunk_id, quote in list(mention_rows) + list(relation_rows):
        key = (str(chunk_id), str(quote))
        if key in seen:
            continue
        if str(chunk_id) not in by_chunk:
            continue
        seen.add(key)
        per_chunk.setdefault(str(chunk_id), []).append(str(quote))
    by_source: dict[str, list[dict[str, str]]] = {}
    for chunk in chunks:
        for quote in per_chunk.get(chunk["id"], []):
            by_source.setdefault(chunk["source_id"], []).append(
                {
                    "chunk_id": chunk["id"],
                    "quote": quote,
                    "source_id": chunk["source_id"],
                    "title": chunk["title"],
                }
            )
    # #768/#1119: interleave sources (best chunk first within each) so the
    # quotes tier cap keeps a citable quote from every retained source.
    lanes = list(by_source.values())
    # #1130: each source leads with its cheapest serialized quote, so the cap never
    # admits a repeat quote while an unrepresented source still has one that fits.
    for lane in lanes:
        cheapest = min(
            range(len(lane)), key=lambda i: _tokens(_serialize_quote(lane[i]))
        )
        lane.insert(0, lane.pop(cheapest))
    for depth in range(max((len(lane) for lane in lanes), default=0)):
        quotes.extend(lane[depth] for lane in lanes if depth < len(lane))
    return quotes


def _decision_chunks(
    rows: list[dict[str, Any]], *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Kept decision records as citable chunks: the quote is the chunk's text slice."""
    if not rows:
        return []
    ids = list({row["chunk_id"] for row in rows})
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    vis_sql, vis_params = source_visible_sql("s", emp)
    with get_pool().connection() as conn:
        found = conn.execute(
            "SELECT c.id::text, c.source_id::text, s.title, c.locator, c.text "
            "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            f"WHERE c.id = ANY(%s::uuid[]) AND {vis_sql}",
            [ids, *vis_params],
        ).fetchall()
    return [
        {"id": r[0], "source_id": r[1], "title": r[2], "locator": r[3], "text": r[4]}
        for r in found
    ]


def _compress_passages(
    texts: list[str], question: str, settings: Settings, usage: dict[str, int]
) -> str:
    """Join passage texts verbatim (token budget enforced by ``_assemble_context``)."""
    del question, settings, usage
    return "\n\n".join(texts)


DECISION_LIMIT = 6
RELATED_PRECEDENT_LIMIT = 3


def _decision_tag(row: dict[str, Any], *, related: bool = False) -> str:
    """``[ACTIVE PRECEDENT — EXCEPTION — 2026-03-10]`` style tag for one record."""
    when = row.get("decided_at")
    day = when.date().isoformat() if when is not None else "date unknown"
    state = str(row.get("lifecycle_state") or "active")
    label = "ACTIVE PRECEDENT" if state == "active" else f"{state.upper()} PRECEDENT"
    if related:
        label = "RELATED PRECEDENT" + (" — same day" if row["same_day"] else "")
    return f"[{label} — {str(row['kind']).upper()} — {day}]"


def _decision_line(row: dict[str, Any], tag: str) -> str:
    parts = [f"{tag} {row['title']}: {row['summary']}"]
    for label, key in (
        ("when", "condition_text"),
        ("why", "rationale_text"),
        ("result", "outcome_text"),
    ):
        if row.get(key):
            parts.append(f"{label}: {row[key]}")
    parts.append(f'quote: "{row["quote"]}" (chunk_id {row["chunk_id"]})')
    line = "; ".join(parts)
    if row.get("policy_title"):
        line += f"\n  [IDEAL POLICY] in force then: {row['policy_title']}"
    return line


_DECISION_COLUMNS = (
    "d.id::text, d.kind, d.title, d.summary, d.condition_text, d.rationale_text, "
    "d.outcome_text, d.lifecycle_state, d.decided_at, d.decided_at_precision, "
    "d.subject_entity_id::text, d.function_id::text, d.source_id::text, "
    "d.chunk_id::text, d.quote, ps.title AS policy_title"
)


def _rows(cur: Any) -> list[dict[str, Any]]:
    names = [d.name for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def _related_precedents(
    conn: Any,
    row: dict[str, Any],
    exclude: set[str],
    employee_id: str | None = None,
) -> list[dict[str, Any]]:
    """Up to 3 other active records sharing subject or function, not later.

    Newest first. A ``date_only`` record dated the same day is ambiguous in
    order, so it is kept and labelled ``same day``.
    """
    if not row.get("subject_entity_id") and not row.get("function_id"):
        return []
    if row.get("decided_at") is None:
        return []
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    vis_sql, vis_params = source_visible_sql("s", emp)
    # The policy has its own audience; a hidden one is not named.
    policy_sql, policy_params = source_visible_sql("ps", emp)
    cur = conn.execute(
        f"SELECT {_DECISION_COLUMNS}, "
        "(d.decided_at_precision = 'date_only' OR %s = 'date_only') "
        "AND d.decided_at::date = %s::date AS same_day "
        "FROM cmap.decision_record d JOIN cmap.source s ON s.id = d.source_id "
        f"LEFT JOIN cmap.source ps ON ps.id = d.policy_source_id AND {policy_sql} "
        f"WHERE d.retracted_at IS NULL AND {vis_sql} AND d.lifecycle_state = 'active' "
        "AND d.id <> ALL(%s::uuid[]) AND d.decided_at IS NOT NULL "
        "AND (d.subject_entity_id = %s::uuid OR d.function_id = %s::uuid) "
        "AND (d.decided_at <= %s OR ((d.decided_at_precision = 'date_only' "
        "  OR %s = 'date_only') AND d.decided_at::date = %s::date)) "
        "ORDER BY d.decided_at DESC LIMIT %s",
        [
            row["decided_at_precision"],
            row["decided_at"],
            *policy_params,
            *vis_params,
            list(exclude),
            row.get("subject_entity_id"),
            row.get("function_id"),
            row["decided_at"],
            row["decided_at_precision"],
            row["decided_at"],
            RELATED_PRECEDENT_LIMIT,
        ],
    )
    return _rows(cur)


def _select_decisions(
    vector: list[float],
    function_ids: list[str] | None,
    include_history: bool,
    settings: Settings | None = None,
    employee_id: str | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Decision precedents for the answer's ``decisions`` tier (#768 Step 4.2).

    Active (or, for a history question, also superseded/reverted) records
    above ``SIMILARITY_FLOOR`` in the routed functions or without a function,
    each followed by up to 3 related earlier precedents. Returns ``(lines, cited_rows)``.
    Contributes nothing while ``BRAIN_DECISIONS_IN_ANSWERS_ENABLED`` is off.
    """
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_decisions_in_answers_enabled:
        return [], []
    if function_ids is not None and not function_ids:
        return [], []
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    vis_sql, vis_params = source_visible_sql("s", emp)
    # The policy has its own audience; a hidden one is not named.
    policy_sql, policy_params = source_visible_sql("ps", emp)
    state_sql = "" if include_history else " AND d.lifecycle_state = 'active'"
    function_sql = (
        ""
        if function_ids is None
        else " AND (d.function_id IS NULL OR d.function_id = ANY(%s::uuid[]))"
    )
    params: list[Any] = [*policy_params, *vis_params] + (
        [] if function_ids is None else [function_ids]
    )
    with get_pool().connection() as conn:
        if (
            conn.execute("SELECT to_regclass('cmap.decision_record')").fetchone()[0]
            is None
        ):
            return [], []
        cur = conn.execute(
            f"SELECT {_DECISION_COLUMNS} "
            "FROM cmap.decision_record d JOIN cmap.source s ON s.id = d.source_id "
            f"LEFT JOIN cmap.source ps ON ps.id = d.policy_source_id AND {policy_sql} "
            f"WHERE d.retracted_at IS NULL AND {vis_sql} AND d.embedding IS NOT NULL"
            + state_sql
            + function_sql
            + " AND 1 - (d.embedding <=> %s::vector) >= %s"
            " ORDER BY d.embedding <=> %s::vector LIMIT %s",
            params
            + [
                vector_literal(vector),
                SIMILARITY_FLOOR,
                vector_literal(vector),
                DECISION_LIMIT,
            ],
        )
        selected = _rows(cur)
        seen = {row["id"] for row in selected}
        lines: list[str] = []
        cited: list[dict[str, Any]] = []
        for row in selected:
            lines.append(_decision_line(row, _decision_tag(row)))
            cited.append(row)
            for rel in _related_precedents(conn, row, seen, employee_id=emp):
                seen.add(rel["id"])
                lines.append(
                    "  " + _decision_line(rel, _decision_tag(rel, related=True))
                )
                cited.append(rel)
    return lines, cited


_FLOW_LIFECYCLE_LABELS = {
    "deprecated": "[DEPRECATED FLOW] ",
    "superseded": "[SUPERSEDED FLOW] ",
}


def _flow_items(
    function_ids: list[str] | None, include_history: bool = False, question: str = ""
) -> list[str]:
    """Ordered process flows (E2) in scope, one line per flow and step.

    #520 E5: repeated processes lead, the one the question names first, with
    their consolidated steps. A flow read as one single job is left out, and
    one not read yet keeps its collected steps.

    #768 Step 3.2: deprecated and superseded flows are left out of current
    answers; a history question keeps them, labelled.

    #2263: a step, and the title, trigger and outcome, are given only when this
    reader may open the document the words come from.
    """
    lifecycle = (
        ""
        if include_history
        else " AND lifecycle_state NOT IN ('deprecated', 'superseded')"
    )
    with get_pool().connection() as conn:
        if function_ids is None:
            flows = conn.execute(
                "SELECT id::text, title, trigger, outcome, lifecycle_state "
                "FROM cmap.process_flow WHERE true" + lifecycle + " ORDER BY title"
            ).fetchall()
        elif function_ids:
            flows = conn.execute(
                "SELECT id::text, title, trigger, outcome, lifecycle_state "
                "FROM cmap.process_flow "
                "WHERE function_id = ANY(%s::uuid[])" + lifecycle + " ORDER BY title",
                (function_ids,),
            ).fetchall()
        else:
            flows = []
        # Only the flows in scope: looking up every process's evidence took
        # 35 s for a question about one department (#1920).
        main = {
            f["id"]: f
            for f in load_main_flows(conn, flow_ids=[str(r[0]) for r in flows])
        }
        single_jobs = {
            str(r[0])
            for r in conn.execute(
                "SELECT id::text FROM cmap.process_flow WHERE scope = 'case'"
            ).fetchall()
        }
        wanted = set(lexical.question_terms(question))
        in_scope = [main[f[0]] for f in flows if f[0] in main]
        in_scope.sort(
            key=lambda f: -len(wanted & set(lexical.question_terms(f"{f['title']} {f['trigger']}")))
        )
        items: list[str] = [line for f in in_scope for line in main_flow_lines(f)]
        for flow_id, title, trigger, outcome, state in flows:
            if flow_id in main or (flow_id in single_jobs and not include_history):
                continue
            label = _FLOW_LIFECYCLE_LABELS.get(str(state or ""), "")
            if not flow_named_by_open(conn, flow_id, _EMPLOYEE_ID.get()):
                title, trigger, outcome = "(name not shown)", None, None
            items.append(
                f"{label}FLOW {title} (trigger: {trigger or '?'} → outcome: {outcome or '?'})"
            )
            steps = conn.execute(
                "SELECT ordinal, input, output, decision, evidence_relation_ids::text[] "
                "FROM cmap.flow_step WHERE flow_id = %s ORDER BY ordinal",
                (flow_id,),
            ).fetchall()
            closed = closed_steps(conn, {s[0]: s[4] for s in steps}, _EMPLOYEE_ID.get())
            for ordinal, step_input, step_output, decision, _ in steps:
                if ordinal in closed:
                    continue
                line = f"  {ordinal}. in: {step_input or '?'} out: {step_output or '?'}"
                if decision:
                    line += f" decision: {decision}"
                items.append(line)
    # #768 Step 9.1: observed reality beside the ideal flows, only for
    # qualified, current, non-regressed snapshots.
    from brain.process_mining import reality_items  # noqa: PLC0415

    items.extend(reality_items())
    return items


def _report_items(reports: list[dict[str, Any]]) -> tuple[list[str], list[Any]]:
    """Render reports as budget items; per-item evidence (None for headings)."""
    lines: list[str] = []
    evidence: list[Any] = []
    for report in reports:
        lines.append(f"## {report['title']}")
        evidence.append(None)
        lines.append(report["summary"])
        evidence.append(None)
        for finding in report["findings"]:
            source_ids = [
                str(source_id) for source_id in (finding.get("source_ids") or [])
            ]
            text = str(finding.get("text") or "")
            lines.append(
                f"- [{finding.get('kind', '')}] {text} "
                f"(sources: {', '.join(source_ids)})"
            )
            evidence.append({"text": text, "source_ids": source_ids})
    return lines, evidence


def _function_report_items(
    function_ids: list[str] | None,
    include_history: bool,
    level: int,
    *,
    prioritize: bool = False,
) -> tuple[list[str], list[dict[str, Any]], list[Any]]:
    """One function report per routed function (C3: level 1, id = function id).

    Returns ``(lines, reports, evidence)`` — ``evidence`` is per-line (None
    for headings) so the budget can report exactly what reached the prompt.
    ``level=2`` loads the company report.
    """
    reports = _load_reports(include_history, level=level, function_ids=function_ids)
    if prioritize and function_ids:
        order = {function_id: index for index, function_id in enumerate(function_ids)}
        reports.sort(key=lambda report: order[report["function_id"]])
    lines, evidence = _report_items(reports)
    return lines, reports, evidence


def _operational_passage_caps(
    chunks: list[dict[str, Any]],
    passage_reserve: int,
    is_operational_lookup: bool,
) -> tuple[tuple[str, set[int], int], tuple[str, set[int], int] | None]:
    rag_indices = {index for index, chunk in enumerate(chunks) if chunk.get("rag_only")}
    capped_rag_indices = {
        index for index in rag_indices if not chunks[index].get("rule_backed")
    }
    token_cap = (
        (
            "passages",
            capped_rag_indices,
            int(passage_reserve * OPERATIONAL_PASSAGE_TOKEN_SHARE),
        )
        if capped_rag_indices
        and len(rag_indices) < len(chunks)
        and not is_operational_lookup
        else None
    )
    return ("passages", rag_indices, OPERATIONAL_CAP), token_cap


def _assemble_context(
    tiers: list[tuple[str, list[str], Any]],
    ceiling: int,
    *,
    group_cap: tuple[set[str], int] | None = None,
    item_cap: tuple[str, set[int], int] | None = None,
    item_token_cap: tuple[str, set[int], int] | None = None,
    tier_caps: dict[str, int] | None = None,
) -> tuple[dict[str, str], int, list[list[int]]]:
    """Fill each tier's items in priority order under a hard token ceiling.

    Each tier carries its own renderer (the quotes tier becomes a JSON
    array); items that do not fit are skipped (a later, smaller item still
    can). Optional ``group_cap`` limits a set of tiers (e.g. summaries + graph)
    to a share of ``ceiling`` so verbatim quotes and passages are never starved.
    Optional ``item_cap`` limits how many indexed items from a tier may fit, and
    ``item_token_cap`` limits the combined token budget spent by those indexed
    items. Optional ``tier_caps`` limits total tokens spent by a named tier so
    one evidence tier (e.g. ``quotes``) cannot starve ``passages``.
    The rendered total is re-measured exactly and, on the worst case,
    the lowest-priority items are dropped until the ceiling holds. Never
    exceeds. Returns the rendered text per tier, its exact token count and
    the kept item indices per tier.
    """
    kept: list[list[int]] = [[] for _ in tiers]
    used = 0
    group_used = 0
    cap_names, cap_limit = group_cap if group_cap is not None else (set(), 0)
    capped_tier, capped_indices, item_limit = item_cap or ("", set(), 0)
    capped_tok_tier, capped_tok_indices, item_token_limit = item_token_cap or (
        "",
        set(),
        0,
    )
    for (name, items, _render), bucket in zip(tiers, kept, strict=True):
        is_capped = group_cap is not None and name in cap_names
        tier_limit = (tier_caps or {}).get(name)
        tier_used = 0
        capped_count = 0
        capped_tokens = 0
        for index, item in enumerate(items):
            cost = _tokens(item) + 3
            if used + cost > ceiling:
                continue
            if is_capped and group_used + cost > cap_limit:
                continue
            if tier_limit is not None and tier_used + cost > tier_limit:
                continue
            in_item_cap = name == capped_tier and index in capped_indices
            in_token_cap = name == capped_tok_tier and index in capped_tok_indices
            if in_item_cap and capped_count >= item_limit:
                continue
            if in_token_cap and capped_tokens + cost > item_token_limit:
                continue
            if in_item_cap:
                capped_count += 1
            if in_token_cap:
                capped_tokens += cost
            bucket.append(index)
            used += cost
            tier_used += cost
            if is_capped:
                group_used += cost

    def _render_all() -> tuple[dict[str, str], int]:
        rendered = {
            name: render([items[index] for index in bucket])
            for (name, items, render), bucket in zip(tiers, kept, strict=True)
        }
        total = _tokens("\n\n".join(text for text in rendered.values() if text))
        return rendered, total

    rendered, total = _render_all()
    while total > ceiling:
        dropped = False
        for bucket in reversed(kept):
            if bucket:
                bucket.pop()
                dropped = True
                break
        if not dropped:
            break
        rendered, total = _render_all()
    return rendered, total, kept


def _render_history(history: list[dict[str, str]]) -> str:
    """Render the conversation turns kept for this request."""
    turns = history[-HISTORY_TURNS:] if history else []
    if not turns:
        return "CONVERSATION SO FAR: (none)"
    lines = ["CONVERSATION SO FAR:"]
    for turn in turns:
        lines.append(
            f"{str(turn.get('role') or 'user')}: {str(turn.get('content') or '')}"
        )
    return "\n".join(lines)


_STANCE_WORDS = {
    "policy": "the written policy says so",
    "practice": "people do it this way in practice",
    "report": "somebody reported it",
    "inference": "inferred, nobody stated it",
}


def _stance_words(stances: str) -> str:
    """#520 H2: say in words whether a fact is the rule or the practice."""
    try:
        counts = json.loads(stances)
        known = [f"{words} ({counts[key]}x)" for key, words in _STANCE_WORDS.items()
                 if counts.get(key)]
    except (ValueError, AttributeError, TypeError):
        known = []
    return f"[{'; '.join(known)}]" if known else ""


def _evidence_words(latest: date | None) -> str:
    """Date a map line, so an old practice does not read as today's."""
    if latest is None:
        return ""
    old = (datetime.now(UTC).date() - latest).days > STALE_DAYS
    note = ", more than 18 months old, may be out of date" if old else ""
    return f" [latest evidence {latest.isoformat()}{note}]"


def _render_graph(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> str:
    """Render the entity/edge list with stances for the prompt."""
    names = {node["id"]: node["name"] for node in nodes}
    lines = ["ENTITIES:"]
    for node in nodes:
        lines.append(
            f"- [{node['type']}] {node['name']}: "
            f"{node['description'] or '(no description)'}"
        )
    lines.append("EDGES:")
    for edge in edges:
        descriptions = "; ".join(edge["descriptions"])
        auth_tag = " [AUTHORITATIVE]" if edge.get("authority_sources") else ""
        score_val = edge.get("score")
        score_part = (
            f" score={score_val:.2f}" if isinstance(score_val, (int, float)) else ""
        )
        lines.append(
            f"- {names.get(edge['from'], edge['from'])} -[{edge['rel_type']}]-> "
            f"{names.get(edge['to'], edge['to'])} weight={edge['weight']}{score_part} "
            f"{_stance_words(edge['stances'])}{auth_tag}"
            f"{_evidence_words(edge.get('evidence_date'))} {descriptions}"
        )
    return "\n".join(lines)


def _search_was_cut(strategies: list[str]) -> bool:
    return any(n.startswith("skipped_") and n.endswith("_timeout") for n in strategies)


def _cut_note(strategies: list[str]) -> str:
    """What the writer is told when part of the search did not finish (#1920)."""
    if not _search_was_cut(strategies):
        return ""
    return (
        "\n\nPART OF THE SEARCH DID NOT FINISH: the DATA may lack what answers the "
        "question. Never write that the records or the DATA do not address, hold or "
        "state something. Add no sentence about the search: that is said for you."
    )


def _say_search_cut(result: dict[str, Any]) -> dict[str, Any]:
    """A gap after a cut search is not a gap in the records: say which it is."""
    trace = result.get("_trace") or {}
    if not _search_was_cut(trace.get("strategies_fired") or []):
        return result
    text = str(result.get("answer_md") or "")
    if not result.get("context_tokens"):
        text = ""  # nothing was read, so nothing can be said about the records
        result["unknowns"] = []
    elif (
        result.get("answered", True)
        and not text.startswith(NOT_FULLY_ANSWERED)
        and not result.get("unknowns")
    ):
        return result
    result["answer_md"] = (SEARCH_CUT + text.removeprefix(NOT_FULLY_ANSWERED)).strip()
    return result


def _dont_know(
    question: str,
    functions_consulted: list[dict[str, Any]],
    mode_used: str,
) -> dict[str, Any]:
    """The honest empty-context answer: nothing in scope is close enough.

    The similarity floor exists so "nearest of nothing" never becomes
    evidence; when the floor (and the function scope) leave no report, flow,
    entity or chunk, no model call is made and the answer says so.
    """
    return {
        "answer_md": (
            "I don't know — nothing in the company map is close enough to "
            "this question to answer from it. Ask your manager who can confirm it."
        ),
        "citations": [],
        "mode_used": mode_used,
        "entities": [],
        "communities": [],
        "unknowns": ["nothing in scope matched the question closely enough"],
        "answered": False,
        "functions_consulted": functions_consulted,
        "context_tokens": 0,
    }


def _local_answer(
    question: str,
    history: list[dict[str, str]],
    settings: Settings,
    usage: dict[str, int],
    function_ids: list[str] | None = None,
    functions_consulted: list[dict[str, Any]] | None = None,
    mode_used: str = "local",
    with_company_report: bool = False,
    prioritized_report_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Scoped mode: function-restricted retrieval under a hard token budget.

    D2: ``is_history_question`` is the history-reach seam — only a question
    explicitly about the past retrieves (labelled) superseded passages; every
    other question is current-only. C4: the context is assembled in priority
    order (function report → ordered flow → relations → quotes → passages)
    until ``BRAIN_ANSWER_CONTEXT_TOKENS`` is spent, and never past it.
    """
    include_history = is_history_question(question)
    map_off = getattr(settings, "brain_answer_map_mode", "full") == "off"
    passage_function_ids = None if map_off else function_ids
    with _timed("embed"):
        vector = embed_texts([question], settings, usage)[0]
    strategies: list[str] = []
    retrieval = _ChunkRetrieval()
    # #1920: the passage searches that need only the question start now and run
    # beside the entity and graph steps.
    with _SearchBeside(
        lambda graph: _search_beside(
            graph, vector, include_history, passage_function_ids, question, strategies, retrieval
        )
    ) as beside:
        entities: list[dict[str, Any]] = []
        if not map_off:
            with _timed("entities"):
                # #768: the whole stage, pool wait included, has a hard cap.
                entity_strategies: list[str] = []
                entity_future = _ARM_POOL.submit(
                    contextvars.copy_context().run,
                    lambda: _select_entities(
                        question, vector, include_history, function_ids, entity_strategies
                    ),
                )
                try:
                    entities = entity_future.result(timeout=ENTITY_STAGE_TIMEOUT_S)
                    strategies.extend(entity_strategies)
                except FuturesTimeout:
                    logger.warning(
                        "answer stage entities timed out after %.0fs; answering without them",
                        ENTITY_STAGE_TIMEOUT_S,
                    )
                    strategies.append("skipped_entities_timeout")
                    entities = []
        # #768: arms that need only the question start now and run in parallel
        # with graph, chunks and each other, instead of one after another.
        early = {
            "item_trace": _prefetch(lambda: item_trace_items(question)),
            "clickup_duration": _prefetch(lambda: _measured_items(question)),
        }
        if not map_off:
            early.update(
                flow=_prefetch(lambda: _flow_items(function_ids, include_history, question)),
                decisions=_prefetch(
                    lambda: _select_decisions(vector, function_ids, include_history, settings)
                ),
                function_reports=_prefetch(
                    lambda: _function_report_items(
                        prioritized_report_ids or function_ids,
                        include_history,
                        level=1,
                        prioritize=prioritized_report_ids is not None,
                    )
                ),
            )
            if with_company_report:
                early["company_report"] = _prefetch(
                    lambda: _function_report_items(None, include_history, level=2)
                )
        if is_journey_question(question):
            early["journey"] = _prefetch(journey_items)
        # C2/#768: a slow or failing graph store degrades the answer instead of failing it.
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        if not map_off:
            nodes, edges = _optional(
                "graph_context",
                lambda: _graph_context(entities, settings, vector, function_ids),
                ([], []),
                strategies,
                time.monotonic(),
            )
        # Strongest links first (``edges`` is ranked): the linked search works
        # through them in that order, so a slow database still returns the best.
        edge_sources = list(
            dict.fromkeys(
                ref["source_id"]
                for edge in edges
                for ref in edge["source_refs"]
                if ref["source_id"]
            )
        )
        beside.graph_found(edge_sources, nodes)
    arms_started = time.monotonic()
    chunks = _optional(
        "chunks",
        lambda: _select_chunks(
            vector,
            edge_sources,
            include_history,
            passage_function_ids,
            question,
            strategies,
            nodes=nodes,
            retrieval=retrieval,
        ),
        [],
        strategies,
        arms_started,
        beside.prefetched(arms_started),
    )
    ceiling = settings.brain_answer_context_tokens

    def _threads() -> list[Any]:
        with get_pool().connection() as conn:
            return _expand_parent_threads(
                chunks, conn, int(ceiling * EVIDENCE_RESERVE_SHARE), include_history
            )

    neighbours = _optional("parent_threads", _threads, [], strategies, arms_started)
    if neighbours:
        strategies.append("parent_thread_expansion")
        chunks = chunks + neighbours
    if map_off:
        quotes = _quotes_for(chunks, include_history, passages_only=True)
    else:
        quotes = _quotes_for(chunks, include_history)
    if not map_off:
        _mark_disputed(chunks, quotes)
    texts = [_passage_text(chunk) for chunk in chunks]
    graph_block = _render_graph(nodes, edges)

    def _disagree() -> list[str]:
        with get_pool().connection() as conn:
            return disagreement_lines(
                conn, [node["id"] for node in nodes], employee_id=_EMPLOYEE_ID.get()
            )

    disagreements = [] if map_off else _optional(
        "disagreements", _disagree, [], strategies, arms_started
    )
    if disagreements:
        graph_block += "\n\nSOURCES DISAGREE:\n" + "\n".join(
            f"- {line}" for line in disagreements
        )
    report_lines: list[str] = []
    report_rows: list[dict[str, Any]] = []
    report_evidence: list[Any] = []
    company_lines: list[str] = []
    company_evidence: list[Any] = []
    if not map_off:
        report_lines, report_rows, report_evidence = _optional(
            "function_reports",
            lambda: _function_report_items(
                prioritized_report_ids or function_ids,
                include_history,
                level=1,
                prioritize=prioritized_report_ids is not None,
            ),
            ([], [], []),
            strategies,
            arms_started,
            early["function_reports"],
        )
        if with_company_report:
            company_lines, company_rows, company_evidence = _optional(
                "company_report",
                lambda: _function_report_items(None, include_history, level=2),
                ([], [], []),
                strategies,
                arms_started,
                early["company_report"],
            )
            report_rows = report_rows + company_rows
    if is_journey_question(question):
        # #768 Task C: the end-to-end item journey leads the company tier.
        journey_lines, journey_evidence = _optional(
            "journey",
            journey_items,
            ([], []),
            strategies,
            arms_started,
            early["journey"],
        )
        company_lines = journey_lines + company_lines
        company_evidence = journey_evidence + company_evidence
    # #768: a question naming an item number gets that item's cited journey.
    item_lines, item_evidence = _optional(
        "item_trace",
        lambda: item_trace_items(question),
        ([], []),
        strategies,
        arms_started,
        early["item_trace"],
    )
    company_lines = item_lines + company_lines
    company_evidence = item_evidence + company_evidence
    duration_lines, duration_evidence = _optional(
        "clickup_duration",
        lambda: _measured_items(question),
        ([], []),
        strategies,
        arms_started,
        early["clickup_duration"],
    )
    flow_lines: list[str] = []
    decision_lines: list[str] = []
    decision_rows: list[dict[str, Any]] = []
    if not map_off:
        flow_lines = _optional(
            "flow",
            lambda: _flow_items(function_ids, include_history, question),
            [],
            strategies,
            arms_started,
            early["flow"],
        )
        decision_lines, decision_rows = _optional(
            "decisions",
            lambda: _select_decisions(vector, function_ids, include_history, settings),
            ([], []),
            strategies,
            arms_started,
            early["decisions"],
        )
    rollup_lines = _optional(
        "exception_rollup",
        lambda: _exception_rollup_lines(question, function_ids),
        [],
        strategies,
        arms_started,
    )
    decision_lines = rollup_lines + decision_lines
    # Priority (plan C4 step 4): function report → company report (hybrid
    # only) → ordered flow → relations → quotes → passages. Reserve 50% of the
    # context budget for direct quotes and passages when evidence exists.
    quote_items = [_serialize_quote(quote) for quote in quotes]
    passage_reserve = int(ceiling * EVIDENCE_RESERVE_SHARE * (1 - QUOTE_RESERVE_SHARE))
    passage_cap, rag_token_cap = _operational_passage_caps(
        chunks, passage_reserve, retrieval.is_operational_lookup
    )
    evidence_reserve_cap = (
        (
            {
                "clickup_duration",
                "function_reports",
                "company",
                "flow",
                "decisions",
                "graph",
            },
            int(ceiling * (1 - EVIDENCE_RESERVE_SHARE)),
        )
        if (quote_items or texts)
        else None
    )
    rendered, context_tokens, kept = _assemble_context(
        [
            ("clickup_duration", duration_lines, "\n".join),
            ("function_reports", report_lines, "\n".join),
            ("company", company_lines, "\n".join),
            ("flow", flow_lines, "\n".join),
            ("decisions", decision_lines, "\n".join),
            ("graph", graph_block.split("\n"), "\n".join),
            ("quotes", quote_items, lambda items: "[" + ",".join(items) + "]"),
            ("passages", texts, "\n\n".join),
        ],
        ceiling,
        group_cap=evidence_reserve_cap,
        item_cap=passage_cap,
        item_token_cap=rag_token_cap,
        tier_caps=(
            {"quotes": int(ceiling * EVIDENCE_RESERVE_SHARE * QUOTE_RESERVE_SHARE)}
            if texts
            else None
        ),
    )
    duration_kept, *kept = kept
    company_text = "\n".join(
        filter(None, (rendered["clickup_duration"], rendered["company"]))
    )
    passages_text = rendered["passages"]
    if passages_text and _tokens(passages_text) > COMPRESS_MIN_TOKENS:
        passages_text = _compress_passages(
            rendered["passages"].split("\n\n"), question, settings, usage
        )
    if (
        not nodes
        and not chunks
        and not report_lines
        and not flow_lines
        and not company_lines
        and not duration_kept
        and not decision_lines
    ):
        empty = _dont_know(question, functions_consulted or [], mode_used)
        empty["_trace"] = {"strategies_fired": strategies}
        return empty
    template = LOCAL_PROMPT_PATH.read_text(encoding="utf-8")
    prompt = (
        (lens_block(_LENS.get()) + template)
        .replace("{{framing}}", framing_block(question) + _cut_note(strategies))
        .replace("{{history}}", _render_history(history))
        .replace("{{question}}", question)
        .replace("{{function_reports}}", rendered["function_reports"] or "(none)")
        .replace("{{company}}", company_text or "(none)")
        .replace("{{flow}}", rendered["flow"] or "(none)")
        .replace("{{decisions}}", rendered["decisions"] or "(none)")
        .replace("{{graph}}", rendered["graph"] or "(none)")
        .replace("{{passages}}", passages_text or "(none)")
        .replace("{{quotes}}", rendered["quotes"] or "[]")
    )
    raw = _ask(prompt, settings, usage)
    answer_md = str(raw.get("answer_md") or "")
    raw_citations = [
        item for item in (raw.get("citations") or []) if isinstance(item, dict)
    ]
    unknowns = [str(item) for item in (raw.get("unknowns") or []) if str(item).strip()]
    report_kept = set(kept[0])
    company_kept = set(kept[1])
    evidence = (
        [
            duration_evidence[index]
            for index in duration_kept
            if duration_evidence[index] is not None
        ]
        + [
            item
            for index, item in enumerate(report_evidence)
            if index in report_kept and item is not None
        ]
        + [
            item
            for index, item in enumerate(company_evidence)
            if index in company_kept and item is not None
        ]
    )
    decisions_kept = {index - len(rollup_lines) for index in kept[3]}
    decision_chunks = _decision_chunks(
        [row for i, row in enumerate(decision_rows) if i in decisions_kept]
    )
    kept_chunk_ids = {chunks[index]["id"] for index in kept[6]} | {
        quotes[index]["chunk_id"] for index in kept[5]
    }
    # #768 5.4: only chunks that survived the budget trim may be cited, and
    # each quote must appear in the evidence text the model actually saw.
    surviving_chunks = [chunk for chunk in chunks if chunk["id"] in kept_chunk_ids]
    prompt_evidence = "\n".join(
        [passages_text or "", rendered["decisions"] or ""]
        + [str(quotes[index]["quote"]) for index in kept[5]]
    )
    final_md, citations = _finalize_local(
        answer_md,
        raw_citations,
        surviving_chunks + decision_chunks,
        evidence,
        prompt_text=prompt_evidence,
    )
    candidates = [_trace_item(chunk) for chunk in chunks]
    return {
        "_trace": {
            "strategies_fired": strategies,
            "source_ids": _trace_source_ids(
                [*chunks, *decision_rows],
                [*duration_evidence, *report_evidence, *company_evidence],
            ),
            "candidates_retrieved": candidates,
            "items_kept_in_budget": [
                item for item in candidates if item["id"] in kept_chunk_ids
            ],
            "items_dropped_by_budget": [
                item for item in candidates if item["id"] not in kept_chunk_ids
            ],
        },
        "_prompt_evidence": prompt_evidence,
        "answer_md": final_md,
        "_abstained": bool(raw.get("abstained")),
        "_abstention": str(raw.get("abstention") or "").strip(),
        "citations": citations,
        "mode_used": mode_used,
        "entities": entities,
        "communities": [
            {"id": row["id"], "level": row["level"], "title": row["title"]}
            for row in report_rows
        ],
        "unknowns": unknowns,
        "functions_consulted": functions_consulted or [],
        "context_tokens": context_tokens,
    }


# -------------------------------------------------------------------- global


def _report_summary(report_md: str) -> str:
    """The prose under the report title, before its Findings section."""
    text = (report_md or "").strip()
    if text.startswith("# "):
        text = text.split("\n", 1)[1] if "\n" in text else ""
    return text.split("\n## Findings", 1)[0].strip()


def _parse_uuid(value: Any) -> str | None:
    """Return canonical UUID string when ``value`` parses as a UUID, else None."""
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        return None


def _valid_report_entity_ids(reports: list[dict[str, Any]]) -> list[str]:
    """Return deduplicated valid UUID strings referenced by report findings."""
    seen: dict[str, None] = {}
    for report in reports:
        for finding in report.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            raw_ids = finding.get("entity_ids")
            if not isinstance(raw_ids, (list, tuple, set)):
                continue
            for item in raw_ids:
                parsed = _parse_uuid(item)
                if parsed is not None:
                    seen.setdefault(parsed, None)
    return list(seen)


def _apply_report_corrections(
    reports: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """G1: corrections win in report assembly (plan Phase G).

    A finding that touches a rejected entity never reaches the answer; a
    finding on a confirmed entity ranks first inside its report.
    """
    entity_ids = _valid_report_entity_ids(reports)
    if not entity_ids:
        return reports
    with get_pool().connection() as conn:
        corrections = load_corrections(conn)
        key_sets = entity_key_sets(conn, sorted(entity_ids))
    for report in reports:
        confirmed: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        for finding in report["findings"]:
            rejected = False
            is_confirmed = False
            for item in finding.get("entity_ids") or []:
                parsed = _parse_uuid(item)
                if parsed is None:
                    continue
                keys = key_sets.get(parsed, set())
                verdict = corrections.verdict_for(keys) if keys else None
                if verdict is not None and verdict.action == "reject":
                    rejected = True
                if verdict is not None and verdict.action == "confirm":
                    is_confirmed = True
            if rejected:
                continue
            if is_confirmed:
                confirmed.append(finding)
            else:
                kept.append(finding)
        report["findings"] = confirmed + kept
    return reports


def _drop_superseded_findings(
    reports: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """D2: a finding whose only sources are superseded is history, not report.

    Kept when the question is about the past (the caller skips this filter).
    """
    with get_pool().connection() as conn:
        superseded = superseded_source_ids(conn)
    if not superseded:
        return reports
    for report in reports:
        kept: list[dict[str, Any]] = []
        for finding in report["findings"]:
            ids = {str(item) for item in (finding.get("source_ids") or [])}
            if ids and ids <= superseded:
                continue
            kept.append(finding)
        report["findings"] = kept
    return reports


def _drop_hidden_findings(
    reports: list[dict[str, Any]], employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Step 2: drop findings whose only sources are retracted or hidden from ``employee_id``."""
    all_ids = sorted(
        {
            str(item)
            for report in reports
            for finding in report.get("findings") or []
            for item in (finding.get("source_ids") or [])
            if _parse_uuid(item)
        }
    )
    if not all_ids:
        return reports
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    with get_pool().connection() as conn:
        visible = {
            r[0]
            for r in conn.execute(
                f"SELECT s.id::text FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND {vis_sql}",
                [all_ids, *vis_params],
            ).fetchall()
        }
    for report in reports:
        kept: list[dict[str, Any]] = []
        for finding in report["findings"]:
            ids = [
                parsed
                for item in (finding.get("source_ids") or [])
                if (parsed := _parse_uuid(item))
            ]
            if not ids:
                kept.append(finding)
                continue
            live_ids = [sid for sid in ids if sid in visible]
            if not live_ids:
                continue
            kept.append(
                finding
                if len(live_ids) == len(ids)
                else {**finding, "source_ids": live_ids}
            )
        report["findings"] = kept
    return reports


def _load_reports(
    include_history: bool = False,
    level: int | None = None,
    function_ids: list[str] | None = None,
    employee_id: str | None = None,
) -> list[dict[str, Any]]:
    """The current map's community reports (C3: level 1 per function, 2 company).

    The newest report for each eligible function and for the company keeps
    reports available during unfinished builds. Older copies never reach an
    answer; a legacy function-less level-1 report counts only at the newest
    report version. ``level`` and ``function_ids`` narrow the load (scoped
    mode reads just the routed functions' reports). D2: findings whose only
    sources are superseded are dropped unless the question is about the past.
    """
    where = "c.level IN (1, 2)"
    params: list[Any] = []
    if level is not None:
        where = "c.level = %s"
        params.append(level)
    if function_ids is not None:
        where += " AND c.function_id = ANY(%s::uuid[])"
        params.append(function_ids)
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT c.id::text, c.level, c.title, c.report_md, c.findings, "
            "c.function_id::text FROM cmap.community c "
            f"WHERE {where} "
            # Match the active buckets and map-visible entities in the builder.
            "AND (c.level <> 1 OR c.function_id IS NULL OR EXISTS ("
            " SELECT 1 FROM cmap.function f "
            " JOIN cmap.entity_function ef ON ef.function_id = f.id "
            " JOIN cmap.mention m ON m.entity_id = ef.entity_id "
            " JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            " JOIN cmap.source s ON s.id = ch.source_id "
            " WHERE f.id = c.function_id AND f.active AND s.map_eligible "
            " AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
            " AND ch.source_id NOT IN (SELECT supersedes_source_id "
            " FROM cmap.source_version WHERE decided_at IS NOT NULL))) "
            "AND c.graph_version = CASE "
            "WHEN c.level = 1 AND c.function_id IS NULL THEN "
            "(SELECT MAX(n.graph_version) FROM cmap.community n "
            " WHERE n.level IN (1, 2)) "
            "ELSE (SELECT MAX(n.graph_version) FROM cmap.community n "
            " WHERE n.level = c.level "
            " AND n.function_id IS NOT DISTINCT FROM c.function_id) END "
            "ORDER BY c.level, c.title",
            params,
        ).fetchall()
    reports: list[dict[str, Any]] = []
    for report_id, level, title, report_md, findings, function_id in rows:
        if not isinstance(findings, list):
            findings = []
        reports.append(
            {
                "id": report_id,
                "level": int(level),
                "title": str(title or ""),
                "summary": _report_summary(str(report_md or "")),
                "findings": [item for item in findings if isinstance(item, dict)],
                "function_id": str(function_id) if function_id else None,
            }
        )
    emp = employee_id if employee_id is not None else _EMPLOYEE_ID.get()
    reports = _drop_hidden_findings(reports, emp)
    if not include_history:
        reports = _drop_superseded_findings(reports)
    return _apply_report_corrections(reports)


def _reports_context(reports: list[dict[str, Any]]) -> str:
    """Render the reports with their findings' source ids for citing."""
    lines = ["REPORTS:"]
    for report in reports:
        lines.append(f"## {report['title']}")
        lines.append(report["summary"])
        for finding in report["findings"]:
            source_ids = [
                str(source_id) for source_id in (finding.get("source_ids") or [])
            ]
            lines.append(
                f"- [{finding.get('kind', '')}] {finding.get('text', '')} "
                f"(sources: {', '.join(source_ids)})"
            )
    return "\n".join(lines)


MAP_WORKERS = 4


def _map_batch(
    template: str,
    question: str,
    batch: list[dict[str, Any]],
    batch_idx: int,
    settings: Settings,
    reserve_call: Callable[[bool], None],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One map call for one batch, with its own private usage counter."""
    usage: dict[str, int] = {}
    prompt = template.replace("{{question}}", question).replace(
        "{{reports}}", _reports_context(batch)
    )
    token = _RESERVE_MAP_CALL.set(reserve_call)
    try:
        raw = _ask(prompt, settings, usage)
    finally:
        _RESERVE_MAP_CALL.reset(token)
    sources_by_finding: dict[str, set[str]] = {}
    for report in batch:
        for finding in report.get("findings") or []:
            text = str(finding.get("text") or "").strip()
            if text:
                sources_by_finding.setdefault(text, set()).update(
                    str(source_id) for source_id in finding.get("source_ids") or []
                )
    points: list[dict[str, Any]] = []
    for point_idx, item in enumerate(raw.get("points") or []):
        if not isinstance(item, dict):
            continue
        try:
            relevance = float(item.get("relevance") or 0)
        except (TypeError, ValueError):
            relevance = 0.0
        text = str(item.get("text") or "").strip()
        shown = sources_by_finding.get(text, set())
        source_ids = [
            str(source_id)
            for source_id in (item.get("source_ids") or [])
            if str(source_id) in shown
        ]
        if not source_ids:
            continue
        points.append(
            {
                "text": text,
                "source_ids": source_ids,
                "relevance": relevance,
                "_order": (batch_idx, point_idx),
            }
        )
    return points, usage


def _usage_add(total: dict[str, int], part: dict[str, int]) -> None:
    """Add one worker's private usage counters into the shared total."""
    for key, value in part.items():
        total[key] = total.get(key, 0) + value


def _map_points(
    question: str,
    reports: list[dict[str, Any]],
    settings: Settings,
    usage: dict[str, int],
    consulted: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Map step: batches of 10 reports, up to 4 batches at once.

    Each batch has a reserved first call and draws retries from the remaining
    job budget. Private usage counters are merged after the workers finish.
    Ties keep a fixed order (relevance desc, batch asc, point asc).
    """
    if _time_left() <= FINAL_CALL_RESERVE_S:
        _note_budget_stop("answer_budget_map")
        return []
    template = MAP_PROMPT_PATH.read_text(encoding="utf-8")
    batches = [
        reports[start : start + MAP_BATCH]
        for start in range(0, len(reports), MAP_BATCH)
    ]
    if not batches:
        return []
    cap = settings.brain_max_frontier_calls_per_job
    if cap is None:
        cap = DEFAULT_MAX_FRONTIER_CALLS
    remaining = cap - usage.get("frontier_calls", 0) - len(batches)
    cap_message = (
        f"BRAIN_MAX_FRONTIER_CALLS_PER_JOB cap of {cap} reached while answering"
    )
    if remaining < 0:
        raise AnswerCapReached(cap_message)
    lock = Lock()
    closed = False

    def reserve_call(retry: bool) -> None:
        # Charge before dispatch, even if this batch never returns a result.
        nonlocal remaining
        with lock:
            if closed or _time_left() <= 0:
                raise _DeadlineReached("map deadline reached")
            if retry:
                if remaining <= 0:
                    raise AnswerCapReached(cap_message)
                remaining -= 1
            usage["frontier_calls"] = usage.get("frontier_calls", 0) + 1

    results: list[tuple[list[dict[str, Any]], dict[str, int]] | None] = [None] * len(
        batches
    )
    pool = ThreadPoolExecutor(max_workers=min(MAP_WORKERS, len(batches)))
    try:
        futures = {
            pool.submit(
                contextvars.copy_context().run,
                _map_batch,
                template,
                question,
                batch,
                batch_idx,
                settings,
                reserve_call,
            ): batch_idx
            for batch_idx, batch in enumerate(batches)
        }
        wait_s = _time_left() - FINAL_CALL_RESERVE_S
        try:
            for future in as_completed(
                futures, timeout=None if wait_s == float("inf") else max(wait_s, 0.0)
            ):
                try:
                    results[futures[future]] = future.result()
                except _DeadlineReached:
                    _note_budget_stop("answer_budget_map")
        except FuturesTimeout:
            logger.warning(
                "answer budget reached in the map step; using finished batches"
            )
            _note_budget_stop("answer_budget_map")
    finally:
        with lock:
            closed = True
        pool.shutdown(wait=False, cancel_futures=True)
    points: list[dict[str, Any]] = []
    for batch, result in zip(batches, results, strict=True):
        if result is None:
            continue
        if consulted is not None:
            consulted.extend(batch)
        batch_points, batch_usage = result
        batch_usage.pop("frontier_calls", None)  # already charged at dispatch
        _usage_add(usage, batch_usage)
        points.extend(batch_points)
    points.sort(key=lambda point: (-point["relevance"], point["_order"]))
    for point in points:
        del point["_order"]
    return points


def _consulted_functions(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The functions behind the consulted reports (C3: title = function name)."""
    wanted = [report["function_id"] for report in reports if report.get("function_id")]
    names: dict[str, tuple[str, str]] = {}
    if wanted:
        with get_pool().connection() as conn:
            rows = conn.execute(
                "SELECT id::text, key, name FROM cmap.function WHERE id = ANY(%s::uuid[])",
                (wanted,),
            ).fetchall()
        for function_id, key, name in rows:
            names[str(function_id)] = (str(key), str(name))
    out: list[dict[str, Any]] = []
    for report in reports:
        function_id = report.get("function_id")
        if function_id and function_id in names:
            key, name = names[function_id]
            out.append({"id": function_id, "key": key, "name": name})
        else:
            out.append({"id": function_id, "key": None, "name": report["title"]})
    return out


def _global_passages(
    question: str,
    include_history: bool,
    settings: Settings,
    usage: dict[str, int],
    retrieval: _ChunkRetrieval,
) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[str]]:
    """Retrieve map-wide verbatim chunks and quotes to ground global answers."""
    vector = embed_texts([question], settings, usage)[0]
    strategies: list[str] = []
    chunks = _select_chunks(
        vector,
        [],
        include_history,
        None,
        question,
        strategies,
        retrieval=retrieval,
    )
    ceiling = settings.brain_answer_context_tokens
    with get_pool().connection() as conn:
        neighbours = _expand_parent_threads(
            chunks, conn, int(ceiling * EVIDENCE_RESERVE_SHARE), include_history
        )
    if neighbours:
        strategies.append("parent_thread_expansion")
        chunks = chunks + neighbours
    if getattr(settings, "brain_answer_map_mode", "full") == "off":
        quotes = _quotes_for(chunks, include_history, passages_only=True)
    else:
        quotes = _quotes_for(chunks, include_history)
    return chunks, quotes, strategies


def _global_answer(
    question: str,
    history: list[dict[str, str]],
    settings: Settings,
    usage: dict[str, int],
) -> dict[str, Any]:
    """Company-wide mode: the company report plus function reports by relevance.

    C4 step 3: the function reports are always selected by relevance (the map
    step keeps the points the question needs) — never only above a one-call
    token budget. The company report is included unconditionally (budget
    permitting). D2: superseded findings reach an answer only for questions
    explicitly about the past. Grounded map-wide passages supplement findings
    so cross-company detail questions still cite verbatim source text.
    """
    include_history = is_history_question(question)
    map_off = getattr(settings, "brain_answer_map_mode", "full") == "off"
    reports = [] if map_off else _load_reports(include_history)
    company_reports = [report for report in reports if report["level"] == 2]
    function_reports = [report for report in reports if report["level"] == 1]
    consulted: list[dict[str, Any]] = []
    points = (
        _map_points(question, function_reports, settings, usage, consulted)
        if function_reports
        else []
    )
    company_lines, company_evidence = _report_items(company_reports)
    if is_journey_question(question):
        # #768 Task C: the end-to-end item journey leads the company tier.
        journey_lines, journey_evidence = journey_items()
        company_lines = journey_lines + company_lines
        company_evidence = journey_evidence + company_evidence
    # #768: a question naming an item number gets that item's cited journey.
    item_lines, item_evidence = item_trace_items(question)
    company_lines = item_lines + company_lines
    company_evidence = item_evidence + company_evidence
    duration_lines, duration_evidence = _measured_items(question)
    company_lines = duration_lines + company_lines
    company_evidence = duration_evidence + company_evidence
    try:
        rollup_lines = _exception_rollup_lines(question)
        company_lines = rollup_lines + company_lines
        company_evidence = [None] * len(rollup_lines) + company_evidence
    except Exception:  # noqa: BLE001 — optional evidence never fails an answer
        logger.warning("answer arm exception_rollup failed; answering without it")
    point_items = [
        f"- [{point.get('relevance', '')}] {point.get('text', '')} "
        f"(sources: {', '.join(point['source_ids'])})"
        for point in points
    ]
    point_evidence: list[Any] = [
        {"text": str(point.get("text") or ""), "source_ids": list(point["source_ids"])}
        for point in points
    ]
    conflicts = []
    if not map_off:
        report_entity_ids = _valid_report_entity_ids(reports)
        with get_pool().connection() as conn:
            conflicts = disagreement_evidence(
                conn, report_entity_ids, employee_id=_EMPLOYEE_ID.get()
            )
    conflict_lines = [
        f"- {item['text']} (sources: {', '.join(item['source_ids'])})"
        for item in conflicts
    ]
    retrieval = _ChunkRetrieval()
    chunks, quotes, chunk_strategies = _global_passages(
        question, include_history, settings, usage, retrieval
    )
    if not map_off:
        _mark_disputed(chunks, quotes)
    quote_items = [_serialize_quote(quote) for quote in quotes]
    texts = [_passage_text(chunk) for chunk in chunks]
    ceiling = settings.brain_answer_context_tokens
    report_cap = int(ceiling * 0.60)
    quote_cap = int(ceiling * 0.15)
    passage_cap, rag_token_cap = _operational_passage_caps(
        chunks, ceiling - report_cap - quote_cap, retrieval.is_operational_lookup
    )
    has_chunks = bool(quote_items or texts)
    rendered, context_tokens, kept = _assemble_context(
        [
            (
                "company",
                company_lines,
                lambda items: ("REPORTS:\n" + "\n".join(items)) if items else "",
            ),
            (
                "points",
                point_items,
                lambda items: ("MAPPED POINTS:\n" + "\n".join(items)) if items else "",
            ),
            (
                "disagreements",
                conflict_lines,
                lambda items: (
                    ("SOURCES DISAGREE:\n" + "\n".join(items)) if items else ""
                ),
            ),
            ("quotes", quote_items, lambda items: "[" + ",".join(items) + "]"),
            ("passages", texts, "\n\n".join),
        ],
        ceiling,
        group_cap=(
            ({"company", "points", "disagreements"}, report_cap) if has_chunks else None
        ),
        item_cap=passage_cap,
        item_token_cap=rag_token_cap,
        tier_caps={"quotes": quote_cap} if texts else None,
    )
    company_kept = set(kept[0])
    points_kept = set(kept[1])
    evidence = [
        item
        for index, item in enumerate(company_evidence)
        if index in company_kept and item is not None
    ] + [
        item
        for index, item in enumerate(point_evidence)
        if index in points_kept and item is not None
    ]
    evidence.extend(conflicts[index] for index in kept[2])
    passages_text = rendered["passages"]
    if passages_text and _tokens(passages_text) > COMPRESS_MIN_TOKENS:
        passages_text = _compress_passages(
            rendered["passages"].split("\n\n"), question, settings, usage
        )
    kept_chunk_ids = {chunks[index]["id"] for index in kept[4]} | {
        quotes[index]["chunk_id"] for index in kept[3]
    }
    surviving_chunks = [chunk for chunk in chunks if chunk["id"] in kept_chunk_ids]
    prompt_evidence = "\n".join(
        [passages_text or ""] + [str(quotes[index]["quote"]) for index in kept[3]]
    )
    context = "\n\n".join(
        text
        for key in ("company", "points", "disagreements")
        if (text := rendered[key])
    )
    template = GLOBAL_PROMPT_PATH.read_text(encoding="utf-8")
    prompt = (
        (lens_block(_LENS.get()) + template)
        .replace("{{framing}}", framing_block(question))
        .replace("{{history}}", _render_history(history))
        .replace("{{question}}", question)
        .replace("{{reports}}", context)
        .replace("{{passages}}", passages_text or "(none)")
        .replace("{{quotes}}", rendered["quotes"] or "[]")
    )
    stage_token = _ANSWER_STAGE.set("answer_global")
    try:
        raw = _ask(prompt, settings, usage)
    finally:
        _ANSWER_STAGE.reset(stage_token)
    answer_md = str(raw.get("answer_md") or "")
    raw_citations = [
        item for item in (raw.get("citations") or []) if isinstance(item, dict)
    ]
    unknowns = [str(item) for item in (raw.get("unknowns") or []) if str(item).strip()]
    final_md, citations = _finalize_global(
        answer_md,
        raw_citations,
        evidence,
        chunks=surviving_chunks,
        prompt_text=prompt_evidence,
    )
    report_items = [
        {
            "id": str(report["id"]),
            "kind": "report",
            "title": str(report["title"]),
            "source_ids": _trace_source_ids([], report["findings"]),
        }
        for report in company_reports
    ]
    kept_reports = [
        item for index, item in enumerate(report_items) if index in company_kept
    ]
    point_trace = [
        {
            "id": f"point:{index}",
            "kind": "point",
            "title": f"Mapped point {index + 1}",
            "source_ids": _trace_source_ids([], [point]),
        }
        for index, point in enumerate(points)
    ]
    chunk_trace = [_trace_item(chunk) for chunk in chunks]
    return {
        "_trace": {
            "strategies_fired": ["global_map_reduce"] + chunk_strategies,
            "source_ids": _trace_source_ids(
                chunks,
                [
                    finding
                    for report in function_reports
                    for finding in report["findings"]
                ]
                + company_evidence
                + points
                + conflicts,
            ),
            "candidates_retrieved": report_items + point_trace + chunk_trace,
            "items_kept_in_budget": kept_reports
            + [item for index, item in enumerate(point_trace) if index in points_kept]
            + [item for item in chunk_trace if item["id"] in kept_chunk_ids],
            "items_dropped_by_budget": [
                item
                for index, item in enumerate(report_items)
                if index not in company_kept
            ]
            + [
                item
                for index, item in enumerate(point_trace)
                if index not in points_kept
            ]
            + [item for item in chunk_trace if item["id"] not in kept_chunk_ids],
        },
        "_prompt_evidence": prompt_evidence,
        "answer_md": final_md,
        "_abstained": bool(raw.get("abstained")),
        "_abstention": str(raw.get("abstention") or "").strip(),
        "citations": citations,
        "mode_used": "global",
        "entities": [],
        "communities": [
            {"id": report["id"], "level": report["level"], "title": report["title"]}
            for report in reports
        ],
        "unknowns": unknowns,
        "functions_consulted": _consulted_functions(consulted),
        "context_tokens": context_tokens,
    }


TRACE_SURFACES = frozenset({"web", "teams", "mcp", "eval"})
_TRACE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="answer-trace")
_trace_futures: list[Any] = []


def _trace_source_ids(rows: list[dict[str, Any]], evidence: list[Any]) -> list[str]:
    """Canonical source IDs across retrieved rows and findings, including dropped items."""
    ids = [row.get("source_id") for row in rows]
    for row in rows:
        # Named under a passage (#1920): withdrawing one must reach the record.
        ids.extend(other["source_id"] for other in row.get("also_in") or [])
    for item in evidence:
        if item:
            ids.extend(item.get("source_ids") or [])
    return sorted({parsed for value in ids if (parsed := _parse_uuid(value))})


def _trace_item(chunk: dict[str, Any]) -> dict[str, Any]:
    """Ids, title and retrieval labels of one chunk — never its text."""
    item: dict[str, Any] = {
        "id": chunk["id"],
        "kind": "chunk",
        "source_id": chunk["source_id"],
        "title": chunk["title"],
        "arms": list(chunk.get("arms") or []),
    }
    if chunk.get("also_in"):
        item["also_in"] = [other["source_id"] for other in chunk["also_in"]]
    if chunk.get("rag_only"):
        item["rag_only"] = True
    if chunk.get("neighbor_of"):
        item["neighbor_of"] = chunk["neighbor_of"]
    return item


def _write_trace(row: dict[str, Any]) -> None:
    """Insert one ``cmap.answer_trace`` row; failures are logged, never raised."""
    try:
        # Not the jobs' connections: a stopping process gives them no new work.
        with page_connections(), get_pool().connection() as conn:
            ids = row["source_ids"]
            # Withdrawn ones are locked too: an erasure may be under way (#2437).
            live = {
                str(source_id)
                for source_id, in_use in conn.execute(
                    "SELECT id, retracted_at IS NULL FROM cmap.source "
                    "WHERE id = ANY(%s::uuid[]) ORDER BY id FOR SHARE",
                    (ids,),
                ).fetchall()
                if in_use
            }
            gone = [source_id for source_id in ids if source_id not in live]
            if gone and permanently_gone(conn, gone):
                return
            conn.execute(
                "INSERT INTO cmap.answer_trace (id, surface, employee_id, question_hash, "
                "mode_used, lens, functions_consulted, strategies_fired, "
                "candidates_retrieved, items_kept_in_budget, items_dropped_by_budget, "
                "context_tokens, supported_share, latency_ms, source_ids, "
                "constitution_version) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s::jsonb, %s::jsonb, "
                "%s, %s, %s, %s::uuid[], %s)",
                (
                    row["id"],
                    row["surface"],
                    row["employee_id"],
                    row["question_hash"],
                    row["mode_used"],
                    row["lens"],
                    json.dumps(row["functions_consulted"], ensure_ascii=False),
                    row["strategies_fired"],
                    json.dumps(row["candidates_retrieved"], ensure_ascii=False),
                    json.dumps(row["items_kept_in_budget"], ensure_ascii=False),
                    json.dumps(row["items_dropped_by_budget"], ensure_ascii=False),
                    row["context_tokens"],
                    row["supported_share"],
                    row["latency_ms"],
                    ids,
                    row["constitution_version"],
                ),
            )
            if gone:
                # A source went while the answer was written: keep no title (#2428).
                conn.execute(CLEAR_TRACE_SQL, {"ids": gone})
            conn.commit()
    except Exception as exc:  # noqa: BLE001 — tracing never fails an answer
        logger.warning("answer trace write failed: %s", type(exc).__name__)


def flush_traces(timeout: float = 10.0) -> None:
    """Wait for pending trace writes (tests and shutdown)."""
    while _trace_futures:
        _trace_futures.pop().result(timeout=timeout)


def _record_trace(
    result: dict[str, Any],
    question: str,
    surface: str,
    employee_id: str | None,
    started: float,
) -> dict[str, Any]:
    """Pop the private ``_trace``, queue the row, add ``trace_id`` / ``strategies_fired``.

    The question is stored only as a sha256; no question or answer text is
    written to the trace or to the log.
    """
    trace = result.pop("_trace", None) or {}
    strategies = list(dict.fromkeys(trace.get("strategies_fired") or []))
    trace_id = str(uuid.uuid4())
    row = {
        "id": trace_id,
        "surface": surface if surface in TRACE_SURFACES else "web",
        "employee_id": _parse_uuid(employee_id),
        "source_ids": trace.get("source_ids") or [],
        "question_hash": hashlib.sha256(question.encode("utf-8")).hexdigest(),
        "mode_used": str(result.get("mode_used") or ""),
        "lens": result.get("lens"),
        "functions_consulted": [
            {
                key: item.get(key)
                for key in ("id", "key", "name", "weight", "prior")
                if key in item
            }
            for item in result.get("functions_consulted") or []
            if isinstance(item, dict)
        ],
        "strategies_fired": strategies,
        "candidates_retrieved": trace.get("candidates_retrieved") or [],
        "items_kept_in_budget": trace.get("items_kept_in_budget") or [],
        "items_dropped_by_budget": trace.get("items_dropped_by_budget") or [],
        "context_tokens": int(result.get("context_tokens") or 0),
        "supported_share": result.get("supported_share"),
        "latency_ms": int((time.monotonic() - started) * 1000),
        "constitution_version": (framing_used.get() or [None])[-1],
    }
    try:
        _trace_futures.append(_TRACE_POOL.submit(_write_trace, row))
        del _trace_futures[:-50]
    except Exception as exc:  # noqa: BLE001
        logger.warning("answer trace queue failed: %s", type(exc).__name__)
    result["trace_id"] = trace_id
    result["strategies_fired"] = strategies
    if row["surface"] == "eval":
        # #768 Step 5.3: the eval harness scores retrieval and budget survival
        # from the same ids/titles the trace row stores (never chunk text).
        result["retrieval_trace"] = {
            "candidates_retrieved": row["candidates_retrieved"],
            "items_kept_in_budget": row["items_kept_in_budget"],
        }
    return result


def answer_question(
    question: str,
    mode: str = "auto",
    history: list[dict[str, str]] | None = None,
    settings: Settings | None = None,
    usage: dict[str, int] | None = None,
    lens: str | None = None,
    *,
    surface: str = "web",
    employee_id: str | None = None,
) -> dict[str, Any]:
    """Answer one question and record its retrieval trace (#768 Step 5.2).

    Adds ``trace_id`` and ``strategies_fired`` to the response; one
    ``cmap.answer_trace`` row is written best-effort in the background.
    """
    started = time.monotonic()
    framing_used.set([])
    deadline_token = _DEADLINE.set(started + ANSWER_BUDGET_S)
    stops: list[str] = []
    stops_token = _BUDGET_STOPS.set(stops)
    failures: list[str] = []
    failures_token = _ASK_FAILURES.set(failures)
    fallback_token = _ALLOW_MODEL_FALLBACK.set(surface != "eval")
    # An eval run or background check must not stall the jobs it shares with.
    in_front = answering() if surface in ("web", "mcp") else nullcontext()
    try:
        with in_front:
            result = _answer_question_inner(
                question,
                mode,
                history,
                settings,
                usage,
                lens,
                employee_id=employee_id,
            )
    except AnswerError as exc:
        # A failed answer leaves a queryable trace: failure classes only, no text.
        if isinstance(exc, AnswerCapReached):
            failures.append(_failure_class(exc))
        if failures:
            _record_trace(
                {"mode_used": "failed", "_trace": {"strategies_fired": failures}},
                question.strip(),
                surface,
                employee_id,
                started,
            )
        raise
    finally:
        _DEADLINE.reset(deadline_token)
        _BUDGET_STOPS.reset(stops_token)
        _ASK_FAILURES.reset(failures_token)
        _ALLOW_MODEL_FALLBACK.reset(fallback_token)
    if stops:
        trace = result.setdefault("_trace", {})
        trace["strategies_fired"] = list(trace.get("strategies_fired") or []) + stops
    return _record_trace(result, question.strip(), surface, employee_id, started)


def _answer_question_inner(
    question: str,
    mode: str = "auto",
    history: list[dict[str, str]] | None = None,
    settings: Settings | None = None,
    usage: dict[str, int] | None = None,
    lens: str | None = None,
    *,
    employee_id: str | None = None,
) -> dict[str, Any]:
    """Answer one question; return the step-9 response shape (C4 adds two fields).

    ``mode`` is ``auto``, ``local`` or ``global``. The caller owns any
    session state: only ``history``'s last turns are used, never stored.
    ``auto`` routes first to 0–3 functions (history included, so follow-ups
    inherit scope): none ⇒ company-wide, a confident top function ⇒ scoped,
    low confidence ⇒ the top function's scope plus the company report in one
    prompt. ``local`` forces scoped mode (routing still scopes it; no routed
    function reads the whole map), ``global`` forces company-wide.
    H1 adds ``supported_share`` — the share of sentences the cited quotes
    support, after every other sentence was rewritten or marked. C4 adds
    ``functions_consulted`` and ``context_tokens``.
    """
    cfg = settings if settings is not None else get_settings()
    counters = usage if usage is not None else {}
    turns = list(history or [])
    text = question.strip()
    if not text:
        raise AnswerError("question is required")
    if mode not in {"auto", "local", "global"}:
        raise AnswerError("mode must be auto, local or global")
    if lens is not None and lens not in lens_keys():
        raise AnswerError("unknown lens")
    token = _LENS.set(lens)
    emp_token = _EMPLOYEE_ID.set(employee_id)
    calc.reset()
    try:
        result = _answer_core(
            text, mode, turns, cfg, counters, lens, employee_id=employee_id
        )
        result = _say_search_cut(_state_offered_numbers(text, turns, result, cfg, counters))
        # Last, so the checks above compared the words the model wrote (shared-db#8064).
        if "answer_md" in result:
            result["answer_md"] = say_in_pop_words(result["answer_md"])
        if "unknowns" in result:
            result["unknowns"] = [say_in_pop_words(item) for item in result["unknowns"]]
    finally:
        _EMPLOYEE_ID.reset(emp_token)
        _LENS.reset(token)
    if lens is not None:
        result["lens"] = lens
        result.setdefault("lens_trace", default_lens_trace(lens))
    return result


def _answer_core(
    text: str,
    mode: str,
    turns: list[dict[str, str]],
    cfg: Settings,
    counters: dict[str, int],
    lens: str | None,
    *,
    employee_id: str | None = None,
) -> dict[str, Any]:
    """The answer paths; ``lens=None`` is exactly the pre-lens behaviour."""
    if mode == "global":
        return _verify_support(
            _global_answer(text, turns, cfg, counters), cfg, counters
        )
    with _timed("scenario"):
        subject = scenario_subject(text) if getattr(cfg, "brain_answer_map_mode", "full") == "full" else None
    if subject is not None:
        # The impact traversal is deterministic and does not use an advisor prompt.
        answer_md, citations, unknown = trace_impact(
            subject, cfg, employee_id=employee_id
        )
        result = _dont_know(text, [], "local")
        result.update(
            answer_md=unknown or answer_md,
            citations=citations,
            unknowns=[unknown] if unknown else [],
            answered=not unknown,
        )
        return _verify_support(result, cfg, counters)
    with _timed("route"):
        routed = _route_functions(text, turns, cfg, counters)
    if routed is None:
        if mode == "auto":
            return _verify_support(
                _global_answer(text, turns, cfg, counters), cfg, counters
            )
        routed = []
    low_confidence = not routed or routed[0]["weight"] < ROUTE_MIN_WEIGHT
    lens_trace: dict[str, Any] | None = None
    if lens is not None:
        with get_pool().connection() as conn:
            vocabulary = load_functions(conn)
        routed, lens_trace = apply_prior(lens, routed, vocabulary, ROUTE_MIN_WEIGHT)
    routed_ids = [item["id"] for item in routed]
    only_company_wide = [item["key"] for item in routed] == ["executive-company-wide"]
    scoped_ids = None if (low_confidence or only_company_wide) else (routed_ids or None)
    prioritized_report_ids = (
        routed_ids if lens_trace and lens_trace["prior_applied"] else None
    )
    if mode == "auto" and not routed:
        return _verify_support(
            _global_answer(text, turns, cfg, counters), cfg, counters
        )
    if mode == "auto" and low_confidence:
        # Low routing confidence: map-wide retrieval plus the company report in
        # ONE prompt — never two answers concatenated (C4 step 5).
        result = _local_answer(
            text,
            turns,
            cfg,
            counters,
            function_ids=scoped_ids,
            functions_consulted=routed,
            mode_used="hybrid",
            with_company_report=True,
            prioritized_report_ids=prioritized_report_ids,
        )
        return _with_trace(_verify_support(result, cfg, counters), lens_trace)
    result = _local_answer(
        text,
        turns,
        cfg,
        counters,
        function_ids=scoped_ids,
        functions_consulted=routed,
        mode_used="local",
        prioritized_report_ids=prioritized_report_ids,
    )
    return _with_trace(_verify_support(result, cfg, counters), lens_trace)


def _with_trace(
    result: dict[str, Any], lens_trace: dict[str, Any] | None
) -> dict[str, Any]:
    if lens_trace is not None:
        result["lens_trace"] = lens_trace
    return result
