"""Background job loop over ``cmap.job``."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from typing import Any
from uuid import UUID

from psycopg.types.json import Json
from psycopg_pool import PoolTimeout

from brain import heartbeat
from brain.chain import handle_ensure_chain, maybe_queue_ensure_chain
from brain.config import FROZEN_GRAPHRAG_JOB_KINDS, get_settings
from brain.consultant import handle_consultant_refresh, maybe_queue_consultant_refresh
from brain.contradictions import handle_contradictions
from brain.correction_triage import handle_triage_correction_note
from brain.daily_spending import check_daily_spending
from brain.db import (
    INTAKE_LANE,
    MAIN_LANE,
    current_lane,
    get_pool,
    insert_job,
    job_run,
    page_connections,
    stopping,
)
from brain.directory_sync import handle_directory_sync, maybe_queue_directory_sync
from brain.eval.a1_graph_capture import handle_a1_graph_capture
from brain.eval.audit_questions import handle_audit_question_candidates
from brain.eval.draft import handle_eval_draft, maybe_queue_eval_draft
from brain.eval.run import handle_evaluate
from brain.eval.source_coverage import handle_audit_source_coverage
from brain.extract.decisions import handle_decisions
from brain.extract.designflow_journey import (
    handle_designflow_journey_sync,
    maybe_queue_designflow_journey_sync,
)
from brain.extract.designflow_licensing import (
    handle_designflow_licensing_sync,
    maybe_queue_designflow_licensing_sync,
)
from brain.extract.flat import FlatProgress, handle_classify_extract
from brain.extract.order_history import (
    handle_order_history_sync,
    maybe_queue_order_history_sync,
)
from brain.extract.relations import _is_billing_error, handle_relations
from brain.extract.structured import (
    handle_structured_backfill,
    maybe_queue_structured_backfill,
)
from brain.function_assign import handle_function_assign
from brain.glossary import handle_glossary_drift, maybe_queue_glossary_drift
from brain.graph.communities import handle_communities
from brain.graph.project import handle_project
from brain.intake.business_rules import (
    handle_business_rules_sync,
    maybe_queue_business_rules_sync,
)
from brain.intake.collect import handle_intake_collect, maybe_queue_intake_collect
from brain.intake.finish_closing import handle_finish_closing
from brain.intake.ingest import (
    handle_cut_private_messages,
    handle_intake_ingest,
    maybe_queue_intake,
)
from brain.intake.private_reports import handle_check_held_reports
from brain.intake.private_talk import handle_check_private_messages
from brain.intake.retract import handle_entity_orphans
from brain.interview import conversation as conversation_mod
from brain.interview.converse import handle_interview_reply
from brain.interview.intake import close_stale_threads
from brain.interview.tick import handle_interview_tick, maybe_queue_interview_tick
from brain.learnings import handle_curate_learnings, maybe_queue_curate_learnings
from brain.llm import (
    background_pricing,
    is_non_retryable_exception,
    kinds_waiting_for_money,
    probe_refusing_accounts,
)
from brain.meetings.sweep import handle_meeting_sweep, maybe_queue_meeting_sweep
from brain.passage_index import keep_signatures_cached
from brain.private_descriptions import handle_count_private_descriptions
from brain.proactive import handle_proactive_tick, maybe_queue_proactive_tick
from brain.process_mining import handle_process_mining, maybe_queue_process_mining
from brain.process_pass import handle_process_pass
from brain.questions import jobs_should_wait
from brain.read.attachment_batch import POLL_SECONDS as ATTACHMENT_BATCH_POLL_SECONDS
from brain.read.attachment_batch import AttachmentReadDeferred
from brain.read.dates import handle_backfill_dates
from brain.read.fill_messages import handle_fill_messages
from brain.read.pipeline import handle_read_source
from brain.read.state import SKIPPED_SUPERSEDED, lock_source_generation
from brain.recommend.recommend import handle_recommend
from brain.reembed import handle_reembed
from brain.relation_quality import handle_relation_quality
from brain.resolve.parties import handle_party_sync, maybe_queue_party_sync
from brain.resolve.repair_write import forget_old_repairs
from brain.resolve.resolve import handle_resolve

logger = logging.getLogger(__name__)

POLL_SECONDS = 2.0
SCHEDULE_CHECK_SECONDS = 60.0

Handler = Callable[[dict[str, Any]], None]

HANDLERS: dict[str, Handler] = {
    "read_source": handle_read_source,
    "backfill_dates": handle_backfill_dates,
    "fill_messages": handle_fill_messages,
    "classify_extract": handle_classify_extract,
    "relations": handle_relations,
    "decisions": handle_decisions,
    "proactive_tick": handle_proactive_tick,
    "curate_learnings": handle_curate_learnings,
    "resolve": handle_resolve,
    # Queued before the passage fill got its own thread (#1920); nothing to do.
    "passage_index": lambda job: None,
    "function_assign": handle_function_assign,
    "process_pass": handle_process_pass,
    "contradictions": handle_contradictions,
    "project": handle_project,
    "communities": handle_communities,
    "recommend": handle_recommend,
    "evaluate": handle_evaluate,
    "a1_graph_capture": handle_a1_graph_capture,
    "audit_source_coverage": handle_audit_source_coverage,
    "audit_question_candidates": handle_audit_question_candidates,
    "interview_tick": handle_interview_tick,
    "reembed": handle_reembed,
    "directory_sync": handle_directory_sync,
    "party_sync": handle_party_sync,
    "order_history_sync": handle_order_history_sync,
    "designflow_journey_sync": handle_designflow_journey_sync,
    "business_rules_sync": handle_business_rules_sync,
    "designflow_licensing_sync": handle_designflow_licensing_sync,
    "process_mining": handle_process_mining,
    "relation_quality": handle_relation_quality,
    "structured_backfill": handle_structured_backfill,
    "ensure_chain": handle_ensure_chain,
    "interview_reply": handle_interview_reply,
    "intake_ingest": handle_intake_ingest,
    "intake_collect": handle_intake_collect,
    "entity_orphans": handle_entity_orphans,
    "meeting_sweep": handle_meeting_sweep,
    "triage_correction_note": handle_triage_correction_note,
    "glossary_drift": handle_glossary_drift,
    "consultant_refresh": handle_consultant_refresh,
    "eval_draft": handle_eval_draft,
    "count_private_descriptions": handle_count_private_descriptions,
    "check_private_messages": handle_check_private_messages,
    "cut_private_messages": handle_cut_private_messages,
    "check_held_reports": handle_check_held_reports,
    "finish_closing": handle_finish_closing,
}

# Kinds whose permanent failure must still get the employee a reply (#604).
CHAIN_KINDS = frozenset({"read_source", "classify_extract", "relations"})


def is_draining() -> bool:
    """Return True when the durable worker drain switch is enabled."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT draining FROM cmap.worker_setting WHERE id"
        ).fetchone()
    return bool(row[0]) if row else False


