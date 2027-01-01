"""Commit-time forgetting (#768 Step 1.2).

``retract_or_delete_source_data`` is the one shared, atomic helper every
retraction path uses: message-level retraction from the collectors and the
admin whole-source delete. It runs inside the caller's transaction, so the
derived artifacts are suppressed at the same commit that retracts the source,
and the graph rebuild is queued in that same transaction (``project`` already
queues ``communities``; never enqueue both).

``retract_intake_item`` retracts one message/task: it marks only that
``cmap.intake_item`` (``suppress_recollect`` keeps retries and re-collection
from restoring it), preserves sibling items, retracts every stored version of
the thread's source and queues a clean re-assembly of the surviving siblings.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

import psycopg
from psycopg.types.json import Json
from psycopg_pool import PoolTimeout

from brain.extract.events import PRUNE_COVERAGE_SQL
from brain.extract.normalize import normalize_name

logger = logging.getLogger(__name__)

# A source mentioning more described entities than this has them cleared ahead
# of its withdrawal. At the slowest measured 0.75 s a row, this many fit.
PRECLEAR_OVER = 100
# What a closing corrects itself, and for how long; a later job does the rest.
AT_ONCE_MS = 4000
RESPELL_PASSAGES = 50
RESPELL_SLICE = 20
PRECLEAR_SLICE = 100
CHUNK_SLICE = 500
ORPHAN_JOB_SLICE = 500

# True once this transaction holds the intake lock or has cleared descriptions.
_WITHDRAWING_SQL = (
    "SELECT NULLIF(current_setting('cmap.orphan_ms', true), '') IS NOT NULL OR EXISTS ("
    "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
    "AND objsubid = 1 AND ((classid::bigint << 32) | objid::bigint) "
    "= hashtext('cmap.intake_source_changes')::bigint)"
)

# What a record of an answer keeps once a document it names is gone (#2428): who
# asked, when, and which ids were used. Any other key, a title above all, may
# hold the document's words.
_TRACE_ITEM_KEYS = "{id,kind,source_id,source_ids,also_in,arms,rag_only,neighbor_of}"


def _trace_ids_only(column: str) -> str:
    return (
        f"{column} = (SELECT COALESCE(jsonb_agg((SELECT jsonb_object_agg(k, v) "
        f"FROM jsonb_each(item) AS pair(k, v) WHERE k = ANY('{_TRACE_ITEM_KEYS}'::text[])) "
        f"ORDER BY n), '[]'::jsonb) "
        f"FROM jsonb_array_elements({column}) WITH ORDINALITY AS items(item, n))"
    )


CLEAR_TRACE_SQL = (
    "UPDATE cmap.answer_trace SET text_cleared_at = now(), "
    + ", ".join(
        _trace_ids_only(column)
        for column in ("candidates_retrieved", "items_kept_in_budget", "items_dropped_by_budget")
    )
    + " WHERE text_cleared_at IS NULL AND source_ids && %(ids)s::uuid[]"
)

# A permanent erasure or an administrator's deletion leaves no record at all.
DELETE_TRACE_SQL = "DELETE FROM cmap.answer_trace WHERE source_ids && %(ids)s::uuid[]"


def permanently_gone(conn: Any, source_ids: Sequence[str]) -> bool:
    """Whether one of these sources was deleted, or held a permanently erased message."""
    ids = list(source_ids)
    return bool(
        conn.execute(
            "SELECT (SELECT count(*) FROM cmap.source WHERE id = ANY(%(ids)s::uuid[])) < %(n)s "
            "OR EXISTS (SELECT 1 FROM cmap.source s JOIN cmap.intake_item i "
            "ON i.origin = s.origin AND i.thread_key = s.external_ref "
            "WHERE s.id = ANY(%(ids)s::uuid[]) AND i.withdrawal_reason = 'mandatory_erasure') "
            "OR EXISTS (SELECT 1 FROM cmap.intake_thread t JOIN cmap.intake_item i "
            "ON i.origin = t.origin AND i.thread_key = t.thread_key "
            "WHERE t.source_id = ANY(%(ids)s::uuid[]) "
            "AND i.withdrawal_reason = 'mandatory_erasure') "
            "OR EXISTS (SELECT 1 FROM cmap.message_file f JOIN cmap.intake_item i "
            "ON i.origin = f.origin AND i.external_id = f.message_ref "
            "WHERE f.source_id = ANY(%(ids)s::uuid[]) "
            "AND i.withdrawal_reason = 'mandatory_erasure') "
            # A file replaced or taken off the message is known only by its old link.
            "OR EXISTS (SELECT 1 FROM cmap.source_parent_link l JOIN cmap.intake_item i "
            "ON i.origin = l.origin AND i.external_id = l.parent_id "
            "WHERE l.source_id = ANY(%(ids)s::uuid[]) AND l.parent_type = 'message' "
            "AND i.withdrawal_reason = 'mandatory_erasure')",
            {"ids": ids, "n": len(ids)},
        ).fetchone()[0]
    )


def erase_intake_item_revisions(conn: Any, item_id: str) -> None:
    """Clear prior mail content while retaining the revision receipts."""
    if _exists(conn, "cmap.intake_item_revision"):
        conn.execute(
            "UPDATE cmap.intake_item_revision SET body_text = NULL, raw = NULL, erased_at = now() "
            "WHERE intake_item_id = %s AND erased_at IS NULL",
            (item_id,),
        )


def _forget_erased_answers(conn: Any, origin: str, external_id: str) -> None:
    """Delete the answer records of a permanently erased message (#2428).

    An earlier withdrawal of the same message only cleared their titles. The lock
    makes an answer that is being recorded finish first, or see the erasure.
    """
    row = conn.execute(
        "SELECT thread_key, id::text FROM cmap.intake_item WHERE origin = %s AND external_id = %s "
        "AND withdrawal_reason = 'mandatory_erasure'",
        (origin, external_id),
    ).fetchone()
    if row is None:
        return
    erase_intake_item_revisions(conn, row[1])
    ids = [
        str(found[0])
        for found in conn.execute(
            "SELECT id FROM cmap.source WHERE retracted_at IS NOT NULL AND (id = ANY(%s::uuid[]) "
            "OR id IN (SELECT source_id FROM cmap.message_file "
            "WHERE origin = %s AND message_ref = %s) "
            "OR id IN (SELECT source_id FROM cmap.source_parent_link "
            "WHERE origin = %s AND parent_type = 'message' AND parent_id = %s)) "
            "ORDER BY id FOR UPDATE",
            (
                thread_source_ids(conn, origin, row[0]),
                origin, external_id, origin, external_id,
            ),
        ).fetchall()
    ]
    conn.execute(DELETE_TRACE_SQL, {"ids": ids})

# Later-phase tables (047-053, #520 J1). Guarded with to_regclass so this
# helper works before those migrations exist; each is invalidated when present.
_LATER_INVALIDATIONS: tuple[tuple[str, str], ...] = (
    (
        "cmap.process_event",
        "DELETE FROM cmap.process_event WHERE source_id = ANY(%(ids)s::uuid[])",
    ),
    (
        "cmap.process_object_link",
        "UPDATE cmap.process_object_link SET retracted_at = now() "
        "WHERE source_id = ANY(%(ids)s::uuid[]) AND retracted_at IS NULL",
    ),
    (
        "cmap.process_event_object",
        """
        DELETE FROM cmap.process_event_object product USING cmap.process_event e
        WHERE product.event_id = e.id AND product.qualifier = 'product'
          AND e.origin = 'clickup' AND e.attributes ? 'projection'
          AND EXISTS (
            SELECT 1 FROM cmap.process_event_object task
            JOIN cmap.process_object_link l
              ON (l.from_scope, l.from_type, l.from_key) = (task.scope_key, task.object_type, task.object_key)
            WHERE task.event_id = e.id AND task.qualifier = 'subject'
              AND (l.to_scope, l.to_type, l.to_key) = (product.scope_key, product.object_type, product.object_key)
              AND l.source_id = ANY(%(ids)s::uuid[])
          )
          AND NOT EXISTS (
            SELECT 1 FROM cmap.process_event_object task
            JOIN cmap.process_object_link l
              ON (l.from_scope, l.from_type, l.from_key) = (task.scope_key, task.object_type, task.object_key)
            JOIN cmap.source s ON s.id = l.source_id AND s.retracted_at IS NULL
            WHERE task.event_id = e.id AND task.qualifier = 'subject'
              AND (l.to_scope, l.to_type, l.to_key) = (product.scope_key, product.object_type, product.object_key)
              AND l.retracted_at IS NULL AND l.valid_from <= e.occurred_at
              AND (l.valid_to IS NULL OR l.valid_to > e.occurred_at)
          )
        """,
    ),
    (
        "cmap.clickup_process_capture",
        "UPDATE cmap.process_object_link l SET retracted_at = now() "
        "FROM cmap.clickup_process_capture cap WHERE cap.source_id = ANY(%(ids)s::uuid[]) "
        "AND l.from_type = 'task' AND l.from_key = cap.task_id "
        "AND l.qualifier = 'verified_pim_product_identity' AND l.retracted_at IS NULL",
    ),
    # Coverage is recomputed from the events that survive (Step 2.3); a case
    # with none left leaves the ledger.
    (
        "cmap.process_coverage",
        PRUNE_COVERAGE_SQL,
    ),
    (
        "cmap.decision_record",
        "UPDATE cmap.decision_record SET retracted_at = COALESCE(retracted_at, now()), "
        "embedding = NULL WHERE source_id = ANY(%(ids)s::uuid[])",
    ),
    (
        "cmap.proactive_run",
        "UPDATE cmap.proactive_run SET invalidated_at = now() "
        "WHERE invalidated_at IS NULL AND source_ids && %(ids)s::uuid[]",
    ),
    (
        "cmap.process_reality_snapshot",
        "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
        "WHERE invalidated_at IS NULL",
    ),
    (
        "cmap.answer_trace",
        CLEAR_TRACE_SQL,
    ),
    (
        "cmap.business_term",
        "UPDATE cmap.business_term SET evidence_source_ids = "
        "ARRAY(SELECT x FROM unnest(evidence_source_ids) x "
        "WHERE x <> ALL(%(ids)s::uuid[])) "
        "WHERE evidence_source_ids && %(ids)s::uuid[]",
    ),
    (
        "cmap.metric_def",
        "UPDATE cmap.metric_def SET invalidated_at = now() "
        "WHERE source_id = ANY(%(ids)s::uuid[])",
    ),
    (
        "cmap.source_parent_link",
        "UPDATE cmap.source_parent_link SET retracted_at = COALESCE(retracted_at, now()) "
        "WHERE source_id = ANY(%(ids)s::uuid[]) AND retracted_at IS NULL",
    ),
    (
        "cmap.clickup_content_item",
        "UPDATE cmap.clickup_content_item SET status = 'retracted', updated_at = now() "
        "WHERE source_id = ANY(%(ids)s::uuid[]) AND status <> 'retracted'",
    ),
)


def _exists(conn: Any, regclass: str) -> bool:
    return bool(
        conn.execute("SELECT to_regclass(%s) IS NOT NULL", (regclass,)).fetchone()[0]
    )


def _graph_entities_exist(conn: Any) -> bool:
    return all(_exists(conn, table) for table in ("cmap.entity", "cmap.mention"))


def _queue_project(conn: Any, payload: dict[str, Any]) -> None:
    """One ``project`` rebuild in this transaction, unless one already waits."""
    from brain.config import get_settings  # noqa: PLC0415

    if get_settings().brain_legacy_graphrag_frozen:
        return
    conn.execute(
        "INSERT INTO cmap.job (kind, payload) SELECT 'project', %s "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'project' "
        "AND state = 'queued')",
        (Json(payload),),
    )


def lock_intake_source_changes(conn: Any) -> None:
    """Serialize thread assembly with item retraction and whole-source deletion."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('cmap.intake_source_changes'))")


