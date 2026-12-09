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

import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import httpx
import psycopg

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
    yield_entity_write_lock,
)
from brain.embed import embed_texts, vector_literal
from brain.extract.relations import DEFAULT_MAX_FRONTIER_CALLS, _complete_items
from brain.lang import detect_language
from brain.llm import post_chat_with_rescue
from brain.seats import stage_model
from brain.text_util import simplified_fold
from brain.translate import upsert_translation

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
CANDIDATE_SAMPLE_QUOTES = 2
MAX_TOKENS = 4000
# Community reports (L0/L1/L2) are the longest frontier outputs; the company
# report with its Top-10 section ran past 4,000 tokens on most stage-6
# candidates (#347), so the reports seat gets its own budget.
STAGE_MAX_TOKENS: dict[str, int] = {"reports": 12000}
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


def prompt_hash(path: Path) -> str:
    """Hash of one prompt file (plan §8: prompts are versioned by hash)."""
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def _post_chat(
    messages: list[dict[str, Any]],
    settings: Settings,
    max_tokens: int = MAX_TOKENS,
) -> dict[str, Any]:
    """POST one frontier chat-completions request in JSON mode."""
    if settings.brain_frontier_model is None:
        raise ResolveError("BRAIN_FRONTIER_MODEL is not set")
    return post_chat_with_rescue(
        {
            "model": settings.brain_frontier_model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        },
        settings=settings,
        timeout=120.0,
        error_cls=ResolveError,
        label="frontier resolve",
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
        self.settings = settings.model_copy(
            update={"brain_frontier_model": stage_model(settings, stage)}
        )
        self.max_tokens = STAGE_MAX_TOKENS.get(stage, MAX_TOKENS)
        self.usage: dict[str, int] = {}
        self.name_vectors: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def name_vectors_for(self, names: list[str]) -> list[list[float]]:
        """Name-only embeddings, embedding each distinct name once per job."""
        missing = list(dict.fromkeys(n for n in names if n not in self.name_vectors))
        if missing:
            vectors = embed_names(missing, self.settings, self.usage)
            self.name_vectors.update(zip(missing, vectors, strict=True))
        return [self.name_vectors[n] for n in names]

    def calls_left(self) -> int:
        """Frontier calls still allowed under the per-job cap."""
        cap = self.settings.brain_max_frontier_calls_per_job
        if cap is None:
            cap = DEFAULT_MAX_FRONTIER_CALLS
        with self._lock:
            return max(cap - self.usage.get("frontier_calls", 0), 0)

    def ask(self, prompt: str) -> dict[str, Any]:
        """One JSON answer, retrying transient provider failures."""
        last_error: ResolveError | None = None
        for _attempt in range(ASK_ATTEMPTS):
            try:
                return self._ask_once(prompt)
            except FrontierCapReached:
                raise
            except (ResolveError, httpx.HTTPError) as exc:
                logger.warning("frontier call failed: %s", exc)
                last_error = exc
        raise last_error if last_error is not None else ResolveError("no attempt")

    def _ask_once(self, prompt: str) -> dict[str, Any]:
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
        body = _post_chat(
            [{"role": "user", "content": prompt}], self.settings, self.max_tokens
        )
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
RESOLVE_BATCH_MENTIONS = 5000
# How often a resolve run lets queued entity-lock waiters go first.
RESOLVE_YIELD_SECONDS = 30.0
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
    "WHERE m.entity_id IS NULL "
)


def _load_unresolved(
    conn: psycopg.Connection, source_id: str | None = None, limit: int | None = None
) -> list[Mention]:
    """Unresolved mentions, longest names first so full names seed entities.

    Documents come first, then ClickUp, Teams and email. Whole-corpus loads
    take each group without a database-wide sort: sorting all unlinked
    mentions read the whole table and hit the statement timeout (2026-12-08),
    so only the rows taken are sorted, here.
    """
    if source_id is not None:
        rows = conn.execute(
            _MENTION_COLUMNS + "AND c.source_id = %s::uuid LIMIT %s",
            (source_id, limit),
        ).fetchall()
        return _ordered(rows)
    mentions: list[Mention] = []
    for group in _ORIGIN_GROUPS:
        remaining = None if limit is None else limit - len(mentions)
        if remaining is not None and remaining <= 0:
            break
        rows = conn.execute(
            _MENTION_COLUMNS + f"AND {group} LIMIT %s", (remaining,)
        ).fetchall()
        mentions.extend(_ordered(rows))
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
        "UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (entity_id, mention.id)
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
    return embed_texts(names, settings, usage)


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
    # The mention's vector is a scalar subquery so the entity embedding index
    # can order the scan (a joined column cannot); the iterative scan may
    # return rows slightly out of order, so they are re-sorted.
    return conn.execute(
        "WITH near AS MATERIALIZED ("
        "SELECT e.id, e.canonical_name, e.description, "
        "e.embedding <=> (SELECT embedding FROM cmap.mention WHERE id = %s) AS distance "
        "FROM cmap.entity e WHERE e.entity_type = %s AND e.embedding IS NOT NULL "
        "ORDER BY distance LIMIT %s"
        ") SELECT id, canonical_name, description FROM near ORDER BY distance",
        (mention.id, mention.entity_type, SHORTLIST_K),
    ).fetchall()