def get_drain_state() -> dict[str, Any]:
    """Return the durable drain switch state and active ``cmap.job`` counts."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT draining, reason, updated_by, updated_at, owner "
            "FROM cmap.worker_setting WHERE id"
        ).fetchone()
        counts = conn.execute(
            "SELECT lane, state, count(*) FROM cmap.job "
            "WHERE state IN ('queued', 'running') GROUP BY lane, state"
        ).fetchall()
    draining, reason, updated_by, updated_at, owner = (
        row if row is not None else (False, None, None, None, None)
    )
    lanes: dict[str, dict[str, int]] = {}
    total_queued = 0
    total_running = 0
    for lane, state, count in counts:
        lane_key = str(lane)
        entry = lanes.setdefault(lane_key, {"queued": 0, "running": 0})
        n = int(count)
        if state == "queued":
            entry["queued"] += n
            total_queued += n
        elif state == "running":
            entry["running"] += n
            total_running += n
    return {
        "draining": bool(draining),
        "reason": reason,
        "updated_by": updated_by,
        "owner": owner,
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
        "queued": total_queued,
        "running": total_running,
        "active_total": total_queued + total_running,
        "lanes": lanes,
    }


class DrainOwnerConflict(Exception):
    """A drain held by one release owner was changed by another."""

    def __init__(self, owner: str) -> None:
        super().__init__(f"drain is held by {owner!r}")
        self.owner = owner


def set_draining(
    draining: bool,
    *,
    reason: str | None = None,
    updated_by: str | None = None,
    owner: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Enable or disable the durable worker drain switch and return its state.

    An active drain with an owner may only be changed by that same owner
    unless ``force`` is set (#768: two releases fought over one drain).
    """
    clean_reason = reason.strip() if isinstance(reason, str) else None
    if clean_reason == "":
        clean_reason = None
    clean_owner = owner.strip() if isinstance(owner, str) else None
    if clean_owner == "":
        clean_owner = None
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT draining, owner FROM cmap.worker_setting WHERE id FOR UPDATE"
        ).fetchone()
        if (
            row is not None
            and row[0]
            and row[1] is not None
            and row[1] != clean_owner
            and not force
        ):
            conn.rollback()
            raise DrainOwnerConflict(row[1])
        conn.execute(
            "INSERT INTO cmap.worker_setting "
            "(id, draining, reason, updated_by, owner, updated_at) "
            "VALUES (true, %s, %s, %s, %s, now()) "
            "ON CONFLICT (id) DO UPDATE SET "
            "draining = EXCLUDED.draining, "
            "reason = EXCLUDED.reason, "
            "updated_by = EXCLUDED.updated_by, "
            "owner = EXCLUDED.owner, "
            "updated_at = now()",
            (draining, clean_reason, updated_by, clean_owner if draining else None),
        )
        conn.commit()
    return get_drain_state()


# Job kinds the worker claims before any other queued job in the same lane
# (#768): a single scheduled run must not wait behind a bulk backlog of
# per-source jobs. Within each group the order stays oldest first.
PRIORITY_KINDS: tuple[str, ...] = (
    "order_history_sync",
    "designflow_journey_sync",
    "business_rules_sync",
    "designflow_licensing_sync",
    "process_mining",
    # One entity-linking pass must not wait days behind a per-source backlog.
    "resolve",
    # The whole-map function rollup after linking also waits behind per-source
    # decisions unless it gets a turn in the existing priority group (#768).
    "function_assign",
    # New mail and chats become sources (bounded runs) ahead of a read backlog
    # that drains at about 36 an hour (#768, 2026-12-08).
    "intake_ingest",
    # The graph rebuild (about 3 minutes) waited 16 hours behind the read
    # backlog, so answers missed a day of linking (#768, 2026-12-08).
    "project",
    # The staff directory sync (about 7 s) lifts people onto roles; it waited
    # over 24 hours behind the read backlog (#768, 2026-12-08).
    "directory_sync",
    "party_sync",
    # The hourly healer queues reads for stranded sources; behind the
    # decisions backlog it last ran 12-07 and 3,457 email/Teams sources sat
    # unread with no job (#768, 2026-12-09).
    "ensure_chain",
    # The report build that follows each graph rebuild sat queued two days
    # behind about 10,000 reads while function reports went stale (#1165).
    "communities",
    # Recommendations follow each report build; behind the decisions backlog
    # they starved while duplicate refreshes piled up (#1297).
    "recommend",
    # Both follow linking. Behind about 20,000 older decisions a new process pass
    # or contradiction scan would wait one to four days (#520).
    "process_pass",
    "contradictions",
    "relation_quality",
    # The hourly Teams transcript collection (about 6 minutes) sat queued from
    # 2026-12-22 behind about 29,000 mail reads and decisions (#593).
    "meeting_sweep",
    # The daily consultant pass, about 10 minutes a run, would wait behind the
    # same backlog (#520).
    "consultant_refresh",
    # A count in 10-minute runs; each would wait behind the same backlog (#520).
    "count_private_descriptions",
    "check_private_messages",
    "cut_private_messages",
    # Text of closed documents stays readable until it has run (#2263).
    "finish_closing",
    # Reports wait off view for it. It shares the cut's worker, so it runs after
    # a cut run has finished and asks each report once about all of its lines.
    "check_held_reports",
)