def retract_or_delete_source_data(
    conn: Any,
    source_ids: list[str],
    *,
    hard_delete: bool = False,
    replaced_by: Mapping[str, str] | None = None,
    live_threads: Sequence[tuple[str, str]] = (),
    cut_by: Mapping[str, str] | None = None,
) -> list[str]:
    """Suppress everything derived from ``source_ids`` inside the caller's transaction.

    Returns the storage paths of hard-deleted sources; the caller deletes those
    objects only after its commit. The caller commits.

    ``replaced_by`` (old id -> new id) names sources that only gave way to
    another copy. Where everyone may read the new one, reports and descriptions
    keep their text and are marked to be rewritten. Every other withdrawal
    blanks them.

    ``cut_by`` (old id -> new id) names versions that gave way only to the same
    conversation with private lines cut. Reports resting on them wait, off view,
    until they are asked about those lines (``brain.intake.private_reports``).

    ``live_threads`` (origin, thread key) are the conversations that keep other
    messages of these sources. A process step stays while one still says it.
    """
    ids = [str(s) for s in dict.fromkeys(source_ids) if s]
    if not ids:
        return []
    kept = {} if hard_delete else _readable_replacements(conn, ids, replaced_by or {})
    preclear_descriptions(conn, [i for i in ids if i not in kept])
    # Share one cleanup budget across all sources and nested file quarantines
    # in this transaction. A timeout must abort the withdrawal too: after a
    # hard delete the mentions needed to retry cleanup no longer exist.
    prior, budget = conn.execute(
        "SELECT current_setting('statement_timeout'), "
        "COALESCE(NULLIF(current_setting('cmap.orphan_ms', true), '')::int, 120000)"
    ).fetchone()
    if budget <= 0:
        raise psycopg.errors.QueryCanceled("orphan cleanup budget exhausted")
    have_projection = _exists(conn, "cmap.clickup_process_capture")
    if hard_delete or have_projection:
        lock_intake_source_changes(conn)
    if hard_delete and have_projection:
        # A hard-deleted ClickUp thread also forgets its activity projection.
        ids = list(
            dict.fromkeys(
                [
                    *ids,
                    *(
                        r[0]
                        for r in conn.execute(
                            "UPDATE cmap.clickup_process_capture cap SET suppressed = true "
                            "FROM cmap.source old WHERE old.origin = 'clickup' "
                            "AND old.external_ref = cap.task_id "
                            "AND old.id = ANY(%s::uuid[]) RETURNING cap.source_id::text",
                            (ids,),
                        ).fetchall()
                        if r[0] is not None
                    ),
                ]
            )
        )
    p = {"ids": ids}
    if have_projection:
        conn.execute(
            "UPDATE cmap.clickup_process_capture SET suppressed = true "
            "WHERE source_id = ANY(%(ids)s::uuid[])",
            p,
        )
    withdrawn: list[Any] = []
    if hard_delete:
        # Keep the staging tombstones after the source and its links are gone.
        # Collectors will still accept new messages with different external IDs.
        withdrawn = conn.execute(
            "WITH threads AS ("
            "  SELECT origin, external_ref AS thread_key FROM cmap.source "
            "  WHERE id = ANY(%(ids)s::uuid[]) "
            "  UNION SELECT origin, thread_key FROM cmap.intake_thread "
            "  WHERE source_id = ANY(%(ids)s::uuid[])"
            ") UPDATE cmap.intake_item i "
            "SET retracted_at = COALESCE(i.retracted_at, now()), suppress_recollect = true, "
            "withdrawal_reason = COALESCE(i.withdrawal_reason, 'unknown_legacy') "
            "FROM threads t WHERE i.origin = t.origin AND i.thread_key = t.thread_key "
            "RETURNING i.id::text",
            p,
        ).fetchall()
    conn.execute(
        "UPDATE cmap.source SET retracted_at = COALESCE(retracted_at, now()) "
        "WHERE id = ANY(%(ids)s::uuid[])",
        p,
    )
    from brain.flow_words import follow_flow_sources, forget_flow_words, replaced_copies

    if hard_delete:  # while the passages still tell which spelling was theirs
        respell_names(conn, ids)
    gone = [i for i in ids if i not in kept]
    gone += replaced_copies(conn, gone)
    _record_replacements(conn, ids, kept)
    # #1921: no report keeps text built from a retracted source, any origin.
    if _exists(conn, "cmap.held_report") and _exists(conn, "cmap.community"):
        from brain.intake.mail_copies import (
            drop_reports_for_sources,
            keep_replaced_reports,
        )
        from brain.intake.private_reports import hold

        keep_replaced_reports(conn, kept)  # first: a refill must see the new copy
        if hard_delete:  # erased text must not wait anywhere
            conn.execute(
                "DELETE FROM cmap.held_report "
                "WHERE source_ids && %s::uuid[] OR rewrite_sources && %s::uuid[]",
                (ids, ids),
            )
        elif cut_by:
            hold(conn, cut_by)
        drop_reports_for_sources(
            conn,
            [i for i in ids if i not in kept],
            reason="erased" if hard_delete else "withdrawn",
        )
    # Keep only the remote cleanup receipt for an attachment being read.
    conn.execute(
        "UPDATE cmap.job SET payload = payload #- '{attachment_vision_batch,results}', "
        "state = CASE WHEN state = 'failed' THEN 'queued' ELSE state END, "
        "run_after = CASE WHEN state IN ('queued', 'failed') THEN now() ELSE run_after END, "
        "attempts = CASE WHEN state = 'failed' THEN 0 ELSE attempts END "
        "WHERE kind = 'read_source' AND payload ? 'attachment_vision_batch' "
        "AND payload->>'source_id' = ANY(%(ids)s::text[])",
        p,
    )
    if have_projection and _graph_entities_exist(conn):
        from brain.intake.clickup_projection import prune_direct_actor_evidence

        prune_direct_actor_evidence(conn, ids)
    # Retrieval: chunks of a retracted source leave every vector query at once.
    # In slices: one statement for a very large source passes the 2-minute limit.
    while conn.execute(
        "UPDATE cmap.chunk SET embedding = NULL WHERE id IN (SELECT id FROM cmap.chunk "
        "WHERE source_id = ANY(%(ids)s::uuid[]) AND embedding IS NOT NULL LIMIT %(slice)s)",
        {**p, "slice": CHUNK_SLICE},
    ).rowcount:
        pass
    conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{budget}ms",))
    started = time.monotonic()
    _clear_orphan_entities(conn, ids, kept, erased=hard_delete)
    remaining = budget - math.ceil((time.monotonic() - started) * 1000)
    conn.execute(
        "SELECT set_config('statement_timeout', %s, true), "
        "set_config('cmap.orphan_ms', %s, true)",
        (prior, str(remaining)),
    )
    # From the sources' relations to the two indexed columns. Asked the other way
    # round (does this contradiction touch these sources) every row is probed (#1920).
    have_relations = _exists(conn, "cmap.relation")
    if have_relations and _exists(conn, "cmap.contradiction"):
        conn.execute(
            "WITH gone AS MATERIALIZED (SELECT r.id FROM cmap.chunk ch "
            "JOIN cmap.relation r ON r.chunk_id = ch.id "
            "WHERE ch.source_id = ANY(%(ids)s::uuid[])) "
            "DELETE FROM cmap.contradiction "
            "WHERE relation_a = ANY(ARRAY(SELECT id FROM gone)) "
            "OR relation_b = ANY(ARRAY(SELECT id FROM gone))",
            p,
        )
    if (have_relations and _graph_entities_exist(conn) and _exists(conn, "cmap.process_flow")
            and _exists(conn, "cmap.flow_step")):
        follow_flow_sources(conn, kept)
        forget_flow_words(conn, gone, live_threads)
    if _exists(conn, "cmap.standing_rule"):
        from brain.extract.standing_rules import settle as settle_rules

        # First: a rule moves on before this source's records go. Out of time or locked,
        # its record goes with them, and the next decisions job quotes another message.
        within_limit(conn, AT_ONCE_MS, lambda: settle_rules(conn))
    if _exists(conn, "cmap.sample_delay"):
        from brain.late_samples import purge_withdrawn_sources

        purge_withdrawn_sources(conn, ids)
    for regclass, sql in _LATER_INVALIDATIONS:
        if _exists(conn, regclass):
            if hard_delete and sql is CLEAR_TRACE_SQL:
                conn.execute(DELETE_TRACE_SQL, p)
                continue
            conn.execute(sql, p)
    paths: list[str] = []
    if hard_delete:
        # The to-do opens again (#520 I7); the words that closed it go (#2263).
        conn.execute(
            "UPDATE cmap.commitment SET closed_source_id = NULL, outcome = NULL, "
            "closed_quote = NULL, closed_on = NULL WHERE closed_source_id = ANY(%(ids)s::uuid[])",
            p,
        )
        rows = conn.execute(
            "DELETE FROM cmap.source WHERE id = ANY(%(ids)s::uuid[]) "
            "RETURNING storage_path",
            p,
        ).fetchall()
        paths = [r[0] for r in rows if r[0]]
    elif have_relations:
        from brain.resolve.bitemporal import sync_relation_retraction

        sync_relation_retraction(conn, ids)
    # The queued project recomputes the affected intervals and conflicts.
    payload: dict[str, Any] = {"retracted_source_ids": ids}
    if len(ids) == 1:
        payload["removed_source_id"] = ids[0]
    if have_relations:
        _queue_project(conn, payload)
    if withdrawn:  # last: a running party sync may make this wait
        from brain.resolve.parties import forget_samples  # noqa: PLC0415

        forget_samples(conn, [r[0] for r in withdrawn])
    return paths


