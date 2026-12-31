"""Entity resolution: merge the same thing named differently (plan step 6).

Job ``resolve`` runs over the whole corpus but only touches mentions with
``entity_id IS NULL``. Each mention goes through, in order:

1. the alias table ``(entity_type, normalized_name)``;
2. an exact match with an already resolved mention (adds the alias);
2b. an alias equal once spaces and punctuation are dropped (``Click Up``);
3. for a Person named by a single first name or initials, the one resolved
   Person whose canonical name starts with it (several → the judge);
4. the nearest entity of the same type by **name-only** embedding cosine,
   assigned at ≥ 0.92 only when the names overlap and the type is not in
   ``JUDGE_ONLY_TYPES``;
5. the frontier judge (``prompts/resolve_judge.md``) for up to five candidates
   with a related spelling (any cosine) or name cosine ≥ 0.60, assigned when it
   names one at confidence ≥ 0.7 (#353).

Rules 4 and 5 shortlist entities by the stored ``name — quote`` embedding but
score them on name-only embeddings (mention surface name vs entity canonical
name). On the 145 labelled alias pairs from #364 the stored text separates
same from different things at chance (AUC 0.52: two things named in one
sentence score 0.98+), while name-only scores AUC 0.89 with no wrong pair at
0.92 and 92% of real aliases at or above 0.60 (#399);
6. otherwise a new entity.

Every judge verdict lands in ``cmap.resolve_decision`` so a later pass never
asks the same (mention, candidate) pair again. After the pass every touched
entity gets fresh counts, and an entity with three or more mentions whose
description was not yet written for that count gets a frontier-written
description and canonical name (``prompts/entity_describe.md``).
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import random
import re
import threading
import time
from bisect import bisect_right
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator, Set
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from brain import embed as embed_mod
from brain import entity_vector
from brain.config import Settings, get_settings
from brain.corrections import (
    Corrections,
    apply_entity_edits,
    apply_renames,
    entity_key,
    entity_key_sets,
    load_corrections,
    mention_key,
)
from brain.db import (
    get_pool,
    release_entity_write_lock,
    try_entity_write_lock,
)
from brain.embed import embed_texts, vector_literal
from brain.extract.relations import DEFAULT_MAX_FRONTIER_CALLS, _complete_items
from brain.intake.retract import SHARED_SOURCE_SQL
from brain.lang import detect_language
from brain.llm import is_non_retryable_exception
from brain.questions import pause_job_thread
from brain.resolve.customer_number import another_customer, customer_numbers
from brain.resolve.index import (
    EntityVectorCache,
    ResolveIndex,
    fetch_mention_vectors,
    get_entity_vector_cache,
)
from brain.resolve.item_code import another_item, item_codes
from brain.resolve.match_decision import MatchQuestion, decide, is_match_decision_model
from brain.resolve.waiting import (
    MENTION_DUE,
    MENTION_WAITS,
    SOURCE_OPEN,
    rare_names_may_wait,
    release_told_numbers,
    set_numbers_aside,
    set_rare_aside,
    unclear_numbers,
    waiting_count,
)
from brain.seats import stage_fallback_model, stage_model
from brain.stage_chat import stage_chat
from brain.text_util import simplified_fold
from brain.translate import upsert_translation
from brain.versions import REPLACED_SQL

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
JUDGE_PROMPT_PATH = PROMPTS_DIR / "resolve_judge.md"
DESCRIBE_PROMPT_PATH = PROMPTS_DIR / "entity_describe.md"

ASSIGN_COSINE = 0.92
JUDGE_COSINE = 0.60
JUDGE_MAX_CANDIDATES = 5
JUDGE_MIN_CONFIDENCE = 0.7
EMBED_TOP_K = 5
# The stored embedding only shortlists; it is a weak identity signal (#399),
# so a wide shortlist is re-scored on name-only embeddings.
SHORTLIST_K = 25
# Different retailers, licensors, roles and people often share context, so
# their mention embeddings sit above ASSIGN_COSINE (Walmart / HomeGoods, Lic
# Manager / Lic Coordinator, #353); these types always go to the judge.
JUDGE_ONLY_TYPES = frozenset(
    {"Customer", "Licensor", "Vendor", "Role", "Department", "Person"}
)
LEXICAL_MIN_COMPACT = 3
LEXICAL_MIN_LEN = 6
LEXICAL_RATIO = 0.8
DESCRIBE_MIN_MENTIONS = 3
DESCRIBE_MAX_QUOTES = 12
# Shared mentions read per name to choose those quotes from. A common name has
# up to 200,000, and reading them all runs into the statement timeout (#1921).
DESCRIBE_MAX_MENTIONS = 100
CANDIDATE_SAMPLE_QUOTES = 2
MAX_TOKENS = 4000
# Community reports (L0/L1/L2) are the longest frontier outputs; the company
# report with its Top-10 section ran past 4,000 tokens on most stage-6
# candidates (#347), so the reports seat gets its own budget.
STAGE_MAX_TOKENS: dict[str, int] = {"reports": 12000, "resolve_match": 16000}
ASK_ATTEMPTS = 3

_INITIALS = re.compile(r"^(?:[A-Za-z]\.\s*){1,3}$|^[A-Z]{1,3}$")
_FIELD_RE = re.compile(
    r'"(canonical_name|description|same_as|reason|title|summary)"\s*:\s*"((?:[^"\\]|\\.)*)"'
    r'|"confidence"\s*:\s*(-?\d+(?:\.\d+)?)'
)


class ResolveError(RuntimeError):
    """Raised when the resolve stage cannot finish."""


class FrontierCapReached(ResolveError):
    """Raised when ``BRAIN_MAX_FRONTIER_CALLS_PER_JOB`` is used up."""

    described = 0  # descriptions saved before the calls ran out


@dataclass
class Mention:
    """One unresolved mention as the resolver sees it."""

    id: str
    entity_type: str
    surface_name: str
    normalized_name: str
    description: str | None
    quote: str
    source_title: str
    has_embedding: bool


@dataclass
class Candidate:
    """One entity offered to the judge."""

    id: str
    canonical_name: str
    description: str | None
    cosine: float


@lru_cache(maxsize=4)
def _cached_prompt(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def prompt_hash(path: Path) -> str:
    """Hash of one prompt file (plan §8: prompts are versioned by hash)."""
    return hashlib.sha256(_cached_prompt(path).encode("utf-8")).hexdigest()


_NAME_VECTOR_CACHE_MAX = 50000
_NAME_VECTOR_CACHE: OrderedDict[tuple[str, int, str], list[float]] = OrderedDict()
_NAME_CACHE_LOCK = threading.Lock()

# The job a _Frontier is asking for, so a refused call uses that job's backup
# model. _post_chat keeps its signature: many tests replace it.
_FRONTIER_STAGE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "frontier_stage", default="resolve"
)


def _post_chat(
    messages: list[dict[str, Any]],
    settings: Settings,
    max_tokens: int = MAX_TOKENS,
) -> dict[str, Any]:
    """POST one frontier chat-completions request in JSON mode."""
    if settings.brain_frontier_model is None:
        raise ResolveError("no model is set for this stage on POP Admin AI Settings")
    stage = _FRONTIER_STAGE.get()
    options: dict[str, Any] = {}
    if stage == "resolve_match" and "deepseek" in settings.brain_frontier_model.lower():
        # Hosts that run a 4-bit copy matched worse than Ember in the test; the
        # 8-bit ones matched better (evals/bakeoffs/2026-12-30-ember-deepseek-1214.md).
        # Only hosts that keep none of our text (Q208): none free means Ember answers.
        options = {
            "reasoning": {"effort": "low"},
            "extra": {"provider": {"quantizations": ["fp8"], "zdr": True}},
        }
    return stage_chat(
        stage,
        messages,
        settings,
        model=settings.brain_frontier_model,
        max_tokens=max_tokens,
        response_format={"type": "json_object"},
        timeout=120.0,
        error_cls=ResolveError,
        label="frontier resolve",
        **options,
    )


class _Frontier:
    """Frontier calls under the per-job cap, with usage counters.

    Callers may share one instance across a worker pool; the cap and the
    usage counters are guarded so ``BRAIN_MAX_FRONTIER_CALLS_PER_JOB`` stays
    a per-job limit while the HTTP calls run in parallel.
    """

    def __init__(self, settings: Settings, stage: str = "resolve") -> None:
        # Resolve, community reports and recommendations share this client;
        # each gets its own seat, carried as the frontier model of a copy.
        self.stage = stage
        self.settings = settings.model_copy(
            update={"brain_frontier_model": stage_model(settings, stage)}
        )
        self.max_tokens = STAGE_MAX_TOKENS.get(stage, MAX_TOKENS)
        self.usage: dict[str, int] = {}
        self.name_vectors: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def name_vectors_for(self, names: list[str]) -> list[list[float]]:
        """Name-only embeddings, embedding each distinct name once per job."""
        unique = list(dict.fromkeys(names))
        use_global_cache = (
            embed_names is _DEFAULT_EMBED_NAMES
            and embed_mod._post_embeddings is embed_mod._DEFAULT_POST_EMBEDDINGS
        )
        if not use_global_cache:
            with self._lock:
                missing = [n for n in unique if n not in self.name_vectors]
            if missing:
                vectors = embed_names(missing, self.settings, self.usage)
                with self._lock:
                    self.name_vectors.update(zip(missing, vectors, strict=True))
            with self._lock:
                return [self.name_vectors[n] for n in names]

        embed_model = stage_model(self.settings, "embed") or ""
        dims = self.settings.brain_embed_dims
        missing_global: list[str] = []
        with self._lock:
            for n in unique:
                if n not in self.name_vectors:
                    missing_global.append(n)
        if missing_global:
            still_missing: list[str] = []
            cached_hits: dict[str, list[float]] = {}
            with _NAME_CACHE_LOCK:
                for n in missing_global:
                    key = (embed_model, dims, n)
                    vec = _NAME_VECTOR_CACHE.get(key)
                    if vec is not None:
                        _NAME_VECTOR_CACHE.move_to_end(key)
                        cached_hits[n] = vec
                    else:
                        still_missing.append(n)
            if cached_hits:
                with self._lock:
                    self.name_vectors.update(cached_hits)
            if still_missing:
                batch_usage: dict[str, int] = {}
                vectors = embed_names(still_missing, self.settings, batch_usage)
                with _NAME_CACHE_LOCK:
                    for n, vec in zip(still_missing, vectors, strict=True):
                        key = (embed_model, dims, n)
                        _NAME_VECTOR_CACHE[key] = vec
                        _NAME_VECTOR_CACHE.move_to_end(key)
                    while len(_NAME_VECTOR_CACHE) > _NAME_VECTOR_CACHE_MAX:
                        _NAME_VECTOR_CACHE.popitem(last=False)
                with self._lock:
                    self.name_vectors.update(zip(still_missing, vectors, strict=True))
                    for k, v in batch_usage.items():
                        self.usage[k] = self.usage.get(k, 0) + v
        with self._lock:
            return [self.name_vectors[n] for n in names]

    def cap_reached_error(self) -> FrontierCapReached:
        cap = self.settings.brain_max_frontier_calls_per_job
        if cap is None:
            cap = DEFAULT_MAX_FRONTIER_CALLS
        return FrontierCapReached(
            f"BRAIN_MAX_FRONTIER_CALLS_PER_JOB cap of {cap} reached; "
            "rerun the resolve job to continue (resolved mentions are skipped)"
        )

    def calls_left(self) -> int:
        """Frontier calls still allowed under the per-job cap."""
        cap = self.settings.brain_max_frontier_calls_per_job
        if cap is None:
            cap = DEFAULT_MAX_FRONTIER_CALLS
        with self._lock:
            return max(cap - self.usage.get("frontier_calls", 0), 0)

    def judge(self, question: MatchQuestion) -> dict[str, Any]:
        """One "same name?" answer, from the model chosen for matching names."""
        model = stage_model(self.settings, "resolve_match")
        if not model or not is_match_decision_model(model):
            return self.ask(build_judge_prompt(question), stage="resolve_match")
        backup = stage_fallback_model(self.settings, "resolve_match", primary_model=model)
        self._take_call()
        try:
            verdict, tokens = decide(
                question, model, self.settings, error_cls=ResolveError, backup=backup
            )
        except (ResolveError, httpx.HTTPError) as exc:
            self._count("frontier_calls", -1)  # it decided nothing; the backup is counted
            if backup is None or is_match_decision_model(backup):
                raise
            logger.warning("matching: %s failed, asking %s: %s", model, backup, str(exc)[:200])
            return self.ask(build_judge_prompt(question), stage="resolve_match", model=backup)
        self._count("frontier_tokens", tokens)
        return verdict

    def _count(self, name: str, amount: int) -> None:
        with self._lock:
            self.usage[name] = self.usage.get(name, 0) + amount

    def ask(
        self, prompt: str, *, stage: str | None = None, model: str | None = None
    ) -> dict[str, Any]:
        """One JSON answer, retrying transient provider failures."""
        last_error: Exception | None = None
        for attempt in range(ASK_ATTEMPTS):
            try:
                return self._ask_once(prompt, stage or self.stage, model)
            except FrontierCapReached:
                raise
            except (ResolveError, httpx.HTTPError) as exc:
                if is_non_retryable_exception(exc):
                    raise
                msg = str(exc)
                if "insufficient_quota" in msg.lower():
                    raise
                logger.warning("frontier call failed: %s", exc)
                last_error = exc
                if attempt + 1 < ASK_ATTEMPTS and (
                    isinstance(exc, httpx.HTTPError) or "HTTP 429" in msg
                ):
                    time.sleep(0.5 * (2**attempt) * (0.5 + random.random() / 2))
        raise last_error if last_error is not None else ResolveError("no attempt")

    def _take_call(self) -> None:
        """Count one call, or raise once the per-job cap is reached."""
        cap = self.settings.brain_max_frontier_calls_per_job
        if cap is None:
            cap = DEFAULT_MAX_FRONTIER_CALLS
        with self._lock:
            used = self.usage.get("frontier_calls", 0)
            if used >= cap:
                raise FrontierCapReached(
                    f"BRAIN_MAX_FRONTIER_CALLS_PER_JOB cap of {cap} reached; "
                    "rerun the resolve job to continue (resolved mentions are skipped)"
                )
            self.usage["frontier_calls"] = used + 1

    def _ask_once(self, prompt: str, stage: str, model: str | None = None) -> dict[str, Any]:
        self._take_call()
        settings, max_tokens = self.settings, self.max_tokens
        if stage != self.stage:
            settings = settings.model_copy(
                update={"brain_frontier_model": model or stage_model(settings, stage)}
            )
            max_tokens = STAGE_MAX_TOKENS.get(stage, MAX_TOKENS)
        token = _FRONTIER_STAGE.set(stage)
        try:
            body = _post_chat([{"role": "user", "content": prompt}], settings, max_tokens)
        finally:
            _FRONTIER_STAGE.reset(token)
        tokens = (body.get("usage") or {}).get("total_tokens")
        if isinstance(tokens, int):
            with self._lock:
                self.usage["frontier_tokens"] = (
                    self.usage.get("frontier_tokens", 0) + tokens
                )
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ResolveError(
                "frontier resolve response has no message content"
            ) from exc
        if isinstance(content, list):
            # Some providers return content as a list of text blocks.
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str):
            raise ResolveError("frontier resolve response has no message content")
        start, end = content.find("{"), content.rfind("}")
        if 0 <= start < end:
            # Models sometimes answer with a trailing comma before the closing
            # brace or bracket; Python's json cannot, so drop it first.
            text = re.sub(r",(\s*[}\]])", r"\1", content[start : end + 1])
            try:
                value = json.loads(text, strict=False)
            except json.JSONDecodeError:
                value = None
            if isinstance(value, dict):
                return value
        salvaged = _salvage_fields(content)
        if salvaged:
            return salvaged
        raise ResolveError(f"resolve response is not JSON: {content[:300]!r}")


def _salvage_fields(content: str) -> dict[str, Any]:
    """Pull complete known fields out of a truncated JSON answer.

    A describe answer cut off at ``max_tokens`` has no closing brace; the
    fields that did finish are still usable (same spirit as the step-5
    relations parser keeping complete items).
    """
    out: dict[str, Any] = {}
    for match in _FIELD_RE.finditer(content):
        if match.group(1) is not None:
            out[match.group(1)] = match.group(2)
        else:
            out["confidence"] = float(match.group(3))
    for name in ("findings", "open_questions"):
        items = _complete_items(content, name)
        if items:
            out[name] = items
    return out


def title_case(name: str) -> str:
    """Title Case a non-Person name without lowering acronyms (``QA``, ``PO``)."""
    words = name.strip().split()
    return " ".join(
        word if word.isupper() else word[:1].upper() + word[1:] for word in words
    )


def is_initials(surface: str) -> bool:
    """``J.``, ``J. S.``, ``JS`` are initials; ``Jo`` is a first name."""
    return bool(_INITIALS.match(surface.strip()))


def name_part_matches(surface: str, normalized: str, canonical: str) -> bool:
    """Plan step 6 rule 3: a first name or initials that start a canonical name."""
    words = canonical.casefold().replace(".", " ").split()
    if not words:
        return False
    if is_initials(surface):
        letters = [char for char in surface.casefold() if char.isalpha()]
        if len(letters) > len(words):
            return False
        return all(
            words[index].startswith(letter) for index, letter in enumerate(letters)
        )
    return words[0] == normalized


# --------------------------------------------------------------------- database


# One whole-corpus resolve job links at most this many mentions, then commits,
# releases the entity-write lock and queues the next batch (#768: a
# 1.1M-mention backlog held the lock for hours and never finished).
# Known names are linked apart (``_link_known_names``), so nearly all of a batch
# needs a model call: with 5,000 a run would end on its limit of 3,000 calls.
RESOLVE_BATCH_MENTIONS = 2000
# How long one run links names it already knows before it goes on. On email that is
# about 9,000 links a minute, against about 100 in the rest of a run (2026-12-25).
KNOWN_NAMES_SECONDS = 30 * 60.0
# Cleared descriptions topic reports wait for that a run writes before it goes on
# with an open walk: the end of a run is over an hour away (#1921).
DESCRIBE_BEFORE_WALK = 1000
# Consecutive timed-out lookups before a batch gives up (database is down).
RESOLVE_MAX_SLOW_IN_A_ROW = 10


# Whole-corpus batches walk one origin group at a time, documents first, so
# a small uploaded chart is never queued behind a million mail mentions.
# Uploaded documents carry no origin.
_ORIGIN_GROUPS: tuple[str, ...] = (
    "s.origin IS NULL",
    "s.origin IN ('clickup', 'clickup_activity')",
    "s.origin = 'teams_chat'",
    "s.origin = 'email'",
    "s.origin NOT IN ('clickup', 'clickup_activity', 'teams_chat', 'email')",
)

_MENTION_COLUMNS = (
    "SELECT m.id, m.entity_type, m.surface_name, m.normalized_name, m.description, "
    "m.quote, s.title, m.embedding IS NOT NULL, s.created_at, c.ordinal "
    "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
    "JOIN cmap.source s ON s.id = c.source_id "
    f"WHERE {MENTION_DUE} AND {SOURCE_OPEN} AND NOT {REPLACED_SQL} "
)


# Sources whose mentions one statement looks up. One statement over a whole
# kind of source ran past the statement timeout and stopped all linking (#1920).
UNRESOLVED_PAGE_SOURCES = 200
# Where each kind's walk stopped; a restart starts it over.
_walk_after: dict[str, str] = {}


# Where the walk over known names stopped: (kind of source, source). Also kept in
# cmap.worker_setting, so that a restart goes on from there.
_known_after: list[tuple[int, str]] = []


def _load_known_after() -> None:
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT known_names_after FROM cmap.worker_setting WHERE id"
        ).fetchone()
    if row is not None and row[0]:
        kind, source_id = row[0]
        _known_after[:] = [(int(kind), str(source_id))]


def _save_known_after(place: tuple[int, str] | None) -> None:
    _known_after[:] = [place] if place else []
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.worker_setting SET known_names_after = %s WHERE id",
            (Jsonb(list(place)) if place else None,),
        )
        conn.commit()


def _ranked_sources(conn: psycopg.Connection) -> list[tuple[int, str]]:
    """Every source whose names may be linked as (kind, id), documents first."""
    rank = " ".join(f"WHEN {group} THEN {n}" for n, group in enumerate(_ORIGIN_GROUPS))
    rows = conn.execute(
        f"SELECT CASE {rank} END, s.id::text FROM cmap.source s WHERE {SOURCE_OPEN}"
    ).fetchall()
    return sorted((int(kind), str(sid)) for kind, sid in rows)


# A running commit ends in seconds, then a question goes first (#1920).
KNOWN_LINK_BATCH = 500


def _merged_elsewhere(corrections: Corrections, linked: dict[str, str]) -> set[str]:
    """The names among ``linked`` (name key -> entity) that a merge correction
    speaks about, unless every name it merges them with leads to that same entity."""
    partners = {key: corrections.merge_partners(key) for key in linked}
    wanted = [key.rpartition("|") for key in sorted(set().union(*partners.values()))]
    if not wanted:
        return set()
    with get_pool().connection() as conn:
        entity_of = {
            mention_key(str(name), str(etype)): str(eid)
            for etype, name, eid in conn.execute(
                "SELECT a.entity_type, a.normalized_name, a.entity_id::text "
                "FROM unnest(%s::text[], %s::text[]) AS q(name, entity_type) "
                "JOIN cmap.entity_alias a ON a.entity_type = q.entity_type "
                "AND a.normalized_name = q.name",
                ([w[0] for w in wanted], [w[2] for w in wanted]),
            ).fetchall()
        }
    return {
        key
        for key, others in partners.items()
        if any(entity_of.get(other) != linked[key] for other in others)
    }


def _forbidden(corrections: Corrections, linked: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """The (name key, entity) links that a never-merge or split correction forbids.

    A correction on a frequent name forbids one other name, not the name itself:
    the batch links it by its alias too, but one by one. After one product was
    split off "Peanuts", 2,000 mentions of the licensor waited for that (#3071).
    """
    asked = {(key, eid) for key, eid in linked if corrections.has_blocking_pair(key)}
    if not asked:
        return set()
    ids = sorted({eid for _, eid in asked})
    with get_pool().connection() as conn:
        keys = entity_key_sets(conn, ids)
        canonical = {
            str(eid): entity_key(str(name), str(etype))
            for eid, name, etype in conn.execute(
                "SELECT id::text, canonical_name, entity_type FROM cmap.entity "
                "WHERE id = ANY(%s::uuid[])",
                (ids,),
            ).fetchall()
        }
    return {
        (key, eid)
        for key, eid in asked
        if corrections.blocks_join(key, canonical.get(eid), keys.get(eid, set()))
    }


def _commit_known(
    rows: list[Any],
    corrections: Corrections,
    vec_cache: EntityVectorCache,
    found: dict[str, int],
) -> None:
    """Link (mention id, type, surface, name, entity) rows, ``KNOWN_LINK_BATCH``
    per commit.

    A name is left to the batch when a correction forbids the entity it leads to,
    or merges it with a name that leads elsewhere. Otherwise the batch would link
    it the same way.
    """
    elsewhere = _merged_elsewhere(
        corrections,
        {mention_key(name, etype): eid for _, etype, _, name, eid in rows if name},
    )
    forbidden = _forbidden(
        corrections, {(mention_key(name, etype), eid) for _, etype, _, name, eid in rows if name}
    )
    known = [
        (Mention(mid, etype, surface, name, None, "", "", False), "alias", eid)
        for mid, etype, surface, name, eid in rows
        if name
        and (key := mention_key(name, etype)) not in elsewhere
        and (key, eid) not in forbidden
    ]
    for first in range(0, len(known), KNOWN_LINK_BATCH):
        pause_job_thread()  # nothing is locked between commits
        _commit_wave(
            known[first : first + KNOWN_LINK_BATCH], [], [], {},
            ResolveIndex(), vec_cache, corrections, set(), found,
        )


def _undecided(
    rows: list[tuple[str, str, str, str, str | None]], corrections: Corrections
) -> list[tuple[str, str, str, str | None]]:
    """(id, type, surface, note) of the names no person has decided about."""
    return [
        (mid, etype, surface, note)
        for mid, etype, surface, name, note in rows
        if not corrections.merge_partners(key := mention_key(name, etype))
        and not corrections.has_blocking_pair(key)
    ]


def _without_unclear_numbers(
    mentions: list[Mention], corrections: Corrections, stats: dict[str, int]
) -> list[Mention]:
    """The mentions to link; a bare number that could mean anything waits (#768)."""
    named = [
        (m.id, m.entity_type, m.surface_name, m.normalized_name, m.description)
        for m in mentions
    ]
    aside = set_numbers_aside(_undecided(named, corrections))
    stats["numbers_aside"] = stats.get("numbers_aside", 0) + len(aside)
    return [m for m in mentions if m.id not in aside]


def _corrected_names(corrections: Corrections) -> set[tuple[str, str]]:
    """Both sides of a merge, split or rejection need ordinary matching."""
    return {
        (etype, name)
        for pair in corrections.pairs
        for key in pair
        for name, _, etype in [key.rpartition("|")]
        if name and etype
    }


def _resume_corrected_names(conn: psycopg.Connection, corrections: Corrections) -> None:
    names = sorted(_corrected_names(corrections))
    if not names:
        return
    resumed = conn.execute(
        "UPDATE cmap.mention m SET waits_since = NULL "
        "FROM unnest(%s::text[], %s::text[]) AS q(entity_type, name), "
        "cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
        "WHERE m.entity_type = q.entity_type AND m.normalized_name = q.name "
        f"AND m.chunk_id = c.id AND {MENTION_WAITS} AND {SOURCE_OPEN}",
        ([t for t, _ in names], [n for _, n in names]),
    )
    if resumed.rowcount:
        # A newly due mention may be behind the batch's saved source.
        _walk_after.clear()


def _link_waiting_names(
    corrections: Corrections, vec_cache: EntityVectorCache, stats: dict[str, int]
) -> None:
    """Link waiting mentions whose name has become known since, however it did."""
    found: dict[str, int] = {}
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT m.id::text, m.entity_type, m.surface_name, m.normalized_name, "
            "a.entity_id::text, m.description "
            "FROM cmap.mention m JOIN cmap.entity_alias a "
            "ON a.entity_type = m.entity_type AND a.normalized_name = m.normalized_name "
            "JOIN cmap.chunk c ON c.id = m.chunk_id "
            "JOIN cmap.source s ON s.id = c.source_id "
            f"WHERE {MENTION_WAITS} AND {SOURCE_OPEN}"
        ).fetchall()
    # A number read before its facts is linked once a fact says what it is.
    unclear = unclear_numbers(
        _undecided([(*row[:4], row[5]) for row in rows], corrections)
    )
    known = [row[:5] for row in rows if row[0] not in unclear]
    try:
        _commit_known(known, corrections, vec_cache, found)
    finally:
        stats["waiting_linked"] = found.get("alias", 0)
        refresh_marked_counts()


def _link_known_names(
    corrections: Corrections, vec_cache: EntityVectorCache, stats: dict[str, int]
) -> None:
    """Link waiting mentions whose exact name already belongs to an entity.

    On 2026-12-25 that was 70% of 6.6 million waiting mentions. It is the rule a
    batch applies first (``alias``), without a model call or an entity index, so
    they need not wait for 5,000 at a time. ``_commit_known`` says which names a
    correction speaks about are left to the batch.
    """
    with get_pool().connection() as conn:
        sources = _ranked_sources(conn)
    if not _known_after:
        _load_known_after()
    start = bisect_right(sources, _known_after[0]) if _known_after else 0
    deadline = time.monotonic() + KNOWN_NAMES_SECONDS
    found: dict[str, int] = {}
    try:
        while start < len(sources) and time.monotonic() < deadline:
            pause_job_thread()  # nothing is locked between pages
            page = sources[start : start + UNRESOLVED_PAGE_SOURCES]
            with get_pool().connection() as conn:
                rows = conn.execute(
                    "SELECT m.id::text, m.entity_type, m.surface_name, "
                    "m.normalized_name, a.entity_id::text, m.description "
                    "FROM cmap.chunk c JOIN cmap.mention m "
                    f"ON m.chunk_id = c.id AND {MENTION_DUE} "
                    "JOIN cmap.entity_alias a ON a.entity_type = m.entity_type "
                    "AND a.normalized_name = m.normalized_name "
                    "WHERE c.source_id = ANY(%s::uuid[])",
                    ([sid for _, sid in page],),
                ).fetchall()
            numbers = set_numbers_aside(
                _undecided([(*row[:4], row[5]) for row in rows], corrections)
            )
            stats["numbers_aside"] = stats.get("numbers_aside", 0) + len(numbers)
            known = [row[:5] for row in rows if row[0] not in numbers]
            # Only the ordinary batch checks corrections, prior mentions and
            # spelling variants before deciding which unknown names can wait.
            _commit_known(known, corrections, vec_cache, found)
            start += UNRESOLVED_PAGE_SOURCES
            _save_known_after(page[-1])
        if start >= len(sources):
            _save_known_after(None)
    finally:
        stats["known_names"] = found.get("alias", 0)
        refresh_marked_counts()


def _load_unresolved(
    conn: psycopg.Connection, source_id: str | None = None, limit: int | None = None
) -> list[Mention]:
    """Unresolved mentions, longest names first so full names seed entities.

    Documents come first, then ClickUp, Teams and email. Whole-corpus loads
    walk each group a page of sources at a time, with no database-wide sort
    or join: both hit the statement timeout (2026-12-08, #1920). Only the
    rows taken are sorted, here.
    """
    if source_id is not None:
        rows = conn.execute(
            _MENTION_COLUMNS + "AND c.source_id = %s::uuid LIMIT %s",
            (source_id, limit),
        ).fetchall()
        return _ordered(rows)
    rank = " ".join(f"WHEN {group} THEN {n}" for n, group in enumerate(_ORIGIN_GROUPS))
    sources = conn.execute(
        f"SELECT s.id::text, CASE {rank} END FROM cmap.source s "
        f"WHERE {SOURCE_OPEN} ORDER BY s.id"
    ).fetchall()
    mentions: list[Mention] = []
    for number, group in enumerate(_ORIGIN_GROUPS):
        ids = [sid for sid, kind in sources if kind == number]
        start = bisect_right(ids, _walk_after.get(group, ""))
        taken: list[Any] = []
        full = False
        while start < len(ids) and not full:
            remaining = None if limit is None else limit - len(mentions) - len(taken)
            if remaining is not None and remaining <= 0:
                full = True
                break
            page = ids[start : start + UNRESOLVED_PAGE_SOURCES]
            pause_job_thread()  # nothing is locked while loading
            rows = conn.execute(
                _MENTION_COLUMNS + "AND c.source_id = ANY(%s::uuid[]) LIMIT %s",
                (page, remaining),
            ).fetchall()
            taken.extend(rows)
            if remaining is not None and len(rows) >= remaining:
                full = True  # this page may hold more; take it again next time
            else:
                start += UNRESOLVED_PAGE_SOURCES
                _walk_after[group] = page[-1]
        mentions.extend(_ordered(taken))
        if full:
            break
        _walk_after.pop(group, None)
    return mentions


def _ordered(rows: list[Any]) -> list[Mention]:
    rows = sorted(
        rows,
        key=lambda r: (str(r[1]), -len(str(r[3] or "")), r[8], r[9], str(r[0])),
    )
    return [
        Mention(
            id=str(row[0]),
            entity_type=str(row[1]),
            surface_name=str(row[2]),
            normalized_name=str(row[3]),
            description=row[4],
            quote=str(row[5]),
            source_title=str(row[6]),
            has_embedding=bool(row[7]),
        )
        for row in rows
    ]


def _assign(
    conn: psycopg.Connection, mention: Mention, entity_id: str, touched: set[str]
) -> None:
    """Point the mention at the entity and record its name as an alias."""
    conn.execute(
        "UPDATE cmap.mention SET entity_id = %s, waits_since = NULL WHERE id = %s",
        (entity_id, mention.id),
    )
    if mention.normalized_name:
        lang = "zh-CN" if detect_language(mention.normalized_name) == "zh" else "en"
        conn.execute(
            "INSERT INTO cmap.entity_alias "
            "(entity_id, entity_type, normalized_name, lang, source) "
            "VALUES (%s, %s, %s, %s, 'resolve') "
            "ON CONFLICT (entity_type, normalized_name) DO NOTHING",
            (entity_id, mention.entity_type, mention.normalized_name, lang),
        )
    mark_for_recount(conn, {entity_id})
    touched.add(entity_id)


def _by_alias(conn: psycopg.Connection, mention: Mention) -> str | None:
    row = conn.execute(
        "SELECT entity_id FROM cmap.entity_alias WHERE entity_type = %s AND normalized_name = %s",
        (mention.entity_type, mention.normalized_name),
    ).fetchone()
    return str(row[0]) if row else None


def _by_exact(conn: psycopg.Connection, mention: Mention) -> str | None:
    row = conn.execute(
        "SELECT entity_id FROM cmap.mention "
        "WHERE entity_type = %s AND normalized_name = %s AND entity_id IS NOT NULL LIMIT 1",
        (mention.entity_type, mention.normalized_name),
    ).fetchone()
    return str(row[0]) if row else None


def _name_part_candidates(
    conn: psycopg.Connection, mention: Mention
) -> list[str] | None:
    """Rule 3 candidates, or None when the rule does not apply to this mention."""
    if mention.entity_type != "Person":
        return None
    if len(mention.normalized_name.split()) != 1 and not is_initials(
        mention.surface_name
    ):
        return None
    rows = conn.execute(
        "SELECT id, canonical_name FROM cmap.entity WHERE entity_type = 'Person'"
    ).fetchall()
    return [
        str(entity_id)
        for entity_id, canonical in rows
        if name_part_matches(
            mention.surface_name, mention.normalized_name, str(canonical)
        )
    ]


def compact_name(name: str) -> str:
    """A name with case, spaces and punctuation dropped (``Click Up`` = ``ClickUp``).

    Traditional characters fold to Simplified first, so ``採購流程`` and
    ``采购流程`` compact alike (matching only; stored text is never rewritten).
    """
    return "".join(char for char in simplified_fold(name).casefold() if char.isalnum())


def _token_in(short: str, long: str) -> bool:
    return short == long or (len(short) >= 3 and short in long)


def names_overlap(a: str, b: str) -> bool:
    """Every word of the shorter name sits inside a word of the longer one.

    ``Liz`` / ``Liz Parkin``, ``Lic Manager`` / ``Licensing Manager``,
    ``Warner Bro`` / ``Warner Brother``; not ``Lic Manager`` / ``Lic Coordinator``.
    """
    words_a, words_b = a.casefold().split(), b.casefold().split()
    if not words_a or not words_b:
        return False

    def inside(short: list[str], long: list[str]) -> bool:
        return len(short) <= len(long) and all(
            any(_token_in(word, other) for other in long) for word in short
        )

    return inside(words_a, words_b) or inside(words_b, words_a)


def is_abbreviation(a: str, b: str) -> bool:
    """``DFlow`` / ``DesignFlow``: the first letter plus the tail of the longer name."""
    short, long = sorted((compact_name(a), compact_name(b)), key=len)
    return (
        len(short) >= 4
        and len(short) < len(long)
        and short[0] == long[0]
        and long.endswith(short[1:])
    )


def names_related(a: str, b: str) -> bool:
    """Spellings close enough that the judge should see the pair, whatever the cosine."""
    ca, cb = compact_name(a), compact_name(b)
    if not ca or not cb:
        return False
    if ca == cb or names_overlap(a, b) or is_abbreviation(a, b):
        return True
    return (
        min(len(ca), len(cb)) >= LEXICAL_MIN_LEN
        and SequenceMatcher(None, ca, cb).ratio() >= LEXICAL_RATIO
    )


def _alias_rows(conn: psycopg.Connection, entity_type: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT entity_id, normalized_name FROM cmap.entity_alias WHERE entity_type = %s",
        (entity_type,),
    ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def _by_compact(conn: psycopg.Connection, mention: Mention) -> str | None:
    """Rule 1b: an alias equal once spaces and punctuation are dropped."""
    key = compact_name(mention.normalized_name)
    if len(key) < LEXICAL_MIN_COMPACT:
        return None
    for entity_id, name in _alias_rows(conn, mention.entity_type):
        if compact_name(name) == key:
            return entity_id
    return None


def _lexical_candidates(conn: psycopg.Connection, mention: Mention) -> list[str]:
    """Entities of the same type with a related spelling (see ``names_related``)."""
    seen: list[str] = []
    for entity_id, name in _alias_rows(conn, mention.entity_type):
        if entity_id not in seen and names_related(mention.normalized_name, name):
            seen.append(entity_id)
    return seen


def embed_names(
    names: list[str], settings: Settings, usage: dict[str, int]
) -> list[list[float]]:
    """Embed bare names (no quote); tests swap this for fixed vectors."""
    return embed_texts(
        names, settings, usage, max_workers=settings.brain_resolve_embed_workers
    )


_DEFAULT_EMBED_NAMES = embed_names


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def _nearest(
    conn: psycopg.Connection,
    mention: Mention,
    frontier: _Frontier,
    ids: list[str] | None = None,
) -> list[Candidate]:
    """Top entities of the same type by name-only cosine (#399)."""
    rows = _shortlist(conn, mention, ids)
    if not rows:
        return []
    vectors = frontier.name_vectors_for(
        [mention.surface_name.strip()] + [str(row[1]) for row in rows]
    )
    scored = [
        Candidate(
            id=str(row[0]),
            canonical_name=str(row[1]),
            description=row[2],
            cosine=_cosine(vectors[0], vector),
        )
        for row, vector in zip(rows, vectors[1:], strict=True)
    ]
    scored.sort(key=lambda item: -item.cosine)
    return scored if ids is not None else scored[:EMBED_TOP_K]


def _shortlist(
    conn: psycopg.Connection, mention: Mention, ids: list[str] | None
) -> list[Any]:
    """Entities to score: ``ids``, or the same type nearest the stored embedding."""
    if ids is not None:
        return conn.execute(
            "SELECT id, canonical_name, description FROM cmap.entity WHERE id = ANY(%s::uuid[])",
            (ids,),
        ).fetchall()
    if not mention.has_embedding:
        return []
    row = conn.execute(
        "SELECT embedding::text FROM cmap.mention WHERE id = %s",
        (mention.id,),
    ).fetchone()
    if row is None or row[0] is None:
        return []
    vec = str(row[0])
    # Two-stage lookup matching answer._select_entities (#2665): shortlist with
    # the compact binary-quantized HNSW index (sql/089), then rerank exact
    # cosine distance via cmap.entity_vector (sql/158) once ready.
    candidate_limit = max(SHORTLIST_K * 8, 64)
    conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
    conn.execute(f"SET LOCAL hnsw.ef_search = {candidate_limit}")
    candidate_ids = [
        r[0]
        for r in conn.execute(
            "SELECT e.id FROM cmap.entity e "
            "WHERE e.entity_type = %s AND e.embedding IS NOT NULL "
            "ORDER BY binary_quantize(e.embedding)::bit(1024) "
            "<~> binary_quantize(%s::vector)::bit(1024) LIMIT %s",
            (mention.entity_type, vec, candidate_limit),
        ).fetchall()
    ]
    if not candidate_ids:
        return []
    if entity_vector.ready(conn):
        return conn.execute(
            "WITH near AS MATERIALIZED ("
            "SELECT ev.entity_id AS id, ev.embedding <=> %s::halfvec(1024) AS distance "
            "FROM cmap.entity_vector ev WHERE ev.entity_id = ANY(%s::uuid[]) "
            "ORDER BY distance LIMIT %s"
            ") SELECT e.id, e.canonical_name, e.description "
            "FROM near JOIN cmap.entity e ON e.id = near.id ORDER BY near.distance",
            (vec, candidate_ids, SHORTLIST_K),
        ).fetchall()
    return conn.execute(
        "WITH near AS MATERIALIZED ("
        "SELECT e.id, e.canonical_name, e.description, "
        "e.embedding <=> %s::vector AS distance "
        "FROM cmap.entity e WHERE e.id = ANY(%s::uuid[]) "
        "ORDER BY distance LIMIT %s"
        ") SELECT id, canonical_name, description FROM near ORDER BY distance",
        (vec, candidate_ids, SHORTLIST_K),
    ).fetchall()


def _past_decisions(conn: psycopg.Connection, mention: Mention) -> dict[str, bool]:
    rows = conn.execute(
        "SELECT candidate_entity_id, decided_same FROM cmap.resolve_decision WHERE mention_id = %s",
        (mention.id,),
    ).fetchall()
    return {str(row[0]): bool(row[1]) for row in rows}


def _sample_quotes(conn: psycopg.Connection, entity_id: str) -> list[str]:
    # Any few will do. Sorting reads every mention of the name: up to 93,000,
    # past the statement timeout, which failed the whole run (2026-12-25).
    rows = conn.execute(
        "SELECT quote FROM cmap.mention WHERE entity_id = %s LIMIT %s",
        (entity_id, CANDIDATE_SAMPLE_QUOTES),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _create_entity(conn: psycopg.Connection, mention: Mention) -> str:
    name = mention.surface_name.strip()
    if mention.entity_type != "Person":
        name = title_case(name)
    row = conn.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, embedding, "
        "description_sources) "
        "SELECT %s, %s, %s, m.embedding, ARRAY[c.source_id] FROM cmap.mention m "
        "JOIN cmap.chunk c ON c.id = m.chunk_id WHERE m.id = %s RETURNING id",
        (mention.entity_type, name, mention.description or mention.quote, mention.id),
    ).fetchone()
    return str(row[0])


# ------------------------------------------------------------- corrections


def _entity_by_key(conn: psycopg.Connection, key: str) -> str | None:
    """The entity carrying this content key (canonical name or alias), if any."""
    norm, etype = key.rsplit("|", 1)
    row = conn.execute(
        "SELECT entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = %s AND normalized_name = %s LIMIT 1",
        (etype, norm),
    ).fetchone()
    if row is not None:
        return str(row[0])
    for entity_id, name in conn.execute(
        "SELECT id::text, canonical_name FROM cmap.entity WHERE entity_type = %s",
        (etype,),
    ).fetchall():
        if entity_key(str(name), str(etype)) == key:
            return str(entity_id)
    return None


def _names_another_customer(
    name_key: str, entity_keys: set[str], known: Callable[[str], bool]
) -> bool:
    """Whether a name and an entry carry different customer numbers."""
    name, _, etype = name_key.rpartition("|")
    return etype == "Customer" and another_customer(
        name, (key.rpartition("|")[0] for key in entity_keys), known
    )


def _names_another_item(name_key: str, entity_keys: set[str], codes: Set[str]) -> bool:
    """Whether a name and an entry carry the codes of different items (#3235)."""
    name, _, etype = name_key.rpartition("|")
    return etype == "Product" and another_item(
        name, (key.rpartition("|")[0] for key in entity_keys), codes
    )


def _blocker(conn: psycopg.Connection, corrections: Corrections, name_key: str) -> Any:
    """``blocked(entity_id)`` honours never-merge / split pairs (G1), customer
    numbers and item codes."""
    codes = item_codes() if name_key.endswith("|Product") else frozenset()

    def known(number: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM cmap.entity_alias "
            "WHERE entity_type = 'Customer' AND normalized_name = %s",
            (number,),
        ).fetchone() is not None

    cache: dict[str, bool] = {}

    def blocked(entity_id: str) -> bool:
        if entity_id not in cache:
            row = conn.execute(
                "SELECT canonical_name, entity_type FROM cmap.entity WHERE id = %s",
                (entity_id,),
            ).fetchone()
            canonical = entity_key(str(row[0]), str(row[1])) if row else None
            keys = entity_key_sets(conn, [entity_id]).get(entity_id, set())
            cache[entity_id] = corrections.blocks_join(
                name_key, canonical, keys
            ) or _names_another_customer(name_key, keys, known) or _names_another_item(
                name_key, keys, codes
            )
        return cache[entity_id]

    return blocked


# ------------------------------------------------------------------------ judge


def match_question(
    conn: psycopg.Connection | None,
    mention: Mention,
    candidates: list[Candidate],
    *,
    sample_quotes: dict[str, list[str]] | None = None,
) -> MatchQuestion:
    return MatchQuestion(
        mention={
            "name": mention.surface_name,
            "type": mention.entity_type,
            "quote": mention.quote,
            "source_title": mention.source_title,
        },
        candidates=[
            {
                "id": item.id,
                "canonical_name": item.canonical_name,
                "description": item.description or "",
                "sample_quotes": (
                    sample_quotes.get(item.id, [])
                    if sample_quotes is not None
                    else _sample_quotes(conn, item.id)
                ),
            }
            for item in candidates
        ],
    )


def build_judge_prompt(question: MatchQuestion) -> str:
    """The question as the chat models read it."""
    return (
        _cached_prompt(JUDGE_PROMPT_PATH)
        .replace("{{mention_json}}", json.dumps(question.mention, ensure_ascii=False))
        .replace("{{candidates_json}}", json.dumps(question.candidates, ensure_ascii=False))
    )


def _chosen(verdict: dict[str, Any], fresh: list[Candidate]) -> tuple[str | None, str]:
    """The candidate a verdict joins the name to, or None, and its reason."""
    try:
        confidence = float(verdict.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    same_as = verdict.get("same_as")
    sure = confidence >= verdict.get("cutoff", JUDGE_MIN_CONFIDENCE)
    chosen = next((item.id for item in fresh if sure and item.id == same_as), None)
    return chosen, str(verdict.get("reason") or "")


def _judge(
    conn: psycopg.Connection,
    mention: Mention,
    candidates: list[Candidate],
    frontier: _Frontier,
) -> str | None:
    """Ask the judge once about the not-yet-asked candidates; record every verdict.

    An un-evidenced name (the surface never appears in its own quote) is
    rejected before the judge runs: a fabricated name is never merged into a
    real entity (plan step 1.4 adversarial row).
    """
    surface = mention.surface_name.strip()
    if surface and surface not in mention.quote:
        return None
    past = _past_decisions(conn, mention)
    for candidate in candidates:
        if past.get(candidate.id):
            return candidate.id
    fresh = [item for item in candidates if item.id not in past][:JUDGE_MAX_CANDIDATES]
    if not fresh:
        return None
    chosen, reason = _chosen(frontier.judge(match_question(conn, mention, fresh)), fresh)
    for candidate in fresh:
        same = candidate.id == chosen
        conn.execute(
            "INSERT INTO cmap.resolve_decision (mention_id, candidate_entity_id, decided_same, reason) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (mention_id, candidate_entity_id) DO NOTHING",
            (mention.id, candidate.id, same, reason),
        )
    frontier.usage["judge_calls"] = frontier.usage.get("judge_calls", 0) + 1
    return chosen


# --------------------------------------------------------------------- the pass


def resolve_mention(
    conn: psycopg.Connection,
    mention: Mention,
    frontier: _Frontier,
    corrections: Corrections,
) -> tuple[str, str]:
    """Run rules 1–6 for one mention; return ``(rule, entity_id)``.

    G1 corrections steer the pass: a merge pair forces the counterpart's
    entity, and a never-merge / split pair keeps the two names apart on every
    run — a full re-read re-creates entities, so this is re-decided from the
    content keys each time (human corrections win over extraction).
    """
    name_key = mention_key(mention.normalized_name, mention.entity_type)
    partner = corrections.merge_partner(name_key)
    if partner is not None:
        forced = _entity_by_key(conn, partner)
        if forced is not None:
            return "correction", forced
    blocked = _blocker(conn, corrections, name_key)
    entity_id = _by_alias(conn, mention)
    if entity_id is not None and not blocked(entity_id):
        return "alias", entity_id
    entity_id = _by_exact(conn, mention)
    if entity_id is not None and not blocked(entity_id):
        return "exact", entity_id
    entity_id = _by_compact(conn, mention)
    if entity_id is not None and not blocked(entity_id):
        return "compact", entity_id
    name_part = _name_part_candidates(conn, mention)
    if name_part is not None:
        name_part = [item for item in name_part if not blocked(item)]
        if not name_part:
            name_part = None
    if name_part is not None and len(name_part) == 1:
        return "name_part", name_part[0]
    if name_part is not None and len(name_part) > 1:
        chosen = _judge(
            conn,
            mention,
            [
                item
                for item in _nearest(conn, mention, frontier, name_part)
                if not blocked(item.id)
            ],
            frontier,
        )
        if chosen is not None:
            return "judge", chosen
        return "new", _create_entity(conn, mention)
    nearest = [
        item for item in _nearest(conn, mention, frontier) if not blocked(item.id)
    ]
    if (
        nearest
        and nearest[0].cosine >= ASSIGN_COSINE
        and mention.entity_type not in JUDGE_ONLY_TYPES
        and names_overlap(mention.normalized_name, nearest[0].canonical_name)
    ):
        return "embedding", nearest[0].id
    # Spelling-related entities reach the judge whatever their cosine (DFlow /
    # DesignFlow); the name-cosine band fills the remaining seats.
    lexical = _lexical_candidates(conn, mention)
    band = sorted(
        [
            item
            for item in _nearest(conn, mention, frontier, lexical)
            if not blocked(item.id)
        ]
        if lexical
        else [],
        key=lambda item: -item.cosine,
    )
    band_ids = {item.id for item in band}
    band += [
        item
        for item in nearest
        if item.cosine >= JUDGE_COSINE and item.id not in band_ids
    ]
    band = band[:JUDGE_MAX_CANDIDATES]
    if band:
        chosen = _judge(conn, mention, band, frontier)
        if chosen is not None:
            return "judge", chosen
    return "new", _create_entity(conn, mention)


# Names recounted per transaction. Small, so a stopped run loses little work and
# a waiting question gets in between: fifty busy names took up to 46 s (#1920).
REFRESH_COUNTS_BATCH = 10
# One recount at a time: two could write an older count over a newer one.
RECOUNT_LOCK = 1920_0001


def _count_batches(entity_ids: set[str]) -> list[set[str]]:
    ordered = sorted(entity_ids)
    return [
        set(ordered[start : start + REFRESH_COUNTS_BATCH])
        for start in range(0, len(ordered), REFRESH_COUNTS_BATCH)
    ]


def _refresh_counts(conn: psycopg.Connection, entity_ids: set[str]) -> None:
    conn.execute(
        "UPDATE cmap.entity e SET mention_count = c.mentions, source_count = c.sources, "
        "updated_at = now() FROM ("
        "  SELECT m.entity_id, count(*) AS mentions, count(DISTINCT ch.source_id) AS sources "
        "  FROM cmap.mention m JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        "  WHERE m.entity_id = ANY(%s::uuid[]) GROUP BY m.entity_id"
        ") c WHERE e.id = c.entity_id",
        (list(entity_ids),),
    )


def mark_for_recount(conn: psycopg.Connection, entity_ids: set[str]) -> None:
    """Note, in the caller's transaction, that these entities' mentions changed.

    The mark commits with the change, so whatever a recount running meanwhile
    writes, a later one reads the change: a count is never wrong for good.
    """
    conn.execute(
        "INSERT INTO cmap.entity_recount (entity_id) SELECT unnest(%s::uuid[])",
        (sorted(entity_ids),),
    )


def refresh_marked_counts(*, require_complete: bool = False) -> None:
    """Recount marked entities, raising on deferred batches before projection."""
    with get_pool().connection() as conn:
        marked = {
            str(row[0])
            for row in conn.execute(
                "SELECT DISTINCT entity_id FROM cmap.entity_recount"
            ).fetchall()
        }
    for batch in _count_batches(marked):
        with get_pool().connection() as conn:
            conn.execute("SET LOCAL statement_timeout = '10min'")
            try:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (RECOUNT_LOCK,))
                # The marks go first: one made after this statement stays for
                # later. A run that counted while this one waited took its own.
                left = {
                    str(row[0])
                    for row in conn.execute(
                        "DELETE FROM cmap.entity_recount "
                        "WHERE entity_id = ANY(%s::uuid[]) RETURNING entity_id",
                        (list(batch),),
                    ).fetchall()
                }
                if left:
                    _refresh_counts(conn, left)
            except (
                psycopg.errors.QueryCanceled,
                # A merge or clean-up may update the same rows in another order.
                psycopg.errors.DeadlockDetected,
            ) as exc:
                conn.rollback()  # the marks are back, so the next run tries again
                if require_complete:
                    raise
                logger.warning("recount of %d entities stopped: %s", len(batch), exc)


def describe_fields(result: dict[str, Any]) -> tuple[str, str, str]:
    """(description in the evidence language, English companion, Chinese companion).

    The companions exist so the translation sidecar (plan step 1.3) can store
    both languages without a second model call.
    """
    description = str(result.get("description") or "").strip()
    description_en = str(result.get("description_en") or "").strip()
    description_zh = str(result.get("description_zh") or "").strip()
    return description, description_en, description_zh


def _describe_template() -> str:
    return _cached_prompt(DESCRIBE_PROMPT_PATH)


def _commit_chunk_size(frontier: _Frontier) -> int:
    workers = frontier.settings.brain_resolve_judge_workers
    left = frontier.calls_left()
    return max(1, min(workers, left)) if left > 0 else 0


@contextmanager
def _describe_conn(
    conn: psycopg.Connection | None, *, lock: bool = False
) -> Iterator[psycopg.Connection]:
    """Use caller's ``conn``, or borrow a pooled connection (optionally locked)."""
    if conn is not None:
        yield conn
        return
    with get_pool().connection() as pooled:
        if lock:
            try_entity_write_lock(pooled, wait_seconds=float("inf"))
            try:
                yield pooled
            finally:
                release_entity_write_lock(pooled)
        else:
            yield pooled


def _drop_unrewritable(conn: psycopg.Connection, entity_ids: list[str]) -> None:
    """Clear a kept description with nothing left to rewrite it from (#1921).

    It was kept because its source was replaced. No shared quote names the
    entity now, so once the new copy has been processed none will. The caller
    commits.
    """
    dead = [
        row[0]
        for row in conn.execute(
            "UPDATE cmap.entity e SET description = NULL, described_at_count = NULL, "
            "rewrite_sources = NULL "
            "WHERE e.id = ANY(%s::uuid[]) AND e.rewrite_sources IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM cmap.mention m "
            "JOIN cmap.chunk c ON c.id = m.chunk_id "
            "JOIN cmap.source s ON s.id = c.source_id "
            f"WHERE m.entity_id = e.id AND {SHARED_SOURCE_SQL}) "
            # The new copy may still be on its way to naming this entity.
            "AND NOT EXISTS (SELECT 1 FROM cmap.source s "
            f"WHERE s.id = ANY(e.rewrite_sources) AND {SOURCE_OPEN} "
            "AND (s.read_state IN ('queued', 'reading', 'extracting') OR EXISTS ("
            "SELECT 1 FROM cmap.job j "
            "WHERE j.kind IN ('read_source', 'classify_extract', 'relations') "
            "AND j.state IN ('queued', 'running') "
            "AND j.payload->>'source_id' = s.id::text) "
            # Read, but its names are not linked yet.
            "OR EXISTS (SELECT 1 FROM cmap.chunk c "
            "JOIN cmap.mention m ON m.chunk_id = c.id "
            f"WHERE c.source_id = s.id AND {MENTION_DUE}))) "
            "RETURNING e.id::text",
            (entity_ids,),
        ).fetchall()
    ]
    if dead:
        conn.execute(
            "DELETE FROM cmap.translation "
            "WHERE kind = 'entity' AND ref_id = ANY(%s::uuid[])",
            (dead,),
        )


def _describe(  # noqa: C901 - over the limit before the check existed
    conn: psycopg.Connection | None,
    frontier: _Frontier,
    vec_cache: EntityVectorCache | None = None,
    only_marked: bool = False,
    awaited_limit: int | None = None,
) -> int:
    """Rewrite description and canonical name for entities with ≥3 mentions.

    Describes at first threshold (3 mentions) and refreshes when mention count
    doubles, running frontier calls and embeddings in parallel batches outside
    the entity write lock. An entity whose description a withdrawal cleared
    (``described_at_count = 0``) goes first, whatever its mention count, then
    one a current incomplete topic report waits on, then one kept
    from a replaced source (``rewrite_sources``). Only quotes a shared report may
    rest on are read (#1921). ``awaited_limit`` takes only entities topic reports
    wait on, and at most that many.
    """
    with _describe_conn(conn) as rconn:
        # Topic reports only: the company report lists nearly every entity. Two
        # versions: while a build runs, most current reports are still in the last.
        rows = rconn.execute(
            "WITH awaited AS (SELECT DISTINCT unnest(entity_ids) AS awaited_id "
            "FROM cmap.community WHERE level = 0 AND incomplete AND graph_version >= "
            "(SELECT min(newest.v) FROM (SELECT DISTINCT graph_version AS v "
            "FROM cmap.community WHERE level = 0 ORDER BY v DESC LIMIT 2) newest)) "
            "SELECT id::text, entity_type, mention_count, canonical_name, description "
            "FROM cmap.entity LEFT JOIN awaited ON awaited_id = id "
            "WHERE (described_at_count = 0 OR (NOT %s AND (rewrite_sources IS NOT NULL "
            "OR (mention_count >= %s "
            "AND (described_at_count IS NULL OR mention_count >= described_at_count * 2))))) "
            "AND (%s::int IS NULL OR awaited_id IS NOT NULL) "
            "ORDER BY (described_at_count IS NOT DISTINCT FROM 0) DESC, "
            "(awaited_id IS NOT NULL) DESC, (rewrite_sources IS NOT NULL) DESC, id "
            "LIMIT %s",
            (only_marked, DESCRIBE_MIN_MENTIONS, awaited_limit, awaited_limit),
        ).fetchall()
    if not rows:
        return 0
    template = _describe_template()
    written = 0
    offset = 0
    while offset < len(rows):
        chunk_len = _commit_chunk_size(frontier)
        if chunk_len <= 0:
            cap = frontier.cap_reached_error()
            cap.described = written
            raise cap
        chunk = rows[offset : offset + chunk_len]
        offset += len(chunk)
        chunk_ids = [str(r[0]) for r in chunk]
        with _describe_conn(conn) as qconn:
            quote_rows = qconn.execute(
                "SELECT c.cid::text, q.surface_name, q.quote, q.source_id, q.id::text "
                "FROM unnest(%s::uuid[]) AS c(cid) "
                "CROSS JOIN LATERAL ("
                "  SELECT DISTINCT ON (r.quote) r.* FROM ("
                "    SELECT m.id, m.surface_name, m.quote, "
                "    ch.source_id::text AS source_id "
                "    FROM cmap.mention m "
                "    JOIN cmap.chunk ch ON ch.id = m.chunk_id "
                "    JOIN cmap.source s ON s.id = ch.source_id "
                # The limit counts shared mentions only, so a name comes back
                # empty only when it has none. No order: that would read all.
                f"    WHERE m.entity_id = c.cid AND {SHARED_SOURCE_SQL} "
                "    LIMIT %s"
                "  ) r ORDER BY r.quote, r.id"
                ") q",
                (chunk_ids, DESCRIBE_MAX_MENTIONS),
            ).fetchall()
        by_eid: dict[str, list[tuple[str, str]]] = {cid: [] for cid in chunk_ids}
        sources_by_eid: dict[str, set[str]] = {cid: set() for cid in chunk_ids}
        read_mentions: dict[str, set[str]] = {cid: set() for cid in chunk_ids}
        for cid, sname, quote, source_id, mention_id in quote_rows:
            if len(by_eid[str(cid)]) < DESCRIBE_MAX_QUOTES:
                read_mentions[str(cid)].add(mention_id)
            by_eid[str(cid)].append((str(sname), str(quote)))
            sources_by_eid[str(cid)].add(source_id)
        unquoted = [cid for cid in chunk_ids if not by_eid[cid]]
        if unquoted:
            with _describe_conn(conn, lock=True) as wconn:
                _drop_unrewritable(wconn, unquoted)
                wconn.commit()

        prompts: list[tuple[str, str, int, str, str | None, str]] = []
        for eid, etype, mcount, old_name, old_desc in chunk:
            eid_s = str(eid)
            mentions = by_eid.get(eid_s, [])
            if not mentions:
                continue
            # With how often each is used: from a bare list the model took "the best
            # full name", also one that a single document gave to one kind of it (#520).
            used = Counter(s for s, _ in mentions)
            names = dict(sorted(used.items(), key=lambda n: (-n[1], n[0])))
            quotes = "\n".join(f"- {q}" for _, q in mentions[:DESCRIBE_MAX_QUOTES])
            prompt = (
                template.replace("{{entity_type}}", str(etype))
                .replace("{{names_json}}", json.dumps(names, ensure_ascii=False))
                .replace("{{quotes}}", quotes)
            )
            prompts.append(
                (eid_s, str(etype), int(mcount), str(old_name), old_desc, prompt)
            )

        results: list[tuple[str, str, int, str, str | None, dict[str, Any]]] = []
        cap_exc: FrontierCapReached | None = None
        if not prompts:
            continue
        if len(prompts) == 1:
            eid_s, etype, mcount, old_name, old_desc, prompt = prompts[0]
            try:
                results.append(
                    (eid_s, etype, mcount, old_name, old_desc, frontier.ask(prompt))
                )
            except FrontierCapReached as exc:
                cap_exc = exc
            except ResolveError as exc:
                logger.warning("describe skipped for entity %s: %s", eid_s, exc)
        else:
            max_w = min(frontier.settings.brain_resolve_judge_workers, len(prompts))
            with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=max_w) as pool:
                futures = [
                    (
                        item,
                        pool.submit(
                            contextvars.copy_context().run, frontier.ask, item[5]
                        ),
                    )
                    for item in prompts
                ]
                for (eid_s, etype, mcount, old_name, old_desc, _prompt), fut in futures:
                    try:
                        res = fut.result()
                    except FrontierCapReached as exc:
                        if cap_exc is None:
                            cap_exc = exc
                    except ResolveError as exc:
                        logger.warning(
                            "describe skipped for entity %s: %s", eid_s, exc
                        )
                    else:
                        results.append((eid_s, etype, mcount, old_name, old_desc, res))

        if results:
            prepared: list[
                tuple[str, str, int, str, str, str, str, str]
            ] = []
            embed_inputs: list[str] = []
            for eid_s, etype, mcount, old_name, old_desc, res in results:
                name = str(res.get("canonical_name") or "").strip()
                desc, desc_en, desc_zh = describe_fields(res)
                canon_desc = desc_en or desc
                final_name = name or old_name
                final_desc = canon_desc or (old_desc or "")
                prepared.append(
                    (eid_s, etype, mcount, name, canon_desc, desc, desc_zh, final_name)
                )
                embed_inputs.append(f"{final_name} — {final_desc}")

            vectors = embed_texts(
                embed_inputs,
                frontier.settings,
                frontier.usage,
                max_workers=frontier.settings.brain_resolve_embed_workers,
            )
            eids_u = [p[0] for p in prepared]
            names_u = [p[3] for p in prepared]
            descs_u = [p[4] for p in prepared]
            counts_u = [p[2] for p in prepared]
            read_u = ["{" + ",".join(sorted(sources_by_eid[eid])) + "}" for eid in eids_u]
            vecs_u = [vector_literal(v) for v in vectors]

            with _describe_conn(conn, lock=True) as wconn:
                # A withdrawal during the model call makes that text withdrawn
                # text. FOR SHARE waits for one still committing (#1921).
                read_from = sorted(
                    set().union(*(sources_by_eid[eid] for eid in eids_u))
                )
                # A permanently deleted source returns no row at all.
                still_shared = {
                    str(row[0])
                    for row in wconn.execute(
                        "SELECT s.id FROM cmap.source s "
                        f"WHERE s.id = ANY(%s::uuid[]) AND {SHARED_SOURCE_SQL} "
                        "ORDER BY s.id FOR SHARE OF s",
                        (read_from,),
                    ).fetchall()
                }
                # A re-read keeps the source but replaces its quotes (#1152).
                still_quoted = {
                    str(row[0])
                    for row in wconn.execute(
                        "SELECT id FROM cmap.mention WHERE id = ANY(%s::uuid[])",
                        (sorted(set().union(*(read_mentions[eid] for eid in eids_u))),),
                    ).fetchall()
                }
                usable = {
                    eid
                    for eid in eids_u
                    if sources_by_eid[eid] <= still_shared
                    and read_mentions[eid] <= still_quoted
                }
                updated_rows = wconn.execute(
                    "UPDATE cmap.entity AS e SET "
                    "canonical_name = COALESCE(NULLIF(v.name, ''), e.canonical_name), "
                    "description = COALESCE(NULLIF(v.descr, ''), e.description), "
                    # A cleared description coming back is new input to every
                    # report naming the entity: their stamps read this (#1921).
                    "updated_at = CASE WHEN e.described_at_count = 0 AND v.descr <> '' "
                    "THEN now() ELSE e.updated_at END, "
                    # An empty answer leaves a cleared entity waiting.
                    "described_at_count = CASE WHEN e.described_at_count = 0 "
                    "AND v.descr = '' THEN 0 ELSE GREATEST(v.mcount, 1) END, "
                    # The mark goes only when new text is stored.
                    "rewrite_sources = CASE WHEN v.descr = '' "
                    "THEN e.rewrite_sources END, "
                    # The record goes with the text it is of.
                    "description_sources = CASE WHEN v.descr = '' "
                    "THEN e.description_sources ELSE v.read_from::uuid[] END, "
                    "embedding = v.vec "
                    "FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::int[], %s::vector[], "
                    "%s::text[]) "
                    "AS v(id, name, descr, mcount, vec, read_from) "
                    "WHERE e.id = v.id AND v.id = ANY(%s::uuid[]) "
                    "RETURNING e.id::text, e.entity_type, e.described_at_count, "
                    "e.rewrite_sources IS NOT NULL",
                    (eids_u, names_u, descs_u, counts_u, vecs_u, read_u, sorted(usable)),
                ).fetchall()
                for eid_s, _et, _mc, _nm, canon_desc, desc, desc_zh, _fn in prepared:
                    if eid_s not in usable:
                        continue
                    upsert_translation(
                        "entity", eid_s, "description", "en", canon_desc, conn=wconn
                    )
                    if desc_zh:
                        upsert_translation(
                            "entity", eid_s, "description", "zh-CN", desc_zh, conn=wconn
                        )
                    elif detect_language(desc) == "zh":
                        upsert_translation(
                            "entity", eid_s, "description", "zh-CN", desc, conn=wconn
                        )
                    elif canon_desc:
                        wconn.execute(
                            "DELETE FROM cmap.translation WHERE kind = 'entity' "
                            "AND ref_id = %s AND field = 'description' AND lang = 'zh-CN'",
                            (eid_s,),
                        )
                wconn.commit()

            if vec_cache is not None and updated_rows:
                vec_by_id = dict(zip(eids_u, vectors, strict=True))
                cache_entries = []
                for uid, utype, ucount, _ in updated_rows:
                    raw_v = vec_by_id.get(str(uid))
                    if raw_v is not None:
                        arr = np.asarray(raw_v, dtype=np.float32)
                        norm = float(np.linalg.norm(arr))
                        if norm:
                            cache_entries.append(
                                (str(uid), str(utype), ucount, arr / norm)
                            )
                if cache_entries:
                    vec_cache.add_vectors(cache_entries)

            # An empty answer leaves its entity waiting, so it is not progress.
            written += sum(1 for row in updated_rows if row[2] and not row[3])
        if cap_exc is not None:
            cap_exc.described = written
            raise cap_exc
    return written


def _blocker_for(
    corrections: Corrections, name_key: str, index: ResolveIndex
) -> Any:
    """Zero-DB blocking predicate backed by ``ResolveIndex``."""

    def known(number: str) -> bool:
        return index.by_alias("Customer", number) is not None

    name, _, etype = name_key.rpartition("|")
    numbered = etype == "Customer" and bool(customer_numbers([name], known))
    codes = index.item_codes
    coded = etype == "Product" and not codes.isdisjoint(name.split())
    if not (numbered or coded) and not corrections.has_blocking_pair(name_key):
        return lambda _eid: False
    cache: dict[str, bool] = {}

    def blocked(entity_id: str) -> bool:
        if entity_id not in cache:
            meta = index.entity_meta.get(entity_id)
            canonical = entity_key(meta[1], meta[0]) if meta else None
            keys = index.entity_keys.get(entity_id, set())
            cache[entity_id] = corrections.blocks_join(
                name_key, canonical, keys
            ) or _names_another_customer(name_key, keys, known) or _names_another_item(
                name_key, keys, codes
            )
        return cache[entity_id]

    return blocked


def _entity_by_key_in_index(index: ResolveIndex, key: str) -> str | None:
    norm, etype = key.rsplit("|", 1)
    eid = index.by_alias(etype, norm)
    if eid is not None:
        return eid
    for candidate_id, (meta_type, cname, _) in index.entity_meta.items():
        if meta_type == etype and entity_key(cname, etype) == key:
            return candidate_id
    return None


def _try_deterministic_match(
    mention: Mention,
    index: ResolveIndex,
    corrections: Corrections,
    exact_map: dict[tuple[str, str], str],
) -> tuple[str, str] | None:
    """Rules 0–3 (except multi-candidate Person name_part) using in-memory index."""
    name_key = mention_key(mention.normalized_name, mention.entity_type)
    partner = corrections.merge_partner(name_key)
    if partner is not None:
        forced = _entity_by_key_in_index(index, partner)
        if forced is not None:
            return "correction", forced
    blocked = _blocker_for(corrections, name_key, index)
    eid = index.by_alias(mention.entity_type, mention.normalized_name)
    if eid is not None and not blocked(eid):
        return "alias", eid
    eid = exact_map.get((mention.entity_type, mention.normalized_name))
    if eid is not None and not blocked(eid):
        return "exact", eid
    for cand_id in index.by_compact_candidates(
        mention.entity_type, mention.normalized_name
    ):
        if not blocked(cand_id):
            return "compact", cand_id
    if mention.entity_type == "Person" and (
        len(mention.normalized_name.split()) == 1 or is_initials(mention.surface_name)
    ):
        cands = [
            eid
            for eid, cname in index.person_entities
            if name_part_matches(mention.surface_name, mention.normalized_name, cname)
            and not blocked(eid)
        ]
        if len(cands) == 1:
            return "name_part", cands[0]
    return None


def _is_person_part(mention: Mention) -> bool:
    """A first name or initials, which a fuller name may turn out to own."""
    return mention.entity_type == "Person" and (
        len(mention.normalized_name.split()) == 1 or is_initials(mention.surface_name)
    )


def _conflicts_with_wave(
    mention: Mention,
    m_vec: np.ndarray | None,
    wave: list[tuple[Mention, np.ndarray | None]],
) -> bool:
    cm = compact_name(mention.normalized_name)
    m_person_part = mention.entity_type == "Person" and (
        len(mention.normalized_name.split()) == 1 or is_initials(mention.surface_name)
    )
    for peer, p_vec in wave:
        if len(cm) >= LEXICAL_MIN_COMPACT and cm == compact_name(peer.normalized_name):
            return True
        if names_related(mention.normalized_name, peer.normalized_name):
            return True
        if mention.entity_type == "Person":
            if m_person_part and name_part_matches(
                mention.surface_name, mention.normalized_name, peer.surface_name
            ):
                return True
            p_person_part = (
                len(peer.normalized_name.split()) == 1
                or is_initials(peer.surface_name)
            )
            if p_person_part and name_part_matches(
                peer.surface_name, peer.normalized_name, mention.surface_name
            ):
                return True
        if m_vec is not None and p_vec is not None and float(m_vec @ p_vec) >= JUDGE_COSINE:
            return True
    return False


def _commit_wave(
    assignments: list[tuple[Mention, str, str]],
    new_items: list[tuple[Mention, list[Mention]]],
    decision_rows: list[tuple[str, str, bool, str]],
    mention_vecs: dict[str, np.ndarray],
    index: ResolveIndex,
    vec_cache: EntityVectorCache,
    corrections: Corrections,
    touched: set[str],
    stats: dict[str, int],
) -> None:
    """Persist one resolved batch/wave under a short ``ENTITY_WRITE_LOCK``."""
    if not assignments and not new_items and not decision_rows:
        return

    with get_pool().connection() as conn:
        try_entity_write_lock(conn, wait_seconds=float("inf"))
        try:
            # Verify any pre-resolved entity targets still exist (drop_orphaned safety).
            target_ids = sorted({eid for _, _, eid in assignments})
            if target_ids:
                existing = {
                    str(r[0])
                    for r in conn.execute(
                        "SELECT id::text FROM cmap.entity WHERE id = ANY(%s::uuid[])",
                        (target_ids,),
                    ).fetchall()
                }
            else:
                existing = set()

            # A deleted mention must leave no link, record or alias behind. The
            # row lock keeps the rest from being deleted before the commit.
            mention_ids = sorted(
                {a[0].id for a in assignments}
                | {m.id for lead, rest in new_items for m in (lead, *rest)}
            )
            alive = {
                str(r[0])
                for r in conn.execute(
                    "SELECT m.id::text FROM cmap.mention m "
                    "JOIN cmap.chunk c ON c.id = m.chunk_id "
                    "JOIN cmap.source s ON s.id = c.source_id "
                    "WHERE m.id = ANY(%s::uuid[]) "
                    # One interview answer's resolve may have linked it first.
                    "AND m.entity_id IS NULL "
                    # A paper can be closed while the batch runs.
                    f"AND {SOURCE_OPEN} FOR KEY SHARE OF m",
                    (mention_ids,),
                ).fetchall()
            }
            new_items = [
                (group[0], group[1:])
                for lead, rest in new_items
                if (group := [m for m in (lead, *rest) if m.id in alive])
            ]

            # A mention whose target is gone stays unlinked for a later pass.
            kept_assignments = [
                a for a in assignments if a[2] in existing and a[0].id in alive
            ]

            # Re-check cmap.entity_alias for new_items in case another writer added one.
            remaining_new: list[tuple[Mention, list[Mention]]] = []
            if new_items:
                check_pairs = list(
                    {(m.entity_type, m.normalized_name) for m, _ in new_items}
                )
                alias_hits = dict(
                    (
                        (str(r[0]), str(r[1])),
                        str(r[2]),
                    )
                    for r in conn.execute(
                        "SELECT a.entity_type, a.normalized_name, a.entity_id::text "
                        "FROM unnest(%s::text[], %s::text[]) AS q(entity_type, normalized_name) "
                        "JOIN cmap.entity_alias a "
                        "ON a.entity_type = q.entity_type AND a.normalized_name = q.normalized_name",
                        (
                            [p[0] for p in check_pairs],
                            [p[1] for p in check_pairs],
                        ),
                    ).fetchall()
                )
                for leader, followers in new_items:
                    hit = alias_hits.get((leader.entity_type, leader.normalized_name))
                    if hit is not None:
                        name_key = mention_key(
                            leader.normalized_name, leader.entity_type
                        )
                        blocked = _blocker_for(corrections, name_key, index)
                        if not blocked(hit):
                            kept_assignments.append((leader, "alias", hit))
                            for f in followers:
                                kept_assignments.append((f, "alias", hit))
                            continue
                    remaining_new.append((leader, followers))

            if decision_rows:
                conn.execute(
                    "INSERT INTO cmap.resolve_decision "
                    "(mention_id, candidate_entity_id, decided_same, reason) "
                    "SELECT v.mid, v.cid, v.same, v.reason "
                    "FROM unnest(%s::uuid[], %s::uuid[], %s::boolean[], %s::text[]) "
                    "AS v(mid, cid, same, reason) "
                    # Judged outside the lock: either side may be gone by now.
                    "WHERE EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = v.cid) "
                    "AND EXISTS (SELECT 1 FROM cmap.mention m WHERE m.id = v.mid) "
                    "ON CONFLICT (mention_id, candidate_entity_id) DO NOTHING",
                    (
                        [d[0] for d in decision_rows],
                        [d[1] for d in decision_rows],
                        [d[2] for d in decision_rows],
                        [d[3] for d in decision_rows],
                    ),
                )

            created_meta: list[tuple[Mention, list[Mention], str, str, str, Any]] = []
            if remaining_new:
                ords = list(range(len(remaining_new)))
                etypes = [m.entity_type for m, _ in remaining_new]
                cnames = [
                    (
                        m.surface_name.strip()
                        if m.entity_type == "Person"
                        else title_case(m.surface_name.strip())
                    )
                    for m, _ in remaining_new
                ]
                descs = [m.description or m.quote for m, _ in remaining_new]
                mids = [m.id for m, _ in remaining_new]
                inserted = conn.execute(
                    "INSERT INTO cmap.entity (entity_type, canonical_name, description, embedding, "
                    "description_sources) "
                    "SELECT q.entity_type, q.canonical_name, q.description, m.embedding, "
                    "CASE WHEN c.id IS NOT NULL THEN ARRAY[c.source_id] END "
                    "FROM unnest(%s::int[], %s::text[], %s::text[], %s::text[], %s::uuid[]) "
                    "AS q(ord, entity_type, canonical_name, description, mention_id) "
                    "LEFT JOIN cmap.mention m ON m.id = q.mention_id "
                    "LEFT JOIN cmap.chunk c ON c.id = m.chunk_id "
                    "ORDER BY q.ord "
                    "RETURNING id::text, described_at_count",
                    (ords, etypes, cnames, descs, mids),
                ).fetchall()
                for (leader, followers), cname, desc, (new_id, dcount) in zip(
                    remaining_new, cnames, descs, inserted, strict=True
                ):
                    new_id_s = str(new_id)
                    kept_assignments.append((leader, "new", new_id_s))
                    for f in followers:
                        kept_assignments.append((f, "alias", new_id_s))
                    created_meta.append(
                        (leader, followers, new_id_s, cname, desc, dcount)
                    )

            if kept_assignments:
                conn.execute(
                    "UPDATE cmap.mention AS m "
                    "SET entity_id = v.entity_id, waits_since = NULL "
                    "FROM unnest(%s::uuid[], %s::uuid[]) AS v(id, entity_id) "
                    "WHERE m.id = v.id AND m.entity_id IS NULL",
                    (
                        [m.id for m, _, _ in kept_assignments],
                        [eid for _, _, eid in kept_assignments],
                    ),
                )
                alias_dedup: dict[tuple[str, str], str] = {}
                for m, _, eid in kept_assignments:
                    if m.normalized_name:
                        alias_dedup.setdefault(
                            (m.entity_type, m.normalized_name), eid
                        )
                if alias_dedup:
                    a_eids: list[str] = []
                    a_types: list[str] = []
                    a_norms: list[str] = []
                    a_langs: list[str] = []
                    for (etype, norm), eid in alias_dedup.items():
                        lang = "zh-CN" if detect_language(norm) == "zh" else "en"
                        a_eids.append(eid)
                        a_types.append(etype)
                        a_norms.append(norm)
                        a_langs.append(lang)
                    conn.execute(
                        "INSERT INTO cmap.entity_alias "
                        "(entity_id, entity_type, normalized_name, lang, source) "
                        "SELECT v.entity_id, v.entity_type, v.normalized_name, v.lang, 'resolve' "
                        "FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::text[]) "
                        "AS v(entity_id, entity_type, normalized_name, lang) "
                        "ON CONFLICT (entity_type, normalized_name) DO NOTHING",
                        (a_eids, a_types, a_norms, a_langs),
                    )
                mark_for_recount(conn, {eid for _, _, eid in kept_assignments})
            conn.commit()
        finally:
            release_entity_write_lock(conn)

    # Update in-memory caches and stats only after commit succeeded.
    vec_entries: list[tuple[str, str, Any, np.ndarray]] = []
    for leader, _followers, new_id_s, cname, desc, dcount in created_meta:
        index.add_entity(new_id_s, leader.entity_type, cname, desc)
        mvec = mention_vecs.get(leader.id)
        if mvec is not None:
            vec_entries.append((new_id_s, leader.entity_type, dcount, mvec))
    if vec_entries:
        vec_cache.add_vectors(vec_entries)

    for m, rule, eid in kept_assignments:
        touched.add(eid)
        stats[rule] = stats.get(rule, 0) + 1
        index.add_alias(eid, m.entity_type, m.normalized_name)


def _score_wave_candidates(
    mentions: list[Mention],
    cand_lists: list[list[str]],
    frontier: _Frontier,
    index: ResolveIndex,
) -> list[list[Candidate]]:
    """Compute name-only cosine scores for every mention's candidate IDs in one batch."""
    all_names: list[str] = []
    for m, cids in zip(mentions, cand_lists, strict=True):
        if not cids:
            continue
        all_names.append(m.surface_name.strip())
        for cid in cids:
            meta = index.entity_meta.get(cid)
            if meta is not None:
                all_names.append(meta[1])
    if not all_names:
        return [[] for _ in mentions]

    frontier.name_vectors_for(all_names)
    with frontier._lock:
        vec_map = {
            n: np.asarray(frontier.name_vectors[n], dtype=np.float32)
            for n in dict.fromkeys(all_names)
        }
    norm_map: dict[str, np.ndarray] = {}
    for n, v in vec_map.items():
        norm = float(np.linalg.norm(v))
        norm_map[n] = (v / norm) if norm else v

    out: list[list[Candidate]] = []
    for m, cids in zip(mentions, cand_lists, strict=True):
        if not cids:
            out.append([])
            continue
        mv = norm_map[m.surface_name.strip()]
        m_zero = not float(np.linalg.norm(mv))
        scored: list[Candidate] = []
        for cid in cids:
            meta = index.entity_meta.get(cid)
            if meta is None:
                continue
            _, cname, desc = meta
            cv = norm_map[cname]
            cos = 0.0 if (m_zero or not float(np.linalg.norm(cv))) else float(mv @ cv)
            scored.append(Candidate(id=cid, canonical_name=cname, description=desc, cosine=cos))
        scored.sort(key=lambda item: -item.cosine)
        out.append(scored)
    return out


def _resolve_batch(  # noqa: C901 - over the limit before the check existed
    cfg: Settings,
    frontier: _Frontier,
    stats: dict[str, int],
    corrections: Corrections,
    limit: int,
) -> int:
    """Resolve up to ``limit`` mentions using in-memory indexing and parallel waves."""
    with get_pool().connection() as conn:
        mentions = _load_unresolved(conn, limit=limit)
    loaded = len(mentions)
    if not mentions:
        return 0
    mentions = _without_unclear_numbers(mentions, corrections, stats)
    codes = item_codes()
    with get_pool().connection() as conn:
        index = ResolveIndex.load(conn)
        index.item_codes = codes

        # Phase 2: deterministic fast-path (Rule 0 correction, Rule 1 alias, batched Rule 2 exact).
        phase2_pairs = list(
            {
                (m.entity_type, m.normalized_name)
                for m in mentions
                if m.normalized_name
                and (
                    (m.entity_type, m.normalized_name) not in index.alias_map
                    or corrections.has_blocking_pair(
                        mention_key(m.normalized_name, m.entity_type)
                    )
                )
            }
        )
        exact_map: dict[tuple[str, str], str] = {}
        if phase2_pairs:
            rows = conn.execute(
                "SELECT q.entity_type, q.normalized_name, m.entity_id::text "
                "FROM unnest(%s::text[], %s::text[]) AS q(entity_type, normalized_name) "
                "CROSS JOIN LATERAL ("
                "  SELECT entity_id "
                "  FROM cmap.mention "
                "  WHERE entity_type = q.entity_type "
                "    AND normalized_name = q.normalized_name "
                "    AND entity_id IS NOT NULL "
                "  LIMIT 1"
                ") m",
                ([p[0] for p in phase2_pairs], [p[1] for p in phase2_pairs]),
            ).fetchall()
            exact_map = {(str(r[0]), str(r[1])): str(r[2]) for r in rows}

    vec_cache = get_entity_vector_cache(cfg)
    touched: set[str] = set()
    try:
        deterministic: list[tuple[Mention, str, str]] = []
        remaining: list[Mention] = []
        for m in mentions:
            hit = _try_deterministic_match(m, index, corrections, exact_map)
            # A first name matches one known person only until this batch adds
            # another, so it waits for the fuller names (#1152).
            if hit is not None and hit[0] != "name_part":
                rule, eid = hit
                deterministic.append((m, rule, eid))
            else:
                remaining.append(m)

        # Commit deterministic matches in bounded chunks under short lock holds.
        for start in range(0, len(deterministic), 1000):
            _commit_wave(
                deterministic[start : start + 1000],
                [],
                [],
                {},
                index,
                vec_cache,
                corrections,
                touched,
                stats,
            )

        corrected = _corrected_names(corrections)
        aside = set_rare_aside(
            [
                (m.id, m.entity_type, m.normalized_name)
                for m in remaining
                if (m.entity_type, m.normalized_name) not in corrected
            ]
        )
        stats["set_aside"] = stats.get("set_aside", 0) + len(aside)
        remaining = [m for m in remaining if m.id not in aside]
        if not remaining:
            return loaded

        # Only now: the names above are linked before a load that can be long.
        with vec_cache.load_lock, get_pool().connection() as conn:
            vec_cache.sync(conn, index.entity_vector_version)

        # Phase 3: intra-batch deduplication by (entity_type, normalized_name).
        work_items: list[tuple[Mention, list[Mention]]] = []
        grouped: dict[tuple[str, str], int] = {}
        for m in remaining:
            name_key = mention_key(m.normalized_name, m.entity_type)
            can_group = (
                bool(m.normalized_name)
                and not corrections.has_blocking_pair(name_key)
                and corrections.merge_partner(name_key) is None
            )
            gkey = (m.entity_type, m.normalized_name)
            if can_group and gkey in grouped:
                work_items[grouped[gkey]][1].append(m)
            else:
                idx = len(work_items)
                work_items.append((m, []))
                if can_group:
                    grouped[gkey] = idx

        # Phase 4: conflict-free parallel waves packed across entity types.
        emb_ids = [m.id for m, _ in work_items if m.has_embedding]
        mention_vecs: dict[str, np.ndarray] = {}
        if emb_ids:
            with get_pool().connection() as conn:
                mention_vecs = fetch_mention_vectors(conn, emb_ids)

        type_counts: dict[str, int] = {}
        for leader, _ in work_items:
            type_counts[leader.entity_type] = (
                type_counts.get(leader.entity_type, 0) + 1
            )

        conflict_names = list(
            dict.fromkeys(
                m.surface_name.strip()
                for m, _ in work_items
                if m.surface_name.strip()
                and type_counts[m.entity_type] >= 2
                and (index.entity_count(m.entity_type) + type_counts[m.entity_type])
                >= SHORTLIST_K * 2
            )
        )
        leader_name_vecs: dict[str, np.ndarray] = {}
        if conflict_names:
            raw_name_vecs = frontier.name_vectors_for(conflict_names)
            for name, raw_v in zip(conflict_names, raw_name_vecs, strict=True):
                arr = np.asarray(raw_v, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                leader_name_vecs[name] = (arr / norm) if norm else arr

        short_names = [w for w in work_items if _is_person_part(w[0])]
        pending = [w for w in work_items if not _is_person_part(w[0])]
        while pending or short_names:
            if not pending:
                pending, short_names = short_names, []
            # #1920: between waves nothing is held (each wave writes on its own
            # connection, under its own lock), so a question goes first here.
            pause_job_thread()
            wave: list[tuple[Mention, list[Mention]]] = []
            wave_by_type: dict[str, list[tuple[Mention, np.ndarray | None]]] = {}
            wave_keys: set[str] = set()
            next_pending: list[tuple[Mention, list[Mention]]] = []
            for leader, followers in pending:
                if len(wave) >= cfg.brain_resolve_wave_size:
                    next_pending.append((leader, followers))
                    continue
                et = leader.entity_type
                name_key = mention_key(leader.normalized_name, et)
                # Resolve the second name against the aliases committed by the first.
                if corrections.pairs and any(
                    frozenset({name_key, peer_key}) in corrections.pairs
                    for peer_key in wave_keys
                ):
                    next_pending.append((leader, followers))
                    continue
                peers = wave_by_type.get(et, ())
                if index.entity_count(et) < SHORTLIST_K * 2:
                    if peers:
                        next_pending.append((leader, followers))
                        continue
                    cvec = None
                else:
                    cvec = leader_name_vecs.get(leader.surface_name.strip())
                    if cvec is None:
                        cvec = mention_vecs.get(leader.id)
                    if peers and _conflicts_with_wave(leader, cvec, list(peers)):
                        next_pending.append((leader, followers))
                        continue
                wave.append((leader, followers))
                wave_keys.add(name_key)
                wave_by_type.setdefault(et, []).append((leader, cvec))
            pending = next_pending

            # Step 1: re-check index against entities created in earlier waves.
            wave_assignments: list[tuple[Mention, str, str]] = []
            wave_new: list[tuple[Mention, list[Mention]]] = []
            wave_decisions: list[tuple[str, str, bool, str]] = []
            unresolved_wave: list[tuple[Mention, list[Mention]]] = []
            for leader, followers in wave:
                hit = _try_deterministic_match(leader, index, corrections, {})
                if hit is not None:
                    rule, eid = hit
                    wave_assignments.append((leader, rule, eid))
                    for f in followers:
                        wave_assignments.append((f, "alias", eid))
                else:
                    unresolved_wave.append((leader, followers))

            cap_exc: Exception | None = None
            if unresolved_wave:
                # Step 2: shortlist + lexical + multi-candidate Person name_part.
                name_part_items: list[tuple[Mention, list[Mention], list[str]]] = []
                regular_items: list[tuple[Mention, list[Mention]]] = []
                for leader, followers in unresolved_wave:
                    name_key = mention_key(leader.normalized_name, leader.entity_type)
                    blocked = _blocker_for(corrections, name_key, index)
                    np_cands: list[str] = []
                    if leader.entity_type == "Person" and (
                        len(leader.normalized_name.split()) == 1
                        or is_initials(leader.surface_name)
                    ):
                        np_cands = [
                            eid
                            for eid, cname in index.person_entities
                            if name_part_matches(
                                leader.surface_name, leader.normalized_name, cname
                            )
                            and not blocked(eid)
                        ]
                    if len(np_cands) > 1:
                        name_part_items.append((leader, followers, np_cands))
                    else:
                        regular_items.append((leader, followers))

                # Vector shortlist per entity_type for regular items with stored embeddings.
                vec_by_type: dict[str, tuple[list[int], list[np.ndarray]]] = {}
                for pos, (leader, _) in enumerate(regular_items):
                    mv = mention_vecs.get(leader.id)
                    if mv is not None:
                        bucket = vec_by_type.setdefault(
                            leader.entity_type, ([], [])
                        )
                        bucket[0].append(pos)
                        bucket[1].append(mv)
                shortlists_by_pos: dict[int, list[str]] = {}
                for vec_etype, (v_positions, v_rows) in vec_by_type.items():
                    batch_shortlists = vec_cache.shortlist_batch(
                        vec_etype, np.stack(v_rows, axis=0), SHORTLIST_K
                    )
                    for pos, cids in zip(
                        v_positions, batch_shortlists, strict=True
                    ):
                        shortlists_by_pos[pos] = cids

                # Score name_part_items and regular_items via batched name_vectors_for.
                score_mentions: list[Mention] = []
                score_cand_lists: list[list[str]] = []
                regular_meta: list[tuple[list[str], list[str], Any]] = []

                for leader, _, np_cands in name_part_items:
                    score_mentions.append(leader)
                    score_cand_lists.append(np_cands)

                for pos, (leader, _) in enumerate(regular_items):
                    name_key = mention_key(leader.normalized_name, leader.entity_type)
                    blocked = _blocker_for(corrections, name_key, index)
                    raw_short = [
                        cid
                        for cid in shortlists_by_pos.get(pos, [])
                        if not blocked(cid)
                    ]
                    raw_lex = [
                        cid
                        for cid in index.lexical_candidates(
                            leader.entity_type,
                            leader.normalized_name,
                            names_related,
                        )
                        if not blocked(cid)
                    ]
                    regular_meta.append((raw_short, raw_lex, blocked))
                    union_cids = list(dict.fromkeys([*raw_short, *raw_lex]))
                    score_mentions.append(leader)
                    score_cand_lists.append(union_cids)

                scored_all = _score_wave_candidates(
                    score_mentions, score_cand_lists, frontier, index
                )

                needs_judge: list[
                    tuple[Mention, list[Mention], list[Candidate]]
                ] = []
                # Unpack name_part_items first.
                for (leader, followers, _), cands in zip(
                    name_part_items, scored_all[: len(name_part_items)], strict=True
                ):
                    surface = leader.surface_name.strip()
                    if cands and not (surface and surface not in leader.quote):
                        needs_judge.append((leader, followers, cands))
                    else:
                        wave_new.append((leader, followers))

                # Unpack regular_items.
                reg_scored = scored_all[len(name_part_items) :]
                for (leader, followers), (raw_short, raw_lex, _), all_scored in zip(
                    regular_items, regular_meta, reg_scored, strict=True
                ):
                    by_id = {c.id: c for c in all_scored}
                    nearest = sorted(
                        [by_id[cid] for cid in raw_short if cid in by_id],
                        key=lambda item: -item.cosine,
                    )[:EMBED_TOP_K]
                    if (
                        nearest
                        and nearest[0].cosine >= ASSIGN_COSINE
                        and leader.entity_type not in JUDGE_ONLY_TYPES
                        and names_overlap(
                            leader.normalized_name, nearest[0].canonical_name
                        )
                    ):
                        eid = nearest[0].id
                        wave_assignments.append((leader, "embedding", eid))
                        for f in followers:
                            wave_assignments.append((f, "alias", eid))
                        continue

                    band = sorted(
                        [by_id[cid] for cid in raw_lex if cid in by_id],
                        key=lambda item: -item.cosine,
                    )
                    band_ids = {item.id for item in band}
                    band += [
                        item
                        for item in nearest
                        if item.cosine >= JUDGE_COSINE and item.id not in band_ids
                    ]
                    band = band[:JUDGE_MAX_CANDIDATES]
                    surface = leader.surface_name.strip()
                    if band and not (surface and surface not in leader.quote):
                        needs_judge.append((leader, followers, band))
                    else:
                        wave_new.append((leader, followers))

                # Step 4: batch-fetch past decisions & candidate quotes, then parallel judge.
                if needs_judge:
                    judge_mids = [m.id for m, _, _ in needs_judge]
                    cand_ids_needed = sorted(
                        {c.id for _, _, cands in needs_judge for c in cands}
                    )
                    with get_pool().connection() as jconn:
                        past_rows = jconn.execute(
                            "SELECT mention_id::text, candidate_entity_id::text, decided_same "
                            "FROM cmap.resolve_decision WHERE mention_id = ANY(%s::uuid[])",
                            (judge_mids,),
                        ).fetchall()
                        quote_rows = (
                            jconn.execute(
                                "SELECT c.cid::text, q.quote "
                                "FROM unnest(%s::uuid[]) AS c(cid) "
                                "CROSS JOIN LATERAL ("
                                # Unsorted, as in _sample_quotes.
                                "  SELECT quote FROM cmap.mention "
                                "  WHERE entity_id = c.cid LIMIT %s"
                                ") q",
                                (cand_ids_needed, CANDIDATE_SAMPLE_QUOTES),
                            ).fetchall()
                            if cand_ids_needed
                            else []
                        )
                    past_by_mid: dict[str, dict[str, bool]] = {
                        mid: {} for mid in judge_mids
                    }
                    for mid, cid, same in past_rows:
                        past_by_mid[str(mid)][str(cid)] = bool(same)
                    quotes_by_cid: dict[str, list[str]] = {
                        cid: [] for cid in cand_ids_needed
                    }
                    for cid, qtext in quote_rows:
                        quotes_by_cid[str(cid)].append(str(qtext))

                    to_judge: list[
                        tuple[Mention, list[Mention], list[Candidate], MatchQuestion]
                    ] = []
                    for leader, followers, band in needs_judge:
                        past = past_by_mid.get(leader.id, {})
                        prior_hit = next(
                            (c.id for c in band if past.get(c.id)), None
                        )
                        if prior_hit is not None:
                            wave_assignments.append((leader, "judge", prior_hit))
                            for f in followers:
                                wave_assignments.append((f, "alias", prior_hit))
                            continue
                        fresh = [
                            c for c in band if c.id not in past
                        ][:JUDGE_MAX_CANDIDATES]
                        if not fresh:
                            wave_new.append((leader, followers))
                            continue
                        question = match_question(
                            None,
                            leader,
                            fresh,
                            sample_quotes=quotes_by_cid,
                        )
                        to_judge.append((leader, followers, fresh, question))

                    if to_judge:
                        left = frontier.calls_left()
                        if left <= 0:
                            cap_exc = frontier.cap_reached_error()
                            to_judge = []
                        elif len(to_judge) > left:
                            cap_exc = frontier.cap_reached_error()
                            to_judge = to_judge[:left]

                    if to_judge:
                        verdicts: list[
                            tuple[
                                Mention,
                                list[Mention],
                                list[Candidate],
                                dict[str, Any],
                            ]
                        ] = []
                        if len(to_judge) == 1:
                            leader, followers, fresh, question = to_judge[0]
                            try:
                                verdicts.append(
                                    (
                                        leader,
                                        followers,
                                        fresh,
                                        frontier.judge(question),
                                    )
                                )
                            except FrontierCapReached as exc:
                                cap_exc = exc
                        else:
                            max_jw = min(
                                cfg.brain_resolve_judge_workers, len(to_judge)
                            )
                            with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=max_jw) as pool:
                                futs = [
                                    (
                                        item,
                                        pool.submit(
                                            contextvars.copy_context().run,
                                            frontier.judge,
                                            item[3],
                                        ),
                                    )
                                    for item in to_judge
                                ]
                                for (leader, followers, fresh, _p), fut in futs:
                                    try:
                                        verdicts.append(
                                            (leader, followers, fresh, fut.result())
                                        )
                                    # Keep the answers already paid for.
                                    except (ResolveError, httpx.HTTPError) as exc:
                                        if cap_exc is None:
                                            cap_exc = exc

                        for leader, followers, fresh, verdict in verdicts:
                            chosen, reason = _chosen(verdict, fresh)
                            for candidate in fresh:
                                wave_decisions.append(
                                    (leader.id, candidate.id, candidate.id == chosen, reason)
                                )
                            with frontier._lock:
                                frontier.usage["judge_calls"] = (
                                    frontier.usage.get("judge_calls", 0) + 1
                                )
                            if chosen is not None:
                                wave_assignments.append((leader, "judge", chosen))
                                for f in followers:
                                    wave_assignments.append((f, "alias", chosen))
                            else:
                                wave_new.append((leader, followers))

            _commit_wave(
                wave_assignments,
                wave_new,
                wave_decisions,
                mention_vecs,
                index,
                vec_cache,
                corrections,
                touched,
                stats,
            )
            if cap_exc is not None:
                raise cap_exc
    finally:
        refresh_marked_counts()
    return loaded


def _resolve_loop(
    conn: psycopg.Connection,
    frontier: _Frontier,
    stats: dict[str, int],
    corrections: Any,
    source_id: str | None = None,
    limit: int | None = None,
) -> int:
    touched: set[str] = set()
    loaded = 0
    try:
        mentions = _load_unresolved(conn, source_id, limit)
        loaded = len(mentions)
        mentions = _without_unclear_numbers(mentions, corrections, stats)
        slow_in_a_row = 0
        # The caller holds the entity lock throughout: handing it over mid-way
        # let another writer delete mentions this list still names (#1136).
        for mention in mentions:
            try:
                rule, entity_id = resolve_mention(conn, mention, frontier, corrections)
            except psycopg.errors.QueryCanceled:
                # On a disk-bound database one candidate lookup can pass the
                # statement timeout; skip that mention (the next run retries
                # it) instead of failing the whole batch (2026-12-08).
                conn.rollback()
                stats["skipped_slow"] = stats.get("skipped_slow", 0) + 1
                slow_in_a_row += 1
                if slow_in_a_row >= RESOLVE_MAX_SLOW_IN_A_ROW:
                    raise
                continue
            slow_in_a_row = 0
            _assign(conn, mention, entity_id, touched)
            conn.commit()
            stats[rule] = stats.get(rule, 0) + 1
    finally:
        # Each assignment left its mark; the caller holds the entity lock, so
        # the counting itself waits for the next recount.
        conn.rollback()
    return loaded


def run_resolve(
    settings: Settings | None = None, *, walk_first: bool = True
) -> dict[str, int]:
    """Resolve every unresolved mention; return counts per rule plus usage."""
    cfg = settings if settings is not None else get_settings()
    frontier = _Frontier(cfg)
    stats: dict[str, int] = {}
    with get_pool().connection() as conn:
        corrections = load_corrections(conn)
        _resume_corrected_names(conn, corrections)
    if release_told_numbers():
        _walk_after.clear()  # they may be behind the batch's saved source
    vec_cache = get_entity_vector_cache(cfg)
    walked = dict(_walk_after)
    # A walk a restart cut short goes on first: a batch can take longer than the
    # time to the next release, and the walk behind it then never moved (#768).
    if not _known_after:
        _load_known_after()
    written = 0
    model_errors = (ResolveError, embed_mod.EmbedError, httpx.HTTPError)
    if _known_after:
        try:
            written = _describe(
                None,
                frontier,
                vec_cache=vec_cache,
                only_marked=True,
                awaited_limit=DESCRIBE_BEFORE_WALK,
            )
        except model_errors as exc:
            # The walk needs no model, so it goes on (#768).
            logger.warning("resolve: descriptions before the walk stopped: %s", exc)
    walk_open = walk_first and bool(_known_after)
    if walk_open:
        _link_known_names(corrections, vec_cache, stats)
    try:
        loaded = _resolve_batch(
            cfg, frontier, stats, corrections, limit=RESOLVE_BATCH_MENTIONS
        )
    except BaseException as exc:
        # The retry must take the failed batch again, not walk past it.
        _walk_after.clear()
        _walk_after.update(walked)
        # Known names need no model: a refused call must not stop them (#768).
        if isinstance(exc, model_errors) and not walk_open:
            _link_known_names(corrections, vec_cache, stats)
            logger.info("resolve: the model failed; stats=%s", stats)
        raise
    full_batch = loaded >= RESOLVE_BATCH_MENTIONS
    if not walk_open and (full_batch or _known_after):
        _link_known_names(corrections, vec_cache, stats)
    # Finish a timed-out walk even when the last batch was short.
    stats["more_pending"] = int(full_batch or bool(_known_after))
    if rare_names_may_wait():
        _link_waiting_names(corrections, vec_cache, stats)
    try:
        # A name is described again whenever its mentions double, so while known
        # names are still being linked only texts marked for rewriting are due.
        stats["described"] = _describe(
            None, frontier, vec_cache=vec_cache, only_marked=bool(_known_after)
        )
    except FrontierCapReached as exc:
        stats["described"] = exc.described
        # The names are linked and what was described is saved. Failing here also
        # stopped the steps below and the next batch (#1920); the next run goes on.
        stats["descriptions_left"] = 1
    stats["described"] += written
    with get_pool().connection() as conn:
        # The write phase never interleaves with drop_orphaned (#604 Step 4).
        try_entity_write_lock(conn, wait_seconds=float("inf"))
        try:
            # G1: a rename correction wins over the describer's rewrite and over
            # whatever names extraction produced (human corrections always win).
            stats["renamed"] = apply_renames(conn, corrections)
            # G2: entity-level edits (type change, alias add/remove) win the same way.
            stats["entity_edited"] = apply_entity_edits(conn, corrections)
            # #768 Step 3.1: lift Person entities onto durable Roles (zero LLM).
            from brain.resolve.roles import lift_person_roles

            lifted = lift_person_roles(conn)
            stats["roles_lifted"] = lifted["inserted"] + lifted["changed"]
            stats["role_steps_relifted"] = lifted["steps_relifted"]
            # #768 Step 3.3: deterministic bi-temporal expiry (zero LLM).
            from brain.resolve.bitemporal import expire_exclusive_relations

            stats["relations_expired"] = expire_exclusive_relations(conn)["expired"]
            conn.commit()
        finally:
            release_entity_write_lock(conn)
    stats["names_waiting"] = waiting_count()
    stats.update(frontier.usage)
    return stats


SOURCE_RESOLVE_LOCK_WAIT_SECONDS = 30.0


def resolve_source(
    source_id: str, settings: Settings | None = None
) -> dict[str, int] | None:
    """Resolve one source's mentions before its interview reply (#604 L4).

    No describing, renames or entity edits: the normal ``resolve`` job does
    those later. ``None`` when the lock stayed busy; the reply then proceeds
    at mention level rather than keeping the employee waiting.
    """
    cfg = settings if settings is not None else get_settings()
    frontier = _Frontier(cfg)
    stats: dict[str, int] = {}
    with get_pool().connection() as conn:
        if not try_entity_write_lock(conn, SOURCE_RESOLVE_LOCK_WAIT_SECONDS):
            return None
        try:
            _resolve_loop(conn, frontier, stats, load_corrections(conn), source_id)
        finally:
            release_entity_write_lock(conn)
    stats.update(frontier.usage)
    return stats


def handle_resolve(job: dict[str, Any]) -> None:
    """Job ``resolve``: incremental whole-corpus entity resolution."""
    if (job.get("payload") or {}).get("mode") == "count_repairs":
        from brain.resolve.repair import handle_count_repairs

        handle_count_repairs(job)
        return
    # A run that was cut short counts as a try, so the next one starts with the
    # other part: neither known nor new names can be cut off every time (#768).
    stats = run_resolve(walk_first=int(job.get("attempts") or 1) % 2 == 1)
    job_id = job.get("id")
    reports_now = False
    if job_id is not None:
        with get_pool().connection() as conn:
            row = conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) "
                "WHERE id = %s RETURNING payload ? 'reports_now'",
                (json.dumps(stats), job_id),
            ).fetchone()
            reports_now = bool(row and row[0])
            conn.commit()
    logger.info("resolve stats=%s", stats)
    # A run that described nothing would only spend the same calls again (#2248).
    if stats.get("more_pending") or (
        stats.get("descriptions_left") and stats.get("described")
    ):
        with get_pool().connection() as conn:
            conn.execute(
                "INSERT INTO cmap.job (kind, payload) SELECT 'resolve', '{}'::jsonb "
                "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'resolve' "
                "AND state = 'queued' AND payload->>'mode' IS DISTINCT FROM 'count_repairs')"
            )
            conn.commit()
    _enqueue_project(reports_now)
    _enqueue_function_assign()


def _enqueue_project(reports_now: bool = False) -> None:
    """Queue one whole-corpus ``project`` job (step 7) unless one is waiting.

    ``reports_now``: an admin asked, so its reports do not wait for the night.
    """
    payload = json.dumps({"reports_now": True} if reports_now else {})
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'project', %s::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'project' AND state = 'queued')",
            (payload,),
        )
        if reports_now:
            conn.execute(
                "UPDATE cmap.job SET payload = payload || %s::jsonb "
                "WHERE kind = 'project' AND state = 'queued'",
                (payload,),
            )
        conn.commit()


def _enqueue_function_assign() -> None:
    """Queue one ``function_assign`` job (repair C2) unless one is waiting."""
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'function_assign', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'function_assign' AND state = 'queued')"
        )
        conn.commit()