def claim_next_job(
    lane: str = MAIN_LANE,
    *,
    respect_drain: bool = False,
    prefer_priority: bool = True,
    kinds: tuple[str, ...] | None = None,
    exclude_kinds: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """Take the next queued job of ``lane``, or None when empty.

    Priority kinds go first when requested. All ties use creation time then id.

    Pass ``respect_drain=True`` (used by ``run_worker``) to return ``None``
    atomically while ``cmap.worker_setting.draining`` is enabled. Leaving the
    default ``False`` keeps direct/in-process callers and non-drain tests
    isolated from global drain state.

    Pass ``kinds`` to claim only those job kinds (used by the extra reader
    workers, which take per-source work only).
    """
    if get_settings().brain_legacy_graphrag_frozen:
        if kinds and all(kind in FROZEN_GRAPHRAG_JOB_KINDS for kind in kinds):
            return None
        exclude_kinds += FROZEN_GRAPHRAG_JOB_KINDS
    if kinds == READER_KINDS:
        priority_kinds: tuple[str, ...] = ("read_source",)
    elif kinds == CLASSIFY_READER_KINDS:
        priority_kinds = ("classify_extract",)
    elif kinds == DECISIONS_HELPER_KINDS:
        priority_kinds = RELATIONS_KINDS
    else:
        priority_kinds = PRIORITY_KINDS
    priority_order = "(kind = ANY(%s)) DESC, " if prefer_priority else ""
    turn_clause = ""
    if kinds == FRESH_READER_KINDS:
        # #2030: a general intake run re-walks every conversation, and older
        # ones kept 968 single-conversation jobs waiting. Single jobs go first,
        # but a general run is due once none has run for GENERAL_INTAKE_GAP.
        turn_clause = (
            f"AND NOT ({GENERAL_INTAKE_SQL} "
            "AND EXISTS (SELECT 1 FROM cmap.job "
            f"WHERE {GENERAL_INTAKE_SQL} AND (state = 'running' OR (state IN ('done', 'failed') "
            f"AND finished_at > now() - interval '{GENERAL_INTAKE_GAP}'))) "
            "AND EXISTS (SELECT 1 FROM cmap.job WHERE state = 'queued' AND run_after <= now() "
            "AND kind = 'intake_ingest' AND payload ? 'thread_prefix')) "
        )
        # On every turn: after a single job, older ones must not go first.
        priority_order += f"({GENERAL_INTAKE_SQL}) DESC, "
    kind_clause = "AND kind = ANY(%s) " if kinds else ""
    exclude_clause = "AND NOT (kind = ANY(%s)) " if exclude_kinds else ""
    drain_clause = (
        "AND NOT COALESCE((SELECT draining FROM cmap.worker_setting WHERE id), false) "
        if respect_drain
        else ""
    )
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, kind, payload, attempts FROM cmap.job "
                "WHERE state = 'queued' AND run_after <= now() AND lane = %s "
                f"{kind_clause}{exclude_clause}{drain_clause}{turn_clause}"
                f"ORDER BY {priority_order}created_at, id "
                "FOR UPDATE SKIP LOCKED "
                "LIMIT 1",
                (
                    lane,
                    *([list(kinds)] if kinds else []),
                    *([list(exclude_kinds)] if exclude_kinds else []),
                    *([list(priority_kinds)] if prefer_priority else []),
                ),
            )
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                return None
            job_id, kind, payload, attempts = row
            updated_payload = None
            if (
                kind == "relations"
                and isinstance(payload, dict)
                and "generation" not in payload
            ):
                # Pending rows from earlier images have no generation yet.
                # Bind it once so retries and continuations cannot adopt a reread.
                try:
                    source_id = UUID(str(payload.get("source_id") or ""))
                except ValueError:
                    source_id = None
                cur.execute(
                    "SELECT id::text FROM cmap.chunk WHERE source_id = %s "
                    "ORDER BY ordinal LIMIT 1",
                    (source_id,),
                )
                first = cur.fetchone()
                payload["generation"] = first[0] if first else None
                updated_payload = Json(payload)
            cur.execute(
                "UPDATE cmap.job "
                "SET state = 'running', attempts = attempts + 1, started_at = now(), "
                "worker_id = %s, payload = COALESCE(%s::jsonb, payload) "
                "WHERE id = %s RETURNING started_at",
                (heartbeat.PROCESS_ID, updated_payload, job_id),
            )
            started_at = cur.fetchone()[0]
        conn.commit()
    job = {
        "id": job_id,
        "kind": kind,
        "payload": payload,
        "attempts": int(attempts) + 1,
        "started_at": started_at,
    }
    return job


# Jobs that answer a person who is waiting right now keep standard pricing.
LIVE_KINDS = frozenset({"interview_reply"})