def thread_source_ids(conn: Any, origin: str, thread_key: str) -> list[str]:
    """Every stored version of one thread's source (current plus superseded).

    Only the thread's own versions: a look-alike guess (``auto_similarity``) joins
    other threads, and withdrawing one mail hid 1,176 of them (#2030).
    """
    rows = conn.execute(
        "WITH RECURSIVE v(id) AS ("
        "  SELECT source_id FROM cmap.intake_thread "
        "  WHERE origin = %s AND thread_key = %s AND source_id IS NOT NULL "
        "  UNION SELECT sv.supersedes_source_id FROM cmap.source_version sv "
        "  JOIN v ON sv.source_id = v.id AND sv.origin = 'intake_update'"
        ") SELECT id::text FROM v WHERE id IS NOT NULL",
        (origin, thread_key),
    ).fetchall()
    return [r[0] for r in rows]


def has_mail_occurrence(conn: Any, external_id: str) -> bool:
    return conn.execute(
        "SELECT EXISTS (SELECT 1 FROM cmap.intake_item i "
        "JOIN cmap.mail_occurrence o ON o.intake_item_id = i.id "
        "WHERE i.origin = 'email' AND i.external_id = %s)",
        (external_id,),
    ).fetchone()[0]


def retract_intake_item(
    conn: Any, origin: str, external_id: str, legacy_mail_only: bool = False
) -> bool:
    """Retract one collected message/task; siblings survive and are re-assembled.

    Returns False when the item is unknown or was already retracted. The
    caller commits.
    """
    lock_intake_source_changes(conn)
    # Another collector may have recorded a copy between batch commits.
    if legacy_mail_only and has_mail_occurrence(conn, external_id):
        return False
    row = conn.execute(
        # With no recorded reason, only fresh proof from the source restores it (#2104).
        "UPDATE cmap.intake_item SET retracted_at = now(), suppress_recollect = true, "
        "withdrawal_reason = COALESCE(withdrawal_reason, 'unknown_legacy') "
        "WHERE origin = %s AND external_id = %s AND retracted_at IS NULL "
        "RETURNING id::text, thread_key, withdrawal_reason",
        (origin, external_id),
    ).fetchone()
    if row is None:
        _forget_erased_answers(conn, origin, external_id)
        return False
    item_id, thread_key, reason = row
    if origin in ("email", "teams_chat"):
        # B3: the message's files lose this parent; a file with none left goes too.
        from brain.intake.message_files import withdraw_message_files  # noqa: PLC0415

        withdraw_message_files(conn, origin, external_id)
    source_ids = thread_source_ids(conn, origin, thread_key)
    if (
        origin == "clickup"
        and external_id == f"task:{thread_key}:header"
        and _exists(conn, "cmap.clickup_process_capture")
    ):
        source_ids.extend(
            r[0]
            for r in conn.execute(
                "UPDATE cmap.clickup_process_capture SET suppressed = true WHERE task_id = %s "
                "RETURNING source_id::text",
                (thread_key,),
            ).fetchall()
            if r[0] is not None
        )
    # Erased text must go at once, even where another message repeats it.
    others = () if reason == "mandatory_erasure" else ((origin, thread_key),)
    retract_or_delete_source_data(conn, source_ids, live_threads=others)
    _forget_erased_answers(conn, origin, external_id)
    live = conn.execute(
        "SELECT count(*) FROM cmap.intake_item WHERE origin = %s AND thread_key = %s "
        "AND retracted_at IS NULL",
        (origin, thread_key),
    ).fetchone()[0]
    conn.execute(
        "UPDATE cmap.intake_thread SET item_count = %s, updated_at = now() "
        "WHERE origin = %s AND thread_key = %s",
        (live, origin, thread_key),
    )
    if origin in ("email", "teams_chat"):
        # #1529: a verdict still being judged on the withdrawn message is stale.
        from brain.intake.reopen import reopen_on_change  # noqa: PLC0415

        reopen_on_change(conn, origin, thread_key)
        # #2030: identical conversations share one source, so rebuild the others
        # from their own messages. A mandatory erasure takes them all.
        for (other,) in conn.execute(
            "SELECT t.thread_key FROM cmap.intake_thread t WHERE t.origin = %s "
            "AND t.thread_key <> %s AND t.verdict = 'kept' "
            "AND t.source_id = ANY(%s::uuid[]) AND %s <> 'mandatory_erasure' "
            "AND EXISTS (SELECT 1 FROM cmap.intake_item i WHERE i.origin = t.origin "
            "AND i.thread_key = t.thread_key AND i.retracted_at IS NULL "
            "AND i.drop_reason IS NULL AND NOT i.restricted_review)",
            (origin, thread_key, source_ids, reason),
        ).fetchall():
            queue_thread_reassembly(conn, origin, other)
    if live:
        queue_thread_reassembly(conn, origin, thread_key)
    from brain.resolve.parties import forget_samples  # noqa: PLC0415

    forget_samples(conn, [item_id])
    return True


