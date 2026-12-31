"""Community detection and hierarchical reports (plan step 8, repair C3).

Level 0: Leiden clusters inside one business function (an entity may appear
in several, one per function it is assigned to; entities with no assignment
share one logged unassigned bucket). Level 1: one report per function, whose
row id is the function's own id — stable forever. Level 2: one company report.
Each community gets one frontier-written report (``prompts/community_report.md``)
built from its own data only, stored in ``cmap.community``; the report's open
questions become ``cmap.open_question`` rows.

Stable identities (repair C3): a level-0 cluster continues the previous
build's cluster with the highest Jaccard overlap (≥ 0.5) inside the same
function, reusing that row's id and title; a report is regenerated when its
content hash (sorted entity ids + relation ids with their updated-at) changes,
not only when its entity set changes. Rows are updated in place under their
stable id, so recommendation and review-flag references survive every rebuild.
A report written while a child report failed is stored ``incomplete`` so the
next run regenerates it instead of caching it without the child. Over-budget
context is map-reduced (summarised in batches, then combined) — never
truncated silently. When the bounded reduce rounds still cannot meet the
budget, the combined summaries are hard-fitted under it at sentence
boundaries with a visible cut marker and the report is stored ``incomplete``
so the next run regenerates it — the job converges instead of failing
(#586).

Cross-boundary hand-offs (repair E4): every level-0 and level-1 report also
receives its **boundary edges** (relations to entities outside the cluster or
function) listed under "Hand-offs in / out", in its context and in its report
text; the company report receives the full function-to-function hand-off
matrix computed from relations and from E2's ``cmap.flow_step`` performer
transitions. Edge caps rank by kind weight x source count (``edge_rank``) so a
once-stated sequence or hand-off survives above repeatedly-stated generic
links. The content hash covers each report's boundary relations (and the
company's flow-step matrix inputs) so a hand-off change regenerates the
report that lists it.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import logging
import math
import re
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import igraph as ig
import leidenalg
import numpy as np
import psycopg
import tiktoken

from brain import passage_index
from brain.config import Settings, get_settings
from brain.constitution import pop_wording, say_in_pop_words
from brain.contradictions import (
    CONFLICT_KINDS,
    GAP_WHY_PREFIX,
    MAX_DISAGREEMENTS,
    disagreement_lines,
    gap_target,
    question_shown_sql,
)
from brain.db import get_pool, index_only_pass
from brain.embed import embed_texts, vector_literal
from brain.graph.project import (
    EDGE_LOAD_TIMEOUT,
    _enqueue_communities,
    _load_edges,
    _load_entities,
    bulk_read,
)
from brain.intake import private_papers, private_reports, private_talk, report_check
from brain.lang import detect_language, looks_english
from brain.llm import kinds_waiting_for_money
from brain.mail_privacy import withheld_ids
from brain.own_words import (
    CHECK_PROMPT_PATH,
    REWORD_PROMPT_PATH,
    SourceTexts,
    Texts,
    folded,
    reword,
)
from brain.questions import pause_job_thread
from brain.resolve.index import get_entity_vector_cache
from brain.resolve.resolve import FrontierCapReached, _Frontier
from brain.seats import stage_model
from brain.translate import ensure_english_question, upsert_translation
from brain.visibility import shown_descriptions

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
REPORT_PROMPT_PATH = PROMPTS_DIR / "community_report.md"
KNOWLEDGE_PROMPT_PATH = PROMPTS_DIR / "knowledge_check.md"
SUMMARISE_PROMPT_PATH = PROMPTS_DIR / "context_summary.md"
PASSAGES_PER_QUESTION = 4
PASSAGE_CHARS = 600
CHECK_BATCH = 15
MIN_IMPORTANCE = 3
MAX_QUESTIONS_PER_AREA = 3
MAX_PEOPLE_IN_CHECK = 30

RESOLUTION_L0 = 1.0
MIN_COMMUNITY = 3
MAX_MERGED_COMMUNITY = 60
MAX_COMMUNITY = 150
# #1921: measured inputs reach 48,000 tokens (topics) and about 45,000
# (departments); under this they are read whole, which also costs less than
# summarising them first. The report model accepts far more.
MAX_CONTEXT_TOKENS = 60_000
MAX_SUMMARY_ROUNDS = 4
MAX_EDGES_IN_CONTEXT = 40
MAX_QUOTES_IN_CONTEXT = 25
MAX_L1_CHILDREN = 40
ROLLUP_GROUP_SIZE = 10
MAX_L2_FINDINGS_PER_FUNCTION = 3
REPORT_WORKERS = 32
# A report whose sources are locked is asked for this often, this far apart.
LOCK_TRIES = 3
LOCK_RETRY_SECONDS = 30
# #1921: a private cut takes a report off view until it is asked about the cut
# lines. Departments are written after a wait for this build's own, this long
# at most.
HELD_WAIT_SECONDS = 30 * 60
HELD_POLL_SECONDS = 5
L0_ASK_CHUNK = 64
# Per-job frontier budget planning. Production showed about six calls per
# level-0 report (context summaries, the report, retries, question rewrite and
# vetting); eight leaves headroom. The reserve covers every function report,
# the company report and the open-question refresh, so the cap can never
# stop the job before the company-wide (level 2) report is written.
L0_CALLS_PER_REPORT = 8
TOP_LEVEL_RESERVE = 1000
# #1921: 21,000 topics never finish. Each department (and the unassigned
# bucket) reports only its most-sourced topics. All of them must fit one run's
# call budget (about 370 reports), or departments stay incomplete: at 50 per
# area a run wrote 302 of 700. The fallback caps bound a report assembled after
# a withdrawal.
L0_TOPICS_PER_AREA = 24
FALLBACK_CHILDREN = 12
FALLBACK_FINDINGS = 30
# Recorded decisions per department read ahead, so enough outlast a withdrawal.
STANDIN_POOL = 3 * FALLBACK_FINDINGS
FALLBACK_SUMMARY_CHARS = 600
FALLBACK_NOTE = (
    "Assembled from topic reports that did not use a withdrawn source; a "
    "rewritten report follows at the next build."
)
# A report whose input had to be cut is as complete as it can be: it says so
# to its reader and is not rebuilt for it (#1921).
CUT_NOTE = (
    "Note: there was too much material for this report, so part of it was left out."
)
CUT_NOTE_ZH = "注：本报告的资料过多，部分内容未纳入。"
DECISION_NOTE = (
    "Assembled from recorded decisions that did not use a withdrawn source; a "
    "rewritten report follows at the next build."
)


def _top_level_reserve(job_cap: int) -> int:
    """Calls held back for the upper levels: never more than half a small cap,
    or no topic report would ever be written (#1890)."""
    return min(TOP_LEVEL_RESERVE, job_cap // 2)


def _l0_chunk_size(calls_left: int, reserve: int = TOP_LEVEL_RESERVE) -> int:
    """Number of reports affordable after reserving the upper-level budget."""
    return min(L0_ASK_CHUNK, max(0, calls_left - reserve) // L0_CALLS_PER_REPORT)


# Repair C3: a level-0 cluster continues the previous build's cluster with the
# highest Jaccard overlap at or above this threshold (same function only).
CLUSTER_MATCH_MIN_JACCARD = 0.5
# Clustering edges and edge-cap ranking: MENTIONS and CONTRADICTS say nothing
# about how work moves; sequence and hand-off relations carry the flow of work
# and count double (repair E4 ranks every edge cap by this kind weight times
# the source count). A generic MENTIONS link is demoted so that, however often
# it repeats, it cannot crowd a once-stated sequence out of a capped list.
CLUSTER_EDGE_EXCLUDED = frozenset({"MENTIONS", "CONTRADICTS"})
EDGE_KIND_WEIGHTS = {"PRECEDES": 2.0, "HANDS_OFF_TO": 2.0, "MENTIONS": 0.1}

# One step of a process flow: flow id, ordinal, performer, the flow's sources.
FlowStep = tuple[str, int, str | None, list[str]]

# What a disagreement or a flow may rest on; ``s`` is cmap.source. Being kept
# for search only (``map_eligible = false``) or having a newer version is no
# privacy limit, so such a source counts here. Every one is recorded in the
# report's ``source_ids``, so that withdrawing it clears the report.
TRACKED_SOURCE_SQL = "s.retracted_at IS NULL AND s.visibility_scope = 'workspace'"

SCOPE_L0 = "one area of how a company operates"
SCOPE_L1 = "one part of the company"
SCOPE_L2 = "the whole company"
COMPANY_EXTRA = (
    "Finish with a section 'Top 10 cross-department issues' ordered by how many "
    "distinct sources mention them."
)


def _cosine(first: list[float], second: list[float]) -> float:
    """Cosine similarity of two embedding vectors."""
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    norm_first = math.sqrt(sum(value * value for value in first))
    norm_second = math.sqrt(sum(value * value for value in second))
    if norm_first == 0.0 or norm_second == 0.0:
        return 0.0
    return dot / (norm_first * norm_second)


@functools.lru_cache(maxsize=1)
def _encoder() -> tiktoken.Encoding:
    """Cached cl100k_base tokenizer (get_encoding takes a lock/filesystem check otherwise)."""
    return tiktoken.get_encoding("cl100k_base")


def _tokens(text: str) -> int:
    """Approximate token count with the cl100k tokenizer."""
    return len(_encoder().encode(text, disallowed_special=()))


def _fit(lines: list[str], frontier: _Frontier, _round: int = 0) -> tuple[str, bool]:
    """Join context lines under the token budget by map-reduce, never truncation.

    An over-budget context is split into batches, each batch is summarised by
    the frontier seat (``prompts/context_summary.md``) and the summaries are
    combined; a still-over-budget combination is summarised again, up to
    ``MAX_SUMMARY_ROUNDS`` rounds. Every input line reaches a model call — the
    old behaviour silently dropped lines from the end and marked the damage
    "context truncated" (audit C2).

    Repair #586: the reduce passes are bounded and deterministic — when the
    budget still cannot be met after ``MAX_SUMMARY_ROUNDS`` rounds, the hard
    fallback ``_fit_sentences`` fits the combined summaries under the budget
    at sentence boundaries with a visible cut marker, and the caller stores
    the report ``incomplete`` so the next run regenerates it, instead of
    raising and failing the job. Returns ``(text, incomplete)``.
    """
    text = "\n".join(lines)
    if _tokens(text) <= MAX_CONTEXT_TOKENS:
        return text, False
    if _round >= MAX_SUMMARY_ROUNDS:
        fitted, cut = _fit_sentences(text, MAX_CONTEXT_TOKENS)
        logger.warning(
            "context map-reduce did not converge in %d rounds; hard-fitted "
            "the context under the token budget at a sentence boundary "
            "(cut=%s)",
            MAX_SUMMARY_ROUNDS,
            cut,
        )
        return fitted, cut
    batches = _batch_lines(lines, max(64, MAX_CONTEXT_TOKENS // 2))
    if len(batches) <= 1:
        summaries = [_ask_summary(frontier, "\n".join(batch)) for batch in batches]
    else:
        summaries = [""] * len(batches)
        with ThreadPoolExecutor(max_workers=min(REPORT_WORKERS, len(batches))) as pool:
            futures = {
                pool.submit(copy_context().run, _ask_summary, frontier, "\n".join(batch)): index
                for index, batch in enumerate(batches)
            }
            for future in as_completed(futures):
                summaries[futures[future]] = future.result()
    combined = [
        "COMBINED SUMMARIES (the full DATA below was summarised in batches; "
        "nothing was dropped):"
    ]
    combined.extend(summaries)
    return _fit(combined, frontier, _round + 1)


# Repair #586: the marker every hard-fitted context ends with. The cut is
# visible to the model AND the saved report says so to its reader (CUT_NOTE), so
# a sentence-boundary cut is never a silent truncation (audit C2's rule stands).
CONTEXT_CUT_MARKER = (
    "[CONTEXT INCOMPLETE: bounded map-reduce rounds could not fit every "
    "summary under the token budget; the rest was cut at a sentence boundary "
    "and the saved report says so (#586).]"
)

_SENTENCE_END = re.compile(r"(?<=[.!?。！？…])\s+")


def _sentence_units(text: str) -> list[str]:
    """Content units in order: sentence ends inside each line, CJK included."""
    units: list[str] = []
    for line in text.split("\n"):
        units.extend(unit for unit in _SENTENCE_END.split(line) if unit.strip())
    return units


def _word_fit(text: str, room_tokens: int) -> str:
    """Cut ``text`` at word boundaries into ``room_tokens`` tokens.

    A single word larger than the room (a CJK run without spaces) is trimmed
    character by character — the budget is a hard guarantee.
    """
    if room_tokens <= 0:
        return ""
    piece: list[str] = []
    for word in text.split(" "):
        candidate = [*piece, word]
        if _tokens(" ".join(candidate)) > room_tokens:
            break
        piece = candidate
    if piece:
        return " ".join(piece)
    cut = max(1, int(len(text) * room_tokens / max(1, _tokens(text))))
    while cut > 1 and _tokens(text[:cut]) > room_tokens:
        cut -= 1
    return text[:cut].rstrip()


def _fit_sentences(text: str, budget_tokens: int) -> tuple[str, bool]:
    """Hard-fit ``text`` under ``budget_tokens`` at sentence boundaries (#586).

    The map-reduce fallback of last resort: whole sentences are kept in order
    while they fit; the first sentence that does not fit is cut at word
    boundaries inside itself so one pathological sentence cannot empty the
    context; the visible ``CONTEXT_CUT_MARKER`` closes the result. Returns
    the fitted text and whether anything was dropped.
    """
    units = _sentence_units(text)
    plain = "\n".join(units)
    if _tokens(plain) <= budget_tokens:
        return plain, False
    room = budget_tokens - _tokens(CONTEXT_CUT_MARKER) - 2
    kept: list[str] = []
    for unit in units:
        if _tokens("\n".join([*kept, unit])) <= room:
            kept.append(unit)
            continue
        if not kept:
            kept.append(_word_fit(unit, room))
        break
    fitted = "\n".join([*kept, "", CONTEXT_CUT_MARKER])
    # Defensive trim: the budget is a hard guarantee, not an approximation.
    while _tokens(fitted) > budget_tokens and len(kept) > 1:
        kept.pop()
        fitted = "\n".join([*kept, "", CONTEXT_CUT_MARKER])
    while _tokens(fitted) > budget_tokens and kept and len(kept[-1]) > 1:
        kept[-1] = kept[-1][:-1].rstrip()
        fitted = "\n".join([*kept, "", CONTEXT_CUT_MARKER])
    return fitted, True


def _batch_lines(lines: list[str], budget_tokens: int) -> list[list[str]]:
    """Pack whole lines into batches under the token budget.

    A single line larger than the budget (a long report body) is hard-split so
    one oversized line can never wedge the batching.
    """
    batches: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0
    for line in lines:
        line_tokens = _tokens(line)
        if line_tokens > budget_tokens:
            if current:
                batches.append(current)
                current, current_tokens = [], 0
            chunk = max(64, budget_tokens * 3)
            for start in range(0, len(line), chunk):
                batches.append([line[start : start + chunk]])
            continue
        if current and current_tokens + line_tokens > budget_tokens:
            batches.append(current)
            current, current_tokens = [], 0
        current.append(line)
        current_tokens += line_tokens
    if current:
        batches.append(current)
    return batches


def _ask_summary(frontier: _Frontier, batch_text: str) -> str:
    """One batch summary from the frontier seat; an empty answer is a failure."""
    template = SUMMARISE_PROMPT_PATH.read_text(encoding="utf-8")
    prompt = template.replace("{{context}}", batch_text)
    for _attempt in range(2):
        result = frontier.ask(prompt)
        summary = str(result.get("summary") or "").strip()
        if summary:
            return summary
        logger.warning("context summarisation returned an empty summary")
    raise RuntimeError("context summarisation returned no summary")


def _clustering_edges(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Clustering view of the projected edges (repair C3).

    MENTIONS and CONTRADICTS never join clusters; PRECEDES and HANDS_OFF_TO
    carry the flow of work and count double.
    """
    out: list[dict[str, Any]] = []
    for edge in edges:
        rel_type = str(edge.get("rel_type") or "")
        if rel_type in CLUSTER_EDGE_EXCLUDED:
            continue
        weighted = dict(edge)
        weighted["weight"] = float(edge["weight"]) * EDGE_KIND_WEIGHTS.get(
            rel_type, 1.0
        )
        out.append(weighted)
    return out


def edge_rank(edge: dict[str, Any]) -> tuple[float, float]:
    """Edge-cap ranking key (repair E4): kind weight x authority-weighted score.

    Sequence and hand-off kinds carry the flow of work; ``score`` blends
    source authority, recency and confidence while falling back to integer
    ``weight`` when absent. Ties go to the higher kind weight.
    Used by this module's edge caps and by ``answer/answer.py``'s
    graph-neighbourhood cap.
    """
    kind_weight = EDGE_KIND_WEIGHTS.get(str(edge.get("rel_type") or ""), 1.0)
    raw = edge.get("score")
    base = float(raw) if raw is not None else float(edge.get("weight") or 0.0)
    return (kind_weight * base, kind_weight)


@dataclass(slots=True)
class _ContentHashIndex:
    """Bulk-loaded map timestamps and relations to avoid per-cluster SQL queries."""

    entity_stamp: dict[str, str]
    rels_by_entity: dict[str, list[tuple[str, str, str | None, str | None]]]
    ef_by_entity: dict[str, list[str]]
    # Entity id -> open disagreement lines. A disagreement can open, close or
    # change without its relations changing, and reports show it (#2049).
    disagreements: Mapping[str, Iterable[str]] = dataclasses.field(default_factory=dict)


# One row per relation with a resolved end. #1920: mention is the largest table;
# read it once, not once for each end of a relation.
_CONTENT_HASH_RELATIONS = (
    "SELECT r.id::text, r.updated_at::text, "
    "max(m.entity_id::text) FILTER (WHERE e.is_from), "
    "max(m.entity_id::text) FILTER (WHERE NOT e.is_from) "
    "FROM cmap.relation r "
    "CROSS JOIN LATERAL (VALUES (r.from_mention_id, true), (r.to_mention_id, false)) "
    "AS e(mention_id, is_from) "
    "JOIN cmap.mention m ON m.id = e.mention_id "
    "WHERE m.entity_id IS NOT NULL "
    "GROUP BY r.id"
)


def _load_content_hash_index(conn: psycopg.Connection) -> _ContentHashIndex:
    """Load entity/relation timestamps and function links in three bulk queries."""
    with bulk_read(conn):
        entity_stamp = {
            str(eid): str(stamp)
            for eid, stamp in conn.execute(
                "SELECT e.id::text, e.updated_at::text FROM cmap.entity e"
            ).fetchall()
        }
        rels_by_entity: dict[str, list[tuple[str, str, str | None, str | None]]] = {}
        # A server-side cursor: a million rows are not held twice.
        with conn.cursor(name="content_hash_relations") as cursor:
            cursor.itersize = 10_000
            cursor.execute(_CONTENT_HASH_RELATIONS)
            for rid, rstamp, feid, teid in cursor:
                entry = (
                    str(rid),
                    str(rstamp),
                    str(feid) if feid is not None else None,
                    str(teid) if teid is not None else None,
                )
                if entry[2] is not None:
                    rels_by_entity.setdefault(entry[2], []).append(entry)
                if entry[3] is not None and entry[3] != entry[2]:
                    rels_by_entity.setdefault(entry[3], []).append(entry)
    ef_by_entity: dict[str, list[str]] = {}
    for eid, fid in conn.execute(
        "SELECT ef.entity_id::text, ef.function_id::text FROM cmap.entity_function ef"
    ).fetchall():
        key = str(eid)
        ef_by_entity.setdefault(key, []).append(f"x:{key}:{fid}:")
    return _ContentHashIndex(
        entity_stamp=entity_stamp,
        rels_by_entity=rels_by_entity,
        ef_by_entity=ef_by_entity,
    )


def _content_hash(
    conn: psycopg.Connection,
    entity_ids: list[str],
    *,
    flows: Sequence[FlowStep] = (),
    index: _ContentHashIndex | None = None,
) -> str:
    """Hash of a report's inputs: sorted entity and relation ids, stamped.

    The hash changes whenever any member entity or any relation among them
    changes (their updated-at), so a report regenerates on a new relation even
    when its entity set is unchanged (audit C2). Repair E4: a report also lists
    its boundary relations under "Hand-offs in / out" with the outside ends'
    function labels, so relations crossing the member set and the entity-function
    pairs of members and their neighbours join the hash as well. ``flows`` (the
    company report only) adds the flow steps its hand-off matrix is computed
    from — flow rows carry no updated_at, so their identity is hashed as content.
    """
    if not entity_ids:
        return hashlib.sha256(b"").hexdigest()
    if index is not None:
        member_set = set(entity_ids)
        parts: list[str] = []
        for eid in member_set:
            stamp = index.entity_stamp.get(eid)
            if stamp is not None:
                parts.append(f"e:{eid}:{stamp}")
        seen_rids: set[str] = set()
        neighbour_eids: set[str] = set()
        for eid in member_set:
            for rid, rstamp, feid, teid in index.rels_by_entity.get(eid, ()):
                if rid not in seen_rids:
                    seen_rids.add(rid)
                    parts.append(f"r:{rid}:{rstamp}")
                if feid is not None:
                    neighbour_eids.add(feid)
                if teid is not None:
                    neighbour_eids.add(teid)
        for eid in member_set | neighbour_eids:
            parts.extend(index.ef_by_entity.get(eid, ()))
        parts.extend(
            {f"d:{line}" for e in member_set for line in index.disagreements.get(e, ())}
        )
        parts.sort()
    else:
        rows = conn.execute(
            "SELECT 'e', e.id::text, e.updated_at::text FROM cmap.entity e "
            "WHERE e.id = ANY(%s::uuid[]) "
            "UNION ALL "
            # Repair E4: the OR includes boundary relations (exactly one end in the
            # set) — their hand-off lines are part of the report's content.
            "SELECT 'r', r.id::text, r.updated_at::text FROM cmap.relation r "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "WHERE fm.entity_id = ANY(%s::uuid[]) OR tm.entity_id = ANY(%s::uuid[]) "
            "UNION ALL "
            # Function labels of members and one-hop neighbours (the counterparty
            # labels in the hand-off lines).
            "SELECT 'x', ef.entity_id::text || ':' || ef.function_id::text, '' "
            "FROM cmap.entity_function ef "
            "WHERE ef.entity_id = ANY(%s::uuid[]) "
            "OR ef.entity_id IN ("
            "SELECT other_id FROM ("
            "SELECT tm.entity_id AS other_id FROM cmap.relation r "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "WHERE fm.entity_id = ANY(%s::uuid[]) "
            "UNION "
            "SELECT fm.entity_id AS other_id FROM cmap.relation r "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "WHERE tm.entity_id = ANY(%s::uuid[])) neighbours)",
            (entity_ids, entity_ids, entity_ids, entity_ids, entity_ids, entity_ids),
        ).fetchall()
        parts = sorted(f"{kind}:{row_id}:{stamp}" for kind, row_id, stamp in rows)
    if flows:
        for flow_id, ordinal, performer, _sources in flows:
            parts.append(f"f:{flow_id}:{ordinal}:{performer or ''}")
        parts.sort()
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _function_names(conn: psycopg.Connection) -> dict[str, list[str]]:
    """entity id -> names of the active functions it is assigned to."""
    out: dict[str, list[str]] = {}
    for entity_id, name in conn.execute(
        "SELECT ef.entity_id::text, f.name FROM cmap.entity_function ef "
        "JOIN cmap.function f ON f.id = ef.function_id "
        "WHERE f.active ORDER BY f.name"
    ).fetchall():
        out.setdefault(str(entity_id), []).append(str(name))
    return out


def _boundary_edges(
    edges: list[dict[str, Any]],
    member_ids: set[str],
    edges_by_entity: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Edges with exactly one endpoint in the set (repair E4).

    These are the report's boundary edges — the relations to entities outside
    the cluster or function — and the raw material of "Hand-offs in / out".
    """
    out: list[dict[str, Any]] = []
    if edges_by_entity is not None:
        seen_ids: set[int] = set()
        # In a fixed order, so equal ranks cut the same relations every build.
        for member_id in sorted(member_ids):
            for edge in edges_by_entity.get(member_id, ()):
                eid_obj = id(edge)
                if eid_obj in seen_ids:
                    continue
                seen_ids.add(eid_obj)
                if (edge["from"] in member_ids) != (edge["to"] in member_ids):
                    out.append(edge)
        return out
    for edge in edges:
        from_in = edge["from"] in member_ids
        to_in = edge["to"] in member_ids
        if from_in != to_in:
            out.append(edge)
    return out


def _handoff_lines(
    edges: list[dict[str, Any]],
    member_ids: set[str],
    names: dict[str, str],
    function_names: dict[str, list[str]],
    edges_by_entity: dict[str, list[dict[str, Any]]] | None = None,
    read: set[str] | None = None,
) -> list[str]:
    """ "Hand-offs in / out" lines for one level-0/level-1 report (repair E4).

    Every boundary relation crossing the cluster or function boundary is
    listed with its direction (``out`` when the edge leaves the report's own
    entities, ``in`` when it arrives), the counterparty's function labels and
    the source count, capped and ranked by ``edge_rank``.
    """
    boundary = _boundary_edges(edges, member_ids, edges_by_entity=edges_by_entity)
    boundary.sort(key=edge_rank, reverse=True)
    lines: list[str] = []
    for edge in boundary[:MAX_EDGES_IN_CONTEXT]:
        if edge["from"] in member_ids:
            direction, inner, outer = "out", edge["from"], edge["to"]
        else:
            direction, inner, outer = "in", edge["to"], edge["from"]
        target = names.get(outer, outer)
        outer_functions = function_names.get(outer)
        if outer_functions:
            target = f"{target} [{', '.join(outer_functions)}]"
        if read is not None:
            read.update(edge.get("source_ids") or ())
        descriptions = "; ".join(edge.get("descriptions") or [])
        lines.append(
            f"- {direction}: {names.get(inner, inner)} -[{edge['rel_type']}]-> "
            f"{target} sources={edge['weight']} {descriptions}".rstrip()
        )
    return lines


def _load_flow_steps(conn: psycopg.Connection) -> list[FlowStep]:
    """Every step of the flows a report may be written from.

    One read gives the hand-off matrix, the content hash and the lineage, so a
    withdrawal in between cannot separate them (#1894). A flow is left out when
    any source it was built from was withdrawn or is not visible to everyone.
    """
    return [
        (str(flow_id), int(ordinal), performer, list(sources))
        for flow_id, ordinal, performer, sources in conn.execute(
            "SELECT fs.flow_id::text, fs.ordinal, fs.performer_entity_id::text, "
            "pf.sources::text[] "
            "FROM cmap.flow_step fs JOIN cmap.process_flow pf ON pf.id = fs.flow_id "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM unnest(pf.sources) AS src(source_id) "
            f"  LEFT JOIN cmap.source s ON s.id = src.source_id AND {TRACKED_SOURCE_SQL} "
            "  WHERE s.id IS NULL) "
            "ORDER BY fs.flow_id, fs.ordinal"
        ).fetchall()
    ]


def _flow_performer_pairs(flows: Sequence[FlowStep]) -> list[tuple[str, str]]:
    """(from performer, to performer) for consecutive steps of each flow.

    E2's ``cmap.flow_step`` rows order the steps of a process by ``ordinal``;
    when consecutive steps have different performers, work moved between them
    — the flow half of the company's hand-off matrix (repair E4).
    """
    by_flow: dict[str, list[tuple[int, str]]] = {}
    for flow_id, ordinal, performer, _sources in flows:
        if performer is not None:
            by_flow.setdefault(flow_id, []).append((ordinal, performer))
    pairs: list[tuple[str, str]] = []
    for steps in by_flow.values():
        steps.sort()
        for (_ordinal_before, performer_before), (
            _ordinal_after,
            performer_after,
        ) in zip(steps, steps[1:], strict=False):
            if performer_before != performer_after:
                pairs.append((performer_before, performer_after))
    return pairs


def _handoff_matrix_lines(
    edges: list[dict[str, Any]],
    function_names: dict[str, list[str]],
    flow_pairs: list[tuple[str, str]],
) -> list[str]:
    """The function-to-function hand-off matrix for the company report (E4).

    Every ordered pair of distinct functions with any signal between them gets
    one line: projected relation edges from the first function's entities to
    the second's (broken down by kind) plus E2 flow-step performer transitions
    between them. Computed from relations and flows, uncapped — the full
    matrix. An entity assigned to several functions contributes to each pair
    its assignments form.
    """
    relations: dict[tuple[str, str], dict[str, int]] = {}
    kinds: dict[tuple[str, str], dict[str, int]] = {}
    flows: dict[tuple[str, str], int] = {}

    def _add(cell: dict[str, int], pair: tuple[str, str]) -> None:
        cell[pair] = cell.get(pair, 0) + 1

    for edge in edges:
        from_functions = function_names.get(edge["from"], [])
        to_functions = function_names.get(edge["to"], [])
        for source in from_functions:
            for target in to_functions:
                if source == target:
                    continue
                pair = (source, target)
                _add(relations, pair)
                kind_counts = kinds.setdefault(pair, {})
                kind_counts[edge["rel_type"]] = kind_counts.get(edge["rel_type"], 0) + 1
    for performer_before, performer_after in flow_pairs:
        for source in function_names.get(performer_before, []):
            for target in function_names.get(performer_after, []):
                if source != target:
                    _add(flows, (source, target))
    pairs = sorted(
        set(relations) | set(flows),
        key=lambda pair: (
            -(relations.get(pair, 0) + flows.get(pair, 0)),
            pair[0],
            pair[1],
        ),
    )
    lines: list[str] = []
    for pair in pairs:
        parts: list[str] = []
        if pair in relations:
            breakdown = ", ".join(
                f"{kind} x{count}" for kind, count in sorted(kinds[pair].items())
            )
            parts.append(f"relations x{relations[pair]} ({breakdown})")
        if pair in flows:
            parts.append(f"flow steps x{flows[pair]}")
        lines.append(f"- {pair[0]} -> {pair[1]}: " + " + ".join(parts))
    return lines


def _function_buckets(
    conn: psycopg.Connection, nodes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """One entity bucket per active function, plus the unassigned leftovers.

    An entity assigned to several functions appears in each of their buckets
    (repair C3). Entities with no active-function assignment land in one
    unassigned bucket (``function_id`` NULL) so nothing disappears from the
    map; the count is logged and reported in stats, never silent.
    """
    rows = conn.execute(
        "SELECT ef.entity_id::text, ef.function_id::text, f.name "
        "FROM cmap.entity_function ef "
        "JOIN cmap.function f ON f.id = ef.function_id "
        "WHERE f.active"
    ).fetchall()
    functions_of: dict[str, list[tuple[str, str]]] = {}
    for entity_id, function_id, name in rows:
        functions_of.setdefault(str(entity_id), []).append(
            (str(function_id), str(name))
        )
    buckets: dict[str, dict[str, Any]] = {}
    unassigned: list[dict[str, Any]] = []
    for node in nodes:
        assignments = functions_of.get(node["id"], [])
        if not assignments:
            unassigned.append(node)
        for function_id, name in dict.fromkeys(assignments):
            bucket = buckets.setdefault(
                function_id,
                {"function_id": function_id, "function_name": name, "nodes": []},
            )
            bucket["nodes"].append(node)
    out = sorted(
        buckets.values(),
        key=lambda bucket: (bucket["function_name"], bucket["function_id"]),
    )
    if unassigned:
        out.append({"function_id": None, "function_name": None, "nodes": unassigned})
    return out


def _saved_clusters(
    conn: psycopg.Connection,
    graph_version: int,
    buckets: list[dict[str, Any]],
    build_since: str | None = None,
) -> list[dict[str, Any]] | None:
    """The grouping an unfinished build saved, if any (#1921).

    A restart of the build that saved it (saved since ``build_since``) goes on
    with it: names that moved, came or went wait for the next build, or ingestion
    would make every restart group again. Names no longer on the map leave it.
    Another build reuses it only for the same map version, when every current
    entity/function pair appears exactly once.
    """
    row = conn.execute(
        "SELECT clusters, graph_version = %s AND saved_at > now() - interval '24 hours', "
        "saved_at >= %s::timestamptz FROM cmap.community_clustering",
        (graph_version, build_since),
    ).fetchone()
    if row is None:
        return None
    if row[2]:
        return _resumed_clusters(row[0], buckets)
    if not row[1]:
        return None
    by_function = {
        bucket["function_id"]: (bucket, {node["id"]: node for node in bucket["nodes"]})
        for bucket in buckets
    }
    clusters: list[dict[str, Any]] = []
    for function_id, member_ids in row[0]:
        if function_id not in by_function:
            return None
        bucket, node_by_id = by_function[function_id]
        try:
            members = [node_by_id.pop(entity_id) for entity_id in member_ids]
        except KeyError:
            return None
        clusters.append(
            {
                "function_id": function_id,
                "function_name": bucket["function_name"],
                "member_ids": member_ids,
                "members": members,
            }
        )
    if any(remaining for _, remaining in by_function.values()):
        return None
    return clusters


def _resumed_clusters(
    saved: list[Any], buckets: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A build's own saved grouping, over the names that are still on the map."""
    nodes = {node["id"]: node for bucket in buckets for node in bucket["nodes"]}
    names = {bucket["function_id"]: bucket["function_name"] for bucket in buckets}
    names.setdefault(None, None)
    clusters: list[dict[str, Any]] = []
    for function_id, member_ids in saved:
        kept = [entity_id for entity_id in member_ids if entity_id in nodes]
        if kept and function_id in names:
            clusters.append(
                {
                    "function_id": function_id,
                    "function_name": names[function_id],
                    "member_ids": kept,
                    "members": [nodes[entity_id] for entity_id in kept],
                }
            )
    return clusters


def _save_clusters(
    conn: psycopg.Connection, graph_version: int, clusters: list[dict[str, Any]]
) -> None:
    """Keep one saved grouping: the build's own."""
    conn.execute("DELETE FROM cmap.community_clustering")
    conn.execute(
        "INSERT INTO cmap.community_clustering (graph_version, clusters) "
        "VALUES (%s, %s::jsonb)",
        (
            graph_version,
            json.dumps([[c["function_id"], c["member_ids"]] for c in clusters]),
        ),
    )


def _match_previous(
    clusters: list[dict[str, Any]], previous_rows: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """Greedy one-to-one Jaccard match of new clusters to the previous build.

    Each new cluster takes the previous cluster with the highest overlap at or
    above ``CLUSTER_MATCH_MIN_JACCARD``; a claimed previous row serves only one
    new cluster (a split keeps the id on the larger half, deterministically
    ordered by score then position).
    """
    pairs: list[tuple[float, int, int]] = []
    for position, cluster in enumerate(clusters):
        members = set(cluster["member_ids"])
        for previous_index, row in enumerate(previous_rows):
            other = row["entity_ids"]
            union = members | other
            if not union:
                continue
            score = len(members & other) / len(union)
            if score >= CLUSTER_MATCH_MIN_JACCARD:
                pairs.append((score, position, previous_index))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_clusters: set[int] = set()
    used_rows: set[int] = set()
    out: dict[int, dict[str, Any]] = {}
    for _score, position, previous_index in pairs:
        if position in used_clusters or previous_index in used_rows:
            continue
        used_clusters.add(position)
        used_rows.add(previous_index)
        out[position] = previous_rows[previous_index]
    return out


def _level0_membership(  # noqa: C901 - over the limit before the check existed
    edges: list[dict[str, Any]],
    entity_ids: list[str],
    entity_sources: dict[str, set[str]] | None = None,
    entity_vectors: dict[str, list[float]] | None = None,
    *,
    vector_loader: Callable[[list[str]], dict[str, list[float]]] | None = None,
) -> dict[str, int]:
    """Leiden level 0, then fold communities smaller than MIN_COMMUNITY.

    A small community merges into its highest-weight edge neighbour; one with
    no edge to any other community merges into the community sharing the most
    sources (``entity_sources``: entity id -> source ids). ``_fold_leftovers``
    then folds whatever neither signal can reach — entities whose mentions were
    deleted carry no source at all (#437) — into the most similar community
    (``entity_vectors``: entity id -> embedding), and keeps every community
    within [MIN_COMMUNITY, MAX_COMMUNITY] entities.
    """
    index_of = {entity_id: position for position, entity_id in enumerate(entity_ids)}
    pairs: list[tuple[int, int]] = []
    weights: list[float] = []
    adjacency: dict[tuple[int, int], float] = {}
    for edge in edges:
        first = index_of.get(edge["from"])
        second = index_of.get(edge["to"])
        if first is None or second is None or first == second:
            continue
        key = (min(first, second), max(first, second))
        adjacency[key] = adjacency.get(key, 0.0) + float(edge["weight"])
        pairs.append(key)
        weights.append(float(edge["weight"]))
    graph = ig.Graph(n=len(entity_ids), edges=pairs, directed=False)
    if pairs:
        graph.es["weight"] = weights
    partition = leidenalg.find_partition(
        graph,
        leidenalg.RBConfigurationVertexPartition,
        weights="weight" if pairs else None,
        resolution_parameter=RESOLUTION_L0,
        seed=0,
    )
    membership = list(partition.membership)
    neighbours: list[list[tuple[int, float]]] = [[] for _ in range(len(entity_ids))]
    for (first, second), weight in adjacency.items():
        neighbours[first].append((second, weight))
        neighbours[second].append((first, weight))
    src_vertices: dict[str, list[int]] = {}
    if entity_sources:
        for vertex, entity_id in enumerate(entity_ids):
            for source_id in entity_sources.get(entity_id, ()):
                src_vertices.setdefault(source_id, []).append(vertex)

    groups: dict[int, list[int]] = {}
    for vertex, community in enumerate(membership):
        groups.setdefault(community, []).append(vertex)
    small_comms: set[int] = {
        community
        for community, members in groups.items()
        if len(members) < MIN_COMMUNITY
    }
    unmergeable: set[int] = set()
    while True:
        candidates = sorted(small_comms - unmergeable)
        if not candidates:
            break
        merged = False
        for community in candidates:
            members = groups[community]
            neighbour_weights: dict[int, float] = {}
            for vertex in members:
                for other, weight in neighbours[vertex]:
                    other_comm = membership[other]
                    if other_comm != community:
                        neighbour_weights[other_comm] = (
                            neighbour_weights.get(other_comm, 0.0) + weight
                        )
            if not neighbour_weights and src_vertices:
                # No edge to another community (an isolated entity or a
                # disconnected pair, most of a real graph: #410). Fall back to
                # the community sharing the most sources with it.
                own_sources: set[str] = set()
                for vertex in members:
                    own_sources |= entity_sources.get(entity_ids[vertex], set())
                size_self = len(members)
                for source_id in own_sources:
                    for other_vertex in src_vertices[source_id]:
                        other_comm = membership[other_vertex]
                        if other_comm == community:
                            continue
                        if len(groups[other_comm]) + size_self <= MAX_MERGED_COMMUNITY:
                            neighbour_weights[other_comm] = (
                                neighbour_weights.get(other_comm, 0.0) + 1.0
                            )
            if not neighbour_weights:
                unmergeable.add(community)
                continue
            target = max(
                neighbour_weights, key=lambda key: (neighbour_weights[key], -key)
            )
            for vertex in members:
                membership[vertex] = target
            groups[target].extend(members)
            del groups[community]
            small_comms.discard(community)
            if len(groups[target]) >= MIN_COMMUNITY:
                small_comms.discard(target)
            merged = True
            break
        if not merged:
            break
    needs_fold = any(
        len(members) < MIN_COMMUNITY or len(members) > MAX_COMMUNITY
        for members in groups.values()
    )
    if not needs_fold:
        return {
            entity_id: membership[position]
            for position, entity_id in enumerate(entity_ids)
        }
    if entity_vectors is None and vector_loader is not None:
        entity_vectors = vector_loader(entity_ids)
    sources = [(entity_sources or {}).get(entity_id, set()) for entity_id in entity_ids]
    vectors = [(entity_vectors or {}).get(entity_id) for entity_id in entity_ids]
    _fold_leftovers(membership, adjacency, sources, vectors)
    return {
        entity_id: membership[position] for position, entity_id in enumerate(entity_ids)
    }


def _fold_leftovers(  # noqa: C901 - over the limit before the check existed
    membership: list[int],
    adjacency: dict[tuple[int, int], float],
    entity_sources: list[set[str]],
    entity_vectors: list[list[float] | None],
) -> None:
    """Fold communities under MIN_COMMUNITY and split those over MAX_COMMUNITY.

    The merge loop only reaches a neighbour through an edge or a shared source.
    Entities with neither — their mentions were deleted upstream, so nothing
    links them any more (#437) — had no candidate and stayed singletons. This
    pass folds whatever is left into the most similar community (edge weight,
    shared sources, then embedding similarity, preferring targets that stay
    under MAX_MERGED_COMMUNITY) and peels any community over MAX_COMMUNITY into
    bounded pieces, so every community holds [MIN_COMMUNITY, MAX_COMMUNITY]
    entities whenever the corpus holds at least MIN_COMMUNITY.
    """
    total = len(membership)
    neighbours: list[list[tuple[int, float]]] = [[] for _ in range(total)]
    for (first, second), weight in adjacency.items():
        neighbours[first].append((second, weight))
        neighbours[second].append((first, weight))
    src_vertices: dict[str, list[int]] = {}
    for vertex, srcs in enumerate(entity_sources):
        for source_id in srcs:
            src_vertices.setdefault(source_id, []).append(vertex)
    has_sources = bool(src_vertices)
    vec_dim = next((len(v) for v in entity_vectors if v is not None), 0)
    has_vectors = vec_dim > 0
    vec_arrays = (
        [
            np.asarray(v) if v is not None else None
            for v in entity_vectors
        ]
        if has_vectors
        else []
    )

    groups: dict[int, set[int]] = {}
    sums: dict[int, np.ndarray] = {}
    counts: dict[int, int] = {}
    for vertex, community in enumerate(membership):
        groups.setdefault(community, set()).add(vertex)
        counts[community] = counts.get(community, 0) + 1
        if has_vectors:
            vector = vec_arrays[vertex]
            if vector is not None:
                if community in sums:
                    sums[community] += vector
                else:
                    sums[community] = vector.astype(np.float64)

    small_comms: set[int] = {
        c for c, members in groups.items() if len(members) < MIN_COMMUNITY
    }
    oversized_comms: set[int] = {
        c for c, members in groups.items() if len(members) > MAX_COMMUNITY
    }

    vec_comm_at: list[int] = []
    vec_slot_of: dict[int, int] = {}
    unit_matrix = np.zeros((max(len(groups), 16), max(vec_dim, 1)), dtype=np.float64)

    def _sync_unit(community: int) -> None:
        nonlocal unit_matrix
        if not has_vectors:
            return
        bucket = sums.get(community)
        if bucket is None or counts.get(community, 0) == 0:
            slot = vec_slot_of.pop(community, None)
            if slot is not None:
                last_comm = vec_comm_at.pop()
                if slot < len(vec_comm_at):
                    vec_comm_at[slot] = last_comm
                    vec_slot_of[last_comm] = slot
                    unit_matrix[slot] = unit_matrix[len(vec_comm_at)]
            return
        norm = float(np.linalg.norm(bucket))
        unit = bucket / norm if norm > 0.0 else bucket
        slot = vec_slot_of.get(community)
        if slot is None:
            slot = len(vec_comm_at)
            if slot >= unit_matrix.shape[0]:
                extra = np.zeros_like(unit_matrix)
                unit_matrix = np.vstack([unit_matrix, extra])
            vec_comm_at.append(community)
            vec_slot_of[community] = slot
        unit_matrix[slot] = unit

    if has_vectors:
        for community in list(sums):
            _sync_unit(community)

    next_comm_id = (max(groups) + 1) if groups else 0

    def _centroid(community: int) -> list[float] | None:
        bucket = sums.get(community)
        if bucket is None:
            return None
        count = counts[community]
        return (bucket / count).tolist()

    def _move(vertex: int, target: int, *, sync_vecs: bool = True) -> None:
        source = membership[vertex]
        membership[vertex] = target
        groups[source].remove(vertex)
        target_group = groups.setdefault(target, set())
        target_group.add(vertex)
        counts[source] -= 1
        counts[target] = counts.get(target, 0) + 1
        if has_vectors:
            vector = vec_arrays[vertex]
            if vector is not None:
                if target in sums:
                    sums[target] += vector
                else:
                    sums[target] = vector.astype(np.float64)
                if source in sums:
                    sums[source] -= vector
        if counts[source] == 0:
            counts.pop(source, None)
            sums.pop(source, None)
            groups.pop(source, None)
            small_comms.discard(source)
            oversized_comms.discard(source)
        else:
            if len(groups[source]) < MIN_COMMUNITY:
                small_comms.add(source)
            else:
                small_comms.discard(source)
            if len(groups[source]) > MAX_COMMUNITY:
                oversized_comms.add(source)
            else:
                oversized_comms.discard(source)
        if len(target_group) < MIN_COMMUNITY:
            small_comms.add(target)
        else:
            small_comms.discard(target)
        if len(target_group) > MAX_COMMUNITY:
            oversized_comms.add(target)
        else:
            oversized_comms.discard(target)
        if sync_vecs:
            _sync_unit(source)
            _sync_unit(target)

    def _split(community: int) -> None:
        nonlocal next_comm_id
        members = list(groups[community])
        centre = _centroid(community) if has_vectors else None

        def _central(vertex: int) -> float:
            if centre is None or entity_vectors[vertex] is None:
                return 0.0
            # Plain floats: sum() adds numpy scalars less precisely.
            return _cosine(np.asarray(entity_vectors[vertex]).tolist(), centre)

        ordered = sorted(members, key=lambda vertex: (-_central(vertex), vertex))
        size = len(ordered)
        chunks: list[list[int]] = []
        position = 0
        while size - position > MAX_COMMUNITY:
            rest = size - position
            take = (
                MAX_COMMUNITY
                if rest - MAX_COMMUNITY >= MIN_COMMUNITY
                else rest - MIN_COMMUNITY
            )
            chunks.append(ordered[position : position + take])
            position += take
        chunks.append(ordered[position:])
        touched: set[int] = {community}
        for chunk in chunks[1:]:
            new_id = next_comm_id
            next_comm_id += 1
            touched.add(new_id)
            for vertex in chunk:
                _move(vertex, new_id, sync_vecs=False)
        for cid in touched:
            _sync_unit(cid)

    while True:
        if oversized_comms:
            oversized_id = min(oversized_comms)
            _split(oversized_id)
            continue
        if not small_comms:
            return
        community = min(small_comms, key=lambda c: (len(groups[c]), c))
        members = list(groups[community])
        edge_by: dict[int, float] = {}
        for vertex in members:
            for other, weight in neighbours[vertex]:
                other_community = membership[other]
                if other_community != community:
                    edge_by[other_community] = (
                        edge_by.get(other_community, 0.0) + weight
                    )
        source_by: dict[int, int] = {}
        if has_sources:
            own: set[str] = set()
            for vertex in members:
                own |= entity_sources[vertex]
            for source_id in own:
                for other_vertex in src_vertices[source_id]:
                    other_community = membership[other_vertex]
                    if other_community != community:
                        source_by[other_community] = (
                            source_by.get(other_community, 0) + 1
                        )
        cos_by: dict[int, float] = {}
        if has_vectors and community in vec_slot_of:
            q = unit_matrix[vec_slot_of[community]]
            if np.any(q):
                dots = unit_matrix[: len(vec_comm_at)] @ q
                for idx, dot_val in enumerate(dots.tolist()):
                    cos_by[vec_comm_at[idx]] = dot_val

        best: int | None = None
        best_key: tuple[float, float, float, int, int] | None = None
        size_self = len(members)
        for other_community, other_members in groups.items():
            if other_community == community:
                continue
            other_len = len(other_members)
            if other_len + size_self > MAX_COMMUNITY:
                continue
            score = (
                3.0 * edge_by.get(other_community, 0.0)
                + 2.0 * source_by.get(other_community, 0)
                + cos_by.get(other_community, 0.0)
            )
            tier = 0.0 if other_len + size_self <= MAX_MERGED_COMMUNITY else 1.0
            key = (
                1.0 if other_len < MIN_COMMUNITY else 0.0,
                tier,
                -score,
                other_len,
                other_community,
            )
            if best_key is None or key < best_key:
                best_key, best = key, other_community
        if best is None:
            # Everything else sits at the hard cap: take the smallest anyway
            # and let _split bring it back under MAX_COMMUNITY.
            candidates = [c for c in groups if c != community]
            if not candidates:
                return
            best = min(candidates, key=lambda c: (counts.get(c, 0), c))
        for vertex in members:
            _move(vertex, best, sync_vecs=False)
        _sync_unit(community)
        _sync_unit(best)


def _entity_sources(conn: psycopg.Connection) -> dict[str, set[str]]:
    """Entity id -> ids of map-eligible sources that mention it."""
    out: dict[str, set[str]] = {}
    # #1920: two small indexes hold every column of the two large tables read here.
    with bulk_read(conn), index_only_pass(conn):
        with conn.cursor(name="entity_sources") as cursor:
            cursor.itersize = 10_000
            cursor.execute(
                "WITH eligible_chunks AS MATERIALIZED ("
                "SELECT ch.id, ch.source_id FROM cmap.chunk ch "
                "JOIN cmap.source s ON s.id = ch.source_id "
                "WHERE s.map_eligible = true "
                "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace') "
                "SELECT DISTINCT m.entity_id::text, ec.source_id::text "
                "FROM eligible_chunks ec JOIN cmap.mention m ON m.chunk_id = ec.id "
                "WHERE m.entity_id IS NOT NULL"
            )
            for entity_id, source_id in cursor:
                out.setdefault(str(entity_id), set()).add(str(source_id))
    return out


def _pick_quotes_from_rows(
    rows: Sequence[tuple[Any, ...]],
) -> list[dict[str, Any]]:
    """Up to MAX_QUOTES_IN_CONTEXT quotes, prioritizing authoritative + recent sources."""
    deduped: dict[str, tuple[str, str, str, str, str, Any]] = {}
    for row in rows:
        quote = str(row[0])
        title = str(row[1])
        source_id = str(row[2])
        source_role = str(row[3]) if len(row) > 3 and row[3] else "observed_practice"
        authority_tier = str(row[4]) if len(row) > 4 and row[4] else "standard"
        eff_date = row[5] if len(row) > 5 else None
        is_auth = 1 if authority_tier == "authoritative" else 0
        date_str = eff_date.isoformat() if hasattr(eff_date, "isoformat") else str(eff_date or "")
        existing = deduped.get(quote)
        if existing is None:
            deduped[quote] = (quote, title, source_id, source_role, authority_tier, eff_date)
        else:
            prev_auth = 1 if existing[4] == "authoritative" else 0
            prev_date = (
                existing[5].isoformat()
                if hasattr(existing[5], "isoformat")
                else str(existing[5] or "")
            )
            if (is_auth, date_str) > (prev_auth, prev_date) or (
                (is_auth, date_str) == (prev_auth, prev_date) and title < existing[1]
            ):
                deduped[quote] = (quote, title, source_id, source_role, authority_tier, eff_date)

    def _sort_key(item: tuple[str, str, str, str, str, Any]) -> tuple[int, str, str, str]:
        _q, t, _s, _role, tier, eff = item
        is_auth = 1 if tier == "authoritative" else 0
        date_str = eff.isoformat() if hasattr(eff, "isoformat") else str(eff or "")
        return (
            -is_auth,
            "\xff" * 16
            if not date_str
            else "".join(chr(255 - ord(c)) for c in date_str),
            _q,
            t,
        )

    ordered = sorted(deduped.values(), key=_sort_key)
    picked: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    for quote, title, source_id, source_role, authority_tier, eff_date in ordered:
        if source_id not in seen_sources and len(picked) < MAX_QUOTES_IN_CONTEXT:
            seen_sources.add(source_id)
            picked.append(
                {
                    "quote": quote,
                    "title": title,
                    "source_id": source_id,
                    "source_role": source_role,
                    "authority_tier": authority_tier,
                    "effective_date": eff_date,
                }
            )
    for quote, title, source_id, source_role, authority_tier, eff_date in ordered:
        if len(picked) >= MAX_QUOTES_IN_CONTEXT:
            break
        item = {
            "quote": quote,
            "title": title,
            "source_id": source_id,
            "source_role": source_role,
            "authority_tier": authority_tier,
            "effective_date": eff_date,
        }
        if item not in picked:
            picked.append(item)
    return picked


def _quote_rows_bulk(
    conn: psycopg.Connection, entity_ids: list[str]
) -> dict[str, list[tuple[str, str, str, str, str, Any]]]:
    """Load each entity's quote candidates, in one pass for a whole build.

    Keeps only the rows :func:`_pick_quotes_from_rows` can reach: each source's
    best quote for the best ``MAX_QUOTES_IN_CONTEXT`` sources, and twice that
    many quotes overall. The largest entities hold tens of thousands.
    """
    out: dict[str, list[tuple[str, str, str, str, str, Any]]] = {}
    if not entity_ids:
        return out
    order = 'is_auth DESC, effective_date DESC NULLS LAST, quote COLLATE "C"'
    # #1921: index reads of the largest entities alone pass the 2-minute limit.
    with bulk_read(conn):
        rows = conn.execute(
            "WITH quoted AS ("
            "SELECT DISTINCT ON (m.entity_id, m.quote) "
            "m.entity_id, m.quote, s.title, ch.source_id, "
            "s.source_role, s.authority_tier, s.effective_date, "
            "(s.authority_tier = 'authoritative') AS is_auth "
            "FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            "WHERE m.entity_id = ANY(%s::uuid[]) AND s.map_eligible = true "
            "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
            "ORDER BY m.entity_id, m.quote, "
            "(s.authority_tier = 'authoritative') DESC, "
            "s.effective_date DESC NULLS LAST, s.title"
            "), placed AS ("
            "SELECT q.*, "
            f"row_number() OVER (PARTITION BY entity_id, source_id ORDER BY {order}) AS in_source, "
            f"row_number() OVER (PARTITION BY entity_id ORDER BY {order}) AS overall "
            "FROM quoted q"
            "), ranked AS ("
            "SELECT p.*, "
            f"row_number() OVER (PARTITION BY entity_id, in_source = 1 ORDER BY {order}) "
            "AS source_place FROM placed p"
            ") SELECT entity_id::text, quote, title, source_id::text, "
            "source_role, authority_tier, effective_date FROM ranked "
            "WHERE overall <= %s OR (in_source = 1 AND source_place <= %s)",
            (entity_ids, 2 * MAX_QUOTES_IN_CONTEXT, MAX_QUOTES_IN_CONTEXT),
        ).fetchall()
    for eid, quote, title, source_id, source_role, authority_tier, eff_date in rows:
        out.setdefault(str(eid), []).append(
            (str(quote), str(title), str(source_id), str(source_role), str(authority_tier), eff_date)
        )
    return out


def _still_readable(
    conn: psycopg.Connection,
    quotes: dict[str, list[tuple[str, str, str, str, str, Any]]],
    entity_ids: list[str],
) -> dict[str, list[tuple[str, str, str, str, str, Any]]]:
    """The loaded quotes of ``entity_ids`` whose source may still be read now.

    Quotes are loaded once per build, so a source withdrawn since then must not
    reach a prompt.
    """
    wanted = {eid: quotes.get(eid, []) for eid in entity_ids}
    source_ids = sorted({row[2] for rows in wanted.values() for row in rows})
    live = {
        str(row[0])
        for row in conn.execute(
            "SELECT id FROM cmap.source WHERE id = ANY(%s::uuid[]) "
            "AND map_eligible = true AND retracted_at IS NULL "
            "AND visibility_scope = 'workspace'",
            (source_ids,),
        ).fetchall()
    }
    return {eid: [row for row in rows if row[2] in live] for eid, rows in wanted.items()}


def _quote_rows(
    conn: psycopg.Connection, entity_ids: list[str]
) -> list[dict[str, Any]]:
    """Up to MAX_QUOTES_IN_CONTEXT quotes, preferring authoritative and distinct sources."""
    rows = conn.execute(
        "SELECT DISTINCT ON (m.quote) m.quote, s.title, ch.source_id, "
        "s.source_role, s.authority_tier, s.effective_date "
        "FROM cmap.mention m "
        "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        "JOIN cmap.source s ON s.id = ch.source_id "
        "WHERE m.entity_id = ANY(%s::uuid[]) AND s.map_eligible = true "
        "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
        "ORDER BY m.quote, "
        "(s.authority_tier = 'authoritative') DESC, s.effective_date DESC NULLS LAST, s.title",
        (entity_ids,),
    ).fetchall()
    return _pick_quotes_from_rows(
        [
            (str(quote), str(title), str(source_id), str(role), str(tier), eff_date)
            for quote, title, source_id, role, tier, eff_date in rows
        ]
    )


# A disagreement's summary draws on both sides, so both must be live and visible
# to everyone, and both are recorded (#1894).
_DISAGREEMENT_LIVE_SQL = (
    "AND NOT EXISTS (SELECT 1 FROM cmap.source s "
    f"WHERE s.id IN (sa.id, sb.id) AND NOT ({TRACKED_SOURCE_SQL})) "
)


def _load_disagreements_by_entity(
    conn: psycopg.Connection,
) -> dict[str, dict[str, set[str]]]:
    """Entity id -> its open disagreement lines, in canonical order, each with the
    sources behind it. One read, so no line appears without its sources (#2049).
    """
    rows = conn.execute(
        "SELECT DISTINCT ct.id::text, ct.kind, ct.summary, sa.title, sb.title, "
        "m.entity_id::text, sa.id::text, sb.id::text "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "JOIN cmap.relation r ON r.id IN (ct.relation_a, ct.relation_b) "
        "JOIN cmap.mention m ON m.id IN (r.from_mention_id, r.to_mention_id) "
        "WHERE ct.status = 'open' AND ct.kind = ANY(%s) AND m.entity_id IS NOT NULL "
        f"{_DISAGREEMENT_LIVE_SQL}"
        "ORDER BY ct.kind, sa.title, ct.id::text",
        (list(CONFLICT_KINDS),),
    ).fetchall()
    out: dict[str, dict[str, set[str]]] = {}
    for _cid, _kind, summary, title_a, title_b, eid, source_a, source_b in rows:
        line = f"sources disagree: {summary} ({title_a} vs {title_b})"
        out.setdefault(eid, {}).setdefault(line, set()).update((source_a, source_b))
    return out


def _read_record(
    cluster: Mapping[str, Any],
    current: Mapping[str, tuple[Any, ...]],
    read: Mapping[str, set[str]],
) -> dict[str, Any]:
    """What one topic report is written from, to be stored beside it (#1921).

    A record only: nothing is shown or blanked by it. ``unrecorded`` names the
    members whose description was written before its sources were kept, so any
    source naming them may be behind it.
    """
    descriptions: set[str] = set()
    unrecorded = []
    for member in cluster["members"]:
        row = current.get(member["id"])
        if row is None or not member["description"]:
            continue
        descriptions.update(row[2])  # a replaced source it still waits on
        if row[4] is None:
            unrecorded.append(member["id"])
        else:
            descriptions.update(row[4])
    previous = cluster.get("previous") or {}
    carried: set[str] = set()
    if cluster.get("title_override"):  # an older report's title, and its inputs
        older = previous.get("read_record")
        if older is None:
            carried.update(previous.get("source_ids") or ())
        else:
            for key, value in older.items():
                if key != "unrecorded":
                    carried.update(value)
            unrecorded.extend(older.get("unrecorded") or ())
    kinds = {**read, "descriptions": descriptions, "title": carried}
    kinds["handoffs"] = cluster.get("handoff_read") or set()
    record = {key: sorted(value) for key, value in kinds.items() if value}
    if unrecorded:
        record["unrecorded"] = sorted(set(unrecorded))
    return record


def _context_l0_lines(
    conn: psycopg.Connection,
    members: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    function_name: str | None = None,
    handoffs: list[str] | None = None,
    edges_by_entity: dict[str, list[dict[str, Any]]] | None = None,
    disagreements_by_entity: Mapping[str, Iterable[str]] | None = None,
    quotes_by_entity: dict[str, list[tuple[Any, ...]]] | None = None,
    read: dict[str, set[str]] | None = None,
) -> list[str]:
    """Build raw L0 context lines before token fitting.

    ``read`` is given the sources behind the relation, quote and disagreement
    lines, by kind (#1921).
    """
    read = {} if read is None else read
    member_ids = {member["id"] for member in members}
    names = {member["id"]: member["name"] for member in members}
    lines = []
    if function_name:
        lines.append(f"FUNCTION: {function_name}")
    lines.append("ENTITIES:")
    for member in members:
        source_id = _member_source(member, (quotes_by_entity or {}).get(member["id"], ()))
        cited = f" (source_ids: {source_id})" if source_id else ""
        lines.append(
            f"- [{member['type']}] {member['name']}: "
            f"{member['description'] or '(no description)'}{cited}"
        )
    if edges_by_entity is not None:
        seen_edge_ids: set[int] = set()
        scoped = []
        for member_id in sorted(member_ids):
            for edge in edges_by_entity.get(member_id, ()):
                eid_obj = id(edge)
                if (
                    eid_obj not in seen_edge_ids
                    and edge["from"] in member_ids
                    and edge["to"] in member_ids
                ):
                    seen_edge_ids.add(eid_obj)
                    scoped.append(edge)
    else:
        scoped = [
            edge
            for edge in edges
            if edge["from"] in member_ids and edge["to"] in member_ids
        ]
    scoped.sort(key=edge_rank, reverse=True)
    lines.append("EDGES:")
    for edge in scoped[:MAX_EDGES_IN_CONTEXT]:
        read.setdefault("edges", set()).update(edge.get("source_ids") or ())
        descriptions = "; ".join(edge.get("descriptions") or [])
        auth_tag = " [AUTHORITATIVE]" if edge.get("authority_sources") else ""
        score_val = edge.get("score")
        score_part = f" score={score_val}" if score_val is not None else ""
        lines.append(
            f"- {names.get(edge['from'], edge['from'])} -[{edge['rel_type']}]-> "
            f"{names.get(edge['to'], edge['to'])} weight={edge['weight']}{score_part} "
            f"stances={edge.get('stances') or '{}'}{auth_tag} {descriptions}"
        )
    if handoffs:
        lines.append(
            "Hand-offs in / out (relations to entities outside this area; "
            "out leaves the area, in arrives):"
        )
        lines.extend(handoffs)
    if quotes_by_entity is not None:
        raw_quotes: list[tuple[Any, ...]] = []
        for member in members:
            raw_quotes.extend(quotes_by_entity.get(member["id"], ()))
        quotes = _pick_quotes_from_rows(raw_quotes)
    else:
        quotes = _quote_rows(conn, [member["id"] for member in members])
    from brain.scoring import format_source_tag

    lines.append("SOURCES (cite these ids, or the one beside the entity a finding rests on):")
    seen: dict[str, str] = {}
    for item in quotes:
        tag = format_source_tag(
            item.get("source_role"),
            item.get("authority_tier"),
            item.get("effective_date"),
        )
        seen[item["source_id"]] = f"{tag} {item['title']}"
    read.setdefault("quotes", set()).update(seen)
    for source_id, title in seen.items():
        lines.append(f"- {source_id}: {title}")
    lines.append("QUOTES:")
    for item in quotes:
        lines.append(f'- [{item["source_id"]}] "{item["quote"]}"')
    if disagreements_by_entity is not None:
        seen_disagreements: set[str] = set()
        disagreements: list[str] = []
        for member in members:
            found = disagreements_by_entity.get(member["id"], ())
            for line in found:
                if isinstance(found, Mapping):
                    read.setdefault("disagreements", set()).update(found[line])
                if line not in seen_disagreements:
                    seen_disagreements.add(line)
                    disagreements.append(line)
                    if len(disagreements) >= MAX_DISAGREEMENTS:
                        break
            if len(disagreements) >= MAX_DISAGREEMENTS:
                break
    else:
        disagreements = disagreement_lines(conn, [member["id"] for member in members])
    if disagreements:
        lines.append(
            "SOURCES DISAGREE (state these as contradictions or gaps in findings):"
        )
        for line in disagreements:
            lines.append(f"- {line}")
    return lines


def _build_source_aliases(
    source_ids: Iterable[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Map full source UUIDs to deterministic collision-free short aliases ``s<hex8+>``."""
    unique_ids = sorted({str(sid).strip() for sid in source_ids if str(sid).strip()})
    if not unique_ids:
        return {}, {}
    length = 8
    max_len = max(len(sid.replace("-", "")) for sid in unique_ids)
    while length < max_len:
        prefixes = ["s" + sid.replace("-", "")[:length] for sid in unique_ids]
        if len(set(prefixes)) == len(unique_ids):
            break
        length += 1
    uuid_to_alias: dict[str, str] = {}
    alias_to_uuid: dict[str, str] = {}
    for sid in unique_ids:
        compact = sid.replace("-", "")
        alias = "s" + compact[:length]
        if alias in alias_to_uuid:
            alias = "s" + compact
        uuid_to_alias[sid] = alias
        alias_to_uuid[alias] = sid
    return uuid_to_alias, alias_to_uuid


def _resolve_source_aliases(
    report: dict[str, Any], alias_to_uuid: dict[str, str]
) -> None:
    """Translate compact source aliases in ``report['findings']`` back to full UUIDs."""
    if not alias_to_uuid:
        return
    for finding in report.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        resolved: list[str] = []
        seen: set[str] = set()
        for raw_id in finding.get("source_ids") or []:
            sid = str(raw_id).strip()
            canonical = alias_to_uuid.get(sid, sid)
            if canonical and canonical not in seen:
                seen.add(canonical)
                resolved.append(canonical)
        finding["source_ids"] = resolved


def _select_findings(
    findings: Sequence[dict[str, Any]] | list[dict[str, Any]],
    max_findings: int | None,
) -> list[dict[str, Any]]:
    items = [f for f in findings if isinstance(f, dict)]
    if max_findings is None or len(items) <= max_findings:
        return items
    ranked = sorted(
        enumerate(items),
        key=lambda pair: (-(len(pair[1].get("source_ids") or [])), pair[0]),
    )
    return [item for _idx, item in ranked[:max_findings]]


def _render_report_block(
    rows: list[dict[str, Any]],
    uuid_to_alias: dict[str, str],
    *,
    max_findings_per_row: int | None = None,
) -> list[str]:
    lines: list[str] = []
    for row in rows:
        lines.append(f"## {row['title']}")
        lines.append(str(row.get("summary") or ""))
        deduped: dict[tuple[str, str], list[str]] = {}
        repeat_counts: dict[tuple[str, str], int] = {}
        for finding in _select_findings(row.get("findings") or [], max_findings_per_row):
            kind = str(finding.get("kind") or "")
            text = " ".join(str(finding.get("text") or "").split())
            key = (kind, text.lower())
            repeat_counts[key] = repeat_counts.get(key, 0) + 1
            aliases = deduped.setdefault(key, [])
            for raw_id in finding.get("source_ids") or []:
                alias = uuid_to_alias.get(str(raw_id), str(raw_id))
                if alias and alias not in aliases:
                    aliases.append(alias)
        seen_display: set[tuple[str, str]] = set()
        for finding in _select_findings(row.get("findings") or [], max_findings_per_row):
            kind = str(finding.get("kind") or "")
            raw_text = " ".join(str(finding.get("text") or "").split())
            key = (kind, raw_text.lower())
            if key in seen_display:
                continue
            seen_display.add(key)
            extra = repeat_counts[key] - 1
            suffix = f" (+{extra} similar)" if extra > 0 else ""
            # #2448: with only the report's pooled list below, the writer of a
            # parent report had to guess which id stands behind which finding.
            cited = f" (source_ids: {', '.join(deduped[key])})" if deduped[key] else ""
            lines.append(f"- [{kind}] {raw_text}{suffix}{cited}")
        aliases = sorted(
            {
                uuid_to_alias.get(str(sid), str(sid))
                for sid in (row.get("source_ids") or [])
                if str(sid).strip()
            }
        )
        lines.append(f"sources: {', '.join(aliases)}")
    return lines


def _context_reports(
    rows: list[dict[str, Any]],
    frontier: _Frontier,
    header: str | None = None,
    handoffs: list[str] | None = None,
    *,
    max_findings_per_row: int | None = None,
    alias_map: dict[str, str] | None = None,
) -> tuple[str, bool]:
    """Level-1/2 context: child reports with compact aliases and K=40 tree rollup.

    Uses collision-free ``s<uuid8>`` aliases so citation validation survives
    without burning 36-char UUID tokens. When ``len(rows) > MAX_L1_CHILDREN``
    and they cannot be read whole, partitions deterministically into groups of ``ROLLUP_GROUP_SIZE`` and
    summarizes each group once before ``_fit``, eliminating context overflow at
    6x+ scale (#607 phase 1).
    """
    all_source_ids = [
        str(sid)
        for row in rows
        for sid in (row.get("source_ids") or [])
        if str(sid).strip()
    ]
    all_source_ids.extend(
        str(sid)
        for row in rows
        for finding in (row.get("findings") or [])
        if isinstance(finding, dict)
        for sid in (finding.get("source_ids") or [])
        if str(sid).strip()
    )
    unique_sources = sorted(set(all_source_ids))
    compact_aliases = (
        len(rows) > MAX_L1_CHILDREN or len(unique_sources) > MAX_L1_CHILDREN
    )
    if compact_aliases:
        uuid_to_alias, alias_to_uuid = _build_source_aliases(unique_sources)
        if alias_map is not None:
            alias_map.update(alias_to_uuid)
        reports_heading = "REPORTS (cite source aliases such as s1234abcd in source_ids):"
    else:
        uuid_to_alias = {sid: sid for sid in unique_sources}
        reports_heading = "REPORTS:"

    lines: list[str] = []
    if header:
        lines.append(header)
    if handoffs:
        lines.append("Hand-offs in / out:")
        lines.extend(handoffs)
    lines.append(reports_heading)

    # Condense children in groups only when they cannot be read whole.
    if (
        len(rows) > MAX_L1_CHILDREN
        and _tokens(
            "\n".join(
                _render_report_block(
                    rows, uuid_to_alias, max_findings_per_row=max_findings_per_row
                )
            )
        )
        > MAX_CONTEXT_TOKENS
    ):
        ordered = sorted(
            rows,
            key=lambda r: (str(r.get("title") or ""), str(r.get("summary") or "")[:80]),
        )
        groups = [
            ordered[group_idx : group_idx + ROLLUP_GROUP_SIZE]
            for group_idx in range(0, len(ordered), ROLLUP_GROUP_SIZE)
        ]
        group_texts = [
            "\n".join(
                _render_report_block(
                    group, uuid_to_alias, max_findings_per_row=max_findings_per_row
                )
            )
            for group in groups
        ]
        summaries = [""] * len(groups)
        with ThreadPoolExecutor(max_workers=min(REPORT_WORKERS, len(groups))) as pool:
            futures = {
                pool.submit(copy_context().run, _ask_summary, frontier, text): idx
                for idx, text in enumerate(group_texts)
            }
            for future in as_completed(futures):
                summaries[futures[future]] = future.result()
        for idx, (group, summary) in enumerate(zip(groups, summaries, strict=True)):
            group_aliases = sorted(
                {
                    uuid_to_alias.get(str(sid), str(sid))
                    for r in group
                    for sid in (r.get("source_ids") or [])
                    if str(sid).strip()
                }
            )
            titles = "; ".join(str(r.get("title") or "Area") for r in group[:4])
            if len(group) > 4:
                titles += f" (+{len(group) - 4} more)"
            lines.append(f"## Group {idx + 1}: {titles}")
            lines.append(summary)
            lines.append(f"sources: {', '.join(group_aliases)}")
    else:
        lines.extend(
            _render_report_block(
                rows, uuid_to_alias, max_findings_per_row=max_findings_per_row
            )
        )
    return _fit(lines, frontier)


# Raise it when stored reports must be written again though their input is the
# same: a changed check or rewording rule that is not in the files below.
REPORT_RULES = 1
_RULE_PROMPTS = (
    REPORT_PROMPT_PATH,
    SUMMARISE_PROMPT_PATH,
    KNOWLEDGE_PROMPT_PATH,
    REWORD_PROMPT_PATH,
    CHECK_PROMPT_PATH,
    private_talk.PROMPT_PATH,
    private_talk.WHOLE_PROMPT_PATH,
)
_SCORE = re.compile(r"(?<= weight=)(\S+) score=\S+")


def _rules_key(settings: Settings) -> str:
    """Fingerprint of the instructions, models and check rules behind a topic report."""
    seats = ("reports", "flat", private_talk.SEAT)  # writes, rewords, checks
    parts = [
        str(REPORT_RULES),
        private_papers.VERSION,
        SCOPE_L0,
        *(str(stage_model(settings, seat)) for seat in seats),
        *(path.read_text(encoding="utf-8") for path in _RULE_PROMPTS),
    ]
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _input_key(lines: Sequence[str], rules: str) -> str:
    """Fingerprint of all that decides one topic report (#3254): ``rules``, then
    the lines shown to the writer, in any order.

    A relation's score is left out: it falls a little every day with the age of
    its sources and states nothing.
    """
    context = "\n".join(sorted(_SCORE.sub(r"\1", line) for line in lines))
    shown = f"{pop_wording(context)}\0{context}"
    return f"{rules}:{hashlib.sha256(shown.encode('utf-8')).hexdigest()}"


def _keep_unchanged(
    conn: psycopg.Connection, cluster: Mapping[str, Any], graph_version: int
) -> dict[str, Any] | None:
    """Keep a topic's stored text when its writer would read the same (#3254).

    The caller holds the topic's sources. None, and nothing written, when the
    row is blank, held, incomplete, waits to be rewritten, or has other names:
    its questions are found by its title and its exact names.
    """
    row = conn.execute(
        "UPDATE cmap.community c SET graph_version = %s, content_hash = %s, "
        "source_ids = %s::uuid[], read_record = %s::jsonb "
        "WHERE c.id = %s::uuid AND c.input_key = %s AND c.entity_ids = %s::uuid[] "
        "AND c.report_md IS NOT NULL AND c.title IS NOT NULL "
        "AND c.content_hash IS NOT NULL AND NOT c.incomplete "
        "AND c.rewrite_sources IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM cmap.held_report h WHERE h.community_id = c.id) "
        f"RETURNING {_ROW_COLUMNS}",
        (
            graph_version,
            cluster["content_hash"],
            cluster["source_ids"],
            json.dumps(cluster["read_record"]),
            cluster["row_id"],
            cluster["input_key"],
            cluster["member_ids"],
        ),
    ).fetchone()
    return None if row is None else _parse_row(row)


def _ask_report(
    frontier: _Frontier, scope: str, extra_instructions: str, context: str
) -> dict[str, Any]:
    """One community report from the frontier model."""
    template = REPORT_PROMPT_PATH.read_text(encoding="utf-8")
    prompt = (
        template.replace("{{scope}}", scope)
        .replace("{{wording}}", pop_wording(context))
        .replace("{{extra_instructions}}", extra_instructions)
        .replace("{{context}}", context)
    )
    result = frontier.ask(prompt)
    findings = result.get("findings")
    if not isinstance(findings, list):
        findings = []
    open_questions = result.get("open_questions")
    if not isinstance(open_questions, list):
        open_questions = []
    return {
        # Staff see the title beside each question.
        "title": say_in_pop_words(str(result.get("title") or "").strip())
        or "Untitled area",
        "title_en": say_in_pop_words(str(result.get("title_en") or "").strip()),
        "summary": str(result.get("summary") or "").strip(),
        "summary_en": str(result.get("summary_en") or "").strip(),
        "findings": [item for item in findings if isinstance(item, dict)],
        "open_questions": [
            say_in_pop_words(str(item)) for item in open_questions if str(item).strip()
        ],
    }


def _report_md(report: dict[str, Any]) -> str:
    """Render one stored report as Markdown."""
    lines = [f"# {report['title']}", "", report["summary"], "", "## Findings"]
    for finding in report["findings"]:
        lines.append(
            f"- **[{finding.get('kind', '')}]** {finding.get('text', '')} "
            f"_({finding.get('stance', '')})_"
        )
    if report["open_questions"]:
        lines.append("")
        lines.append("## Open questions")
        for question in report["open_questions"]:
            lines.append(f"- {question}")
    handoffs = report.get("handoffs") or []
    if handoffs:
        lines.append("")
        lines.append("## Hand-offs in / out")
        lines.extend(handoffs)
    return "\n".join(lines)


def _cited(findings: Any) -> set[str]:
    """The sources a report's findings name."""
    return {
        str(source_id)
        for finding in findings or []
        if isinstance(finding, dict)
        for source_id in finding.get("source_ids") or []
    }


def _in_own_words(
    conn: psycopg.Connection,
    reports: Sequence[tuple[dict[str, Any], Iterable[tuple[str, str]]]],
    sources: SourceTexts,
    valid_sources: set[str],
    settings: Settings,
    stats: dict[str, Any],
) -> None:
    """#2343: reword what new reports copy from withheld sources.

    Each report comes with the ``(quote, source id)`` pairs its prompt showed.
    It is compared with those quotes and with every source it cites.
    """
    quotes = [list(shown) for _report, shown in reports]
    hidden, _ = withheld_ids(conn, {sid for row in quotes for _quote, sid in row}, set())
    slots: list[tuple[Any, Any]] = []
    items: list[tuple[str, Texts, Texts]] = []
    for (report, _shown), row in zip(reports, quotes, strict=True):
        cited = _cited(report["findings"]) & valid_sources
        sources.load(conn, cited)
        withheld, shown = sources.of(cited)
        withheld += tuple(folded(q) for q, sid in row if sid in hidden)
        shown += tuple(folded(q) for q, sid in row if sid not in hidden)
        places = [(report, key) for key in ("title", "title_en", "summary", "summary_en")]
        places += [(finding, "text") for finding in report["findings"]]
        places += [
            (report["open_questions"], i) for i in range(len(report["open_questions"]))
        ]
        for holder, key in places:
            text = holder.get(key) if isinstance(holder, dict) else holder[key]
            slots.append((holder, key))
            items.append((str(text or ""), withheld, shown))
    changed = reword(items, settings)
    _count_texts(stats, items, changed)
    for index, (text, _cut) in changed.items():
        holder, key = slots[index]
        holder[key] = text
    for report, _shown in reports if changed else ():
        report["title"] = report["title"] or "Untitled area"
        report["findings"] = [f for f in report["findings"] if f.get("text") != ""]
        report["open_questions"] = [q for q in report["open_questions"] if q]


# Added to the second writing of a report the private-talk check refused (#1921).
NOTHING_PRIVATE = (
    "Write nothing about any named person's pay or charges, health, family, private life, "
    "hiring, discipline or how well they work, and nothing that follows from it."
)


def _kept_out(
    reports: Sequence[dict[str, Any] | None],
    again: Callable[[int], dict[str, Any] | None],
    stats: dict[str, Any],
) -> list[dict[str, Any] | None]:
    """#1921, Q126/Q157: what may be stored of each new report, or None.

    A finding or open question that fails is left out. A report whose title or
    summary fails is written once more by ``again``; failing that, it is not
    stored. One that could not be asked is not stored either, and is counted
    apart: the caller then ends the build with ``_wait_for_check``.
    """
    with ThreadPoolExecutor(8) as pool:
        stands = list(
            pool.map(lambda r: None if r is None else report_check.scrub(r), reports)
        )
    out: list[dict[str, Any] | None] = []
    for index, (report, stood) in enumerate(zip(reports, stands, strict=True)):
        if report is not None and stood is False:
            report = again(index)
            stood = False if report is None else report_check.scrub(report)
            stats["reports_rewritten_private"] += 1
        if reports[index] is not None and stood is not True:
            stats["reports_not_asked" if stood is None else "reports_refused_private"] += 1
            report = None
        out.append(report)
    return out


def _wait_for_check(stats: dict[str, Any]) -> None:
    """End the build here. The job waits and is claimed again; what is stored
    stays and is reused (#1921)."""
    logger.warning(
        "communities: the report check cannot be asked; %d written reports not stored, "
        "%d refused, %d stored; the build waits",
        stats["reports_not_asked"],
        stats["reports_refused_private"],
        stats["reports"],
    )
    raise report_check.CheckUnavailableError("the report check cannot be asked; the build waits")


def _count_texts(
    stats: dict[str, Any],
    items: Sequence[tuple[str, Texts, Texts]],
    changed: Mapping[int, tuple[str, bool]],
) -> None:
    """Texts compared with a withheld source, reworded, and cut for want of a rewording."""
    cut = sum(was_cut for _text, was_cut in changed.values())
    stats["texts_checked"] += sum(1 for text, withheld, _ in items if text and withheld)
    stats["texts_reworded"] += len(changed) - cut
    stats["texts_left_out"] += cut


def _reword_stored(
    conn: psycopg.Connection,
    sources: SourceTexts,
    settings: Settings,
    stats: dict[str, Any],
) -> None:
    """#2343: reword what stored reports copy from withheld sources.

    Runs before a build reads them, so no reused report keeps a copy. A report
    the model could not reword loses those sentences and is marked incomplete,
    which has this build write it again.
    """
    started = time.monotonic()
    rows = conn.execute(
        "SELECT id::text, title, report_md, findings FROM cmap.community "
        "WHERE report_md IS NOT NULL AND findings IS NOT NULL"
    ).fetchall()
    translated: dict[str, list[tuple[str, str, str]]] = {}
    for ref_id, field, lang, text in conn.execute(
        "SELECT ref_id::text, field, lang, text FROM cmap.translation "
        "WHERE kind = 'community' AND ref_id = ANY(%s)",
        ([row[0] for row in rows],),
    ).fetchall():
        translated.setdefault(ref_id, []).append((field, lang, text))
    sources.load(conn, {sid for row in rows for sid in _cited(row[3])})
    conn.commit()  # nothing is held open across the model calls

    slots: list[tuple[int, str]] = []
    items: list[tuple[str, Texts, Texts]] = []
    for position, (row_id, title, report_md, findings) in enumerate(rows):
        withheld, shown = sources.of(_cited(findings))
        if not withheld:
            continue
        texts = [str(title or ""), *_split_report_md(report_md)]
        texts += [str(f.get("text") or "") for f in findings]
        texts += _report_tail(report_md)[0]
        texts += [text for _field, _lang, text in translated.get(row_id, [])]
        # By paragraph: a report put together from others can be long.
        for part in dict.fromkeys(p for text in texts for p in text.split("\n\n")):
            slots.append((position, part))
            items.append((part, withheld, shown))
    new_texts: dict[int, dict[str, tuple[str, bool]]] = {}
    changed = reword(items, settings)
    _count_texts(stats, items, changed)
    for index, change in changed.items():
        position, part = slots[index]
        new_texts.setdefault(position, {})[part] = change

    for position, changes in new_texts.items():
        row_id, title, report_md, findings = rows[position]

        def fixed(text: str, changes: dict[str, tuple[str, bool]] = changes) -> str:
            parts = (changes.get(p, (p, False))[0] for p in text.split("\n\n"))
            return "\n\n".join(part for part in parts if part)

        questions, handoffs = _report_tail(report_md)
        heading, summary = _split_report_md(report_md)
        kept = [{**f, "text": fixed(str(f.get("text") or ""))} for f in findings]
        kept = [finding for finding in kept if finding["text"]]
        body = _report_md(
            {
                "title": fixed(heading) or "Untitled area",
                "summary": fixed(summary),
                "findings": kept,
                "open_questions": [q for q in map(fixed, questions) if q],
                "handoffs": handoffs,
            }
        )
        # Unless a withdrawal or another build replaced the text meanwhile.
        written = conn.execute(
            "UPDATE cmap.community SET title = %s, report_md = %s, findings = %s, "
            "incomplete = incomplete OR %s WHERE id = %s AND report_md = %s RETURNING id",
            (
                fixed(str(title or "")) or "Untitled area",
                body,
                json.dumps(kept, ensure_ascii=False),
                any(cut for _text, cut in changes.values()),
                row_id,
                report_md,
            ),
        ).fetchone()
        if written is None:
            continue
        for field, lang, text in translated.get(row_id, []):
            if fixed(text) != text:
                conn.execute(
                    "UPDATE cmap.translation SET text = %s WHERE kind = 'community' "
                    "AND ref_id = %s AND field = %s AND lang = %s AND text = %s",
                    (fixed(text) or "—", row_id, field, lang, text),
                )
    conn.commit()
    stats["stored_texts_seconds"] = round(time.monotonic() - started, 1)
    logger.info(
        "communities: stored texts checked for copies: %d, reworded %d, left out %d, in %.1fs",
        stats["texts_checked"],
        stats["texts_reworded"],
        stats["texts_left_out"],
        stats["stored_texts_seconds"],
    )


def _report_tail(report_md: str) -> tuple[list[str], list[str]]:
    """The open questions and hand-off lines ``_report_md`` rendered."""
    body, _, handoffs = report_md.partition("\n## Hand-offs in / out\n")
    _, _, questions = body.partition("\n## Open questions\n")
    return (
        [line[2:] for line in questions.splitlines() if line.startswith("- ")],
        handoffs.splitlines(),
    )


def _filter_findings(
    report: dict[str, Any], valid_sources: set[str]
) -> tuple[list[dict[str, Any]], int]:
    """Keep only findings citing at least one real source; count the rest."""
    kept: list[dict[str, Any]] = []
    dropped = 0
    for finding in report["findings"]:
        source_ids = [
            str(source_id)
            for source_id in (finding.get("source_ids") or [])
            if str(source_id) in valid_sources
        ]
        if not source_ids:
            dropped += 1
            continue
        finding["source_ids"] = source_ids
        kept.append(finding)
    return kept, dropped


def _store(
    conn: psycopg.Connection,
    level: int,
    parent_id: str | None,
    report: dict[str, Any],
    entity_ids: list[str],
    graph_version: int,
    valid_sources: set[str],
    *,
    row_id: str | None = None,
    function_id: str | None = None,
    content_hash: str = "",
    incomplete: bool = False,
    title_override: str | None = None,
    source_ids: Sequence[str] | None = None,
    cut: bool = False,
    waiting: Iterable[str] = (),
    cleared: Iterable[str] = (),
    read_record: Mapping[str, Any] | None = None,
    input_key: str | None = None,
) -> tuple[str, int]:
    """Write one report, updating its stable row in place when there is one.

    ``row_id`` is the report's stable identity (the function's id at level 1,
    the Jaccard-matched cluster id at level 0, the company row at level 2);
    updating that row keeps every ``cmap.recommendation`` / ``cmap.review_flag``
    reference valid across rebuilds. ``title_override`` keeps a matched
    cluster's title (and sets the function name at level 1).
    """
    findings, dropped = _filter_findings(report, valid_sources)
    report["findings"] = findings
    # ``waiting``: what the input text was itself written from, when some of it
    # has not been rewritten since a source was replaced (#1921).
    waiting = sorted({str(item) for item in waiting})
    stored_sources = sorted(
        {str(source) for source in (source_ids or ()) if source}
        | {
            str(source_id)
            for finding in findings
            for source_id in finding.get("source_ids") or []
            if source_id
        }
    )
    if title_override is not None:
        report["title"] = title_override
        report["title_en"] = ""
    title_en = str(report.get("title_en") or "").strip()
    summary_en = str(report.get("summary_en") or "").strip()
    canonical = {
        "title": title_en or report["title"],
        "summary": summary_en or report["summary"],
        "findings": findings,
        "open_questions": report["open_questions"],
        "handoffs": report.get("handoffs") or [],
    }
    if cut:
        canonical["summary"] = f"{canonical['summary']}\n\n{CUT_NOTE}"
    community_id = row_id or str(uuid.uuid4())
    row = conn.execute(
        "INSERT INTO cmap.community (id, level, parent_id, title, report_md, "
        "findings, entity_ids, graph_version, content_hash, incomplete, function_id, "
        "source_ids, rewrite_sources, cleared_ids, read_record, input_key) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s::uuid[], "
        "%s::uuid[], %s::jsonb, %s) "
        "ON CONFLICT (id) DO UPDATE SET parent_id = EXCLUDED.parent_id, "
        "title = EXCLUDED.title, report_md = EXCLUDED.report_md, "
        "findings = EXCLUDED.findings, entity_ids = EXCLUDED.entity_ids, "
        "graph_version = EXCLUDED.graph_version, "
        "content_hash = EXCLUDED.content_hash, incomplete = EXCLUDED.incomplete, "
        "function_id = EXCLUDED.function_id, source_ids = EXCLUDED.source_ids, "
        "rewrite_sources = EXCLUDED.rewrite_sources, "
        "cleared_ids = EXCLUDED.cleared_ids, read_record = EXCLUDED.read_record, "
        "input_key = EXCLUDED.input_key "
        "RETURNING id",
        (
            community_id,
            level,
            parent_id,
            canonical["title"],
            _report_md(canonical),
            json.dumps(findings, ensure_ascii=False),
            entity_ids,
            graph_version,
            content_hash,
            incomplete,
            function_id,
            stored_sources,
            waiting or None,
            sorted(set(cleared).intersection(stored_sources)) or None,
            None if read_record is None else json.dumps(read_record),
            input_key,
        ),
    ).fetchone()
    community_id = str(row[0])
    if row_id is not None:
        # Only translations supplied by this write still describe the report.
        conn.execute(
            "DELETE FROM cmap.translation WHERE kind = 'community' AND ref_id = %s "
            "AND lang = 'zh-CN' AND field IN ('title', 'summary')",
            (community_id,),
        )
    translations = [
        ("title", "en", canonical["title"]),
        ("summary", "en", canonical["summary"]),
    ]
    if (
        canonical["title"] != report["title"]
        or detect_language(str(report["title"])) == "zh"
    ):
        translations.append(("title", "zh-CN", report["title"]))
        summary_zh = report["summary"] + (f"\n\n{CUT_NOTE_ZH}" if cut else "")
        translations.append(("summary", "zh-CN", summary_zh))
    for field, lang, text in translations:
        upsert_translation("community", community_id, field, lang, text, conn=conn)
    return community_id, dropped


def _closest_passages(conn: psycopg.Connection, vector: list[float]) -> list[str]:
    """The passages in the whole brain nearest one question."""
    vec = vector_literal(vector)
    if get_settings().brain_passage_signature_search_enabled and passage_index.ready(conn):
        texts = passage_index.closest_texts(
            conn, vector, vec=vec, limit=PASSAGES_PER_QUESTION
        )
    else:
        rows = conn.execute(
            "SELECT text FROM cmap.chunk WHERE embedding IS NOT NULL "
            "ORDER BY embedding <=> %s::vector LIMIT %s",
            (vec, PASSAGES_PER_QUESTION),
        ).fetchall()
        texts = [str(row[0]) for row in rows]
    return [" ".join(text.split())[:PASSAGE_CHARS] for text in texts]


def _departments(conn: psycopg.Connection) -> list[str]:
    """The departments active employees say they work in (their own wording)."""
    rows = conn.execute(
        # to_jsonb: the directory's own department column is optional.
        "SELECT DISTINCT trim(COALESCE(NULLIF(trim(f.department), ''), NULLIF(trim(to_jsonb(e)->>'department'), ''))) "
        "FROM public.employees e LEFT JOIN cmap.employee_flags f ON f.employee_id = e.id "
        "WHERE e.disabled_at IS NULL AND COALESCE(NULLIF(trim(f.department), ''), NULLIF(trim(to_jsonb(e)->>'department'), '')) IS NOT NULL "
        "ORDER BY 1"
    ).fetchall()
    return [str(row[0]) for row in rows]


_TRAILING_PARENS = re.compile(r"\s*[（(][^()（）]*[)）]\s*$")
_POLLUTED_SEPARATORS = re.compile(r"[/|\\;:→=•·&+,@0-9]|->")
_CONJUNCTION_RE = re.compile(
    r"\b(?:and|or|for|with|from|to|via|by|as)\b", re.IGNORECASE
)
_NON_PERSON_WORDS = frozenset(
    {
        "designer",
        "designers",
        "manager",
        "director",
        "coordinator",
        "lead",
        "assistant",
        "buyer",
        "buyers",
        "team",
        "dept",
        "department",
        "division",
        "licensor",
        "vendor",
        "factory",
        "supplier",
        "client",
        "customer",
        "staff",
        "intern",
        "analyst",
        "specialist",
        "engineer",
        "representative",
        "contact",
        "owner",
        "proxy",
        "shared",
        "recipient",
        "person",
        "employee",
        "unknown",
        "tbd",
        "sales",
        "salesman",
        "salesperson",
        "licensing",
        "production",
        "operations",
        "admin",
        "shipping",
        "logistics",
        "warehouse",
        "accounting",
        "finance",
        "legal",
        "tech",
        "technical",
        "creative",
        "senior",
        "junior",
        "head",
        "vp",
        "ceo",
        "coo",
        "cfo",
        "pm",
        "qc",
        "qa",
        "pd",
        "new",
        "other",
        "all",
        "everyone",
        "anybody",
        "someone",
        "nobody",
        "him",
        "her",
        "them",
        "oracle",
    }
)


def _fold_person_key(name: str) -> str:
    """Normalised accent-free key with trailing parentheticals stripped."""
    text = " ".join(str(name or "").split())
    while True:
        stripped = _TRAILING_PARENS.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )
    return " ".join(folded.split()).casefold()


def _clean_area_person(raw: str) -> str | None:
    """Return a clean person name or None for lane headers, roles, and junk."""
    text = " ".join(str(raw or "").split())
    while True:
        stripped = _TRAILING_PARENS.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    if not text or text.casefold() == "the oracle":
        return None
    if _POLLUTED_SEPARATORS.search(text) or _CONJUNCTION_RE.search(text):
        return None
    tokens = text.split()
    if len(tokens) == 1 and text.isascii() and text.islower():
        return None
    lower_tokens = [tok.strip(".,!?'\"()[]{}").casefold() for tok in tokens]
    if any(tok in _NON_PERSON_WORDS for tok in lower_tokens if tok):
        return None
    if len(lower_tokens) != len(set(lower_tokens)):
        return None
    if text.isascii() and len(tokens) > 3:
        return None
    return text


def _active_employee_maps(
    conn: psycopg.Connection,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(by_email, by_folded_name)`` for active company employees."""
    rows = conn.execute(
        "SELECT name, email FROM public.employees "
        "WHERE disabled_at IS NULL AND name IS NOT NULL ORDER BY name, id"
    ).fetchall()
    by_email: dict[str, str] = {}
    by_folded_name: dict[str, str] = {}
    for name_val, email_val in rows:
        name = " ".join(str(name_val).split())
        if not name or name.casefold() == "the oracle":
            continue
        if _POLLUTED_SEPARATORS.search(name) or "ai test" in name.casefold():
            continue
        if email_val:
            by_email.setdefault(str(email_val).strip().casefold(), name)
        key = _fold_person_key(name)
        if key:
            by_folded_name.setdefault(key, name)
    return by_email, by_folded_name


def _area_people_bulk(conn: psycopg.Connection, entity_ids: list[str]) -> dict[str, str]:
    """Map Person entity id -> canonical employee name for a batch (#589)."""
    if not entity_ids:
        return {}
    rows = conn.execute(
        "SELECT id::text, canonical_name FROM cmap.entity WHERE entity_type = 'Person' "
        "AND id = ANY(%s::uuid[])",
        (entity_ids,),
    ).fetchall()
    by_email, by_folded_name = _active_employee_maps(conn)
    out: dict[str, str] = {}
    for eid, raw in rows:
        raw_str = str(raw or "").strip()
        if not raw_str:
            continue
        email_hit = by_email.get(raw_str.casefold())
        if email_hit:
            out[str(eid)] = email_hit
            continue
        if _clean_area_person(raw_str) is None:
            continue
        emp_hit = by_folded_name.get(_fold_person_key(raw_str))
        if emp_hit:
            out[str(eid)] = emp_hit
    return out


def _vet_question_groups(  # noqa: C901 - over the limit before the check existed
    conn: psycopg.Connection,
    groups: list[tuple[list[str], list[str]]],
    frontier: _Frontier,
    settings: Settings,
    *,
    departments: list[str] | None = None,
) -> list[dict[str, dict[str, Any]]]:
    """Vet candidate questions across multiple areas with bulk embeddings and parallel batches."""
    out: list[dict[str, dict[str, Any]]] = [{} for _ in groups]
    unique_questions: list[str] = []
    seen_q: set[str] = set()
    for questions, _people in groups:
        for question in questions:
            if question not in seen_q:
                seen_q.add(question)
                unique_questions.append(question)
    if not unique_questions:
        return out
    try:
        vectors = embed_texts(unique_questions, settings)
    except Exception:  # noqa: BLE001 - never fail the run
        logger.warning(
            "question vetting could not embed %d questions", len(unique_questions)
        )
        return out

    passages_by_q: dict[str, str] = {}
    for question, vector in zip(unique_questions, vectors, strict=True):
        passages = "\n".join(
            f"  - {text}" for text in _closest_passages(conn, vector)
        )
        passages_by_q[question] = passages or "  (no passages)"

    dept_list = _departments(conn) if departments is None else departments
    by_lower = {dep.lower(): dep for dep in dept_list}
    raw_template = KNOWLEDGE_PROMPT_PATH.read_text(encoding="utf-8").replace(
        "{{departments}}", "\n".join(dept_list) or "(none)"
    )

    by_people: dict[tuple[str, ...], list[tuple[int, str]]] = {}
    for group_idx, (questions, people) in enumerate(groups):
        if not questions:
            continue
        people_key = tuple(people)
        bucket = by_people.setdefault(people_key, [])
        for question in questions:
            bucket.append((group_idx, question))

    tasks: list[tuple[tuple[str, ...], list[tuple[int, str]], str]] = []
    for people_key, items in by_people.items():
        template = raw_template.replace(
            "{{people}}", "\n".join(people_key) or "(none)"
        )
        for start in range(0, len(items), CHECK_BATCH):
            batch_items = items[start : start + CHECK_BATCH]
            blocks = [
                f"{number}. {question}\n{passages_by_q[question]}"
                for number, (_gidx, question) in enumerate(batch_items, start=1)
            ]
            tasks.append(
                (
                    people_key,
                    batch_items,
                    template.replace("{{candidates}}", "\n\n".join(blocks)),
                )
            )

    if not tasks:
        return out

    responses: list[dict[str, Any] | None] = [None] * len(tasks)
    if len(tasks) == 1:
        try:
            responses[0] = frontier.ask(tasks[0][2])
        except FrontierCapReached:
            raise
        except Exception:  # noqa: BLE001 - never fail the run
            logger.warning("question vetting failed for %d questions", len(tasks[0][1]))
    else:
        with ThreadPoolExecutor(max_workers=min(REPORT_WORKERS, len(tasks))) as pool:
            futures = {
                pool.submit(copy_context().run, frontier.ask, prompt): idx
                for idx, (_pk, _items, prompt) in enumerate(tasks)
            }
            for future in as_completed(futures):
                idx = futures[future]
                try:
                    responses[idx] = future.result()
                except FrontierCapReached:
                    raise
                except Exception:  # noqa: BLE001 - never fail the run
                    logger.warning(
                        "question vetting failed for %d questions",
                        len(tasks[idx][1]),
                    )

    for (people_key, batch_items, _prompt), result in zip(
        tasks, responses, strict=True
    ):
        if not isinstance(result, dict):
            continue
        results = result.get("results")
        if not isinstance(results, list):
            continue
        people_lower = {name.lower(): name for name in people_key}
        for item in results:
            if not isinstance(item, dict):
                continue
            try:
                number = int(item.get("n"))
                importance = int(item.get("importance"))
            except (TypeError, ValueError):
                continue
            if not 1 <= number <= len(batch_items):
                continue
            group_idx, question = batch_items[number - 1]
            out[group_idx][question] = {
                "answered": bool(item.get("answered")),
                "importance": max(1, min(5, importance)),
                "person": people_lower.get(
                    str(item.get("person") or "").strip().lower(), ""
                ),
                "department": by_lower.get(
                    str(item.get("department") or "").strip().lower(), ""
                ),
            }
    return out


def _worth_asking(verdicts: dict[str, dict[str, Any]], limit: int) -> list[str]:
    """Unanswered, important questions — the most important ``limit`` of them."""
    good = [
        question
        for question, verdict in verdicts.items()
        if not verdict["answered"] and verdict["importance"] >= MIN_IMPORTANCE
    ]
    good.sort(key=lambda question: -verdicts[question]["importance"])
    return good[: max(0, limit)]


def _store_open_questions(
    conn: psycopg.Connection,
    report: dict[str, Any],
    entity_ids: list[str],
    source_ids: list[str],
    frontier: _Frontier,
    settings: Settings,
    seen: set[str],
    *,
    departments: list[str] | None = None,
) -> int:
    """Store the report's few questions that matter and the brain cannot answer.

    ``seen`` holds this run's questions only, so one gap raised by several
    reports in the same run is stored once.
    """
    return _store_open_questions_chunk(
        conn,
        [(report, entity_ids)],
        [source_ids],
        frontier,
        settings,
        seen,
        departments=departments,
    )


def _store_open_questions_chunk(
    conn: psycopg.Connection,
    entries: list[tuple[dict[str, Any], list[str]]],
    sources: list[list[str]],
    frontier: _Frontier,
    settings: Settings,
    seen: set[str],
    *,
    departments: list[str] | None = None,
) -> int:
    """Store vetted open questions for a chunk of reports in batched bulk calls."""
    chosen = _prepare_open_questions(
        conn, entries, frontier, settings, seen, departments=departments
    )
    return sum(
        _insert_open_questions(conn, report, entity_ids, source_ids, questions)
        for (report, entity_ids), source_ids, questions in zip(
            entries, sources, chosen, strict=True
        )
    )


def _prepare_open_questions(
    conn: psycopg.Connection,
    entries: list[tuple[dict[str, Any], list[str]]],
    frontier: _Frontier,
    settings: Settings,
    seen: set[str],
    *,
    departments: list[str] | None = None,
) -> list[list[tuple[str, dict[str, Any]]]]:
    """Every model call for a chunk's questions, writing nothing."""
    if not entries:
        return []
    fresh_per_entry: list[list[str]] = []
    to_translate: list[tuple[int, int, str]] = []
    for entry_idx, (report, _entity_ids) in enumerate(entries):
        fresh: list[str] = []
        for question in report["open_questions"]:
            key = " ".join(question.lower().split())
            if key and key not in seen:
                seen.add(key)
                q_text = str(question or "").strip()
                if q_text:
                    fresh.append(q_text)
                    if looks_english(q_text) is not True:
                        to_translate.append((entry_idx, len(fresh) - 1, q_text))
        fresh_per_entry.append(fresh)

    if to_translate:
        if len(to_translate) == 1:
            e_idx, q_idx, q_text = to_translate[0]
            fresh_per_entry[e_idx][q_idx] = (
                ensure_english_question(q_text, frontier.ask) or ""
            )
        else:
            with ThreadPoolExecutor(
                max_workers=min(REPORT_WORKERS, len(to_translate))
            ) as pool:
                futures = {
                    pool.submit(copy_context().run, ensure_english_question, q_text, frontier.ask): (
                        e_idx,
                        q_idx,
                    )
                    for e_idx, q_idx, q_text in to_translate
                }
                for future in as_completed(futures):
                    e_idx, q_idx = futures[future]
                    try:
                        fresh_per_entry[e_idx][q_idx] = future.result() or ""
                    except FrontierCapReached:
                        raise

    english_per_entry: list[list[str]] = [
        [say_in_pop_words(q) for q in qs if q] for qs in fresh_per_entry
    ]
    all_eids = sorted(
        {
            str(eid)
            for idx, (_rep, eids) in enumerate(entries)
            if english_per_entry[idx]
            for eid in eids
        }
    )
    people_by_id = _area_people_bulk(conn, all_eids)
    groups: list[tuple[list[str], list[str]]] = []
    for idx, (_report, entity_ids) in enumerate(entries):
        people = sorted(
            {people_by_id[str(eid)] for eid in entity_ids if str(eid) in people_by_id}
        )[:MAX_PEOPLE_IN_CHECK]
        groups.append((english_per_entry[idx], people))

    verdicts_per_entry = _vet_question_groups(
        conn, groups, frontier, settings, departments=departments
    )
    return [
        [
            (question, verdicts[question])
            for question in _worth_asking(verdicts, MAX_QUESTIONS_PER_AREA)
        ]
        for verdicts in verdicts_per_entry
    ]


def _shown_quote_sources(
    cluster: dict[str, Any], quotes_by_entity: dict[str, list[tuple[Any, ...]]]
) -> set[str]:
    """The documents a topic's prompt shows, picked as ``_context_l0_lines`` does."""
    rows = [q for eid in cluster["member_ids"] for q in quotes_by_entity.get(eid, ())]
    beside = {
        _member_source(member, quotes_by_entity.get(member["id"], ()))
        for member in cluster["members"]
    }
    return {item["source_id"] for item in _pick_quotes_from_rows(rows)} | (beside - {None})


def _member_source(
    member: dict[str, Any], rows: Sequence[tuple[Any, ...]]
) -> str | None:
    """One document that mentions this entity, for its line in the prompt (#2448).

    A topic's few quotes rarely reach the documents a description was written
    from, so the writer cited whatever it was shown. A document that states the
    description comes first (#2465); most have none, and an entity without any
    document would make the writer borrow another one's again.
    """
    def plain(text: Any) -> str:
        return " ".join(str(text or "").casefold().split()).removesuffix(".")

    said = plain(member["description"])
    name = plain(member["name"])
    stated = {said, f"{name}: {said}", f"{name} {said}"}
    own = [row for row in rows if said and plain(row[0]) in stated]
    picked = _pick_quotes_from_rows(own or rows)
    return picked[0]["source_id"] if picked else None


def _question_sources(
    report: dict[str, Any], shown: Iterable[str], valid_sources: set[str]
) -> list[str]:
    """The documents a report's questions can come from (#2342).

    Those its findings name and those its prompt showed: quotes for a topic,
    the findings of the reports below for a department or the company. Not every
    document of every member, thousands of them, or any withdrawal would hide
    the question. The report itself follows those, and writing it again
    replaces its questions.
    """
    return sorted((_cited(report.get("findings")) | set(shown)) & valid_sources)


def _insert_open_questions(
    conn: psycopg.Connection,
    report: dict[str, Any],
    entity_ids: list[str],
    source_ids: list[str],
    questions: list[tuple[str, dict[str, Any]]],
) -> int:
    """Write one report's prepared questions; the caller commits.

    ``source_ids`` (``_question_sources``) decide who is shown a question.
    A question lists only the members its own words name (sql/203). Which
    report it belongs to is the fingerprint of all of them, written with it.
    """
    for question, verdict in questions:
        conn.execute(
            "WITH q AS (INSERT INTO cmap.open_question "
            "(question, why, entity_ids, state, priority, suggested_person, department, "
            "source_ids) VALUES (%(question)s, %(why)s, "
            "cmap.named_in(%(question)s, %(members)s::uuid[]), 'open', %(priority)s, "
            "%(person)s, %(department)s, %(sources)s::uuid[]) RETURNING id) "
            "INSERT INTO cmap.question_list_key (question_id, list_key) "
            "SELECT id, md5((%(members)s::uuid[])::text)::uuid FROM q",
            {
                "question": question,
                "why": report["title"],
                "members": entity_ids,
                "priority": verdict["importance"],
                "person": verdict["person"] or None,
                "department": verdict["department"],
                "sources": source_ids,
            },
        )
    return len(questions)


def _refresh_open_questions(
    conn: psycopg.Connection,
    run_started: Any,
    kept_rows: set[str],
    frontier: _Frontier,
    settings: Settings,
    *,
    departments: list[str] | None = None,
) -> int:
    """Retire waiting questions that no longer deserve to be asked.

    A rebuilt area's questions were regenerated from current knowledge, so its
    old unasked ones go. Unasked questions of areas kept as they were are
    vetted again: answered or unimportant ones go, and each area keeps at most
    ``MAX_QUESTIONS_PER_AREA``. Contradiction gaps are independent of report
    areas and are vetted once an eligible evidence contributor is available.
    A question the check could not judge stays as it is, and so does a hidden
    one of a kept area: its words are not sent to the model (#2342).
    """
    shown_sql, _ = question_shown_sql("q")
    rows = conn.execute(
        "SELECT id::text, question, entity_ids, starts_with(why, %s), skipped_by, "
        f"{shown_sql}, ({private_reports.QUESTION_KEY})::text FROM cmap.open_question q "
        "WHERE state = 'open' AND target_employee_id IS NULL AND created_at < %s "
        "ORDER BY created_at, id",
        (GAP_WHY_PREFIX, run_started),
    ).fetchall()
    # A report's question is its report's by the fingerprint of the report's
    # members (sql/197); its own list only names what it is about.
    members_by_key = {
        key: [str(item) for item in ids]
        for key, ids in conn.execute(
            "SELECT md5(entity_ids::text)::uuid::text, entity_ids FROM cmap.community "
            "WHERE id = ANY(%s::uuid[]) "
            "AND md5(entity_ids::text)::uuid::text = ANY(%s::text[])",
            (sorted(kept_rows), sorted({row[-1] for row in rows})),
        ).fetchall()
    }
    retire: list[str] = []
    areas: dict[tuple[str, bool], list[tuple[str, str, list[str]]]] = {}
    gap_targets: dict[str, tuple[str | None, str | None, str]] = {}
    for qid, question, ids, is_gap, skipped_by, shown, list_key in rows:
        entity_ids = [str(item) for item in (ids or [])]
        if not shown and (is_gap or list_key in members_by_key):
            continue
        if is_gap:
            department, person, target = gap_target(conn, entity_ids, [])
            if target is None or target in {str(item) for item in skipped_by}:
                continue
            gap_targets[qid] = (department, person, target)
            area, about = " ".join(sorted(set(entity_ids))), entity_ids
        elif list_key not in members_by_key:
            retire.append(str(qid))
            continue
        else:
            area, about = list_key, members_by_key[list_key]
        areas.setdefault((area, is_gap), []).append((qid, str(question), about))
    dept_list = _departments(conn) if departments is None else departments
    area_values = list(areas.values())
    for start in range(0, len(area_values), 64):
        area_chunk = area_values[start : start + 64]
        chunk_eids = sorted(
            {str(eid) for members in area_chunk for eid in members[0][2]}
        )
        people_by_id = _area_people_bulk(conn, chunk_eids)
        groups: list[tuple[list[str], list[str]]] = []
        chunk_maps: list[dict[str, str]] = []
        for members in area_chunk:
            ids_by_question: dict[str, str] = {}
            for qid, question, _ids in members:
                if question in ids_by_question:
                    retire.append(qid)
                else:
                    ids_by_question[question] = qid
            people = sorted(
                {
                    people_by_id[str(eid)]
                    for eid in members[0][2]
                    if str(eid) in people_by_id
                }
            )[:MAX_PEOPLE_IN_CHECK]
            groups.append((list(ids_by_question), people))
            chunk_maps.append(ids_by_question)
        verdicts_chunk = _vet_question_groups(
            conn, groups, frontier, settings, departments=dept_list
        )
        for ids_by_question, verdicts in zip(chunk_maps, verdicts_chunk, strict=True):
            keep = set(_worth_asking(verdicts, MAX_QUESTIONS_PER_AREA))
            for question, verdict in verdicts.items():
                qid = ids_by_question[question]
                if question not in keep:
                    retire.append(qid)
                    continue
                department, person, target = gap_targets.get(
                    qid, (verdict["department"], verdict["person"] or None, None)
                )
                conn.execute(
                    "UPDATE cmap.open_question SET priority = %s, suggested_person = %s, "
                    "department = %s, target_employee_id = %s WHERE id = %s "
                    "AND state = 'open' AND target_employee_id IS NULL "
                    "AND (%s::uuid IS NULL OR NOT (%s::uuid = ANY(skipped_by)))",
                    (
                        verdict["importance"],
                        person,
                        department,
                        target,
                        qid,
                        target,
                        target,
                    ),
                )
        conn.commit()
    if retire:
        conn.execute(
            "UPDATE cmap.open_question SET state = 'dismissed' WHERE id = ANY(%s::uuid[]) "
            "AND state = 'open' AND target_employee_id IS NULL",
            (retire,),
        )
    conn.commit()
    return len(retire)


def _split_report_md(report_md: str) -> tuple[str, str]:
    """Recover ``(title, summary)`` from the Markdown ``_report_md`` renders."""
    head = str(report_md).split("\n## Findings", 1)[0]
    title, _, summary = head.partition("\n\n")
    if title.startswith("# "):
        title = title[2:]
    return title.strip(), summary.strip()


def _parse_row(row: Any) -> dict[str, Any]:
    """One community row as reuse metadata (title/summary split from report_md)."""
    title, summary = _split_report_md(row[2] or "")
    findings = row[3] if isinstance(row[3], list) else json.loads(row[3] or "[]")
    title = title or str(row[1] or "")
    return {
        "row_id": str(row[0]),
        # #1921: blanked rows once came back titled "None"; never carry it on.
        "title": "" if title == "None" else title,
        "has_text": row[2] is not None,
        "source_ids": None
        if row[7] is None
        else frozenset(str(item) for item in row[7]),
        "summary": summary,
        "findings": findings,
        "entity_ids": frozenset(str(item) for item in (row[4] or [])),
        "content_hash": row[5],
        "incomplete": bool(row[6]),
        # Set while the text waits to be rewritten from a replaced source.
        "rewrite": frozenset(str(item) for item in row[8] or []),
        # Closed sources in the lineage that this text was asked about.
        "cleared": frozenset(str(item) for item in row[9] or []),
    }


_ROW_COLUMNS = (
    "id::text, title, report_md, findings, entity_ids, content_hash, incomplete, "
    "source_ids::text[], rewrite_sources::text[], cleared_ids::text[]"
)


def _previous_l0_rows(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Level-0 rows as stored, for Jaccard identity matching and reuse.

    A rerun over the same graph matches each new cluster to these rows,
    reusing the matched row's id and title (and its whole report when the
    content hash is unchanged), so a pass stopped partway continues where it
    died.
    """
    rows = conn.execute(
        f"SELECT {_ROW_COLUMNS}, function_id::text, read_record, input_key "
        "FROM cmap.community WHERE level = 0"
    ).fetchall()
    out = []
    for row in rows:
        parsed = _parse_row(row)
        parsed["function_id"] = str(row[10]) if row[10] is not None else None
        parsed["read_record"] = row[11]
        parsed["input_key"] = row[12]
        out.append(parsed)
    return out


def _stored_topics(conn: psycopg.Connection, topic_ids: list[str]) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        f"SELECT {_ROW_COLUMNS} FROM cmap.community "
        "WHERE id = ANY(%s::uuid[]) AND report_md IS NOT NULL "
        "AND source_ids IS NOT NULL",
        (topic_ids,),
    ).fetchall()
    return {str(row[0]): _parse_row(row) for row in rows}


def _stored_row(conn: psycopg.Connection, row_id: str) -> dict[str, Any] | None:
    """One community row by id, or None."""
    row = conn.execute(
        f"SELECT {_ROW_COLUMNS} FROM cmap.community WHERE id = %s", (row_id,)
    ).fetchone()
    return None if row is None else _parse_row(row)


def _company_row(conn: psycopg.Connection) -> dict[str, Any] | None:
    """The newest level-2 row (the company report's stable identity)."""
    row = conn.execute(
        f"SELECT {_ROW_COLUMNS} FROM cmap.community WHERE level = 2 "
        "ORDER BY graph_version DESC, created_at DESC LIMIT 1"
    ).fetchone()
    return None if row is None else _parse_row(row)


def _summary_of(stored: dict[str, Any]) -> dict[str, Any]:
    """The parent-facing summary block of one report."""
    return {
        "title": stored["title"],
        # The cut note is for readers; a parent report is not told to repeat it.
        "summary": stored["summary"].replace(f"\n\n{CUT_NOTE}", ""),
        "findings": stored["findings"],
        "source_ids": sorted(
            {
                source_id
                for finding in stored["findings"]
                for source_id in finding.get("source_ids", [])
            }
        ),
    }


def _ask_with_retry(
    frontier: _Frontier, scope: str, extra_instructions: str, context: str
) -> dict[str, Any] | None:
    """One community report; a flaky answer never kills the pass.

    ``frontier.ask`` already retries transient failures; one more full ask
    follows before the community is skipped and counted.
    """
    try:
        return _ask_report(frontier, scope, extra_instructions, context)
    except FrontierCapReached:
        raise
    except Exception as exc:
        logger.warning("community report failed: %s", exc)
    try:
        return _ask_report(frontier, scope, extra_instructions, context)
    except FrontierCapReached:
        raise
    except Exception as exc:
        logger.warning("community report failed on retry: %s", exc)
        return None


def _ask_many(
    frontier: _Frontier,
    tasks: list[tuple[str, str, str]],
    workers: int = REPORT_WORKERS,
) -> list[dict[str, Any] | None]:
    """Run report asks on a bounded pool, preserving input order in results.

    Only the frontier calls are parallel; contexts are built before and every
    store runs after, so the written rows are identical to a serial pass.
    """
    if not tasks:
        return []
    results: list[dict[str, Any] | None] = [None] * len(tasks)
    with ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
        futures = {
            pool.submit(copy_context().run, _ask_with_retry, frontier, scope, extra, context): index
            for index, (scope, extra, context) in enumerate(tasks)
        }
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    return results


def _live_sources(conn: psycopg.Connection, source_ids: set[str]) -> set[str]:
    """Which of ``source_ids`` a report may still rest on."""
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT s.id::text FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) "
            f"AND {TRACKED_SOURCE_SQL}",
            (sorted(source_ids),),
        ).fetchall()
    }


def _decision_children(
    conn: psycopg.Connection, function_id: str | None, exclude: frozenset[str]
) -> list[dict[str, Any]]:
    """#1921: the last resort, when every topic report used a withdrawn source.

    One source can sit in all of a department's topic reports. A recorded
    decision is written from one passage of one source, so what is left after a
    withdrawal is exact. No quote is carried: reports never show raw messages.
    """
    where = "d.function_id = %s" if function_id else "d.function_id IS NOT NULL"
    rows = conn.execute(
        "SELECT d.kind, d.title, d.summary, d.source_id::text FROM cmap.decision_record d "
        "JOIN cmap.source s ON s.id = d.source_id "
        f"WHERE {where} AND d.lifecycle_state = 'active' AND d.retracted_at IS NULL "
        "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
        "AND s.map_eligible = true AND NOT (d.source_id = ANY(%s::uuid[])) "
        "ORDER BY d.decided_at DESC NULLS LAST, d.id LIMIT %s",
        (
            *([function_id] if function_id else []),
            sorted(exclude),
            STANDIN_POOL,
        ),
    ).fetchall()
    return [
        {
            "title": f"{kind.capitalize()}: {title}",
            "summary": str(summary),
            "findings": [
                {
                    "kind": kind,
                    "stance": "report",
                    "text": str(title),
                    "source_ids": [str(source_id)],
                }
            ],
            "source_ids": frozenset([str(source_id)]),
            "entity_ids": [],
        }
        for kind, title, summary, source_id in rows
    ]


def _without_private_decisions(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The recorded decisions the private-talk check lets a stand-in repeat (#1921).

    Those read ahead are used with no call, so a withdrawal fills a department
    while the model cannot be paid for. Only when none was read is it asked now;
    if it cannot be, the stand-in waits for the next build.
    """
    if not children:
        return []
    passages = [[child["title"], child["summary"]] for child in children]
    passed = report_check.passed_before(passages)
    if not any(passed):
        passed = report_check.read_passages(passages[:FALLBACK_FINDINGS]) or []
    return [c for c, ok in zip(children, passed, strict=False) if ok][:FALLBACK_FINDINGS]


def read_stand_ins_ahead() -> dict[str, int]:
    """Read the decisions a stand-in would repeat while the check can be asked (#1921)."""
    with get_pool().connection() as conn:
        functions = [
            row[0]
            for row in conn.execute(
                "SELECT id::text FROM cmap.function WHERE active ORDER BY name"
            ).fetchall()
        ]
        found = dict.fromkeys(
            (child["title"], child["summary"])
            for function_id in [*functions, None]  # None: the company's stand-in
            for child in _decision_children(conn, function_id, frozenset())
        )
    passages = [list(passage) for passage in found]
    kept = report_check.passed_before(passages)
    unread = [p for p, ok in zip(passages, kept, strict=True) if not ok]
    read = passed = 0
    for start in range(0, len(unread), FALLBACK_FINDINGS):
        answers = report_check.read_passages(unread[start : start + FALLBACK_FINDINGS])
        if answers is None:
            break
        read += len(answers)
        passed += sum(answers)
    return {
        "stand_ins_ready": len(passages) - len(unread) + passed,
        "stand_ins_unread": len(unread) - read,
    }


def _compose_report(
    conn: psycopg.Connection,
    *,
    level: int,
    row_id: str,
    title: str,
    function_id: str | None,
    child_level: int | None,
    graph_version: int,
    exclude: frozenset[str] = frozenset(),
) -> bool:
    """Assemble one report with no model call.

    From stored ``child_level`` reports, or from recorded decisions when
    ``child_level`` is None.
    """
    where = "level = %s AND report_md IS NOT NULL AND source_ids IS NOT NULL"
    params: list[Any] = [child_level]
    if level == 1:
        where += " AND function_id = %s"
        params.append(function_id)
    children = [
        _parse_row(row)
        for row in conn.execute(
            f"SELECT {_ROW_COLUMNS} FROM cmap.community WHERE {where} "
            "ORDER BY graph_version DESC, cardinality(source_ids) DESC, id",
            params,
        ).fetchall()
    ]
    live = _live_sources(
        conn, {sid for child in children for sid in child["source_ids"]}
    )
    used = [c for c in children if c["source_ids"] <= live][:FALLBACK_CHILDREN]
    note = FALLBACK_NOTE
    if child_level is None:
        # The only text here that no check has read: every other stand-in is made
        # of stored report text.
        used = _without_private_decisions(_decision_children(conn, function_id, exclude))
        note = DECISION_NOTE
    if not used:
        return False
    sources = {sid for child in used for sid in child["source_ids"]}
    waiting = sorted({sid for child in used for sid in child.get("rewrite") or ()})
    findings: dict[str, dict[str, Any]] = {}
    for child in used:
        for finding in child["findings"]:
            cited = [s for s in finding.get("source_ids") or [] if s in sources]
            if cited:
                findings.setdefault(
                    str(finding.get("text") or ""), {**finding, "source_ids": cited}
                )
    ranked = sorted(findings.values(), key=lambda item: -len(item["source_ids"]))
    paragraphs = [note]
    for child in used:
        body = child["summary"].replace(FALLBACK_NOTE, "")
        body = body.replace(DECISION_NOTE, "").strip()
        paragraphs.append(
            f"{child['title'] or 'Topic'}: {body[:FALLBACK_SUMMARY_CHARS]}"
        )
    report = {
        "title": title,
        "summary": "\n\n".join(paragraphs),
        "findings": ranked[:FALLBACK_FINDINGS],
        "open_questions": [],
    }
    conn.execute(
        "INSERT INTO cmap.community (id, level, title, report_md, findings, "
        "entity_ids, graph_version, content_hash, incomplete, function_id, source_ids, "
        "rewrite_sources) "
        "VALUES (%s, %s, %s, %s, %s, %s::uuid[], %s, NULL, true, %s, %s::uuid[], %s::uuid[]) "
        "ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, "
        "report_md = EXCLUDED.report_md, findings = EXCLUDED.findings, "
        "entity_ids = EXCLUDED.entity_ids, graph_version = EXCLUDED.graph_version, "
        "content_hash = NULL, input_key = NULL, incomplete = true, "
        "function_id = EXCLUDED.function_id, source_ids = EXCLUDED.source_ids, "
        "rewrite_sources = EXCLUDED.rewrite_sources",
        (
            row_id,
            level,
            title,
            _report_md(report),
            json.dumps(report["findings"], ensure_ascii=False),
            sorted({eid for child in used for eid in child["entity_ids"]}),
            graph_version,
            function_id,
            sorted(sources),
            waiting or None,
        ),
    )
    return True


def compose_fallbacks(
    conn: psycopg.Connection,
    exclude: frozenset[str] = frozenset(),
    *,
    company_id: str | None = None,
) -> int:
    """Fill every blank department and company report from surviving reports.

    #1921. A withdrawal blanks a report whose sources it touches, and a full
    rebuild takes hours. Called in the same transaction, this publishes a body
    taken only from reports that never used a withdrawn source, or else from
    decisions recorded from other sources (``exclude`` names the withdrawn
    ones). Rows are stored incomplete, so the next build rewrites them. The
    caller commits.
    """
    graph_version = int(
        conn.execute(
            "SELECT COALESCE(MAX(graph_version), 0) FROM cmap.community"
        ).fetchone()[0]
    )
    written = 0
    for function_id, name in conn.execute(
        "SELECT f.id::text, f.name FROM cmap.function f WHERE f.active "
        "AND NOT EXISTS (SELECT 1 FROM cmap.community c "
        "WHERE c.id = f.id AND c.report_md IS NOT NULL) ORDER BY f.name"
    ).fetchall():
        for child_level in (0, None):
            if _compose_report(
                conn,
                level=1,
                row_id=str(function_id),
                title=str(name),
                function_id=str(function_id),
                child_level=child_level,
                graph_version=graph_version,
                exclude=exclude,
            ):
                written += 1
                break
    company = conn.execute(
        "SELECT id::text, report_md IS NOT NULL FROM cmap.community "
        "WHERE level = 2 ORDER BY graph_version DESC, created_at DESC LIMIT 1"
    ).fetchone()
    # A rolled-back first publication leaves no company row to refill.
    if company is None and company_id is not None:
        company = (company_id, False)
    if company is not None and not company[1]:
        for child_level in (1, 0, None):
            if _compose_report(
                conn,
                level=2,
                row_id=str(company[0]),
                title="Company report",
                function_id=None,
                child_level=child_level,
                graph_version=graph_version,
                exclude=exclude,
            ):
                written += 1
                break
    return written


def _waiting_on(conn: psycopg.Connection, row_ids: list[str]) -> list[str]:
    """What the listed reports still wait to be rewritten from."""
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT x::text FROM cmap.community c "
            "CROSS JOIN LATERAL unnest(c.rewrite_sources) x "
            "WHERE c.id = ANY(%s::uuid[])",
            (row_ids,),
        ).fetchall()
    ]


def _with_text(conn: psycopg.Connection, row_ids: list[str]) -> dict[str, set[str]]:
    """Still-readable reports (a withdrawal blanks them) -> their lineage."""
    return {
        str(row[0]): {str(item) for item in row[1] or []}
        for row in conn.execute(
            "SELECT id::text, source_ids::text[] FROM cmap.community "
            "WHERE id = ANY(%s::uuid[]) AND report_md IS NOT NULL",
            (row_ids,),
        ).fetchall()
    }


def _show_parents(conn: psycopg.Connection, graph_version: int) -> None:
    """Keep department and company reports on the map while level 0 is rebuilt.

    The map page reads exactly the newest version.
    """
    conn.execute(
        "UPDATE cmap.community SET graph_version = %s WHERE report_md IS NOT NULL "
        "AND graph_version < %s "
        "AND (id IN (SELECT id FROM cmap.function WHERE active) OR id = ("
        "SELECT id FROM cmap.community WHERE level = 2 "
        "ORDER BY graph_version DESC, created_at DESC LIMIT 1))",
        (graph_version, graph_version),
    )


def _repair_reports(conn: psycopg.Connection) -> None:
    """Before a build: drop dead-source text and refill blank parents."""
    from brain.intake.mail_copies import drop_reports_for_sources

    dead = [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT x::text FROM cmap.community c "
            "CROSS JOIN LATERAL unnest(c.source_ids) x "
            "WHERE c.report_md IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM cmap.source s WHERE s.id = x AND s.retracted_at IS NULL)"
        ).fetchall()
    ]
    drop_reports_for_sources(conn, dead, reason="dead_source")
    compose_fallbacks(conn)


def _wait_for_held(conn: psycopg.Connection, row_ids: list[str]) -> None:
    """Wait while one of these topic reports is held and the check can run.

    Ends at once on a drain, and never starts when the check is stopped: no job
    that can be claimed now, or no money for it.
    """
    started = time.monotonic()
    while True:
        money = "check_held_reports" not in kinds_waiting_for_money(get_settings())[0]
        row = conn.execute(
            "SELECT count(*) FROM cmap.held_report "
            "WHERE community_id = ANY(%s::uuid[]) "
            # Waiting for a conversation not rebuilt yet: no run can answer it.
            "AND NOT EXISTS (SELECT 1 FROM unnest(removed) r "
            "WHERE replaced->>r::text = r::text) "
            "AND EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'check_held_reports' "
            "AND (state = 'running' OR (state = 'queued' AND run_after <= now() AND %s))) "
            "AND NOT COALESCE((SELECT draining FROM cmap.worker_setting WHERE id), false)",
            (row_ids, money),
        ).fetchone()
        conn.commit()  # nothing stays open while asleep
        waited = time.monotonic() - started
        if not row[0] or waited >= HELD_WAIT_SECONDS:
            break
        time.sleep(HELD_POLL_SECONDS)
    if waited:
        logger.info("communities: waited %.0f s for held reports, %d left", waited, row[0])


def _keep_returning_topics(
    conn: psycopg.Connection, graph_version: int, row_ids: list[str]
) -> set[str]:
    """Move topics held for a check, or back from it, to this version (#1921).

    The build read them while blank, so it kept none of them. Moved back or
    blanked at the end, their checked text is lost or never read. Text resting
    on a source now gone, or closed and not asked about, does not count.
    """
    return {
        str(row[0])
        for row in conn.execute(
            "UPDATE cmap.community c SET graph_version = %s "
            "WHERE c.id = ANY(%s::uuid[]) AND ("
            "EXISTS (SELECT 1 FROM cmap.held_report h WHERE h.community_id = c.id) "
            "OR (c.report_md IS NOT NULL AND c.source_ids IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM unnest(c.source_ids) x "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.source s WHERE s.id = x "
            "AND s.retracted_at IS NULL AND (s.visibility_scope = 'workspace' "
            "OR x = ANY(COALESCE(c.cleared_ids, '{}'))))))) "
            "RETURNING c.id::text",
            (graph_version, row_ids),
        ).fetchall()
    }


def _closed_ok(row: Mapping[str, Any], repair: bool) -> frozenset[str]:
    """The closed sources a stored text may still rest on: none in a repair (#3070)."""
    return frozenset() if repair else row["cleared"]


def blank_reports(conn: psycopg.Connection) -> list[str]:
    """Topics and departments of the shown version with no text of their own (#3070).

    Blanked or never written, or a department showing a stand-in. The company
    report is left to the night's build, so its stand-in waits for it. One
    waiting for a private-line check comes back by itself, unless the version
    it waits for is not coming (``private_reports.LEFT_TO_REPAIR``).
    """
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT c.id::text FROM cmap.community c WHERE c.content_hash IS NULL "
            "AND c.level < 2 "
            "AND c.graph_version = (SELECT max(graph_version) FROM cmap.community) "
            "AND (c.level <> 1 OR c.id IN (SELECT id FROM cmap.function WHERE active)) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.held_report h WHERE h.community_id = c.id "
            f"AND NOT COALESCE({private_reports.LEFT_TO_REPAIR}, false)) "
            "ORDER BY 1"
        ).fetchall()
    ]


def repair_allowed(conn: psycopg.Connection) -> bool:
    """Whether another repair may run before the next full build (#3070).

    A repair reads the whole map, as a build does, so there is one. If it failed,
    or a report it wrote was refused, there is one more. So is there when held
    reports were left to it after the last one: a later closing gets its own.
    """
    runs = conn.execute(
        "SELECT state = 'failed' "
        "OR COALESCE((payload#>>'{usage,reports_failed}')::int, 0) > 0 "
        "FROM cmap.job WHERE kind = 'communities' AND payload ? 'repair' "
        "AND created_at > COALESCE((SELECT max(finished_at) FROM cmap.job "
        "WHERE kind = 'communities' AND state = 'done' "
        "AND NOT COALESCE(payload ? 'repair', false)), '-infinity')"
    ).fetchall()
    if not runs or (len(runs) == 1 and bool(runs[0][0])):
        return True
    return bool(
        conn.execute(
            "SELECT 1 FROM cmap.held_report h JOIN cmap.community c ON c.id = h.community_id "
            f"WHERE c.content_hash IS NULL AND {private_reports.LEFT_TO_REPAIR} "
            "AND h.held_at + interval '30 minutes' > (SELECT max(created_at) FROM cmap.job "
            "WHERE kind = 'communities' AND payload ? 'repair') LIMIT 1"
        ).fetchone()
    )


def _joined_into(conn: psycopg.Connection, gone: set[str]) -> dict[str, str]:
    """Where each of these names went when a repair job joined it into another."""
    found: dict[str, str] = {}
    ask = set(gone)
    while ask:  # the name it went into may itself have been joined since
        rows = conn.execute(
            "SELECT from_id::text, to_id::text FROM cmap.entity_repair "
            "WHERE table_name = 'entity' AND from_id = ANY(%s::uuid[])",
            (sorted(ask),),
        ).fetchall()
        found.update((str(old), str(new)) for old, new in rows)
        ask = {str(new) for _old, new in rows} - set(found)

    def last(entity_id: str) -> str:
        seen: set[str] = set()
        while entity_id in found and entity_id not in seen:
            seen.add(entity_id)
            entity_id = found[entity_id]
        return entity_id

    return {entity_id: last(entity_id) for entity_id in gone if entity_id in found}


def _topics_as_grouping(
    conn: psycopg.Connection, graph_version: int, buckets: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The shown version's topics as they are, each with its stored row (#3070)."""
    nodes = {node["id"]: node for bucket in buckets for node in bucket["nodes"]}
    names = {bucket["function_id"]: bucket["function_name"] for bucket in buckets}
    names.setdefault(None, None)
    shown = {
        str(row[0])
        for row in conn.execute(
            "SELECT id::text FROM cmap.community WHERE level = 0 AND graph_version = %s",
            (graph_version,),
        ).fetchall()
    }
    held = {
        str(row[0])
        for row in conn.execute(
            "SELECT h.community_id::text FROM cmap.held_report h "
            f"WHERE NOT COALESCE({private_reports.LEFT_TO_REPAIR}, false)"
        ).fetchall()
    }
    rows = [row for row in _previous_l0_rows(conn) if row["row_id"] in shown]
    # A name joined into another since the build takes the topic with it.
    joined = _joined_into(
        conn, {eid for row in rows for eid in row["entity_ids"] if eid not in nodes}
    )
    clusters: list[dict[str, Any]] = []
    for row in rows:
        members = sorted({joined.get(eid, eid) for eid in row["entity_ids"]} & set(nodes))
        if not members or row["function_id"] not in names:
            continue
        clusters.append(
            {
                "function_id": row["function_id"],
                "function_name": names[row["function_id"]],
                "member_ids": members,
                "members": [nodes[eid] for eid in members],
                "stored_row": row,
                "held": row["row_id"] in held,
            }
        )
    return clusters


def _keep_blank_topics(
    conn: psycopg.Connection, graph_version: int, clusters: list[dict[str, Any]]
) -> list[str]:
    """Give each chosen topic left without text a blank row on this version.

    A repair run finds it there and writes only it (#3070). Returns the ids.
    """
    rows: list[str] = []
    for cluster in clusters:
        if cluster["row_id"] is None:
            cluster["row_id"] = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO cmap.community (id, level, entity_ids, graph_version, "
                "incomplete, function_id, source_ids) "
                "VALUES (%s, 0, %s::uuid[], %s, true, %s, %s::uuid[])",
                (
                    cluster["row_id"],
                    cluster["member_ids"],
                    graph_version,
                    cluster["function_id"],
                    cluster["source_ids"],
                ),
            )
            rows.append(cluster["row_id"])
        else:
            rows += [
                str(row[0])
                for row in conn.execute(
                    "UPDATE cmap.community SET graph_version = %s, "
                    "entity_ids = %s::uuid[], source_ids = %s::uuid[], function_id = %s "
                    "WHERE id = %s AND report_md IS NULL RETURNING id::text",
                    (
                        graph_version,
                        cluster["member_ids"],
                        cluster["source_ids"],
                        cluster["function_id"],
                        cluster["row_id"],
                    ),
                ).fetchall()
            ]
    return rows


def run_communities(  # noqa: C901 - over the limit before the check existed
    settings: Settings | None = None,
    *,
    build_since: str | None = None,
    only: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Detect communities and write their reports at levels 0, 1 and 2.

    Level 0 is Leiden per function bucket, level 1 is one report per function
    (row id = the function's id), level 2 is the company report. A report is
    reused only while its content hash is unchanged and every child report is
    present; otherwise it is regenerated in place under its stable id.

    ``only`` makes this a repair run of those reports (#3070): each with no text
    of its own is written from sources everyone may read now. The topics stay as
    they are grouped, no stored text is written again, nothing moves to a new
    version and nothing is pruned.
    """
    repair = only is not None
    from brain.intake.mail_copies import (
        ReportInputsWithdrawn,
        current_map_rights_versions,
        require_current_map_report_inputs,
    )

    cfg = settings if settings is not None else get_settings()
    frontier = _Frontier(cfg, "reports")
    reserve = _top_level_reserve(frontier.calls_left())
    rules_key = _rules_key(cfg)
    stats: dict[str, Any] = {
        "communities_l0": 0,
        "communities_l1": 0,
        "reports": 0,
        "reports_reused": 0,
        "reports_same_input": 0,
        "reports_failed": 0,
        "findings_dropped": 0,
        "texts_checked": 0,
        "texts_reworded": 0,
        "texts_left_out": 0,
        "topics_left_closed": 0,
        "reports_rewritten_private": 0,
        "reports_refused_private": 0,
        "reports_not_asked": 0,
        "open_questions": 0,
        "open_questions_retired": 0,
        "cluster_ids_reused": 0,
        "unassigned_entities": 0,
    }
    seen_questions: set[str] = set()
    kept_rows: set[str] = set()
    with get_pool().connection() as conn:
        start_versions = current_map_rights_versions(conn)
        # Each model step is checked against the versions read just before it,
        # so a withdrawal costs that step, not the whole multi-hour build.
        rights_versions = start_versions

        def hold_inputs(
            report_source_ids: Sequence[str] | None = None,
            *,
            row_id: str | None = None,
            batch: bool = False,
            cleared: Iterable[str] = (),
        ) -> bool:
            """Lock a report's sources, or roll back if one was withdrawn.

            Also called before a report row is written: a withdrawal locks the
            source and then the report, so the same order cannot deadlock.

            Sources someone else keeps locked are asked for again. Then this one
            report is left as it is and ``row_id`` is marked for rewriting. With
            no single report to leave out (``batch``, or no sources), the error
            ends the build.
            """
            for tries_left in reversed(range(LOCK_TRIES)):
                # A failed try must not undo what the transaction already holds.
                conn.execute("SAVEPOINT report_inputs")
                try:
                    require_current_map_report_inputs(
                        conn,
                        rights_versions,
                        source_ids=report_source_ids,
                        cleared=list(cleared),
                    )
                    conn.execute("RELEASE SAVEPOINT report_inputs")
                    return True
                except ReportInputsWithdrawn:
                    conn.rollback()
                    logger.warning(
                        "communities: a source was withdrawn; report not published"
                    )
                    return False
                except psycopg.errors.LockNotAvailable:
                    conn.execute("ROLLBACK TO SAVEPOINT report_inputs")
                    if tries_left:
                        time.sleep(LOCK_RETRY_SECONDS)
                    elif batch or not report_source_ids:
                        raise
            conn.rollback()
            if row_id:
                conn.execute(
                    "UPDATE cmap.community SET incomplete = true WHERE id = %s",
                    (row_id,),
                )
                conn.commit()
            logger.warning(
                "communities: sources stayed locked; report left for the next build"
            )
            return False

        def commit_report(
            report_source_ids: Sequence[str] | None = None,
            *,
            row_id: str | None = None,
            batch: bool = False,
            cleared: Iterable[str] = (),
        ) -> bool:
            """Commit, or roll back and return False (see ``hold_inputs``)."""
            if not hold_inputs(
                report_source_ids, row_id=row_id, batch=batch, cleared=cleared
            ):
                return False
            conn.commit()
            return True

        # For the whole build: under load even a lookup by id passed the role's
        # 2 minutes and ended it (#1921). The pool resets it on return.
        conn.execute(f"SET statement_timeout = '{EDGE_LOAD_TIMEOUT}'")
        conn.commit()
        conn.limits_set = True
        run_started = conn.execute("SELECT now()").fetchone()[0]
        graph_version = int(
            conn.execute(
                "SELECT COALESCE(MAX(graph_version), 0) FROM cmap.community"
                if repair
                else "SELECT COALESCE(MAX(version), 0) FROM cmap.graph_version"
            ).fetchone()[0]
        )
        _repair_reports(conn)
        conn.commit()
        source_texts = SourceTexts()
        if not repair:
            _reword_stored(conn, source_texts, cfg, stats)
        # Each statement already sees its own moment (read committed), so the
        # build ends its transaction between the large reads: an open one holds
        # up index builds and vacuum for as long as the grouping runs (#1921).
        conn.commit()
        nodes = _load_entities(conn)
        if not nodes:
            stats.update(frontier.usage)
            return stats
        conn.commit()
        edges = _load_edges(conn)
        conn.commit()
        # What a finding may cite, and the wider set a stored report may rest on.
        source_rows = conn.execute(
            f"SELECT s.id, s.map_eligible FROM cmap.source s WHERE {TRACKED_SOURCE_SQL}"
        ).fetchall()
        valid_sources = {str(row[0]) for row in source_rows if row[1]}
        tracked_sources = {str(row[0]) for row in source_rows}
        entity_ids = [node["id"] for node in nodes]
        cluster_edges = _clustering_edges(edges)
        conn.commit()
        entity_sources = _entity_sources(conn)
        conn.commit()
        names = {node["id"]: node["name"] for node in nodes}
        function_names = _function_names(conn)
        hash_index = _load_content_hash_index(conn)
        edges_by_entity: dict[str, list[dict[str, Any]]] = {}
        for edge in edges:
            edges_by_entity.setdefault(edge["from"], []).append(edge)
            if edge["to"] != edge["from"]:
                edges_by_entity.setdefault(edge["to"], []).append(edge)

        buckets = _function_buckets(conn, nodes)
        stats["unassigned_entities"] = sum(
            len(bucket["nodes"]) for bucket in buckets if bucket["function_id"] is None
        )
        if stats["unassigned_entities"]:
            logger.warning(
                "%d entities carry no active function assignment and are "
                "clustered in the unassigned bucket",
                stats["unassigned_entities"],
            )

        # Level 0: one Leiden pass per function bucket — an entity assigned to
        # several functions appears in one cluster per function. Cache fetched
        # embeddings across buckets so multi-function entities are loaded once.
        saved = (
            _topics_as_grouping(conn, graph_version, buckets)
            if repair
            else _saved_clusters(conn, graph_version, buckets, build_since)
        )
        stats["clustering_reused"] = int(saved is not None)
        clusters: list[dict[str, Any]] = saved or []
        if saved is None:
            vectors: dict[str, Any] | None = None

            def _load_bucket_vectors(ids: list[str]) -> dict[str, Any]:
                nonlocal vectors
                if vectors is None:
                    vectors = get_entity_vector_cache(cfg).load_all(cfg)
                return {eid: vectors[eid] for eid in ids if eid in vectors}

            conn.commit()  # grouping is long and reads nothing but the vectors
            for bucket in buckets:
                pause_job_thread()
                bucket_ids = [member["id"] for member in bucket["nodes"]]
                membership = _level0_membership(
                    cluster_edges,
                    bucket_ids,
                    entity_sources,
                    vector_loader=_load_bucket_vectors,
                )
                grouped: dict[int, list[str]] = {}
                for entity_id, community in membership.items():
                    grouped.setdefault(community, []).append(entity_id)
                node_by_id = {member["id"]: member for member in bucket["nodes"]}
                for community in sorted(grouped):
                    member_ids = sorted(grouped[community])
                    clusters.append(
                        {
                            "function_id": bucket["function_id"],
                            "function_name": bucket["function_name"],
                            "member_ids": member_ids,
                            "members": [node_by_id[entity_id] for entity_id in member_ids],
                        }
                    )
        clusters.sort(
            key=lambda cluster: (
                cluster["function_id"] or "",
                tuple(cluster["member_ids"]),
            )
        )
        stats["communities_l0"] = len(clusters)
        if saved is None:
            _save_clusters(conn, graph_version, clusters)
            conn.commit()
        disagreements_by_entity = _load_disagreements_by_entity(conn)
        hash_index.disagreements = disagreements_by_entity
        for cluster in clusters:
            cluster["source_ids"] = sorted(
                {
                    source_id
                    for entity_id in cluster["member_ids"]
                    for source_id in entity_sources.get(entity_id, ())
                }
                | {
                    source_id
                    for entity_id in cluster["member_ids"]
                    for behind in disagreements_by_entity.get(entity_id, {}).values()
                    for source_id in behind
                }
            )
        del entity_sources, cluster_edges, buckets

        # Stable identities: each cluster continues the previous build's
        # cluster with the highest Jaccard overlap in the same function,
        # reusing that row's id and title (repair C3).
        previous_by_function: dict[str | None, list[dict[str, Any]]] = {}
        for row in _previous_l0_rows(conn):
            previous_by_function.setdefault(row["function_id"], []).append(row)
        by_function: dict[str | None, list[dict[str, Any]]] = {}
        for cluster in clusters:
            cluster["content_hash"] = _content_hash(
                conn, cluster["member_ids"], index=hash_index
            )
            cluster["handoff_read"] = set()
            cluster["handoffs"] = _handoff_lines(
                edges,
                set(cluster["member_ids"]),
                names,
                function_names,
                edges_by_entity=edges_by_entity,
                read=cluster["handoff_read"],
            )
            cluster["kept"] = False
            cluster["summary"] = None
            cluster["previous"] = None
            by_function.setdefault(cluster["function_id"], []).append(cluster)
        for function_id, group in by_function.items():
            matched = (
                {position: cluster["stored_row"] for position, cluster in enumerate(group)}
                if repair
                else _match_previous(group, previous_by_function.get(function_id, []))
            )
            for position, cluster in enumerate(group):
                previous = matched.get(position)
                if previous is None:
                    cluster["row_id"] = None
                    cluster["title_override"] = None
                    cluster["reuse"] = False
                    continue
                cluster["previous"] = previous
                cluster["row_id"] = previous["row_id"]
                # Never carry text forward without all its original sources.
                prior_sources = previous["source_ids"]
                covered = (
                    not previous["rewrite"]
                    and prior_sources is not None
                    and prior_sources.issubset(cluster["source_ids"])
                )
                cluster["title_override"] = (
                    (previous["title"] or None) if covered else None
                )
                cluster["reuse"] = (
                    covered
                    and not previous["incomplete"]
                    and bool(previous["title"])
                    and previous["content_hash"] == cluster["content_hash"]
                    # Changed instructions or checks: every topic is asked again.
                    and (previous["input_key"] or "").startswith(rules_key)
                )
                if repair:
                    # A repair writes no stored text again. A topic it reads
                    # adds its own lineage below; one it does not adds nothing.
                    cluster["reuse"] = previous["has_text"]
                    cluster["title_override"] = previous["title"] or None
                stats["cluster_ids_reused"] += 1

        # Ask level 0 only where the content hash changed or the row is new,
        # committing chunk by chunk so progress survives restarts and memory
        # stays bounded.
        departments = _departments(conn)
        for cluster in clusters:
            if not cluster["reuse"]:
                continue
            cluster["summary"] = _summary_of(cluster["previous"])
            cluster["kept"] = True
            if repair:
                continue
            cluster["source_ids"] = sorted(
                set(cluster["source_ids"])
                | {
                    str(source_id)
                    for finding in cluster["previous"].get("findings") or []
                    for source_id in finding.get("source_ids") or []
                    if str(source_id) in valid_sources
                }
            )
            conn.execute(
                "UPDATE cmap.community SET graph_version = %s, function_id = %s, "
                "source_ids = %s::uuid[] WHERE id = %s",
                (
                    graph_version,
                    cluster["function_id"],
                    cluster["source_ids"],
                    cluster["row_id"],
                ),
            )
            kept_rows.add(str(cluster["row_id"]))
            stats["reports_reused"] += 1
            stats["reports"] += 1
        _show_parents(conn, graph_version)
        commit_report(
            [
                source_id
                for cluster in clusters
                if cluster["reuse"] and not repair
                for source_id in cluster["source_ids"]
            ],
            batch=True,
        )

        # #1921: rank by importance (distinct sources, then size) and report the
        # top topics of each area. Topics with no text go first, then rank order
        # across areas, so a short budget never leaves a department empty.
        for group in by_function.values():
            ranked = sorted(
                group,
                key=lambda c: (
                    -len(valid_sources.intersection(c["source_ids"])),
                    -len(c["member_ids"]),
                    c["member_ids"],
                ),
            )
            for rank, cluster in enumerate(ranked):
                previous = cluster["previous"]
                cluster["rank"] = rank
                cluster["marked"] = bool(previous and previous["rewrite"])
                cluster["selected"] = (
                    not (cluster["held"] or cluster["reuse"]) and cluster["row_id"] in only
                    if only is not None
                    else rank < L0_TOPICS_PER_AREA or cluster["marked"]
                )
                cluster["stored"] = bool(
                    previous
                    and previous["has_text"]
                    and previous["source_ids"] is not None
                    and previous["source_ids"] <= tracked_sources | previous["cleared"]
                )
        ask_items = sorted(
            (c for c in clusters if c["selected"] and not c["reuse"]),
            # No text first, then text waiting to be rewritten, then the rest.
            key=lambda c: (
                c["stored"] and not c["marked"],
                c["stored"],
                c["rank"],
                c["function_id"] or "",
            ),
        )
        forgotten: set[str] = set()

        def before_step() -> None:
            """Refresh the rights versions and forget sources retracted mid-run."""
            nonlocal rights_versions, edges, disagreements_by_entity
            # Between units of work, after a commit: a live question comes first.
            pause_job_thread()
            rights_versions = current_map_rights_versions(conn)
            if rights_versions[2] != start_versions[2]:
                raise RuntimeError("mail permissions changed during report generation")
            dead = {
                str(row[0])
                for row in conn.execute(
                    "SELECT id::text FROM cmap.source "
                    "WHERE retracted_at >= %s - interval '15 minutes'",
                    (run_started,),
                ).fetchall()
            } - forgotten
            # A source closed to the company mid-build is forgotten the same way.
            closed = conn.execute(
                "SELECT id::text FROM cmap.source WHERE visibility_scope <> 'workspace'"
            ).fetchall()
            dead |= tracked_sources.intersection(str(row[0]) for row in closed)
            if not dead:
                return
            forgotten.update(dead)
            valid_sources.difference_update(dead)
            tracked_sources.difference_update(dead)
            # Dropped, not read again: a line added since has no recorded source.
            disagreements_by_entity = {
                eid: {line: ids for line, ids in found.items() if ids.isdisjoint(dead)}
                for eid, found in disagreements_by_entity.items()
            }
            for cluster in clusters:
                if not dead.isdisjoint(cluster["source_ids"]):
                    # Descriptions can blend mentions from several sources.
                    for member in cluster["members"]:
                        member["description"] = ""
                    cluster["title_override"] = None
                    cluster["summary"] = None
                cluster["source_ids"] = [
                    s for s in cluster["source_ids"] if s not in forgotten
                ]
            gone = {
                (str(a), str(b), str(kind))
                for a, b, kind in conn.execute(
                    "SELECT DISTINCT fm.entity_id, tm.entity_id, r.rel_type "
                    "FROM cmap.chunk ch JOIN cmap.relation r ON r.chunk_id = ch.id "
                    "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
                    "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
                    "WHERE ch.source_id = ANY(%s::uuid[])",
                    (sorted(dead),),
                ).fetchall()
            }

            if not gone:
                return

            def kept(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return [
                    e for e in items if (e["from"], e["to"], e["rel_type"]) not in gone
                ]

            edges = kept(edges)
            for entity_id, items in edges_by_entity.items():
                edges_by_entity[entity_id] = kept(items)
            for cluster in clusters:
                cluster["handoff_read"] = set()
                cluster["handoffs"] = _handoff_lines(
                    edges,
                    set(cluster["member_ids"]),
                    names,
                    function_names,
                    edges_by_entity=edges_by_entity,
                    read=cluster["handoff_read"],
                )

        total_ask = len(ask_items)
        stats["l0_deferred"] = 0
        stats["l0_completed"] = 0
        start = 0
        loaded_quotes: dict[str, list[tuple[str, str, str, str, str, Any]]] = {}
        loaded_to = 0
        while start < total_ask:
            size = _l0_chunk_size(frontier.calls_left(), reserve)
            if not size:
                stats["l0_deferred"] = total_ask - start
                logger.warning(
                    "communities: frontier cap nearly spent; deferring %d level-0 "
                    "reports",
                    stats["l0_deferred"],
                )
                break
            before_step()
            if not report_check.can_ask():
                _wait_for_check(stats)
            chunk = ask_items[start : start + size]
            step = len(chunk)
            chunk_eids = sorted(
                {eid for cluster in chunk for eid in cluster["member_ids"]}
            )
            if start + len(chunk) > loaded_to:
                # #1921: one read covers every report the call budget pays for.
                affordable = max(0, frontier.calls_left() - reserve)
                loaded_to = start + max(size, affordable // L0_CALLS_PER_REPORT)
                loaded_quotes = _quote_rows_bulk(
                    conn,
                    sorted(
                        {
                            eid
                            for cluster in ask_items[start:loaded_to]
                            for eid in cluster["member_ids"]
                        }
                    ),
                )
            quotes_by_entity = _still_readable(conn, loaded_quotes, chunk_eids)
            # Read again now: since members were loaded a withdrawal may have
            # cleared a description, or it was rewritten from what is left.
            # The live new copies are read with the text, in one statement.
            current = {
                str(row[0]): (str(row[1] or ""), row[2], row[3] or [], row[4], row[5])
                for row in conn.execute(
                    "SELECT e.id, e.description, e.described_at_count, "
                    "e.rewrite_sources::text[], ARRAY(SELECT s.id::text "
                    "FROM cmap.source s WHERE s.id = ANY(e.rewrite_sources) "
                    f"AND {TRACKED_SOURCE_SQL}), e.description_sources::text[] "
                    "FROM cmap.entity e WHERE e.id = ANY(%s::uuid[])",
                    (chunk_eids,),
                ).fetchall()
            }
            awaiting = {eid for eid, row in current.items() if row[1] == 0}
            open_to_all = shown_descriptions(conn, chunk_eids) if repair else None
            for cluster in chunk:
                cluster["waiting"] = {
                    source_id
                    for member in cluster["members"]
                    if member["id"] in current
                    for source_id in current[member["id"]][2]
                }
                # A new copy it waits on is an input too, mentioned or not, so
                # withdrawing it during the call stops the write (#1921).
                cluster["source_ids"] = sorted(
                    set(cluster["source_ids"]).union(
                        *(
                            current[member["id"]][3]
                            for member in cluster["members"]
                            if member["id"] in current
                        )
                    )
                )
                for member in cluster["members"]:
                    if member["id"] in current:
                        member["description"] = (
                            current[member["id"]][0]
                            if open_to_all is None or member["id"] in open_to_all
                            else ""
                        )
            read_by_kind: list[dict[str, set[str]]] = [{} for _ in chunk]
            raw_lines_list = [
                _context_l0_lines(
                    conn,
                    cluster["members"],
                    edges,
                    function_name=cluster["function_name"],
                    handoffs=cluster["handoffs"],
                    edges_by_entity=edges_by_entity,
                    disagreements_by_entity=disagreements_by_entity,
                    quotes_by_entity=quotes_by_entity,
                    read=read,
                )
                for cluster, read in zip(chunk, read_by_kind, strict=True)
            ]
            for cluster, read in zip(chunk, read_by_kind, strict=True):
                cluster["read_record"] = _read_record(cluster, current, read)
            asking: list[tuple[dict[str, Any], list[str]]] = []
            for cluster, lines in zip(chunk, raw_lines_list, strict=True):
                cluster["input_key"] = _input_key(lines, rules_key)
                earlier = cluster["previous"]
                if (
                    not repair
                    and earlier is not None
                    # As above: never carry text on without all its sources.
                    and earlier["input_key"] == cluster["input_key"]
                    and earlier["source_ids"] is not None
                    and earlier["source_ids"].issubset(cluster["source_ids"])
                    and not cluster["waiting"]
                    and awaiting.isdisjoint(cluster["member_ids"])
                ):
                    # Withdrawn or locked: a new text could not be stored either.
                    if not hold_inputs(cluster["source_ids"], row_id=cluster["row_id"]):
                        continue
                    same = _keep_unchanged(conn, cluster, graph_version)
                    if same is not None and commit_report(
                        cluster["source_ids"], row_id=cluster["row_id"]
                    ):
                        cluster["summary"] = _summary_of(same)
                        cluster["kept"] = True
                        kept_rows.add(str(cluster["row_id"]))
                        for key in (
                            "l0_completed",
                            "reports",
                            "reports_reused",
                            "reports_same_input",
                        ):
                            stats[key] += 1
                        continue
                asking.append((cluster, lines))
            conn.commit()  # let go of sources held for a topic that did change
            chunk = [cluster for cluster, _lines in asking]
            raw_lines_list = [lines for _cluster, lines in asking]
            if not chunk:
                start += step
                continue
            fit_results: list[tuple[str, bool]] = [("", False)] * len(chunk)
            if len(chunk) == 1:
                fit_results[0] = _fit(raw_lines_list[0], frontier)
            else:
                with ThreadPoolExecutor(
                    max_workers=min(REPORT_WORKERS, len(chunk))
                ) as pool:
                    futures = {
                        pool.submit(copy_context().run, _fit, lines, frontier): idx
                        for idx, lines in enumerate(raw_lines_list)
                    }
                    for future in as_completed(futures):
                        fit_results[futures[future]] = future.result()
            chunk_contexts: list[str] = []
            for cluster, (context, incomplete) in zip(chunk, fit_results, strict=True):
                chunk_contexts.append(context)
                cluster["awaiting"] = not awaiting.isdisjoint(cluster["member_ids"])
                cluster["context_incomplete"] = incomplete
            asked = _ask_many(
                frontier,
                [(SCOPE_L0, "", context) for context in chunk_contexts],
            )
            _in_own_words(
                conn,
                [
                    (
                        report,
                        (
                            (quote[0], quote[2])
                            for eid in cluster["member_ids"]
                            for quote in quotes_by_entity.get(eid, ())
                        ),
                    )
                    for cluster, report in zip(chunk, asked, strict=True)
                    if report is not None
                ],
                source_texts,
                valid_sources,
                cfg,
                stats,
            )

            def rewrite(
                index: int,
                contexts: list[str] = chunk_contexts,
                clusters: list[Any] = chunk,
                quoted: Mapping[str, Any] = quotes_by_entity,
            ) -> dict[str, Any] | None:
                report = _ask_with_retry(
                    frontier, SCOPE_L0, NOTHING_PRIVATE, contexts[index]
                )
                if report is not None:
                    quotes = (
                        (quote[0], quote[2])
                        for eid in clusters[index]["member_ids"]
                        for quote in quoted.get(eid, ())
                    )
                    _in_own_words(
                        conn, [(report, quotes)], source_texts, valid_sources, cfg, stats
                    )
                return report

            asked = _kept_out(asked, rewrite, stats)
            prepared = iter(
                _prepare_open_questions(
                    conn,
                    [
                        (report, cluster["member_ids"])
                        for cluster, report in zip(chunk, asked, strict=True)
                        if report is not None
                    ],
                    frontier,
                    cfg,
                    seen_questions,
                    departments=departments,
                )
            )
            for cluster, report in zip(chunk, asked, strict=True):
                if report is None:
                    # A failed child leaves no row; its parents are regenerated
                    # (never reused) and marked incomplete below.
                    stats["reports_failed"] += 1
                    continue
                report["handoffs"] = cluster["handoffs"]
                questions = next(prepared)
                if not hold_inputs(cluster["source_ids"], row_id=cluster["row_id"]):
                    continue
                row_id, dropped = _store(
                    conn,
                    0,
                    None,
                    report,
                    cluster["member_ids"],
                    graph_version,
                    valid_sources,
                    row_id=cluster["row_id"],
                    function_id=cluster["function_id"],
                    content_hash=cluster["content_hash"],
                    # Cut input says so and is final; a member still waiting
                    # for its description is rewritten once it has one.
                    incomplete=cluster["awaiting"],
                    cut=cluster["context_incomplete"],
                    # A title carried over may be older than POP's glossary.
                    title_override=say_in_pop_words(cluster["title_override"] or "")
                    or None,
                    source_ids=cluster["source_ids"],
                    waiting=cluster["waiting"],
                    read_record=cluster["read_record"],
                    input_key=cluster["input_key"],
                )
                cluster["source_ids"] = sorted(
                    set(cluster["source_ids"])
                    | {
                        str(source_id)
                        for finding in report.get("findings") or []
                        for source_id in finding.get("source_ids") or []
                        if str(source_id) in valid_sources
                    }
                )
                open_questions = _insert_open_questions(
                    conn,
                    report,
                    cluster["member_ids"],
                    _question_sources(
                        report, _shown_quote_sources(cluster, quotes_by_entity), valid_sources
                    ),
                    questions,
                )
                # One commit per report and its questions: a withdrawn source or
                # a restart costs only what is not yet committed (#1921).
                if not commit_report(cluster["source_ids"], row_id=cluster["row_id"]):
                    continue
                stats["open_questions"] += open_questions
                stats["findings_dropped"] += dropped
                stats["l0_completed"] += not cluster["awaiting"]
                cluster["row_id"] = row_id
                cluster["summary"] = _summary_of(report)
                cluster["kept"] = True
                stats["reports"] += 1
            start += step
            logger.info(
                "communities l0 progress: %d/%d",
                start,
                total_ask,
            )
            if stats["reports_not_asked"]:
                _wait_for_check(stats)

        stats["l0_remaining"] = total_ask - stats["l0_completed"]

        # Level 1: one report per function; the row id IS the function's id,
        # so it is stable for ever and references survive regeneration.
        function_groups: dict[str, list[dict[str, Any]]] = {}
        topic_ids = [c["row_id"] for c in clusters if c["row_id"]]
        _wait_for_held(conn, topic_ids)
        before_step()
        # A released topic can have fewer lines and cite a replacement copy
        # created after the build took its source snapshot.
        topics = _stored_topics(conn, topic_ids)
        new_sources = {
            sid for topic in topics.values() for sid in topic["source_ids"]
        } - tracked_sources
        if new_sources:
            source_rows = conn.execute(
                "SELECT s.id, s.map_eligible FROM cmap.source s "
                f"WHERE s.id = ANY(%s::uuid[]) AND {TRACKED_SOURCE_SQL}",
                (sorted(new_sources),),
            ).fetchall()
            tracked_sources.update(str(row[0]) for row in source_rows)
            valid_sources.update(str(row[0]) for row in source_rows if row[1])
        for cluster in clusters:
            cluster["stale"] = False
            topic = topics.get(cluster["row_id"])
            if (
                topic is None
                or not topic["source_ids"] <= tracked_sources | _closed_ok(topic, repair)
            ):
                cluster["summary"] = None
                cluster["kept"] = False
            elif cluster["summary"] is not None or cluster["selected"]:
                cluster["stale"] = cluster["summary"] is None or bool(topic["rewrite"])
                cluster["summary"] = _summary_of(topic)
                cluster["kept"] = True
                cluster["cleared"] = topic["cleared"]
                cluster["source_ids"] = sorted(
                    set(cluster["source_ids"]) | topic["source_ids"]
                )
                if cluster["stale"]:
                    conn.execute(
                        "UPDATE cmap.community SET graph_version = %s WHERE id = %s",
                        (graph_version, cluster["row_id"]),
                    )
            if cluster["function_id"] is not None:
                function_groups.setdefault(cluster["function_id"], []).append(cluster)
        conn.commit()  # no row lock is held across the next model calls
        level1_rows: dict[str, str] = {}
        level1_summaries: list[tuple[int, dict[str, Any]]] = []
        partial_function = False
        pending = [
            (function_id, False)
            for function_id in sorted(
                function_groups,
                key=lambda key: (function_groups[key][0]["function_name"], key),
            )
        ]
        while pending:
            function_id, retried = pending.pop(0)
            group = function_groups[function_id]
            function_name = group[0]["function_name"]
            existing = _stored_row(conn, function_id) if repair else None
            if only is not None and (
                function_id not in only or (existing and existing["content_hash"])
            ):
                # A repair keeps every other department as it is.
                if existing and existing["has_text"]:
                    level1_rows[function_id] = function_id
                    kept_summary = {**_summary_of(existing), "title": function_name}
                    kept_summary["row_id"] = function_id
                    level1_summaries.append(
                        (sum(len(c["member_ids"]) for c in group), kept_summary)
                    )
                continue
            member_ids = sorted(
                {member for cluster in group for member in cluster["member_ids"]}
            )
            l1_source_ids = sorted(
                {sid for cluster in group for sid in cluster["source_ids"]}
            )
            before_step()
            l1_source_ids = [s for s in l1_source_ids if s not in forgotten]
            content_hash = _content_hash(conn, member_ids, index=hash_index)
            function_handoffs = _handoff_lines(
                edges,
                set(member_ids),
                names,
                function_names,
                edges_by_entity=edges_by_entity,
            )
            reportable = [c for c in group if c["selected"] or c["reuse"]]
            # Re-read: a child blanked since its summary was taken is not used.
            shown = _with_text(conn, [c["row_id"] for c in reportable if c["row_id"]])
            available = [
                cluster["summary"]
                for cluster in reportable
                if cluster["summary"] is not None and cluster["row_id"] in shown
            ]
            # The parent carries the lineage of every child text it reads, so a
            # later withdrawal of any of it reaches the parent. A child it does
            # not read adds nothing: its closed source would refuse the parent.
            read = [c["row_id"] for c in reportable if c["summary"] is not None]
            cleared = frozenset().union(
                *(c.get("cleared", ()) for c in reportable if c["summary"] is not None)
            )
            if not retried:
                stats["topics_left_closed"] += sum(
                    c["summary"] is None
                    and not shown.get(c["row_id"], set()) <= tracked_sources
                    for c in reportable
                )
            l1_source_ids = sorted(
                set(l1_source_ids).union(*(shown.get(row, ()) for row in read))
            )
            # A name waiting for its description marks its topic only. Withdrawals
            # leave some name waiting nearly always, so a parent's mark never cleared.
            complete = len(available) == len(reportable) and not any(
                c["stale"] for c in reportable
            )
            existing = _stored_row(conn, function_id)
            stats["communities_l1"] += not retried
            # A withdrawal during the call rejects the report. One more try,
            # without what was withdrawn; never one a later report needs.
            asked = set(seen_questions)
            if (
                existing
                and not existing["incomplete"]
                and not existing["rewrite"]
                and existing["content_hash"] == content_hash
                and complete
                # As at level 0: never keep text whose sources are not all here.
                and existing["source_ids"] is not None
                and existing["source_ids"].issubset(l1_source_ids)
            ):
                l1_source_ids = sorted(
                    set(l1_source_ids)
                    | {
                        str(source_id)
                        for finding in existing.get("findings") or []
                        for source_id in finding.get("source_ids") or []
                        if str(source_id) in valid_sources
                    }
                )
                conn.execute(
                    "UPDATE cmap.community SET graph_version = %s, source_ids = %s::uuid[], "
                    "cleared_ids = %s::uuid[] WHERE id = %s",
                    (graph_version, l1_source_ids, sorted(cleared) or None, function_id),
                )
                level1_rows[function_id] = function_id
                if not commit_report(l1_source_ids, row_id=function_id, cleared=cleared):
                    if not retried and frontier.calls_left() > len(pending) + 1:
                        pending.insert(0, (function_id, True))
                        continue
                    compose_fallbacks(conn)
                    conn.commit()
                    partial_function = True
                    continue
                kept_rows.add(str(function_id))
                reused_summary = _summary_of(existing)
                reused_summary["title"] = function_name
                reused_summary["row_id"] = function_id
                level1_summaries.append((len(member_ids), reused_summary))
                stats["reports_reused"] += 1
                stats["reports"] += 1
                continue
            if not available:
                # Every child failed: a report built from nothing is worse
                # than the old one flagged incomplete for the next run.
                if existing:
                    conn.execute(
                        "UPDATE cmap.community SET incomplete = true WHERE id = %s",
                        (function_id,),
                    )
                    commit_report([])
                if retried:
                    compose_fallbacks(conn)
                    conn.commit()
                continue
            l1_aliases: dict[str, str] = {}
            if not report_check.can_ask():
                _wait_for_check(stats)
            context, context_incomplete = _context_reports(
                available,
                frontier,
                header=f"FUNCTION: {function_name}",
                handoffs=function_handoffs,
                alias_map=l1_aliases,
            )
            def write(
                extra: str,
                context: str = context,
                l1_aliases: dict[str, str] = l1_aliases,
            ) -> dict[str, Any] | None:
                report = _ask_with_retry(frontier, SCOPE_L1, extra, context)
                if report is not None:
                    _resolve_source_aliases(report, l1_aliases)
                    _in_own_words(
                        conn, [(report, ())], source_texts, valid_sources, cfg, stats
                    )
                return report

            report = write("")
            report = _kept_out([report], lambda _: write(NOTHING_PRIVATE), stats)[0]
            if stats["reports_not_asked"]:
                _wait_for_check(stats)
            if report is None:
                stats["reports_failed"] += 1
                if existing:
                    conn.execute(
                        "UPDATE cmap.community SET incomplete = true WHERE id = %s",
                        (function_id,),
                    )
                    commit_report([])
                if retried:
                    compose_fallbacks(conn)
                    conn.commit()
                continue
            partial_function |= not complete
            report["handoffs"] = function_handoffs
            if not hold_inputs(l1_source_ids, row_id=function_id, cleared=cleared):
                if not retried and frontier.calls_left() > len(pending) + 1:
                    pending.insert(0, (function_id, True))
                    continue
                compose_fallbacks(conn)
                conn.commit()
                partial_function = True
                continue
            row_id, dropped = _store(
                conn,
                1,
                None,
                report,
                member_ids,
                graph_version,
                valid_sources,
                row_id=function_id,
                function_id=function_id,
                content_hash=content_hash,
                incomplete=not complete,
                cut=context_incomplete,
                title_override=function_name,
                source_ids=l1_source_ids,
                cleared=cleared,
                waiting=_waiting_on(conn, list(shown)),
            )
            l1_source_ids = sorted(
                set(l1_source_ids)
                | {
                    str(source_id)
                    for finding in report.get("findings") or []
                    for source_id in finding.get("source_ids") or []
                    if str(source_id) in valid_sources
                }
            )
            open_questions = _store_open_questions(
                conn,
                report,
                member_ids,
                _question_sources(
                    report, (sid for c in available for sid in c["source_ids"]), valid_sources
                ),
                frontier,
                cfg,
                seen_questions,
                departments=departments,
            )
            if not commit_report(l1_source_ids, cleared=cleared):
                seen_questions.intersection_update(asked)  # rolled back with it
                if not retried and frontier.calls_left() > len(pending) + 1:
                    pending.insert(0, (function_id, True))
                    continue
                compose_fallbacks(conn)
                conn.commit()
                partial_function = True
                continue
            level1_rows[function_id] = row_id
            stats["findings_dropped"] += dropped
            stats["open_questions"] += open_questions
            l1_summary = _summary_of(report)
            l1_summary["title"] = function_name
            l1_summary["row_id"] = function_id
            level1_summaries.append((len(member_ids), l1_summary))
            stats["reports"] += 1

        # Level 2: the company report. When business functions exist, build from
        # the Level-1 function reports (ordered largest-first) rather than
        # thousands of raw Level-0 clusters so the company summary never
        # truncates or lets an unassigned/fringe cluster dominate the company
        # view. Fall back to Level-0 summaries only when no functions exist.
        departments_written = level1_summaries
        departments_partial = partial_function
        if repair:  # the company keeps its text or stand-in until the night
            kept_company = _company_row(conn)
            company_row = kept_company["row_id"] if kept_company else None
        for retried in () if repair else (False, True):
            level1_summaries = departments_written
            partial_function = departments_partial
            asked = set(seen_questions)
            before_step()
            # Department inputs are read back now: a withdrawal since they were
            # written has already rebuilt or blanked the stored row.
            current_inputs: list[tuple[int, dict[str, Any]]] = []
            input_sources: set[str] = set()
            input_rows: list[str] = []
            company_cleared: set[str] = set()
            for cluster in clusters:
                company_cleared |= cluster.get("cleared", frozenset())
            for count, summary in level1_summaries:
                stored = _stored_row(conn, summary["row_id"])
                if (
                    stored is None
                    or not stored["has_text"]
                    or not set(stored["source_ids"] or ())
                    <= tracked_sources | _closed_ok(stored, repair)
                ):
                    partial_function = True
                    continue
                partial_function |= stored["incomplete"]
                company_cleared |= stored["cleared"]
                input_sources.update(stored["source_ids"] or ())
                input_rows.append(summary["row_id"])
                current_inputs.append(
                    (count, {**_summary_of(stored), "title": summary["title"]})
                )
            level1_summaries = current_inputs
            if level1_summaries:
                missing_inputs = partial_function or len(level1_summaries) < len(function_groups)
                company_inputs = [
                    summary
                    for _count, summary in sorted(
                        level1_summaries,
                        key=lambda item: (-item[0], str(item[1].get("title") or "")),
                    )
                ]
            else:
                missing_inputs = bool(function_groups) or any(
                    cluster["summary"] is None for cluster in clusters
                )
                # Topics too may have been blanked while departments were written.
                topic_ids = [c["row_id"] for c in clusters if c["summary"] is not None]
                topics = _stored_topics(conn, topic_ids)
                company_inputs = []
                for topic_id in topic_ids:
                    topic = topics.get(topic_id)
                    if topic is None or not topic["source_ids"] <= (
                        tracked_sources | _closed_ok(topic, repair)
                    ):
                        missing_inputs = True
                        continue
                    company_cleared |= topic["cleared"]
                    input_sources.update(topic["source_ids"])
                    input_rows.append(topic_id)
                    company_inputs.append(_summary_of(topic))
            incomplete_children = missing_inputs or stats["reports_failed"] > 0
            flows = _load_flow_steps(conn)
            matrix_lines = _handoff_matrix_lines(
                edges, function_names, _flow_performer_pairs(flows)
            )
            company_source_ids = sorted(
                (
                    {sid for cluster in clusters for sid in cluster["source_ids"]}
                    - forgotten
                )
                | {sid for _flow, _step, _performer, sources in flows for sid in sources}
                | input_sources
            )
            # The matrix is computed from relations and flows (E4): the hash covers
            # the flow-step hand-offs too, so a flow change regenerates it.
            company_hash = _content_hash(conn, entity_ids, flows=flows, index=hash_index)
            existing_company = _company_row(conn)
            if (
                existing_company
                and not existing_company["incomplete"]
                and not existing_company["rewrite"]
                and existing_company["content_hash"] == company_hash
                and not incomplete_children
                and existing_company["source_ids"] is not None
                and existing_company["source_ids"].issubset(company_source_ids)
            ):
                company_source_ids = sorted(
                    set(company_source_ids)
                    | {
                        str(source_id)
                        for finding in existing_company.get("findings") or []
                        for source_id in finding.get("source_ids") or []
                        if str(source_id) in valid_sources
                    }
                )
                company_row = existing_company["row_id"]
                kept_rows.add(str(company_row))
                conn.execute(
                    "UPDATE cmap.community SET graph_version = %s, source_ids = %s::uuid[], "
                    "cleared_ids = %s::uuid[] WHERE id = %s",
                    (
                        graph_version,
                        company_source_ids,
                        sorted(company_cleared.intersection(company_source_ids)) or None,
                        company_row,
                    ),
                )
                if commit_report(
                    company_source_ids, row_id=company_row, cleared=company_cleared
                ):
                    stats["reports_reused"] += 1
                elif not retried and frontier.calls_left() > 0:
                    continue
                else:
                    compose_fallbacks(conn)
                    conn.commit()
            else:
                l2_aliases: dict[str, str] = {}
                if not report_check.can_ask():
                    _wait_for_check(stats)
                company_context, context_incomplete = _context_reports(
                    company_inputs,
                    frontier,
                    handoffs=matrix_lines,
                    max_findings_per_row=MAX_L2_FINDINGS_PER_FUNCTION,
                    alias_map=l2_aliases,
                )
                def write_company(
                    extra: str,
                    company_context: str = company_context,
                    l2_aliases: dict[str, str] = l2_aliases,
                ) -> dict[str, Any]:
                    company = _ask_with_retry(frontier, SCOPE_L2, extra, company_context)
                    if company is None:
                        raise RuntimeError("company community report failed after retries")
                    _resolve_source_aliases(company, l2_aliases)
                    _in_own_words(
                        conn, [(company, ())], source_texts, valid_sources, cfg, stats
                    )
                    return company

                company = _kept_out(
                    [write_company(COMPANY_EXTRA)],
                    lambda _: write_company(f"{COMPANY_EXTRA}\n{NOTHING_PRIVATE}"),
                    stats,
                )[0]
                if stats["reports_not_asked"]:
                    _wait_for_check(stats)
                if company is not None:
                    company["handoffs"] = matrix_lines
                def company_fallback(row_id: str | None) -> str | None:
                    compose_fallbacks(conn, company_id=row_id)
                    conn.commit()
                    current = _company_row(conn)
                    return current["row_id"] if current else None

                old_row = existing_company["row_id"] if existing_company else None
                if company is None:
                    # Refused by the check: the company keeps a report with no new text.
                    company_row = company_fallback(old_row)
                elif not hold_inputs(
                    company_source_ids, row_id=old_row, cleared=company_cleared
                ):
                    if not retried and frontier.calls_left() > 0:
                        continue
                    company_row = company_fallback(
                        existing_company["row_id"] if existing_company else None
                    )
                else:
                    company_row, dropped = _store(
                        conn,
                        2,
                        None,
                        company,
                        entity_ids,
                        graph_version,
                        valid_sources,
                        row_id=existing_company["row_id"] if existing_company else None,
                        content_hash=company_hash,
                        incomplete=incomplete_children,
                        cut=context_incomplete,
                        source_ids=company_source_ids,
                        waiting=_waiting_on(conn, input_rows),
                        cleared=company_cleared,
                    )
                    company_source_ids = sorted(
                        set(company_source_ids)
                        | {
                            str(source_id)
                            for finding in company.get("findings") or []
                            for source_id in finding.get("source_ids") or []
                            if str(source_id) in valid_sources
                        }
                    )
                    open_questions = _store_open_questions(
                        conn,
                        company,
                        entity_ids,
                        _question_sources(
                            company,
                            (sid for c in company_inputs for sid in c["source_ids"]),
                            valid_sources,
                        ),
                        frontier,
                        cfg,
                        seen_questions,
                        departments=departments,
                    )
                    if commit_report(
                        company_source_ids, row_id=company_row, cleared=company_cleared
                    ):
                        stats["findings_dropped"] += dropped
                        stats["open_questions"] += open_questions
                    else:
                        seen_questions.intersection_update(asked)  # rolled back
                        if not retried and frontier.calls_left() > 0:
                            continue
                        company_row = company_fallback(company_row)
            break
        stats["reports"] += not repair

        returning = _keep_returning_topics(
            conn,
            graph_version,
            [
                cluster["row_id"]
                for cluster in clusters
                if cluster["row_id"]
                and not cluster["kept"]
                and (cluster["selected"] or cluster["reuse"])
            ],
        )
        for cluster in clusters:
            if cluster["row_id"] in returning:
                cluster["kept"] = True

        # Wire the tree: level 0 under its function report (unassigned
        # clusters straight under the company), functions under the company.
        for function_id, parent_row in level1_rows.items():
            children = [
                cluster["row_id"]
                for cluster in function_groups[function_id]
                if cluster["kept"] and cluster["row_id"]
            ]
            if children:
                conn.execute(
                    "UPDATE cmap.community SET parent_id = %s WHERE id = ANY(%s::uuid[])",
                    (parent_row, children),
                )
        unassigned_children = [
            cluster["row_id"]
            for cluster in clusters
            if cluster["function_id"] is None and cluster["kept"] and cluster["row_id"]
        ]
        if unassigned_children and company_row:
            conn.execute(
                "UPDATE cmap.community SET parent_id = %s WHERE id = ANY(%s::uuid[])",
                (company_row, unassigned_children),
            )
        if level1_rows and company_row:
            conn.execute(
                "UPDATE cmap.community SET parent_id = %s WHERE id = ANY(%s::uuid[])",
                (company_row, list(level1_rows.values())),
            )
        # A stand-in written while this version had no rows yet kept the old
        # number, and the map shows only the newest.
        _show_parents(conn, graph_version)
        commit_report([])
        if repair:
            stats.update(frontier.usage)
            return stats
        # Saved even when some are deferred: a continuation may never come, and
        # a repair finds only topics that have a row.
        blank = _keep_blank_topics(
            conn,
            graph_version,
            [c for c in clusters if c["selected"] and not c["kept"]],
        )
        conn.commit()  # a rolled-back question refresh must not undo them
        try:
            stats["open_questions_retired"] = _refresh_open_questions(
                conn, run_started, kept_rows, frontier, cfg, departments=departments
            )
        except FrontierCapReached as exc:
            conn.rollback()
            logger.warning("communities: open-question refresh skipped: %s", exc)
        if cfg.brain_community_prune_enabled and company_row:
            selected = [
                cluster["row_id"]
                for cluster in clusters
                if cluster["kept"] and cluster["row_id"]
            ]
            selected += [*blank, *level1_rows.values(), company_row]
            stats["communities_pruned"] = prune_old_versions(
                conn, graph_version, selected
            )
        commit_report([])
        if not stats.get("l0_deferred"):
            conn.execute("DELETE FROM cmap.community_clustering")
            conn.commit()
    single_source = sum(1 for n in nodes if int(n.get("source_count") or 0) <= 1)
    stats["source_count_1_entities"] = single_source
    stats["source_count_1_share"] = round(single_source / len(nodes), 4)
    stats.update(frontier.usage)
    return stats


KEEP_VERSIONS = 2


def prune_old_versions(
    conn: psycopg.Connection, graph_version: int, selected: list[str]
) -> int:
    """Delete reports superseded more than one build ago; return the count.

    Runs only after a successful build. ``selected`` is every report this
    build chose (new or reused). A report left at the current version number
    that this build did not choose (two builds of one projection) is first
    moved back one version, except for active department reports with text
    kept visible by _show_parents.
    Reports older than the newest ``KEEP_VERSIONS`` versions are deleted
    unless a recommendation or a review flag still points at them, or it is the
    newest text a department or the company has (#1921). A withdrawal and the
    private checks reach such a row like any other.
    """
    conn.execute(
        "UPDATE cmap.community SET graph_version = %s "
        "WHERE graph_version >= %s AND NOT (id = ANY(%s::uuid[])) "
        "AND NOT (level = 1 AND report_md IS NOT NULL "
        "AND id IN (SELECT id FROM cmap.function WHERE active))",
        (graph_version - 1, graph_version, selected),
    )
    # A topic this build did not choose is never rewritten, so text still
    # waiting there is blanked instead of being kept for good (#1921).
    from brain.intake.mail_copies import _clear_reports

    _clear_reports(
        conn,
        " AND rewrite_sources IS NOT NULL AND level = 0 AND NOT (id = ANY(%s::uuid[]))",
        (selected,),
        reason="topic_not_chosen",
    )
    doomed = [
        str(row[0])
        for row in conn.execute(
            "SELECT c.id FROM cmap.community c WHERE c.graph_version <= %s "
            "AND NOT EXISTS (SELECT 1 FROM cmap.recommendation r "
            "                WHERE r.community_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.review_flag f "
            "                WHERE f.item_type = 'community' AND f.item_id = c.id::text) "
            "AND NOT (c.report_md IS NOT NULL "
            "  AND (c.level = 2 OR (c.level = 1 AND c.function_id IS NOT NULL)) "
            "  AND NOT EXISTS (SELECT 1 FROM cmap.community n WHERE n.level = c.level "
            "    AND n.function_id IS NOT DISTINCT FROM c.function_id "
            "    AND n.report_md IS NOT NULL "
            "    AND (n.graph_version, n.created_at, n.id) "
            "      > (c.graph_version, c.created_at, c.id)))",
            (graph_version - KEEP_VERSIONS,),
        ).fetchall()
    ]
    if not doomed:
        return 0
    conn.execute(
        "UPDATE cmap.community SET parent_id = NULL "
        "WHERE parent_id = ANY(%s::uuid[]) AND NOT (id = ANY(%s::uuid[]))",
        (doomed, doomed),
    )
    conn.execute(
        "DELETE FROM cmap.translation WHERE kind = 'community' AND ref_id = ANY(%s)",
        (doomed,),
    )
    conn.execute("DELETE FROM cmap.community WHERE id = ANY(%s::uuid[])", (doomed,))
    return len(doomed)


def _enqueue_recommend() -> None:
    """Queue one empty-payload ``recommend`` job unless one is already queued."""
    with get_pool().connection() as conn:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('cmap.enqueue_recommend'))"
        )
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) "
            "SELECT 'recommend', '{}'::jsonb "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM cmap.job "
            "  WHERE kind = 'recommend' AND state = 'queued' "
            "  AND payload = '{}'::jsonb"
            ")"
        )
        conn.commit()


def handle_communities(job: dict[str, Any]) -> None:
    """Job ``communities``: Leiden levels 0-2 and one report per community.

    With ``repair`` in its payload, only its ``targets`` without text are written.
    """
    job_id = job.get("id")
    if (job.get("payload") or {}).get("repair"):
        targets = frozenset((job.get("payload") or {}).get("targets") or ())
        stats = run_communities(only=targets)
        with get_pool().connection() as conn:
            if job_id is not None:
                conn.execute(
                    "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) "
                    "WHERE id = %s",
                    (json.dumps(stats), job_id),
                )
            if not repair_allowed(conn):
                for report_id in sorted(targets.intersection(blank_reports(conn))):
                    logger.warning(
                        "communities: report %s still has no text; "
                        "left for the next full build",
                        report_id,
                    )
            conn.commit()
        logger.info("communities repair stats=%s", stats)
        return
    # When this build began: restarts and continuations keep its grouping.
    build_since = (job.get("payload") or {}).get("build_since")
    if build_since is None and job_id is not None:
        with get_pool().connection() as conn:
            row = conn.execute(
                "SELECT created_at::text FROM cmap.job WHERE id = %s", (job_id,)
            ).fetchone()
        build_since = row[0] if row else None
    if not (job.get("payload") or {}).get("continuation_of"):
        with get_pool().connection() as conn:
            private_reports.queue_nightly(conn)
            conn.commit()
    stats = run_communities(build_since=build_since)
    try:
        stats.update(read_stand_ins_ahead())
    except Exception as exc:  # noqa: BLE001 - the build stands without it
        logger.warning("communities: stand-ins not read ahead: %s", type(exc).__name__)
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) WHERE id = %s",
                (json.dumps(stats), job_id),
            )
            conn.commit()
    logger.info("communities stats=%s", stats)
    remaining = stats.get("l0_remaining", 0)
    previous_remaining = (job.get("payload") or {}).get("l0_remaining")
    if stats.get("l0_deferred") and stats["l0_completed"] and (
        previous_remaining is None or remaining < previous_remaining
    ):
        _enqueue_communities(
            {
                "continuation_of": str(job_id),
                "l0_remaining": remaining,
                "build_since": build_since,
            }
        )
    # Step 13: recommendations run after every communities pass.
    _enqueue_recommend()