def run_handler(job: dict[str, Any]) -> FlatProgress | AttachmentReadDeferred | None:
    """Run the handler registered for this job kind."""
    if (
        job["kind"] in FROZEN_GRAPHRAG_JOB_KINDS
        and get_settings().brain_legacy_graphrag_frozen
    ):
        return None
    handler = HANDLERS.get(job["kind"])
    if handler is None:
        raise ValueError(f"no handler for job kind {job['kind']!r}")
    if job["kind"] in LIVE_KINDS:
        handler(job)
        return
    with background_pricing():
        if handler is handle_classify_extract:
            progress = handle_classify_extract(job, should_pause=is_draining)
            if progress is not None:
                return replace(progress, claimed_at=job["started_at"])
        if handler is handle_read_source:
            return handle_read_source(job)
        handler(job)
    return None


MAX_ATTEMPTS = 3
RETRY_BASE_SECONDS = 300.0
# Hard ceiling on any retry hold (#768 Step 1.2): no later change to
# MAX_ATTEMPTS or the base can create a wait over 30 minutes.
RETRY_MAX_SECONDS = 1800.0


# A job that found no free database connection did nothing wrong (#1922): it
# goes back without using up a try, for this long, then counts as any failure.
POOL_WAIT_RETRY_SECONDS = 60
POOL_WAIT_MAX_SECONDS = 1800


def _requeue_pool_wait(job_id: Any, error: str) -> bool:
    """Requeue a job no connection was free for; False once its time is up."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "UPDATE cmap.job SET state = 'queued', started_at = NULL, error = %s, "
            "attempts = GREATEST(attempts - 1, 0), "
            "run_after = now() + make_interval(secs => %s), "
            "payload = jsonb_set(payload, '{pool_wait_since}', "
            "COALESCE(payload->'pool_wait_since', to_jsonb(extract(epoch FROM now())))) "
            "WHERE id = %s AND COALESCE((payload->>'pool_wait_since')::float8, "
            "extract(epoch FROM now())) > extract(epoch FROM now()) - %s RETURNING id",
            (error, POOL_WAIT_RETRY_SECONDS, job_id, POOL_WAIT_MAX_SECONDS),
        ).fetchone()
        if row is None:
            conn.execute(
                "UPDATE cmap.job SET payload = payload - 'pool_wait_since' WHERE id = %s",
                (job_id,),
            )
        conn.commit()
    return row is not None


# A job a provider refused over billing did nothing wrong either: it goes back
# with its tries intact. ``billing_recovered`` ends the wait early.
BILLING_WAIT_SECONDS = 1500


def _requeue_billing_wait(job_id: Any, error: str) -> None:
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET state = 'queued', started_at = NULL, error = %s, "
            "attempts = GREATEST(attempts - 1, 0), "
            "run_after = now() + make_interval(secs => %s), "
            "payload = payload || jsonb_build_object('billing_wait', true) WHERE id = %s",
            (error, BILLING_WAIT_SECONDS, job_id),
        )
        conn.commit()


def finish_job(job_id: Any, error: str | None, *, non_retryable: bool = False) -> str:
    """Mark a job done; on error retry it with backoff, then mark it failed.

    A failed job goes back to the queue until it has been tried
    ``MAX_ATTEMPTS`` times, waiting 5 minutes x 4^(tries so far - 1) first
    (5 min, then 20 min). Its error text is kept either way. Returns the
    state written.
    """
    pool = get_pool()
    with pool.connection() as conn:
        if error is None:
            conn.execute(
                "UPDATE cmap.job SET state = 'done', error = NULL, finished_at = now(), "
                "payload = payload - 'attachment_vision_batch' WHERE id = %s",
                (job_id,),
            )
            conn.commit()
            return "done"
        if non_retryable:
            conn.execute(
                "UPDATE cmap.job SET state = 'failed', finished_at = now(), error = %s WHERE id = %s",
                (error, job_id),
            )
            conn.commit()
            return "failed"
        row = conn.execute(
            "UPDATE cmap.job SET "
            "state = CASE WHEN attempts < %s THEN 'queued' ELSE 'failed' END, "
            "run_after = CASE WHEN attempts < %s "
            "  THEN now() + make_interval(secs => LEAST(%s * power(4, GREATEST(attempts, 1) - 1), %s)) "
            "  ELSE run_after END, "
            "started_at = CASE WHEN attempts < %s THEN NULL ELSE started_at END, "
            "finished_at = CASE WHEN attempts < %s THEN NULL ELSE now() END, "
            "payload = CASE WHEN kind = 'classify_extract' AND payload ? 'flat_checkpoint' "
            "THEN jsonb_set(payload, '{flat_checkpoint}', "
            "(payload->'flat_checkpoint') - 'ordinal' - 'frontier_calls') "
            "ELSE payload END, "
            "error = %s WHERE id = %s RETURNING state",
            (
                MAX_ATTEMPTS,
                MAX_ATTEMPTS,
                RETRY_BASE_SECONDS,
                RETRY_MAX_SECONDS,
                MAX_ATTEMPTS,
                MAX_ATTEMPTS,
                error,
                job_id,
            ),
        ).fetchone()
        conn.commit()
    return str(row[0]) if row else "failed"


FINISH_ATTEMPTS = 3


def _finish_flat_claim(job_id: Any, progress: FlatProgress) -> str | None:
    """Publish a checkpoint or a terminal relations job in one transaction."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT payload, lane FROM cmap.job WHERE id = %s AND state = 'running' "
            "AND started_at = %s FOR UPDATE",
            (job_id, progress.claimed_at),
        ).fetchone()
        if row is None:
            return None
        payload, lane = row
        payload.pop("pool_wait_since", None)
        usage = payload.setdefault("usage", {})
        for key, count in progress.usage.items():
            usage[key] = usage.get(key, 0) + count
        if progress.checkpoint is not None:
            payload["flat_checkpoint"] = progress.checkpoint
            conn.execute(
                "UPDATE cmap.job j SET payload = %s, state = 'queued', "
                "attempts = GREATEST(attempts - 1, 0), started_at = NULL, "
                "run_after = CASE WHEN %s AND j.lane = %s AND EXISTS ("
                " SELECT 1 FROM cmap.job next WHERE next.id <> j.id AND next.lane = j.lane "
                " AND next.kind IN ('classify_extract', 'read_source') "
                " AND next.state = 'queued' AND next.run_after <= now()"
                ") THEN now() + interval '3 seconds' ELSE now() END, "
                "error = NULL WHERE id = %s",
                (Json(payload), progress.did_work, MAIN_LANE, job_id),
            )
            conn.commit()
            return "queued"
        payload.pop("flat_checkpoint", None)
        payload.pop("skipped", None)
        if progress.skipped:
            payload["skipped"] = SKIPPED_SUPERSEDED
        if progress.relations_source_id is not None:
            source_id = progress.relations_source_id
            live = lock_source_generation(conn, source_id, progress.generation)
            if not live:
                payload["skipped"] = SKIPPED_SUPERSEDED
            if (
                live
                and conn.execute(
                    "SELECT 1 FROM cmap.job WHERE kind = 'relations' "
                    "AND payload->>'source_id' = %s AND state IN ('queued', 'running') "
                    "AND (CASE WHEN payload ? 'generation' "
                    "THEN payload->>'generation' IS NOT DISTINCT FROM %s "
                    "ELSE state = 'queued' END) LIMIT 1",
                    (source_id, progress.generation),
                ).fetchone()
                is None
            ):
                insert_job(
                    conn,
                    "relations",
                    {"source_id": source_id, "generation": progress.generation},
                    lane=lane,
                )
        conn.execute(
            "UPDATE cmap.job SET payload = %s, state = 'done', "
            "finished_at = now(), error = NULL WHERE id = %s",
            (Json(payload), job_id),
        )
        conn.commit()
        return "done"