def queue_thread_reassembly(conn: Any, origin: str, thread_key: str) -> bool:
    """Queue one thread's rebuild; False when the same rebuild already waits."""
    return conn.execute(
        "INSERT INTO cmap.job (kind, payload) SELECT 'intake_ingest', %s "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_ingest' "
        "AND state = 'queued' AND payload->>'thread_prefix' = %s "
        "AND payload->>'origin' = %s)",
        (Json({"origin": origin, "thread_prefix": thread_key}), thread_key, origin),
    ).rowcount == 1


def quarantine_or_revoke_source(conn: Any, source_id: str, reason: str) -> list[str]:
    """Quarantine a source and retract all derived evidence without touching siblings."""
    preclear_descriptions(conn, [source_id])  # before the source row is locked
    conn.execute(
        "UPDATE cmap.source SET visibility_scope = 'quarantined', "
        "quarantine_reason = %s, allowed_employee_ids = '{}'::uuid[], "
        "map_eligible = false WHERE id = %s::uuid",
        (reason, source_id),
    )
    paths = retract_or_delete_source_data(conn, [source_id])
    if _exists(conn, "cmap.clickup_content_item"):
        conn.execute(
            "UPDATE cmap.clickup_content_item SET visibility_scope = 'quarantined', "
            "allowed_employee_ids = '{}'::uuid[], quarantine_reason = %s, "
            "status = 'quarantined', status_reason = %s, updated_at = now() "
            "WHERE source_id = %s::uuid",
            (reason, reason, source_id),
        )
    # B1: a quarantined message thread takes its files with it, unless something
    # else usable still carries the same file (#1661).
    from brain.intake.message_files import has_usable_carrier  # noqa: PLC0415

    files = conn.execute(
        "SELECT DISTINCT l.source_id::text FROM cmap.intake_thread t "
        "JOIN cmap.intake_item i ON i.origin = t.origin AND i.thread_key = t.thread_key "
        "JOIN cmap.source_parent_link l ON l.parent_type = 'message' "
        "  AND l.origin = i.origin AND l.parent_id = i.external_id "
        "  AND l.retracted_at IS NULL "
        "JOIN cmap.source f ON f.id = l.source_id AND f.retracted_at IS NULL "
        "  AND f.visibility_scope <> 'quarantined' "
        "WHERE t.source_id = %s::uuid",
        (source_id,),
    ).fetchall()
    for (file_id,) in files:
        if not has_usable_carrier(conn, file_id):
            paths += quarantine_or_revoke_source(conn, file_id, reason)
    return paths


