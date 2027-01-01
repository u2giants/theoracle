"""Recover stalled source ingestion and explicitly enabled legacy extraction."""

from __future__ import annotations

import logging
from typing import Any

import psycopg

from brain.config import FROZEN_GRAPHRAG_JOB_KINDS, get_settings
from brain.db import get_pool
from brain.function_assign import function_assign_prompt_hash, queue_weekly_recount
from brain.interview.conversation import awaits_reply
from brain.read.state import set_read_state
from brain.relation_quality import queue_weekly_count
from brain.resolve.waiting import names_are_due
from brain.versions import REPLACED, REPLACED_SQL, settle_replaced

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 3600
STALE_READ_SECONDS = 600
FAILED_COOLDOWN_SECONDS = 6 * 3600
MAX_COLAB_DEFER_SECONDS = 1800

_ACTIVE = "state IN ('queued', 'running')"
# A job for the whole company, not for one source.
_WHOLE = "NOT payload ? 'source_id'"

# Repairs share the linker worker. Only steps that change the map feed later stages.
_LINKING = "payload->>'mode' IS DISTINCT FROM 'count_repairs'"
_GRAPH_CHANGE = f"({_LINKING} OR payload->>'step' IN ('join', 'move', 'undo'))"

# Whole-company steps, each with the step whose result it needs.
GRAPH_STEPS = (("function_assign", "resolve"),)
OVERDUE_HOURS = 24
DAILY_LATE_HOURS = 36