def record_result(
    job_id: Any, error: str | None, progress: FlatProgress | AttachmentReadDeferred | None = None,
    *, non_retryable: bool = False, pool_wait: bool = False, billing_wait: bool = False,
) -> str | None:
    """Write the job's result, retrying a failed write (repair plan A7).

    If every try fails the job stays ``running`` and the orphan sweep puts it
    back on the queue at the next start.
    """
    for attempt in range(1, FINISH_ATTEMPTS + 1):
        try:
            # Shutdown can begin during an earlier attempt to save the result.
            with page_connections() if stopping() else nullcontext():
                if isinstance(progress, AttachmentReadDeferred):
                    with get_pool().connection() as conn:
                        conn.execute(
                            "UPDATE cmap.job SET state = 'queued', started_at = NULL, "
                            "attempts = GREATEST(attempts - 1, 0), "
                            "run_after = now() + make_interval(secs => %s), error = NULL "
                            "WHERE id = %s AND state = 'running'",
                            (ATTACHMENT_BATCH_POLL_SECONDS, job_id),
                        )
                        conn.commit()
                    return "queued"
                if progress is not None:
                    return _finish_flat_claim(job_id, progress)
                if billing_wait and error is not None:
                    _requeue_billing_wait(job_id, error)
                    return "queued"
                if pool_wait and error is not None:
                    if _requeue_pool_wait(job_id, error):
                        return "queued"
                    pool_wait = False
                if non_retryable:
                    return finish_job(job_id, error, non_retryable=True)
                return finish_job(job_id, error)
        except Exception as exc:
            logger.warning(
                "could not record job %s result (try %d): %s", job_id, attempt, exc
            )
            time.sleep(min(2.0 * attempt, 5.0))
    return None


def after_job_failed(job: dict[str, Any], state: str | None) -> None:
    """A chain job that failed for good still gets the employee a reply."""
    if state != "failed" or job["kind"] not in CHAIN_KINDS:
        return
    payload = job.get("payload") or {}
    source_id = str(payload.get("source_id") or "")
    if not source_id:
        return
    try:
        if job["kind"] == "relations" and "generation" in payload:
            conversation_mod.source_chain_ended(
                source_id,
                failed=True,
                generation=(payload["generation"],),
            )
        else:
            conversation_mod.source_chain_ended(source_id, failed=True)
    except Exception as exc:
        logger.warning(
            "interview reply after failed %s not queued: %s", job["kind"], exc
        )


# A restart (every deploy) kills the job in flight and leaves it 'running'
# forever. Once the previous container is certainly gone, jobs that were
# already running before this process started go back to the queue.
ORPHAN_GRACE_SECONDS = 180.0
# Later sweeps find the jobs of another copy of the brain that died (#520 H5).
ORPHAN_SWEEP_SECONDS = 60.0


def boot_time() -> Any:
    """The database clock now; jobs started before it belong to a dead process."""
    with get_pool().connection() as conn:
        return conn.execute("SELECT now()").fetchone()[0]


def wait_for_boot_time(stop: threading.Event) -> Any:
    """``boot_time``, retried until the database answers; None once stopped."""
    while not stop.is_set():
        try:
            return boot_time()
        except Exception as exc:
            logger.warning("start-up time check failed: %s", exc)
            stop.wait(POLL_SECONDS)
    return None