# What a shared description or report may be written from (the same filter as
# ``brain.graph.project._load_entities``); ``s`` is cmap.source.
SHARED_SOURCE_SQL = (
    "s.map_eligible AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
    "AND NOT EXISTS (SELECT 1 FROM cmap.source_version sv "
    "WHERE sv.supersedes_source_id = s.id AND sv.decided_at IS NOT NULL)"
)


def _readable_replacements(
    conn: Any, ids: list[str], replaced_by: Mapping[str, str]
) -> dict[str, str]:
    """The replacements whose new copy is stored and everyone may read."""
    pairs = {
        str(old): str(new)
        for old, new in replaced_by.items()
        if str(old) in ids and new and str(new) not in ids
    }
    if not pairs:
        return {}
    shared = {
        r[0]
        for r in conn.execute(
            "SELECT s.id::text FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND "
            + SHARED_SOURCE_SQL,
            (sorted(set(pairs.values())),),
        ).fetchall()
    }
    return {old: new for old, new in pairs.items() if new in shared}


def forget_replacements(conn: Any, source_ids: list[str]) -> None:
    """Drop what these sources name as their replacement, and pointers to them."""
    conn.execute(
        "UPDATE cmap.source SET replaced_by = NULL WHERE replaced_by IS NOT NULL "
        "AND (id = ANY(%s::uuid[]) OR replaced_by = ANY(%s::uuid[]))",
        (source_ids, source_ids),
    )


