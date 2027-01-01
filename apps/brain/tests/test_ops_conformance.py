"""Operational records alone can prove both completed overruns and open delays."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import TupleRow
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.answer_structured import overdue_answer, stage_variance_answer
from ops.conformance import run_conformance
from ops.events_sync import APPROVAL_STAGES, RecordedEvent, StageTransition, sync_events
from ops.spine import MasterRecord
from ops.spine.sync_designflow import sync_designflow
from ops.spine.sync_directory_and_rules import Expectation, sync_expectations


def test_closed_and_open_stage_findings(ops_db: psycopg.Connection[TupleRow]) -> None:
    cutoff = datetime(2026, 12, 30, tzinfo=UTC)
    start = cutoff - timedelta(days=30)
    stages = ("3D sampling", "Sample", *APPROVAL_STAGES)
    nodes = sync_designflow(ops_db, [
        MasterRecord("item", str(index), f"Fixture {index}") for index in range(12)
    ])
    node_id = nodes["item", "0"]
    sync_expectations(ops_db, [
        Expectation("plm.stage_duration", name, "fixture/plm", name, Decimal(15))
        for name in stages
    ])
    ops_db.execute(
        """
        INSERT INTO ops.coverage_window
            (connector, scope_key, window_start, window_end, upstream_count, held_count)
        VALUES ('designflow', 'stage_transitions', %s, %s, 50, 50),
               ('designflow', 'incomplete', %s, %s, 3, 2)
        """,
        (start, cutoff, start, cutoff),
    )
    batch = []
    for index in range(12):
        subject = nodes["item", str(index)]
        for bucket, days, name in (
            ("overrun", 22 + 2 * (index % 3), "3D sampling"),
            ("on-time", 13, "3D sampling"), ("small", 29, "Sample")
        ):
            if bucket == "small" and index >= 9:
                continue
            for phase, at in (("started", start), ("completed", start + timedelta(days=days))):
                batch.append(RecordedEvent(
                    f"{bucket}-{index}-{phase}", "stage transition", at, subject,
                    stage=StageTransition(name, bucket, phase, name, bucket),
                ))
    for stage in stages[1:]:
        batch.append(RecordedEvent(
            stage, "stage transition", start, node_id,
            stage=StageTransition(stage, "open", "started", stage),
        ))
    batch.extend([
        RecordedEvent("future", "stage transition", cutoff + timedelta(days=1), node_id,
                      stage=StageTransition("Sample", "open", "completed", "Sample")),
        RecordedEvent("unknown", "stage transition", start, node_id,
                      stage=StageTransition("Sample", "unknown", "started", "Sample"),
                      coverage_scope="incomplete"),
        RecordedEvent("within-budget", "stage transition", cutoff - timedelta(days=14), node_id,
                      stage=StageTransition("Sample", "early", "started", "Sample")),
        RecordedEvent("cancel-start", "stage transition", start, node_id,
                      stage=StageTransition("Sample", "cancel", "started", "Sample")),
        RecordedEvent("cancel-end", "stage transition", start + timedelta(days=1), node_id,
                      stage=StageTransition("Sample", "cancel", "cancelled", "Sample")),
    ])
    chunks_before = None
    if ops_db.execute("SELECT to_regclass('cmap.chunk')").fetchone() != (None,):
        chunks_before = ops_db.execute("SELECT count(*) FROM cmap.chunk").fetchone()
    spans_before = ops_db.execute("SELECT count(*) FROM ops.evidence_span").fetchone()

    synced = sync_events(ops_db, "designflow", lambda: iter(batch))
    assert sync_events(ops_db, "designflow", batch) == synced
    with pytest.raises(ValueError, match="ID was reused"):
        sync_events(ops_db, "designflow", [RecordedEvent("Sample", "conflict", start, node_id)])
    sync_events(ops_db, "coldlion", [RecordedEvent("1", "Sales order receipt", start, node_id)])
    sync_events(ops_db, "clickup", [RecordedEvent("1", "Status changed", start, node_id)])
    if chunks_before is not None:
        chunks_after = ops_db.execute("SELECT count(*) FROM cmap.chunk").fetchone()
        assert chunks_after == chunks_before
        assert ops_db.execute(
            "SELECT count(*) FROM pg_constraint WHERE conrelid = 'ops.event'::regclass "
            "AND confrelid = 'cmap.chunk'::regclass"
        ).fetchone() == (0,)
    assert ops_db.execute("SELECT count(*) FROM ops.evidence_span").fetchone() == spans_before
    run_id = run_conformance(ops_db, cutoff)
    repeat_id = run_conformance(ops_db, cutoff)
    assert len(set(ops_db.execute(
        "SELECT input_id_digest FROM ops.calc_run WHERE id IN (%s, %s)", (run_id, repeat_id)
    ).fetchall())) == 1
    cohorts = ops_db.execute(
        """
        SELECT stage_name, sample_size, budget_days, median_actual_days, iqr_days,
               p_value, bh_q_value, total_days_lost
        FROM ops.finding WHERE calc_run_id = %s AND finding_kind = 'stage_overrun_cohort'
        ORDER BY total_days_lost DESC LIMIT 5
        """,
        (run_id,),
    ).fetchall()
    assert cohorts == [("3D sampling", 12, 15, 24, 4, Decimal(1) / 4096, Decimal(2) / 4096, 108)]
    assert ops_db.execute(
        "SELECT coverage_summary_json->>'uncovered_attempts' FROM ops.calc_run WHERE id = %s", (run_id,)
    ).fetchone() == ("1",)
    overdue = ops_db.execute(
        "SELECT stage_name FROM ops.finding WHERE calc_run_id = %s AND finding_kind = 'open_stage_overdue'",
        (run_id,),
    ).fetchall()
    assert sorted(stage for stage, in overdue) == sorted(stages[1:])
    ops_db.execute("SET LOCAL ROLE oracle_ops")
    assert "108 total days lost" in stage_variance_answer(ops_db, calc_run_id=run_id).text
    assert "[WORKED OUT" in overdue_answer(ops_db, calc_run_id=run_id).text


def test_private_event_visibility_and_span_erasure(ops_db: psycopg.Connection[TupleRow]) -> None:
    item = ops_db.execute(
        "INSERT INTO ops.evidence_item (origin, external_id) VALUES ('private', 'fixture') RETURNING id"
    ).fetchone()
    assert item is not None
    revision = ops_db.execute(
        "INSERT INTO ops.evidence_revision (evidence_id, revision_no, content_hash) "
        "VALUES (%s, 1, 'fixture') RETURNING id",
        item,
    ).fetchone()
    assert revision is not None
    span = ops_db.execute(
        "INSERT INTO ops.evidence_span (evidence_id, revision_id, span_index, byte_start, byte_end) "
        "VALUES (%s, %s, 0, 0, 1) RETURNING id",
        (*item, *revision),
    ).fetchone()
    assert span is not None
    ops_db.execute(
        "INSERT INTO ops.event (activity, basis, evidence_span_id) VALUES ('fixture', 'said', %s)",
        span,
    )
    with ops_db.transaction(force_rollback=True):
        ops_db.execute("SET LOCAL ROLE oracle_ops")
        assert ops_db.execute("SELECT count(*) FROM ops.event").fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), ops_db.transaction():
            ops_db.execute("SELECT * FROM ops.coverage_window")
    ops_db.execute("UPDATE ops.evidence_revision SET erased_at = now() WHERE id = %s", revision)
    assert ops_db.execute("SELECT count(*) FROM ops.event").fetchone() == (0,)