# A read that was in flight when the process died this many times is treated
# as the cause: on 2026-12-09 a few 7-30 MB ClickUp files crashed the brain on
# every restart, each crash took all relations work down with it, and the
# sweep requeued them forever (attempts reached 7, #768).
ORPHAN_FAIL_KINDS: tuple[str, ...] = ("read_source",)
ORPHAN_FAILED_ERROR = "stopped: the brain restarted during this read 3 times"


# Set once the start-up sweep has run. The rebuild worker waits for it, so a
# job queued later cannot run ahead of the rebuild the restart interrupted
# (#1921).
_orphans_swept = threading.Event()


def _sweep_orphans_after_grace(stop: threading.Event, booted_at: Any) -> None:
    """Requeue a dead process's jobs once the grace has passed, then every minute.

    ``booted_at`` predates every claim of this process: read later, it could
    fall after a live job's start and put that job back on the queue (#1226).

    Runs on its own thread: in the main loop the sweep waited behind whatever
    long job the main worker claimed first, so a crash's relations jobs stayed
    'running' for over 20 minutes (2026-12-10 12:25 AM EST, #768).
    """
    if stop.wait(ORPHAN_GRACE_SECONDS):
        return
    while not stop.is_set():
        try:
            requeue_orphans(booted_at)
            _orphans_swept.set()
        except Exception as exc:
            logger.warning("orphaned job sweep failed: %s", exc)
            stop.wait(POLL_SECONDS)
            continue
        stop.wait(ORPHAN_SWEEP_SECONDS)


def requeue_orphans(started_before: Any) -> int:
    """Requeue jobs left 'running' by a process that no longer exists.

    That is a job whose process has given no sign of life for two minutes. A job
    with no process on record counts when it started before ``started_before``.

    A read killed by restarts ``MAX_ATTEMPTS`` times fails instead, and its
    source is marked failed, so one file cannot crash the brain forever.
    Restarts are counted in the payload: ``attempts`` also counts ordinary
    errors, so two failed downloads and one deploy failed a good file (#1215).
    """
    dead = (
        "state = 'running' AND ((worker_id IS NULL AND started_at < %s) "
        "OR (%s AND worker_id <> %s "
        # A process that just started may not have written its first sign yet.
        "AND started_at < now() - make_interval(secs => %s) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.worker_process p "
        "WHERE p.id = worker_id AND p.seen_at > now() - make_interval(secs => %s))))"
    )
    whose = (
        started_before,
        heartbeat.can_judge_others(),
        heartbeat.PROCESS_ID,
        heartbeat.SILENT_SECONDS,
        heartbeat.SILENT_SECONDS,
    )
    with get_pool().connection() as conn:
        failed = conn.execute(
            "UPDATE cmap.job SET state = 'failed', finished_at = now(), error = %s "
            f"WHERE {dead} AND kind = ANY(%s) "
            "AND COALESCE((payload->>'restarts')::int, 0) + 1 >= %s "
            "RETURNING payload->>'source_id'",
            (
                ORPHAN_FAILED_ERROR,
                *whose,
                list(ORPHAN_FAIL_KINDS),
                MAX_ATTEMPTS,
            ),
        ).fetchall()
        source_ids = [sid for (sid,) in failed if sid]
        if source_ids:
            conn.execute(
                "UPDATE cmap.source SET read_state = 'failed', read_error = %s "
                "WHERE id::text = ANY(%s) AND read_state IN ('queued', 'reading')",
                (ORPHAN_FAILED_ERROR, source_ids),
            )
        rows = conn.execute(
            "UPDATE cmap.job SET state = 'queued', started_at = NULL, "
            "payload = CASE WHEN kind = ANY(%s) THEN jsonb_set(payload, '{restarts}', "
            "to_jsonb(COALESCE((payload->>'restarts')::int, 0) + 1)) ELSE payload END, "
            # Counted above, so it does not also use up one of the ordinary tries.
            "attempts = CASE WHEN kind = ANY(%s) THEN GREATEST(attempts - 1, 0) "
            "ELSE attempts END "
            f"WHERE {dead} RETURNING id",
            (list(ORPHAN_FAIL_KINDS), list(ORPHAN_FAIL_KINDS), *whose),
        ).fetchall()
        conn.commit()
    for source_id in source_ids:
        # An employee may be waiting on this read (#1215).
        after_job_failed(
            {"kind": "read_source", "payload": {"source_id": source_id}}, "failed"
        )
    if failed:
        logger.warning("failed %d read(s) orphaned by restarts too often", len(failed))
    if rows:
        logger.warning("requeued %d job(s) orphaned by a restart", len(rows))
    return len(rows)