def _record_replacements(conn: Any, ids: list[str], kept: dict[str, str]) -> None:
    """A replaced source names its newest copy (#1921); read-time checks use it.

    Every other withdrawal forgets it.
    """
    gone = [i for i in ids if i not in kept]
    if gone:
        forget_replacements(conn, gone)
    for old, new in kept.items():
        # Current again, if it was itself replaced earlier.
        conn.execute(
            "UPDATE cmap.source SET replaced_by = NULL WHERE id = %s::uuid", (new,)
        )
        conn.execute(
            "UPDATE cmap.source SET replaced_by = %(new)s::uuid "
            "WHERE (id = %(old)s::uuid OR replaced_by = %(old)s::uuid) "
            "AND id <> %(new)s::uuid",
            {"old": old, "new": new},
        )


# ``e`` is cmap.entity. Its description records what it was written from, and that is
# none of these documents (#2263).
WRITTEN_FROM_OTHERS_SQL = (
    "(e.description IS NOT NULL AND e.description_sources IS NOT NULL "
    "AND NOT e.description_sources && %(ids)s::uuid[] "
    "AND NOT COALESCE(e.rewrite_sources, '{}') && %(ids)s::uuid[])"
)


def preclear_descriptions(conn: Any, ids: list[str], *, keep_known: bool = False) -> None:
    """Clear a large source's descriptions before its withdrawal takes any lock.

    Call it before the withdrawal writes anything. It commits each slice on a
    connection of its own, so a stopped run goes on where it stopped; a cleared
    description is safe by itself, since resolve rewrites it, and the withdrawal
    clears again whatever was written back. It does nothing for a small source,
    or in a transaction already holding the intake lock or a cleanup, which the
    second connection could wait on for ever. ``keep_known`` as in
    ``_clear_orphan_entities``.
    """
    if not ids or not _graph_entities_exist(conn) or conn.execute(_WITHDRAWING_SQL).fetchone()[0]:
        return
    entities = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT e.id::text FROM cmap.chunk c "
            "JOIN cmap.mention m ON m.chunk_id = c.id "
            "JOIN cmap.entity e ON e.id = m.entity_id "
            "WHERE c.source_id = ANY(%(ids)s::uuid[]) "
            "AND (e.description IS NOT NULL OR e.described_at_count > 0) "
            f"AND NOT (%(keep_known)s AND {WRITTEN_FROM_OTHERS_SQL}) ORDER BY 1",
            {"ids": ids, "keep_known": keep_known},
        ).fetchall()
    ]
    if len(entities) <= PRECLEAR_OVER:
        return
    from brain.db import get_pool  # noqa: PLC0415

    # The caller's transaction waits idle while this works; a limit left on a
    # pooled connection must not end it (#1921).
    conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
    try:
        with get_pool().connection() as side:
            for start in range(0, len(entities), PRECLEAR_SLICE):
                part = entities[start : start + PRECLEAR_SLICE]
                side.execute("SET LOCAL lock_timeout = '5s'")
                side.execute(
                    "UPDATE cmap.entity SET description = NULL, described_at_count = 0, "
                    "rewrite_sources = NULL WHERE id = ANY(%s::uuid[]) "
                    "AND (description IS NOT NULL OR described_at_count > 0)",
                    (part,),
                )
                side.execute(
                    "DELETE FROM cmap.translation "
                    "WHERE kind = 'entity' AND ref_id = ANY(%s::uuid[])",
                    (part,),
                )
                side.commit()
    except (psycopg.errors.LockNotAvailable, PoolTimeout):
        # The withdrawal itself still clears everything, within its own limit.
        logger.warning("description pre-clearing stopped early", exc_info=True)