def _past_decisions(conn: psycopg.Connection, mention: Mention) -> dict[str, bool]:
    rows = conn.execute(
        "SELECT candidate_entity_id, decided_same FROM cmap.resolve_decision WHERE mention_id = %s",
        (mention.id,),
    ).fetchall()
    return {str(row[0]): bool(row[1]) for row in rows}


def _sample_quotes(conn: psycopg.Connection, entity_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT quote FROM cmap.mention WHERE entity_id = %s ORDER BY id LIMIT %s",
        (entity_id, CANDIDATE_SAMPLE_QUOTES),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _create_entity(conn: psycopg.Connection, mention: Mention) -> str:
    name = mention.surface_name.strip()
    if mention.entity_type != "Person":
        name = title_case(name)
    row = conn.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, embedding) "
        "SELECT %s, %s, %s, embedding FROM cmap.mention WHERE id = %s RETURNING id",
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


def _blocker(conn: psycopg.Connection, corrections: Corrections, name_key: str) -> Any:
    """``blocked(entity_id)`` honours never-merge / split pairs (G1)."""
    cache: dict[str, bool] = {}

    def blocked(entity_id: str) -> bool:
        if entity_id not in cache:
            row = conn.execute(
                "SELECT canonical_name, entity_type FROM cmap.entity WHERE id = %s",
                (entity_id,),
            ).fetchone()
            canonical = entity_key(str(row[0]), str(row[1])) if row else None
            keys = entity_key_sets(conn, [entity_id]).get(entity_id, set())
            cache[entity_id] = corrections.blocks_join(name_key, canonical, keys)
        return cache[entity_id]

    return blocked


# ------------------------------------------------------------------------ judge