def maybe_queue_ensure_chain() -> bool:
    """Queue one ``ensure_chain`` when none was queued in the last hour."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'ensure_chain', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'ensure_chain' "
            "AND created_at > now() - make_interval(secs => %s)) RETURNING id",
            (INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None


def _queue(conn: Any, kind: str, payload: str = "{}") -> None:
    conn.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES (%s, %s::jsonb)", (kind, payload)
    )


RAG_FA_PROBE_TIMEOUT = "15s"


def _rag_fa_probe(conn: Any, prompt_hash: str) -> Any:
    """One read rag_only chunk still lacking a function run, or ``None``."""
    return conn.execute(
        "SELECT 1 FROM cmap.chunk c "
        "JOIN cmap.source s ON s.id = c.source_id "
        "WHERE s.ingest_tier = 'rag_only' AND s.read_state = 'read' "
        "AND c.embedding IS NOT NULL "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM cmap.extraction e "
        "  WHERE e.chunk_id = c.id AND e.stage = 'function' AND e.prompt_hash = %s"
        ") "
        "LIMIT 1",
        (prompt_hash,),
    ).fetchone()


def _recently_failed(conn: Any, kind: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM cmap.job WHERE kind = %s AND state = 'failed' "
        f"AND {_LINKING} AND NOT COALESCE(payload ? 'repair', false) "
        "AND finished_at > now() - make_interval(secs => %s) LIMIT 1",
        (kind, FAILED_COOLDOWN_SECONDS),
    ).fetchone()
    return row is not None


def _active(conn: Any, kind: str, *, whole: bool = False) -> bool:
    only = f"AND {_WHOLE} " if whole else ""
    row = conn.execute(
        f"SELECT 1 FROM cmap.job WHERE kind = %s AND {_ACTIVE} AND {_LINKING} {only}LIMIT 1",
        (kind,),
    ).fetchone()
    return row is not None


def _colab_deferral_active(conn: Any, source_id: str) -> bool:
    """Return True while a Colab-offloaded source is within its 30-minute drain window."""
    row = conn.execute(
        "SELECT ("
        "  COALESCE(("
        "    SELECT j.finished_at > now() - make_interval(secs => %s) "
        "    FROM cmap.job j "
        "    WHERE j.kind = 'relations' AND j.state = 'done' "
        "      AND j.payload->>'source_id' = %s "
        "    ORDER BY j.created_at DESC LIMIT 1"
        "  ), false) "
        "  OR EXISTS ("
        "    SELECT 1 FROM cmap.colab_lease_item cli "
        "    JOIN cmap.colab_lease cl ON cl.id = cli.lease_id "
        "    WHERE cli.source_id = %s "
        "      AND ("
        "        (cl.state = 'active' AND cl.expires_at > now()) "
        "        OR cl.leased_at > now() - make_interval(secs => %s) "
        "        OR (cli.state = 'accepted' AND cl.completed_at > now() - make_interval(secs => %s))"
        "      )"
        "  )"
        ")",
        (
            MAX_COLAB_DEFER_SECONDS,
            source_id,
            source_id,
            MAX_COLAB_DEFER_SECONDS,
            MAX_COLAB_DEFER_SECONDS,
        ),
    ).fetchone()
    return bool(row and row[0])


def _heal_sources(conn: Any, stats: dict[str, int]) -> None:
    # Conversations also stop using a text when their messages move or are withdrawn.
    settle_replaced(conn)
    # The newer version was closed or failed, so the one before it is read after all.
    conn.execute(
        "UPDATE cmap.source s SET read_state = 'queued', read_error = NULL "
        "WHERE s.read_state = 'skipped' AND s.read_error = %s AND s.retracted_at IS NULL "
        f"AND NOT {REPLACED_SQL}",
        (REPLACED,),
    )
    unread = conn.execute(
        "SELECT s.id::text, s.created_at FROM cmap.source s "
        "WHERE s.read_state IN ('queued', 'reading') "
        # A held source is not read; once released it is healed here (#2056).
        "AND s.visibility_scope <> 'quarantined' "
        "AND s.created_at < now() - make_interval(secs => %s) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.job j WHERE j.kind = 'read_source' "
        f"  AND j.payload->>'source_id' = s.id::text AND j.{_ACTIVE} ) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.job j WHERE j.kind = 'read_source' "
        "  AND j.payload->>'source_id' = s.id::text AND j.state = 'failed' "
        "  AND j.finished_at > now() - make_interval(secs => %s))",
        (STALE_READ_SECONDS, FAILED_COOLDOWN_SECONDS),
    ).fetchall()
    for source_id, created_at in unread:
        conn.execute(
            # Dated like its source, so a healed read is not put behind
            # newer backlogs (3,432 email threads from 12-08 waited, #768).
            # queued_at keeps the real day, for today's spend (#1201).
            "INSERT INTO cmap.job (kind, payload, created_at) "
            "VALUES ('read_source', "
            "jsonb_build_object('source_id', %s::text, 'queued_at', now()), "
            "LEAST(now(), %s))",
            (source_id, created_at),
        )
        stats["read_source"] += 1
    if get_settings().brain_legacy_graphrag_frozen:
        return
    # Resume sources indexed during the freeze in bounded batches. The update and
    # queue write commit together, so a second healer cannot take the same source.
    resumed = conn.execute(
        "WITH pending AS (SELECT id FROM cmap.source "
        "WHERE ingest_tier = 'indexed_unextracted' AND read_state = 'read' "
        "AND retracted_at IS NULL AND visibility_scope <> 'quarantined' "
        "ORDER BY created_at, id LIMIT 500 FOR UPDATE SKIP LOCKED), "
        "resumed AS (UPDATE cmap.source s SET ingest_tier = 'full', read_state = 'extracting' "
        "FROM pending WHERE s.id = pending.id RETURNING s.id) "
        "INSERT INTO cmap.job (kind, payload) "
        "SELECT 'classify_extract', jsonb_build_object('source_id', id::text) FROM resumed"
    )
    stats["classify_extract"] += resumed.rowcount
    stalled = conn.execute(
        "SELECT s.id::text, s.colab_offload, "
        "(SELECT j.kind || '|' || j.state || '|' || COALESCE(j.error, '') FROM cmap.job j "
        "  WHERE j.kind IN ('classify_extract', 'relations') "
        "  AND j.payload->>'source_id' = s.id::text "
        "  ORDER BY j.created_at DESC LIMIT 1) "
        "FROM cmap.source s WHERE s.read_state = 'extracting' "
        # A withdrawn source's job does nothing, so it came back every hour
        # (148 emails, 2026-12-25). Once restored it is healed here.
        "AND s.retracted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM cmap.job j "
        "  WHERE j.kind IN ('classify_extract', 'relations') "
        f"  AND j.payload->>'source_id' = s.id::text AND j.{_ACTIVE})"
    ).fetchall()
    conn.commit()
    colab_enabled = get_settings().brain_colab_lease_enabled
    for source_id, colab_offload, last in stalled:
        parts = str(last or "").split("|", 2)
        last_kind = parts[0] if len(parts) >= 1 else ""
        state = parts[1] if len(parts) >= 2 else ""
        error = parts[2] if len(parts) >= 3 else ""
        if (
            colab_enabled
            and bool(colab_offload)
            and last_kind == "relations"
            and state == "done"
            and not awaits_reply(str(source_id))
        ):
            if _colab_deferral_active(conn, str(source_id)):
                # Deferred intentionally to /colab/lease (#664) within 30 minutes
                # or while a Colab lease is active/recent.
                continue
            # Stalled > 30 minutes with no Colab worker activity: fall back to cloud extraction.
            conn.execute(
                "UPDATE cmap.source SET colab_offload = false WHERE id = %s",
                (source_id,),
            )
            conn.execute(
                "INSERT INTO cmap.job (kind, payload) "
                "VALUES ('relations', jsonb_build_object('source_id', %s::text))",
                (source_id,),
            )
            stats["classify_extract"] += 1
            continue
        if state == "failed":
            # Its retries are spent: say so instead of looping for ever. An
            # admin retry (re-read) starts it again.
            set_read_state(source_id, "failed", error or "extraction failed")
            stats["marked_failed"] += 1
            continue
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) "
            "VALUES ('classify_extract', jsonb_build_object('source_id', %s::text))",
            (source_id,),
        )
        stats["classify_extract"] += 1
    conn.commit()


def _overdue(conn: Any, kind: str, before: str) -> bool:
    """True when finished work of ``before`` has waited a day for ``kind``.

    The contradictions scan waits ``SCAN_EVERY_HOURS``: linking was busy at every
    hourly check of a day, so only this rule starts a scan (#3207).
    """
    hours = OVERDUE_HOURS
    return bool(
        conn.execute(
            "SELECT min(b.finished_at) < now() - make_interval(hours => %s) FROM cmap.job b "
            f"WHERE b.kind = %s AND b.state = 'done' AND {_GRAPH_CHANGE} "
            "AND b.finished_at > COALESCE(("
            "  SELECT max(started_at) FROM cmap.job "
            f"  WHERE kind = %s AND state = 'done' AND {_WHOLE}), '-infinity'::timestamptz)",
            (hours, before, kind),
        ).fetchone()[0]
    )


def steps_without_success(conn: Any) -> list[dict[str, Any]]:
    """Whole-company steps with no success in the last day, for the health page."""
    kinds = ["resolve", *(kind for kind, _ in GRAPH_STEPS), "recommend"]
    if get_settings().brain_legacy_graphrag_frozen:
        kinds = [kind for kind in kinds if kind not in FROZEN_GRAPHRAG_JOB_KINDS]
    if not kinds:
        return []
    rows = conn.execute(
        "SELECT k.kind, max(j.finished_at) FROM unnest(%s::text[]) WITH ORDINALITY k(kind, n) "
        f"LEFT JOIN cmap.job j ON j.kind = k.kind AND j.state = 'done' AND {_WHOLE} "
        f"AND {_LINKING} AND NOT COALESCE(j.payload ? 'repair', false) GROUP BY k.kind, k.n "
        "HAVING COALESCE(max(j.finished_at), '-infinity') < now() - make_interval(hours => "
        "CASE WHEN k.kind IN ('communities', 'recommend') THEN %s ELSE %s END) "
        "ORDER BY k.n",
        (kinds, DAILY_LATE_HOURS, OVERDUE_HOURS),
    ).fetchall()
    return [
        {"stage": str(kind), "last_success_at": at.isoformat() if at else None}
        for kind, at in rows
    ]


def _heal_graph(conn: Any, stats: dict[str, int]) -> None:
    """Recover optional legacy linking and function assignment jobs."""
    steps = GRAPH_STEPS
    for kind, before in steps:
        if (
            _overdue(conn, kind, before)
            and not _active(conn, kind, whole=True)
            and not _recently_failed(conn, kind)
        ):
            _queue(conn, kind)
            stats[kind] += 1
    conn.commit()
    if (
        names_are_due(conn)
        and not _active(conn, "resolve")
        and not _recently_failed(conn, "resolve")
    ):
        _queue(conn, "resolve")
        stats["resolve"] += 1
        conn.commit()
        return
    for kind, before in steps:
        behind = conn.execute(
            "SELECT (SELECT max(finished_at) FROM cmap.job WHERE kind = %s AND state = 'done' "
            f"AND {_GRAPH_CHANGE}) "
            "> COALESCE((SELECT max(started_at) FROM cmap.job "
            "            WHERE kind = %s AND state = 'done'), '-infinity'::timestamptz)",
            (before, kind),
        ).fetchone()[0]
        if not behind:
            continue
        if _active(conn, kind) or _active(conn, before) or _recently_failed(conn, kind):
            continue
        _queue(conn, kind)
        stats[kind] += 1
        conn.commit()
        return
    prompt_hash = function_assign_prompt_hash()
    # Bounded: on a saturated database this probe ran for minutes and held a
    # pooled slot (#768). A timed-out probe just waits for the next tick.
    conn.execute("SAVEPOINT rag_fa_probe")
    conn.execute(f"SET LOCAL statement_timeout = '{RAG_FA_PROBE_TIMEOUT}'")
    try:
        needs_rag_fa = _rag_fa_probe(conn, prompt_hash)
    except psycopg.errors.QueryCanceled:
        conn.execute("ROLLBACK TO SAVEPOINT rag_fa_probe")
        logger.warning("rag_only function_assign probe timed out; retrying next tick")
        needs_rag_fa = None
    conn.execute("SET LOCAL statement_timeout = DEFAULT")
    conn.execute("RELEASE SAVEPOINT rag_fa_probe")
    if (
        needs_rag_fa
        and not _active(conn, "function_assign")
        and not _recently_failed(conn, "function_assign")
    ):
        _queue(conn, "function_assign")
        stats["function_assign"] += 1
        conn.commit()


def _heal_decisions(conn: Any, stats: dict[str, int]) -> None:
    """Queue decision extraction for recent sources whose hook was lost (#768 4.1)."""
    from brain.extract.decisions import pending_sources, queue_for_source  # noqa: PLC0415

    for source_id in pending_sources(conn):
        queue_for_source(conn, source_id)
        stats["decisions"] += 1
    conn.commit()


def run_ensure_chain() -> dict[str, int]:
    """Queue whatever step of the chain was left behind; return the counts."""
    stats = {
        "read_source": 0,
        "classify_extract": 0,
        "marked_failed": 0,
        "resolve": 0,
        "function_assign": 0,
        "decisions": 0,
    }
    with get_pool().connection() as conn:
        _heal_sources(conn, stats)
        if not get_settings().brain_legacy_graphrag_frozen:
            _heal_graph(conn, stats)
            _heal_decisions(conn, stats)
        conn.commit()
    return stats


def handle_ensure_chain(job: dict[str, Any]) -> None:
    """Job ``ensure_chain``: heal a stalled pipeline, and queue the weekly counts."""
    del job
    stats = run_ensure_chain()
    if any(stats.values()):
        logger.warning("ensure_chain healed stalled work: %s", stats)
    if get_settings().brain_legacy_graphrag_frozen:
        return
    with get_pool().connection() as conn:
        queue_weekly_count(conn)
        queue_weekly_recount(conn)
