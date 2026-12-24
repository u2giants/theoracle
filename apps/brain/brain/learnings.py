"""Bounded usage-learning tie-breakers (#768 Step 8.2).

Influence, never veto. A learning says "when a question uses this term,
prefer passages about this entity / function / glossary term". It can only
reorder passages retrieval already found:

- the boost is at most ``+0.15`` on a 0-1 normalized score (schema and code);
- a passage only moves past passages of the same group (authority tier,
  ``rag_only`` and superseded flags), so a boosted ``standard`` passage never
  passes an ``authoritative`` one, and nothing is added that missed the
  similarity floor, lexical match, lifecycle or function scope;
- ``rejected`` and ``superseded`` learnings never boost.

``curate_learnings()`` (job ``curate_learnings``, weekly or on demand) mines
applied correction notes, eval runs whose expected sources were dropped, and
the #520 feedback table only when it exists. Both functions are no-ops until
``BRAIN_USAGE_LEARNING_ENABLED=true``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from brain.config import Settings, get_settings
from brain.db import get_pool

logger = logging.getLogger(__name__)

MAX_BOOST = 0.15
BOOST_PER_EVIDENCE = 0.05
CURATE_INTERVAL_SECONDS = 7 * 24 * 3600
FUNCTION_WEIGHT_FLOOR = 0.2
MAX_TRIGGER_WORDS = 8
MAX_MATCHES = 64
# #520 G4/H4 feedback rows: read only when the table exists.
FEEDBACK_TABLE = "cmap.answer_feedback"

_NON_WORD = re.compile(r"[^\w]+")


def normalize_term(text: str) -> str:
    """Casefolded words joined by single spaces (punctuation dropped)."""
    return " ".join(_NON_WORD.sub(" ", text.casefold()).split())


def _trigger_phrases(text: str) -> set[str]:
    """Match whole phrases, or a standalone alphanumeric business code."""
    words = normalize_term(text).split()
    phrases = {
        " ".join(words[start:end])
        for start in range(len(words))
        for end in range(start + 2, min(len(words), start + MAX_TRIGGER_WORDS) + 1)
    }
    phrases.update(
        w for w in words if any(c.isalpha() for c in w) and any(c.isdigit() for c in w)
    )
    return phrases


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _boost(evidence: int) -> float:
    return round(min(MAX_BOOST, BOOST_PER_EVIDENCE * max(1, evidence)), 4)


# ------------------------------------------------------------ answer path


def _matching_learnings(conn: Any, question: str) -> dict[str, dict[str, float]]:
    phrases = _trigger_phrases(question)
    if not phrases:
        return {}
    rows = conn.execute(
        "SELECT target_kind, target_id::text, boost FROM cmap.usage_learning "
        "WHERE status = 'active' AND normalized_term = ANY(%s) "
        "AND cardinality(source_ids) > 0 ORDER BY boost DESC, id LIMIT %s",
        (sorted(phrases), MAX_MATCHES),
    ).fetchall()
    targets: dict[str, dict[str, float]] = {}
    for kind, target, boost in rows:
        targets.setdefault(kind, {}).setdefault(target, min(MAX_BOOST, float(boost)))
    return targets


def _chunk_boosts(
    conn: Any, targets: dict[str, dict[str, float]], candidates: list[dict[str, Any]]
) -> dict[str, float]:
    """Fetch each target kind in one batch; boosts never stack."""
    ids = [item["id"] for item in candidates if _is_uuid(item["id"])]
    boosts: dict[str, float] = {}

    def bump(chunk_id: str, value: float) -> None:
        boosts[chunk_id] = max(boosts.get(chunk_id, 0.0), value)

    if ids and "entity" in targets:
        rows = conn.execute(
            "SELECT DISTINCT entity_id::text, chunk_id::text FROM cmap.mention "
            "WHERE entity_id = ANY(%s::uuid[]) AND chunk_id = ANY(%s::uuid[])",
            (list(targets["entity"]), ids),
        ).fetchall()
        for target, chunk in rows:
            bump(chunk, targets["entity"][target])
    if ids and "function" in targets:
        rows = conn.execute(
            "SELECT function_id::text, chunk_id::text FROM cmap.chunk_function "
            "WHERE function_id = ANY(%s::uuid[]) AND chunk_id = ANY(%s::uuid[]) AND weight >= %s",
            (list(targets["function"]), ids, FUNCTION_WEIGHT_FLOOR),
        ).fetchall()
        for target, chunk in rows:
            bump(chunk, targets["function"][target])
    if "term" in targets:
        rows = conn.execute(
            "SELECT id::text, term, aliases FROM cmap.business_term "
            "WHERE id = ANY(%s::uuid[]) AND status <> 'deprecated'",
            (list(targets["term"]),),
        ).fetchall()
        texts = [
            (item["id"], f" {normalize_term(str(item.get('text') or ''))} ")
            for item in candidates
        ]
        for target, term, aliases in rows:
            words = [normalize_term(w) for w in [term, *(aliases or [])]]
            for chunk, text in texts:
                if any(w and f" {w} " in text for w in words):
                    bump(chunk, targets["term"][target])
    return boosts


def authority_group(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        # A rule-backed record ranks with the process evidence, not the routine one.
        bool(item.get("rag_only")) and not item.get("rule_backed"),
        str(item.get("authority_tier") or "standard"),
        bool(item.get("superseded")),
    )


def rerank(
    candidates: list[dict[str, Any]], boosts: dict[str, float]
) -> list[dict[str, Any]]:
    """Reorder by normalized score + bounded boost, only within each group.

    Every group keeps the exact positions it held, so a boost never moves a
    passage past one of another authority tier (or rag_only / superseded).
    """
    if not boosts or not candidates:
        return candidates
    order = {item["id"]: index for index, item in enumerate(candidates)}
    slots: dict[tuple[Any, ...], list[int]] = {}
    members: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for index, item in enumerate(candidates):
        slots.setdefault(authority_group(item), []).append(index)
        members.setdefault(authority_group(item), []).append(item)
    out: list[dict[str, Any]] = list(candidates)
    for key, items in members.items():
        # Normalize within the group: its best passage scores 1.0.
        top = max(float(item.get("score") or 0.0) for item in items) or 1.0
        ranked = sorted(
            items,
            key=lambda item: (
                -(
                    float(item.get("score") or 0.0) / top  # noqa: B023
                    + min(MAX_BOOST, boosts.get(item["id"], 0.0))
                ),
                order[item["id"]],
            ),
        )
        for slot, item in zip(slots[key], ranked, strict=True):
            if boosts.get(item["id"]):
                item["learning_boost"] = min(MAX_BOOST, boosts[item["id"]])
            out[slot] = item
    return out


def apply_learning_tiebreaker(
    question: str | None,
    candidates: list[dict[str, Any]],
    conn: Any | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Apply active learnings to fused candidates; unchanged when disabled."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_usage_learning_enabled or not question or not candidates:
        return candidates
    try:
        if conn is not None:
            with conn.transaction():
                return _apply(question, candidates, conn)
        with get_pool().connection() as own:
            return _apply(question, candidates, own)
    except Exception:  # noqa: BLE001 - a tie-breaker never fails an answer
        logger.exception("usage learning skipped")
        return candidates


def _apply(
    question: str, candidates: list[dict[str, Any]], conn: Any
) -> list[dict[str, Any]]:
    learnings = _matching_learnings(conn, question)
    if not learnings:
        return candidates
    return rerank(candidates, _chunk_boosts(conn, learnings, candidates))


# ---------------------------------------------------------------- curation


def _upsert(
    conn: Any,
    term: str,
    kind: str,
    target: str,
    origin: str,
    evidence: int,
    source_ids: list[str],
) -> None:
    normalized = normalize_term(term)
    if not normalized or not source_ids:
        return
    conn.execute(
        "INSERT INTO cmap.usage_learning (trigger_term, normalized_term, target_kind, "
        "target_id, boost, origin, evidence_count, source_ids) "
        "VALUES (%s, %s, %s, %s::uuid, %s, %s, %s, %s::uuid[]) "
        "ON CONFLICT (normalized_term, target_kind, target_id) DO UPDATE SET "
        "boost = EXCLUDED.boost, evidence_count = EXCLUDED.evidence_count, "
        "source_ids = EXCLUDED.source_ids, curated_at = now(), "
        "status = CASE WHEN cmap.usage_learning.status = 'superseded' "
        "THEN 'active' ELSE cmap.usage_learning.status END "
        "WHERE cmap.usage_learning.status <> 'rejected'",
        (
            term,
            normalized,
            kind,
            target,
            _boost(evidence),
            origin,
            evidence,
            source_ids,
        ),
    )


def _canonical_terms(conn: Any) -> dict[str, list[tuple[str, str]]]:
    rows = conn.execute(
        "SELECT id::text, term FROM cmap.business_term WHERE status = 'canonical' ORDER BY id"
    ).fetchall()
    terms: dict[str, list[tuple[str, str]]] = {}
    for term_id, term in rows:
        terms.setdefault(normalize_term(term), []).append((term_id, term))
    return terms


def _mine_corrections(conn: Any, terms: dict[str, list[tuple[str, str]]]) -> int:
    """Applied correction notes: canonical term in the note -> its function."""
    rows = conn.execute(
        "SELECT function_id::text, source_id::text, what_is_wrong || ' ' || correction_text "
        "FROM cmap.correction_note "
        "WHERE status = 'applied' AND function_id IS NOT NULL AND source_id IS NOT NULL"
    ).fetchall()
    found: dict[tuple[str, str], tuple[str, int, set[str]]] = {}
    for function_id, source_id, text in rows:
        for phrase in _trigger_phrases(text) & terms.keys():
            _, term = terms[phrase][0]
            key = (phrase, function_id)
            _, count, sources = found.get(key, (term, 0, set()))
            sources.add(source_id)
            found[key] = (term, count + 1, sources)
    for (_, function_id), (term, count, sources) in found.items():
        _upsert(
            conn,
            term,
            "function",
            function_id,
            "correction_note",
            count,
            sorted(sources),
        )
    return len(found)


def _mine_eval_misses(conn: Any, terms: dict[str, list[tuple[str, str]]]) -> int:
    """Latest eval run: an expected source was dropped or never retrieved ->
    canonical terms in that question point at the glossary term."""
    row = conn.execute(
        "SELECT results FROM cmap.eval_run ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return 0
    results = row[0] if isinstance(row[0], list) else json.loads(row[0])
    found: dict[str, tuple[str, int, set[str]]] = {}
    for item in results:
        if item.get("error") or item.get("budget_survival_recall") in (None, 1.0):
            continue
        titles = list(item.get("expected_sources") or [])
        sources = conn.execute(
            "SELECT id::text FROM cmap.source WHERE title = ANY(%s)", (titles,)
        ).fetchall()
        if not sources:
            continue
        for phrase in _trigger_phrases(str(item.get("question") or "")) & terms.keys():
            for term_id, term in terms[phrase]:
                _, count, ids = found.get(term_id, (term, 0, set()))
                ids.update(r[0] for r in sources)
                found[term_id] = (term, count + 1, ids)
    for term_id, (term, count, ids) in found.items():
        _upsert(conn, term, "term", term_id, "eval_miss", count, sorted(ids))
    return len(found)


def _mine_feedback(conn: Any) -> int:
    """#520 G4/H4 feedback, only when that table exists (zero dependency)."""
    row = conn.execute("SELECT to_regclass(%s)", (FEEDBACK_TABLE,)).fetchone()
    if row is None or row[0] is None:
        return 0
    # The #520 feedback shape is not built yet; nothing to mine until it is.
    logger.info("usage learning: %s present but not mined yet", FEEDBACK_TABLE)
    return 0