def _clear_orphan_entities(
    conn: Any,
    ids: list[str],
    replaced_by: Mapping[str, str] | None = None,
    *,
    keep_known: bool = False,
    erased: bool = False,
) -> None:
    """Every entity a retracted source mentions loses its description.

    A description blends quotes without recording which, so one live mention
    elsewhere proves nothing about it (#1921). ``described_at_count = 0`` marks
    it as waiting for a new one; entity translations are of descriptions only.
    The live-mention check is left to the job queued here, which finds the
    entities with no shared source left: they wait for nothing. Clearing a
    description rewrites the entity's search indexes, so an entity already
    waiting is not written again.

    For a replaced source (old -> new) the description stays, marked to be
    rewritten; ``rewrite_sources`` keeps both, so losing either still clears it.

    ``keep_known`` leaves a description alone that records other sources only.

    ``erased``: the sources are deleted next. The job is told which names are shown
    as they spell them, since nothing tells it afterwards (#3173). It is asked in
    the one statement that reads their mentions anyway: a deletion must not fail
    on a second reading.
    """
    if not _graph_entities_exist(conn):
        return
    kept = replaced_by or {}
    for old, new in kept.items():
        conn.execute(
            "UPDATE cmap.entity e SET rewrite_sources = ARRAY(SELECT DISTINCT x FROM "
            "unnest(COALESCE(e.rewrite_sources, '{}') || "
            "ARRAY[%(old)s, %(new)s]::uuid[]) x) "
            "WHERE e.id IN ("
            "SELECT m.entity_id FROM cmap.chunk c "
            "JOIN cmap.mention m ON m.chunk_id = c.id "
            "WHERE c.source_id = %(old)s::uuid AND m.entity_id IS NOT NULL "
            "UNION SELECT w.id FROM cmap.entity w WHERE w.rewrite_sources IS NOT NULL "
            "AND %(old)s::uuid = ANY(w.rewrite_sources)) "
            "AND e.description IS NOT NULL",
            {"old": old, "new": new},
        )
    gone = [i for i in ids if i not in kept]
    if not gone:
        return
    rows = conn.execute(
        """
        WITH affected AS MATERIALIZED (
            SELECT entity_id, bool_or(shown) AS shown FROM (
            SELECT m.entity_id, m.surface_name = e.canonical_name AS shown
            FROM cmap.chunk c JOIN cmap.mention m ON m.chunk_id = c.id
            JOIN cmap.entity e ON e.id = m.entity_id
            WHERE c.source_id = ANY(%(ids)s::uuid[])
            AND NOT (%(keep_known)s AND """
        + WRITTEN_FROM_OTHERS_SQL
        + """)
            UNION ALL
            SELECT w.id, false FROM cmap.entity w
            WHERE w.rewrite_sources IS NOT NULL AND w.rewrite_sources && %(ids)s::uuid[]
            ) named GROUP BY entity_id
        ), cleared AS (
            UPDATE cmap.entity e
            SET description = NULL, described_at_count = 0, rewrite_sources = NULL
            FROM affected
            WHERE e.id = affected.entity_id
            AND (e.description IS NOT NULL OR e.described_at_count > 0
                 OR e.rewrite_sources IS NOT NULL)
        ), dropped AS (
            DELETE FROM cmap.translation t USING affected
            WHERE t.kind = 'entity' AND t.ref_id = affected.entity_id
        )
        SELECT entity_id::text, shown FROM affected
        """,
        {"ids": gone, "keep_known": keep_known},
    ).fetchall()
    # The ids, not the sources: a hard delete takes the mentions with it. In
    # slices, so that no one job outgrows its statement limit.
    for start in range(0, len(rows), ORPHAN_JOB_SLICE):
        part = rows[start : start + ORPHAN_JOB_SLICE]
        payload = {"entity_ids": [r[0] for r in part]}
        if erased:
            payload["erased_name_ids"] = [r[0] for r in part if r[1]]
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) VALUES ('entity_orphans', %s)",
            (Json(payload),),
        )


def _name_as_open_documents_do(conn: Any, ids: list[str], *, erased: bool = False) -> None:
    """Give a name the spelling of an open document when only closed ones use its own (#2263).

    The next description names it properly; until then everyone sees this name. A
    spelling from the staff list or an administrator stays. ``erased``: the
    documents that used it are deleted, so none is looked for.
    """
    if not ids or not _graph_entities_exist(conn) or not _exists(conn, "cmap.entity_alias"):
        return
    used = (
        "SELECT 1 FROM cmap.entity_alias a JOIN cmap.mention m ON m.entity_type = a.entity_type "
        "AND m.normalized_name = a.normalized_name "
        # Not "=": PostgreSQL would read every mention of the name for each spelling.
        "AND m.entity_id IS NOT DISTINCT FROM a.entity_id "
        "JOIN cmap.chunk c ON c.id = m.chunk_id JOIN cmap.source s ON s.id = c.source_id "
        "WHERE a.entity_id = e.id AND m.surface_name = e.canonical_name"
    )
    conn.execute(
        # In this order: a common spelling has very many mentions, and the first
        # open one settles it.
        "WITH unsaid AS MATERIALIZED (SELECT e.id FROM cmap.entity e "
        f"  WHERE e.id = ANY(%s::uuid[]) AND NOT EXISTS ({used} AND {SHARED_SOURCE_SQL})), "
        "closed AS MATERIALIZED (SELECT e.id FROM unsaid JOIN cmap.entity e ON e.id = unsaid.id "
        f"  WHERE %s OR EXISTS ({used}) AND NOT EXISTS ({used} "
        "  AND a.source IS NOT NULL AND a.source <> 'resolve')) "
        "UPDATE cmap.entity e SET canonical_name = open.name, updated_at = now() "
        "FROM closed CROSS JOIN LATERAL ("
        "  SELECT mode() WITHIN GROUP (ORDER BY said.surface_name) AS name FROM ("
        "    SELECT m.surface_name FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "    JOIN cmap.source s ON s.id = c.source_id "
        f"    WHERE m.entity_id = closed.id AND m.surface_name <> '' AND {SHARED_SOURCE_SQL} "
        "    LIMIT 200) said) open "
        "WHERE e.id = closed.id AND open.name IS NOT NULL",
        (ids, erased),
    )


def within_limit(conn: Any, ms: int, work: Callable[[], Any]) -> bool:
    """Do ``work``, or nothing of it when one of its statements runs past ``ms``.

    For what a later job repeats: a closing must never fail on it, because then
    the text stays open.
    """
    try:
        with conn.transaction():
            limit = conn.execute("SELECT current_setting('statement_timeout')").fetchone()
            conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{ms}ms",))
            work()
            conn.execute("SELECT set_config('statement_timeout', %s, true)", limit)
    except psycopg.errors.QueryCanceled:
        logger.warning("closing: left to the later job after %s ms", ms)
        return False
    return True


def respell_names(conn: Any, source_ids: list[str]) -> bool:
    """Correct at once the names shown as sources just closed spell them (#2263).

    Processes first and all of them, since their titles are copied from the name.
    Of the others as many as fit in the time (the largest file holds 20,000
    passages). False when some may be left, for job ``entity_orphans``.
    """
    if not _graph_entities_exist(conn) or not _exists(conn, "cmap.entity_alias"):
        return True
    if _exists(conn, "cmap.process_flow"):
        _name_as_open_documents_do(
            conn,
            [
                str(row[0])
                for row in conn.execute(
                    "SELECT DISTINCT process_entity_id FROM cmap.process_flow "
                    "WHERE sources && %s::uuid[]",
                    (source_ids,),
                ).fetchall()
            ],
        )
    ids: list[str] = []

    def find() -> None:
        ids.extend(_names_as_spelled_in(conn, _passages(conn, source_ids, RESPELL_PASSAGES)))

    deadline = time.monotonic() + AT_ONCE_MS / 1000
    if not within_limit(conn, AT_ONCE_MS, find):
        return False
    for start in range(0, len(ids), RESPELL_SLICE):
        left = math.floor((deadline - time.monotonic()) * 1000)
        part = ids[start : start + RESPELL_SLICE]
        correct = partial(_name_as_open_documents_do, conn, part)
        if left <= 0 or not within_limit(conn, left, correct):
            return False
    more = conn.execute(
        "SELECT 1 FROM cmap.chunk WHERE source_id = ANY(%s::uuid[]) OFFSET %s LIMIT 1",
        (source_ids, RESPELL_PASSAGES),
    ).fetchone()
    return more is None


