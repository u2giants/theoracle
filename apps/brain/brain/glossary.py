"""Auto-discovered business glossary (#768 Step 6.1).

Job ``glossary_drift`` (weekly, or on demand) reads recent non-retracted
knowledge chunks and open contradictions, sanitizes them, frames them as
``DATA`` inside ``<<<...>>>`` and asks the non-frontier ``intake_gate`` seat
(``contradictions`` as fallback) for company-specific terms. It only inserts
or updates ``status='proposed'`` rows of ``cmap.business_term``; canonical and
deprecated rows are never touched and nothing is promoted without an admin.

It never runs on the ``flat`` seat (that falls back to the frontier model) and
refuses any seat that resolves to the frontier model (#607 L9).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from brain.config import Settings, get_settings
from brain.constitution import clear_cache, sanitize
from brain.db import get_pool
from brain.llm import message_content, parse_json_reply
from brain.seats import frontier_model, stage_model
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "glossary_drift.md"
SEAT_ORDER = ("intake_gate", "contradictions")
GLOSSARY_INTERVAL_SECONDS = 7 * 24 * 3600
MAX_PASSAGES = 40
MAX_PASSAGE_CHARS = 1200
MAX_DISAGREEMENTS = 20
MAX_TERMS = 15
MAX_TOKENS = 3000


class GlossaryError(RuntimeError):
    """Raised when the glossary stage cannot finish."""


def normalize_term(term: str) -> str:
    folded = unicodedata.normalize("NFKC", term or "").casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s/&+-]", " ", folded)).strip()


def glossary_seat(settings: Settings) -> tuple[str, str] | None:
    """The first non-frontier seat in SEAT_ORDER as (stage, model), else None."""
    frontier = (frontier_model(settings) or "").strip()
    for stage in SEAT_ORDER:
        model = (stage_model(settings, stage) or "").strip()
        if model and model != frontier:
            return stage, model
    return None


def glossary_model(settings: Settings) -> str | None:
    """The model of the first non-frontier seat in SEAT_ORDER, else None."""
    seat = glossary_seat(settings)
    return seat[1] if seat else None


def _load_passages(conn: Any) -> list[dict[str, str]]:
    rows = conn.execute(
        "SELECT c.source_id::text, c.text FROM cmap.chunk c "
        "JOIN cmap.source s ON s.id = c.source_id "
        "WHERE s.retracted_at IS NULL AND s.map_eligible AND s.read_state = 'read' "
        "ORDER BY s.created_at DESC, c.ordinal LIMIT %s",
        (MAX_PASSAGES,),
    ).fetchall()
    return [
        {"source_id": r[0], "text": sanitize(r[1], MAX_PASSAGE_CHARS)} for r in rows
    ]


def _load_disagreements(conn: Any) -> list[dict[str, Any]]:
    # The glossary is shared, so both documents must be open to everyone (#2081).
    visible, params = source_visible_sql("s", unchecked_files=True)
    rows = conn.execute(
        "SELECT c.summary, array_agg(DISTINCT ch.source_id::text) "
        "FROM cmap.contradiction c "
        "JOIN cmap.relation r ON r.id IN (c.relation_a, c.relation_b) "
        "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
        "JOIN cmap.source s ON s.id = ch.source_id "
        "WHERE c.status = 'open' GROUP BY c.id, c.summary "
        f"HAVING bool_and({visible}) LIMIT %s",
        [*params, MAX_DISAGREEMENTS],
    ).fetchall()
    return [{"summary": sanitize(r[0], 500), "source_ids": list(r[1])} for r in rows]


def _known_terms(conn: Any) -> list[str]:
    rows = conn.execute(
        "SELECT term FROM cmap.business_term ORDER BY normalized_term LIMIT 200"
    ).fetchall()
    return [sanitize(r[0], 80) for r in rows]


def build_prompt(
    passages: list[dict[str, str]],
    disagreements: list[dict[str, Any]],
    known: list[str],
) -> str:
    passage_text = "\n\n".join(
        f"[src:{p['source_id']}] {p['text']}" for p in passages
    ) or "(none)"
    disagreement_text = "\n".join(
        " ".join(f"[src:{s}]" for s in d["source_ids"]) + f" {d['summary']}"
        for d in disagreements
    ) or "(none)"
    return (
        PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{known_terms}}", "\n".join(known) or "(none)")
        .replace("{{passages}}", passage_text)
        .replace("{{disagreements}}", disagreement_text)
    )


def parse_terms(content: str) -> list[dict[str, Any]]:
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise GlossaryError("glossary reply is not JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("terms"), list):
        raise GlossaryError("glossary reply has no terms list")
    return [t for t in payload["terms"] if isinstance(t, dict)]


def _ask(
    prompt: str, model: str, settings: Settings, *, stage: str
) -> list[dict[str, Any]]:
    body = stage_chat(
        stage,
        [{"role": "user", "content": prompt}],
        settings,
        model=model,
        temperature=0,
        max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=GlossaryError,
        never_model=frontier_model(settings),
        label="glossary drift",
        parse=parse_terms,
    )
    return parse_terms(message_content(body))


def store_proposals(
    conn: Any, proposals: list[dict[str, Any]], allowed_source_ids: set[str]
) -> dict[str, int]:
    """Insert new proposals or update changed ones. Leave reviewed terms alone.

    A proposal needs at least one cited source id that was in the DATA and is
    still non-retracted. The caller commits.
    """
    stats = {"inserted": 0, "updated": 0, "skipped": 0}
    for item in proposals[:MAX_TERMS]:
        term = sanitize(str(item.get("term") or ""), 80)
        definition = sanitize(str(item.get("definition") or ""), 600)
        norm = normalize_term(term)
        cited = [
            str(s).removeprefix("src:")
            for s in (item.get("source_ids") or [])
            if isinstance(s, str)
        ]
        sources = sorted({s for s in cited if s in allowed_source_ids})
        if sources:
            live = conn.execute(
                "SELECT id::text FROM cmap.source WHERE id = ANY(%s::uuid[]) "
                "AND retracted_at IS NULL",
                (sources,),
            ).fetchall()
            sources = sorted(r[0] for r in live)
        if not norm or not definition or not sources:
            stats["skipped"] += 1
            continue
        aliases = sorted(
            {
                sanitize(str(a), 80)
                for a in (item.get("aliases") or [])
                if isinstance(a, str) and normalize_term(a) not in ("", norm)
            }
        )[:10]
        row = conn.execute(
            "INSERT INTO cmap.business_term (term, normalized_term, definition, "
            "aliases, evidence_source_ids, status) "
            "VALUES (%s, %s, %s, %s, %s::uuid[], 'proposed') "
            "ON CONFLICT (normalized_term) DO UPDATE SET "
            "definition = EXCLUDED.definition, "
            "aliases = ARRAY(SELECT DISTINCT alias FROM unnest("
            "  cmap.business_term.aliases || EXCLUDED.aliases) AS a(alias) ORDER BY alias), "
            "evidence_source_ids = ARRAY(SELECT DISTINCT source_id FROM unnest("
            "  cmap.business_term.evidence_source_ids || EXCLUDED.evidence_source_ids) "
            "  AS s(source_id) ORDER BY source_id), "
            "version = cmap.business_term.version + 1, updated_at = now() "
            "WHERE cmap.business_term.status = 'proposed' "
            "AND (cmap.business_term.definition IS DISTINCT FROM EXCLUDED.definition "
            "OR NOT cmap.business_term.aliases @> EXCLUDED.aliases "
            "OR NOT cmap.business_term.evidence_source_ids @> EXCLUDED.evidence_source_ids) "
            "RETURNING (xmax = 0)",
            (term, norm, definition, aliases, sources),
        ).fetchone()
        if row is None:
            stats["skipped"] += 1
        elif row[0]:
            stats["inserted"] += 1
        else:
            stats["updated"] += 1
    return stats


def run_glossary_drift(settings: Settings | None = None) -> dict[str, Any]:
    cfg = settings if settings is not None else get_settings()
    seat = glossary_seat(cfg)
    if seat is None:
        raise GlossaryError(
            "no non-frontier model on the intake_gate or contradictions seat"
        )
    stage, model = seat
    with get_pool(cfg).connection() as conn:
        passages = _load_passages(conn)
        disagreements = _load_disagreements(conn)
        known = _known_terms(conn)
    if not passages and not disagreements:
        return {"model": model, "passages": 0, "inserted": 0, "updated": 0, "skipped": 0}
    allowed = {p["source_id"] for p in passages}
    for d in disagreements:
        allowed.update(d["source_ids"])
    proposals = _ask(build_prompt(passages, disagreements, known), model, cfg, stage=stage)
    with get_pool(cfg).connection() as conn:
        stats = store_proposals(conn, proposals, allowed)
        conn.commit()
    clear_cache()
    return {"model": model, "passages": len(passages), **stats}


def handle_glossary_drift(job: dict[str, Any]) -> None:
    del job
    logger.info("glossary_drift: %s", run_glossary_drift())


def maybe_queue_glossary_drift(settings: Settings | None = None) -> bool:
    """Queue glossary drift unless pending or successfully completed this week."""
    cfg = settings if settings is not None else get_settings()
    if glossary_model(cfg) is None:
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'glossary_drift', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'glossary_drift' "
            "AND (state IN ('queued', 'running') "
            "OR (state = 'done' AND finished_at > now() - make_interval(secs => %s)))) "
            "RETURNING id",
            (GLOSSARY_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None