# Per-source job kinds that extra main-lane reader workers may run in
# parallel (#768). Whole-map jobs stay on the single main worker.
READER_KINDS: tuple[str, ...] = ("read_source", "classify_extract")
# Every other general reader drains classify_extract first: with readers that
# always took read_source first, an endless read backlog starved
# classify_extract (0 finished 12:57-4:40 PM EST 2026-12-09, #768), so no new
# source ever reached relations.
CLASSIFY_READER_KINDS: tuple[str, ...] = ("classify_extract", "read_source")
RELATIONS_KINDS: tuple[str, ...] = ("relations",)
# A relations worker with nothing of its own to do takes a decisions job: one
# worker alone needed three days for the backlog of 2026-12-25 (#520).
DECISIONS_HELPER_KINDS: tuple[str, ...] = (*RELATIONS_KINDS, "decisions")
# Linking has its own worker: on the main worker it waited behind a 45-minute
# intake run after the 2026-12-08 release (#768).
LINKER_KINDS: tuple[str, ...] = ("resolve",)
# Scheduled housekeeping and syncs get one worker of their own: on the single
# main worker they ran only between jobs, so the directory sync waited about
# 90 minutes behind a long decisions job on 2026-12-13 (#768).
# Whole-map rebuilds (minutes to an hour each) run on their own worker: on the
# main worker they took ~51 of 60 minutes after the 2026-12-13 release and
# decisions finished 4 an hour (#768).
WHOLE_MAP_KINDS: tuple[str, ...] = (
    "communities",
    "function_assign",
    "project",
    "recommend",
    "process_pass",
    "contradictions",
    "relation_quality",
)
SCHEDULED_KINDS: tuple[str, ...] = tuple(
    k for k in PRIORITY_KINDS if k not in LINKER_KINDS + WHOLE_MAP_KINDS
)
# The first reader also turns collected mail and chats into sources, so new
# messages never wait behind an hours-long whole-map job (#768, 2026-12-03).
FRESH_READER_KINDS: tuple[str, ...] = ("read_source", "intake_ingest")
# An intake run that is not for one conversation. Keep it aligned with
# 107_job_general_intake_index.sql.
GENERAL_INTAKE_SQL = "kind = 'intake_ingest' AND NOT (payload ? 'thread_prefix')"
GENERAL_INTAKE_GAP = "30 minutes"


def scheduled_worker_kinds(readers: int) -> tuple[str, ...]:
    """What the one scheduled worker claims.

    An intake_ingest run can take hours, and on 2026-12-23 one held this
    worker while every sync and chain check waited (#1921). Reader 0 claims
    it, so the scheduled worker takes it only when there are no readers.
    """
    if readers:
        return tuple(k for k in SCHEDULED_KINDS if k != "intake_ingest")
    return SCHEDULED_KINDS


def relations_worker_kinds(n: int, decisions_helpers: int) -> tuple[str, ...]:
    """What relations worker ``n`` claims; the first ``decisions_helpers`` also help."""
    return DECISIONS_HELPER_KINDS if n < decisions_helpers else RELATIONS_KINDS


def main_worker_excludes(readers: int, relations_workers: int) -> tuple[str, ...]:
    """Kinds the main worker leaves to the workers that own them.

    From three readers on, one of them classifies first (``_reader_kinds``), so
    reads never starve it. The main worker then leaves both reading kinds alone: it claims oldest first, so thousands of older classify_extract
    jobs kept decisions, which only it claims, from getting a turn (#1921).
    """
    exclude = LINKER_KINDS + SCHEDULED_KINDS + WHOLE_MAP_KINDS
    # Leave long batch waits to relations workers unless this is their fallback.
    if relations_workers > 0:
        exclude += RELATIONS_KINDS
    if readers >= 3:
        exclude += READER_KINDS
    return exclude


# The check for unmapped headers reads every ClickUp header chunk (about
# 200 MB), almost always to find nothing (#1920).
STRUCTURED_BACKFILL_CHECK_SECONDS = 900.0
_last_backfill_check: float | None = None


def _queue_structured_backfill_when_due() -> None:
    global _last_backfill_check
    now = time.monotonic()
    last = _last_backfill_check
    if last is not None and now - last < STRUCTURED_BACKFILL_CHECK_SECONDS:
        return
    _last_backfill_check = now
    if not get_settings().brain_legacy_graphrag_frozen:
        maybe_queue_structured_backfill()


def _run_main_schedules(stop: threading.Event | None = None) -> None:
    """Queue any due main-lane periodic jobs and sweep stale conversations."""
    steps = (
        ("interview tick scheduling", maybe_queue_interview_tick),
        ("directory sync scheduling", maybe_queue_directory_sync),
        ("party sync scheduling", maybe_queue_party_sync),
        ("order history sync scheduling", maybe_queue_order_history_sync),
        ("designflow journey sync scheduling", maybe_queue_designflow_journey_sync),
        ("business rules sync scheduling", maybe_queue_business_rules_sync),
        ("designflow licensing sync scheduling", maybe_queue_designflow_licensing_sync),
        ("process mining scheduling", maybe_queue_process_mining),
        ("structured backfill scheduling", _queue_structured_backfill_when_due),
        ("message intake scheduling", maybe_queue_intake),
        ("meeting sweep scheduling", maybe_queue_meeting_sweep),
        ("chain healing scheduling", maybe_queue_ensure_chain),
        ("glossary drift scheduling", maybe_queue_glossary_drift),
        ("consultant refresh scheduling", maybe_queue_consultant_refresh),
        ("eval draft scheduling", maybe_queue_eval_draft),
        ("proactive tick scheduling", maybe_queue_proactive_tick),
        ("usage learning scheduling", maybe_queue_curate_learnings),
        ("teams intake sweep", close_stale_threads),
        ("interview conversation sweep", conversation_mod.sweep_conversations),
        ("name repair undo expiry", forget_old_repairs),
        ("passage signature caching", keep_signatures_cached),
        ("daily spending limit", check_daily_spending),
    )
    for label, fn in steps:
        if stop is not None and stop.is_set():
            return
        try:
            if is_draining():
                return
        except Exception as exc:
            logger.warning("drain state check failed: %s", exc)
            return
        try:
            fn()
        except Exception as exc:
            logger.warning("%s failed: %s", label, exc)


def _schedule_main_loop(stop: threading.Event) -> None:
    """Run main-lane schedule checks on their own interval while not draining.

    Runs on its own thread so a busy main worker (long whole-map jobs or a
    priority-job stream) never starves 6-hourly syncs (#768).
    """
    while not stop.wait(SCHEDULE_CHECK_SECONDS):
        try:
            if is_draining():
                continue
        except Exception as exc:
            logger.warning("drain state check failed: %s", exc)
            continue
        try:
            probe_refusing_accounts(get_settings())
        except Exception as exc:
            logger.warning("billing probe failed: %s", exc)
        _run_main_schedules(stop)