def _passages(conn: Any, source_ids: list[str], first: int | None = None) -> list[str]:
    rows = conn.execute(
        "SELECT id::text FROM cmap.chunk WHERE source_id = ANY(%s::uuid[]) "
        "ORDER BY ordinal LIMIT %s",
        (source_ids, first),
    ).fetchall()
    return [row[0] for row in rows]


def _names_as_spelled_in(conn: Any, passages: list[str]) -> list[str]:
    """The entities shown as these passages spell them.

    In slices: a file of 13,000 passages takes about a minute from disk.
    """
    if not _graph_entities_exist(conn):
        return []
    names: dict[str, None] = {}
    for start in range(0, len(passages), CHUNK_SLICE):
        rows = conn.execute(
            # The passages apart: joined at once, PostgreSQL reads every name there is.
            "WITH said AS MATERIALIZED (SELECT DISTINCT m.entity_id, m.surface_name "
            "  FROM cmap.mention m "
            "  WHERE m.chunk_id = ANY(%s::uuid[]) AND m.entity_id IS NOT NULL) "
            "SELECT DISTINCT e.id::text FROM said JOIN cmap.entity e ON e.id = said.entity_id "
            "AND e.canonical_name = said.surface_name",
            (passages[start : start + CHUNK_SLICE],),
        ).fetchall()
        names.update((row[0], None) for row in rows)
    return list(names)


def _not_given_by_staff(conn: Any, ids: list[str]) -> list[str]:
    """Those whose shown name is not a spelling of the staff list or an administrator."""
    if not _exists(conn, "cmap.entity") or not _exists(conn, "cmap.entity_alias"):
        return []
    rows = conn.execute(
        "SELECT e.id::text, e.entity_type, e.canonical_name, ARRAY(SELECT a.normalized_name "
        "FROM cmap.entity_alias a WHERE a.entity_id = e.id AND a.entity_type = e.entity_type "
        "AND a.source IS NOT NULL AND a.source <> 'resolve') "
        "FROM cmap.entity e WHERE e.id = ANY(%s::uuid[])",
        (ids,),
    ).fetchall()
    return [i for i, etype, name, given in rows if normalize_name(name, etype) not in given]


def _finish_closed(conn: Any, source_id: str, *, roles: bool) -> None:
    """What the closing of this source had no time for: its names, or its roles (#3173).

    Never both for one of them: a role taken at once may be back from an open document.
    """
    from brain.visibility import forget_read_roles

    if conn.execute(
        f"SELECT 1 FROM cmap.source s WHERE s.id = %s::uuid AND {SHARED_SOURCE_SQL}",
        (source_id,),
    ).fetchone():
        return  # open again
    if roles:
        if not all(_exists(conn, table) for table in (
            "cmap.relation", "cmap.mention", "cmap.flow_step", "cmap.process_flow",
        )):
            return
        forget_read_roles(conn, source_id)
        conn.commit()
        return
    ids = _names_as_spelled_in(conn, _passages(conn, [source_id]))
    for start in range(0, len(ids), RESPELL_SLICE):
        _name_as_open_documents_do(conn, ids[start : start + RESPELL_SLICE])
        conn.commit()


def handle_entity_orphans(job: dict[str, Any]) -> None:
    """Job ``entity_orphans``: the deferred live-mention check, outside the withdrawal."""
    from brain.db import get_pool

    payload = job.get("payload") or {}
    sources = [str(s) for s in payload.get("source_ids") or []]
    ids = [str(s) for s in payload.get("entity_ids") or []]
    names_of, roles_of = payload.get("names_of_source"), payload.get("roles_of_source")
    erased = [str(s) for s in payload.get("erased_name_ids") or []]
    if not (sources or ids or names_of or roles_of or erased):
        return
    with get_pool().connection() as conn:
        if not _graph_entities_exist(conn):
            return
        if names_of:
            _finish_closed(conn, str(names_of), roles=False)
        if roles_of:
            _finish_closed(conn, str(roles_of), roles=True)
        for start in range(0, len(erased), RESPELL_SLICE):
            part = erased[start : start + RESPELL_SLICE]
            _name_as_open_documents_do(conn, _not_given_by_staff(conn, part), erased=True)
            conn.commit()
        if sources:
            # A whole cleanup by source, which queues its own check by entity.
            _clear_orphan_entities(conn, sources)
        # Probe once per entity, stopping at the first live mention.
        conn.execute(
            """
            WITH dead AS MATERIALIZED (
                SELECT a.entity_id FROM unnest(%(ids)s::uuid[]) AS a(entity_id)
                LEFT JOIN LATERAL (
                    SELECT true AS found FROM cmap.mention m
                    JOIN cmap.chunk c ON c.id = m.chunk_id
                    JOIN cmap.source s ON s.id = c.source_id
                    WHERE m.entity_id = a.entity_id AND """
            + SHARED_SOURCE_SQL
            + """
                    LIMIT 1
                ) live ON true
                WHERE live.found IS NULL
            )
            UPDATE cmap.entity e SET described_at_count = NULL FROM dead
            WHERE e.id = dead.entity_id AND e.described_at_count = 0
            """,
            {"ids": ids},
        )
        _name_as_open_documents_do(conn, ids)
        conn.commit()