def build_judge_prompt(
    conn: psycopg.Connection, mention: Mention, candidates: list[Candidate]
) -> str:
    mention_json = json.dumps(
        {
            "name": mention.surface_name,
            "type": mention.entity_type,
            "quote": mention.quote,
            "source_title": mention.source_title,
        },
        ensure_ascii=False,
    )
    candidates_json = json.dumps(
        [
            {
                "id": item.id,
                "canonical_name": item.canonical_name,
                "description": item.description or "",
                "sample_quotes": _sample_quotes(conn, item.id),
            }
            for item in candidates
        ],
        ensure_ascii=False,
    )
    return (
        JUDGE_PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{mention_json}}", mention_json)
        .replace("{{candidates_json}}", candidates_json)
    )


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
    verdict = frontier.ask(build_judge_prompt(conn, mention, fresh))
    same_as = verdict.get("same_as")
    reason = str(verdict.get("reason") or "")
    try:
        confidence = float(verdict.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    chosen: str | None = None
    for candidate in fresh:
        same = candidate.id == same_as and confidence >= JUDGE_MIN_CONFIDENCE
        if same:
            chosen = candidate.id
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


def describe_fields(result: dict[str, Any]) -> tuple[str, str, str]:
    """(description in the evidence language, English companion, Chinese companion).

    The companions exist so the translation sidecar (plan step 1.3) can store
    both languages without a second model call.
    """
    description = str(result.get("description") or "").strip()
    description_en = str(result.get("description_en") or "").strip()
    description_zh = str(result.get("description_zh") or "").strip()
    return description, description_en, description_zh


def _describe(conn: psycopg.Connection, frontier: _Frontier) -> int:
    """Rewrite description and canonical name for entities with ≥3 new-count mentions.

    Candidates are selected corpus-wide, not from this run's touched entities,
    so a run interrupted by the frontier cap finishes describing on the next run.
    """
    rows = conn.execute(
        "SELECT id, entity_type, mention_count FROM cmap.entity "
        "WHERE mention_count >= %s "
        "AND described_at_count IS DISTINCT FROM mention_count",
        (DESCRIBE_MIN_MENTIONS,),
    ).fetchall()
    template = DESCRIBE_PROMPT_PATH.read_text(encoding="utf-8")
    written = 0
    for entity_id, entity_type, mention_count in rows:
        mentions = conn.execute(
            "SELECT DISTINCT ON (quote) surface_name, quote FROM cmap.mention "
            "WHERE entity_id = %s ORDER BY quote, id",
            (entity_id,),
        ).fetchall()
        names = sorted({str(row[0]) for row in mentions})
        quotes = "\n".join(f"- {row[1]}" for row in mentions[:DESCRIBE_MAX_QUOTES])
        prompt = (
            template.replace("{{entity_type}}", str(entity_type))
            .replace("{{names_json}}", json.dumps(names, ensure_ascii=False))
            .replace("{{quotes}}", quotes)
        )
        try:
            result = frontier.ask(prompt)
        except FrontierCapReached:
            raise
        except ResolveError as exc:
            # A description is an enhancement over the mention quote; a call
            # the provider keeps failing leaves this entity for the next run
            # (the pass is already resumable, see the docstring).
            logger.warning("describe skipped for entity %s: %s", entity_id, exc)
            continue
        name = str(result.get("canonical_name") or "").strip()
        description, description_en, description_zh = describe_fields(result)
        canonical_description = description_en or description
        row = conn.execute(
            "UPDATE cmap.entity SET canonical_name = COALESCE(NULLIF(%s, ''), canonical_name), "
            "description = COALESCE(NULLIF(%s, ''), description), described_at_count = %s "
            "WHERE id = %s RETURNING canonical_name, description",
            (name, canonical_description, mention_count, entity_id),
        ).fetchone()
        # The embedding follows the rewritten text, one entity per call so a
        # cap-hit interruption cannot leave a described entity stale (step-6
        # drift note on #240).
        vector = embed_texts(
            [f"{str(row[0])} — {str(row[1] or '')}"],
            frontier.settings,
            frontier.usage,
        )[0]
        conn.execute(
            "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
            (vector_literal(vector), entity_id),
        )
        conn.commit()
        upsert_translation(
            "entity", entity_id, "description", "en", canonical_description
        )
        if description_zh:
            upsert_translation(
                "entity", entity_id, "description", "zh-CN", description_zh
            )
        elif detect_language(description) == "zh":
            upsert_translation("entity", entity_id, "description", "zh-CN", description)
        written += 1
    return written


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
        slow_in_a_row = 0
        last_yield = time.monotonic()
        for mention in mentions:
            if time.monotonic() - last_yield >= RESOLVE_YIELD_SECONDS:
                yield_entity_write_lock(conn)
                last_yield = time.monotonic()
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
        # Counts stay right for whatever was assigned, even if the cap hit.
        conn.rollback()
        if touched:
            _refresh_counts(conn, touched)
            conn.commit()
    return loaded


def run_resolve(settings: Settings | None = None) -> dict[str, int]:
    """Resolve every unresolved mention; return counts per rule plus usage."""
    cfg = settings if settings is not None else get_settings()
    frontier = _Frontier(cfg)
    stats: dict[str, int] = {}
    with get_pool().connection() as conn:
        # The write phase never interleaves with drop_orphaned (#604 Step 4).
        try_entity_write_lock(conn, wait_seconds=float("inf"))
        try:
            corrections = load_corrections(conn)
            loaded = _resolve_loop(
                conn, frontier, stats, corrections, limit=RESOLVE_BATCH_MENTIONS
            )
            stats["more_pending"] = int(loaded >= RESOLVE_BATCH_MENTIONS)
            stats["described"] = _describe(conn, frontier)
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
    stats = run_resolve()
    job_id = job.get("id")
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) WHERE id = %s",
                (json.dumps(stats), job_id),
            )
            conn.commit()
    logger.info("resolve stats=%s", stats)
    if stats.get("more_pending"):
        with get_pool().connection() as conn:
            conn.execute(
                "INSERT INTO cmap.job (kind, payload) SELECT 'resolve', '{}'::jsonb "
                "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'resolve' "
                "AND state = 'queued')"
            )
            conn.commit()
    _enqueue_project()
    _enqueue_function_assign()


def _enqueue_project() -> None:
    """Queue one whole-corpus ``project`` job (step 7) unless one is waiting."""
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'project', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'project' AND state = 'queued')"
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