def run_worker(
    stop: threading.Event,
    lane: str = MAIN_LANE,
    kinds: tuple[str, ...] | None = None,
    booted_at: Any = None,
) -> None:
    """Claim, run and record jobs until ``stop`` is set; sleep 2 s when idle.

    A job that raises is retried with backoff before it is marked failed.
    About once a minute the main lane also queues the hourly ``ensure_chain``
    (heals work left behind), queues the hourly ``interview_tick`` (a no-op
    while ``BRAIN_INTERVIEW_ENABLED`` is false), queues ``directory_sync`` and
    6-hourly ERP/DesignFlow syncs when configured, closes Teams intake threads
    quiet for 20 minutes and heals interview conversations (#604). Only the
    main lane schedules; the interview lane (``lane='interview'``) only claims
    its own jobs.
    """
    # Only the one unrestricted main worker schedules and sweeps; reader
    # workers (``kinds`` set) only claim their own per-source jobs.
    main = lane == MAIN_LANE and kinds is None
    # The delta-collection lane queues its own 30-minute run: on the main
    # worker it only ran between jobs, so hour-long whole-map jobs stretched
    # the cadence to ~45 minutes and failed the 24-hour check (#768).
    intake_scheduler = lane == INTAKE_LANE and kinds is None
    last_schedule_check = 0.0
    prefer_priority = True
    # The linker owns resolve. On the main worker a second resolve only waited
    # on the linker's entity-write lock, and whole-map jobs such as the
    # directory sync waited behind it (#768, 2026-12-08).
    exclude: tuple[str, ...] = ()
    if main:
        configured = get_settings()
        exclude = main_worker_excludes(
            configured.brain_main_readers, configured.brain_relations_workers
        )
    scheduler_thread: threading.Thread | None = None
    if main:
        if booted_at is None:
            booted_at = wait_for_boot_time(stop)
        threading.Thread(
            target=heartbeat.run, args=(stop,), name="brain-heartbeat", daemon=True
        ).start()
        threading.Thread(
            target=_sweep_orphans_after_grace,
            args=(stop, booted_at),
            name="brain-orphan-sweep",
            daemon=True,
        ).start()
        scheduler_thread = threading.Thread(
            target=_schedule_main_loop,
            args=(stop,),
            name="brain-main-scheduler",
            daemon=True,
        )
        scheduler_thread.start()
    try:
        while not stop.is_set():
            now = time.monotonic()
            try:
                draining = is_draining()
            except Exception as exc:
                logger.warning("drain state check failed: %s", exc)
                stop.wait(POLL_SECONDS)
                continue
            # #1920: the interview lane talks to a person, so it never waits.
            if draining or (lane != "interview" and jobs_should_wait()):
                stop.wait(POLL_SECONDS)
                continue
            if kinds == WHOLE_MAP_KINDS and not _orphans_swept.is_set():
                stop.wait(POLL_SECONDS)
                continue
            # The day's last dollars are for answers, then new messages (#520, #1922):
            # the jobs stay queued, untouched, instead of being refused in turn.
            skip = (*exclude, *kinds_waiting_for_money(get_settings())[0])
            # A queued priority job (one linking pass, a scheduled sync) goes
            # before any non-priority work (#768, 2026-12-08).
            job: dict[str, Any] | None = None
            if main and prefer_priority:
                try:
                    job = claim_next_job(
                        lane,
                        respect_drain=True,
                        kinds=PRIORITY_KINDS,
                        prefer_priority=False,
                        exclude_kinds=skip,
                    )
                except Exception as exc:
                    logger.warning("priority job claim failed: %s", exc)
            if intake_scheduler and now - last_schedule_check >= SCHEDULE_CHECK_SECONDS:
                last_schedule_check = now
                try:
                    maybe_queue_intake_collect()
                except Exception as exc:
                    logger.warning("intake collection scheduling failed: %s", exc)
            if job is None:
                try:
                    job = claim_next_job(
                        lane,
                        respect_drain=True,
                        kinds=kinds,
                        prefer_priority=prefer_priority,
                        exclude_kinds=skip,
                    )
                except Exception as exc:
                    logger.warning("job claim failed: %s", exc)
                    stop.wait(POLL_SECONDS)
                    continue
            if job is None:
                stop.wait(POLL_SECONDS)
                continue
            # After a scheduled job, give the oldest eligible job the next turn.
            prefer_priority = job["kind"] not in PRIORITY_KINDS
            error: str | None = None
            non_retryable = False
            pool_wait = False
            billing_wait = False
            progress = None
            token = current_lane.set(lane)
            try:
                with job_run() as cut:
                    progress = run_handler(job)
            except Exception as exc:
                logger.exception("job %s failed", job["id"])
                error = str(exc)
                non_retryable = is_non_retryable_exception(exc)
                pool_wait = isinstance(exc, PoolTimeout)
                billing_wait = _is_billing_error(exc)
            finally:
                current_lane.reset(token)
            if stopping() and (error is not None or cut()):
                # Left 'running', as a killed job is: the next start's sweep
                # puts it back, and no failure is counted (#1920).
                logger.info("job %s left for the next start", job["id"])
                continue
            # A job that finished is recorded, also while stopping (#1920).
            state = record_result(
                job["id"], error, progress, non_retryable=non_retryable,
                pool_wait=pool_wait, billing_wait=billing_wait,
            )
            if error is not None:
                after_job_failed(job, state)
    finally:
        if scheduler_thread is not None:
            scheduler_thread.join(timeout=5.0)