def _prune(conn: Any) -> int:
    """Supersede learnings backed only by retracted sources, and the weaker
    side of competing targets of the same kind."""
    retracted = conn.execute(
        "UPDATE cmap.usage_learning u SET status = 'superseded', curated_at = now() "
        "WHERE u.status = 'active' "
        "AND NOT EXISTS (SELECT 1 FROM cmap.source s WHERE s.id = ANY(u.source_ids) "
        "AND s.retracted_at IS NULL)"
    ).rowcount
    contradicted = conn.execute(
        "UPDATE cmap.usage_learning u SET status = 'superseded', curated_at = now() "
        "FROM (SELECT id, row_number() OVER (PARTITION BY normalized_term, target_kind "
        "ORDER BY evidence_count DESC, curated_at ASC, id ASC) AS rn "
        "FROM cmap.usage_learning WHERE status = 'active') r "
        "WHERE u.id = r.id AND r.rn > 1"
    ).rowcount
    return int(retracted or 0) + int(contradicted or 0)


def curate_learnings(settings: Settings | None = None) -> dict[str, int] | None:
    """Mine and prune ``cmap.usage_learning``; ``None`` when disabled."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_usage_learning_enabled:
        return None
    with get_pool().connection() as conn:
        terms = _canonical_terms(conn)
        summary = {
            "correction_note": _mine_corrections(conn, terms),
            "eval_miss": _mine_eval_misses(conn, terms),
            "feedback": _mine_feedback(conn),
        }
        summary["superseded"] = _prune(conn)
        conn.commit()
    logger.info("curate_learnings %s", summary)
    return summary


def handle_curate_learnings(job: dict[str, Any]) -> None:
    """Worker job ``curate_learnings``."""
    del job
    curate_learnings()


def maybe_queue_curate_learnings(settings: Settings | None = None) -> bool:
    """Queue one curate run a week, only while the switch is on."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_usage_learning_enabled:
        return False
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'curate_learnings', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'curate_learnings' "
            "AND (state IN ('queued','running') "
            "OR created_at > now() - make_interval(secs => %s))) RETURNING id",
            (CURATE_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None
