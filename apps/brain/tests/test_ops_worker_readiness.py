"""Worker capacity and release safety against disposable PostgreSQL."""

from decimal import Decimal
from threading import Event, Thread
from unittest.mock import Mock
from uuid import uuid4

import pytest

from brain import __main__ as entry
from brain.intake.retract import retract_or_delete_source_data
from ops.db import connect
from ops.fold_obligations import deliver_once
from ops.migrate import SQL_DIR, migrate
from ops.queue import (
    BACKFILL_TIER,
    OutcomeUnknown,
    Queue,
    RightsWithdrawn,
    check_rights,
    consume,
    heartbeat,
    worker_ready,
)


def test_worker_process_capacity_health_and_drain(monkeypatch):
    migrate()
    queue = Queue()
    instance = uuid4()
    monkeypatch.setenv("ORACLE_IMAGE_SHA", "f" * 40)
    key = uuid4().hex
    backfill = queue.enqueue(
        key, "observations", "a" * 64, {"mode": "backfill"}, priority_tier=BACKFILL_TIER,
    )
    claimed = Event()
    drained = Event()
    stop = Event()

    def work(lease, stopping, tick):
        assert lease.id == backfill
        claimed.set()
        tick()
        assert stopping.wait(10)
        drained.set()
        return False

    worker = Thread(target=consume, args=(queue, stop, instance, "general", work), daemon=True)
    worker.start()
    try:
        assert claimed.wait(10)
        with connect() as conn:
            assert not worker_ready(conn, instance)
            heartbeat(conn, instance, "fresh")
            assert worker_ready(conn, instance)
        assert entry._api_ready().status_code == 200
        assert entry._live_version() == {"sha": "f" * 40, "worker_sha": "f" * 40}
        assert queue.claim(fresh_only=True, stages=("observations",)) is None
        live = queue.enqueue(key + "-new", "observations", "b" * 64, {})
        lease = queue.claim(fresh_only=True, stages=("observations",))
        assert lease is not None and lease.id == live
        queue.complete(lease, lambda _: None)
    finally:
        stop.set()
        worker.join(10)
        with connect() as conn:
            conn.execute("DELETE FROM ops.job_completion_receipt WHERE work_piece_key = %s", (key + "-new",))
            conn.execute("DELETE FROM ops.job WHERE work_piece_key IN (%s, %s)", (key, key + "-new"))
            conn.execute("DELETE FROM ops.worker_heartbeat WHERE instance = %s", (instance,))
    assert drained.is_set()
    assert entry._api_ready().status_code == 503
    monkeypatch.setenv("BRAIN_DRAIN_SECONDS", "9999")
    assert entry._drain_seconds() <= 1800


def test_post_drop_withdraws_and_erases_retained_sources(db):
    drop = (SQL_DIR / "decommission" / "010_drop_retired_cmap_graphrag.sql").read_text()
    # Apply the exact DDL inside this test's rollback-only transaction.
    body = drop.split("BEGIN;", 1)[1].rsplit("COMMIT;", 1)[0]
    with db.transaction(force_rollback=True):
        ids = [
            str(db.execute(
                """INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes)
                   VALUES ('transcript', 'Fixture', %s, %s, 7) RETURNING id""", (f"fixture/{i}", str(i) * 64),
            ).fetchone()[0]) for i in range(3)
        ]
        retract_or_delete_source_data(db, ids[:1])
        db.execute(body)
        assert db.execute("SELECT to_regclass('cmap.entity')").fetchone() == (None,)
        assert retract_or_delete_source_data(db, ids[1:2]) == []
        assert db.execute(
            "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s", (ids[1],),
        ).fetchone() == (True,)
        assert retract_or_delete_source_data(db, ids[2:], hard_delete=True) == ["fixture/2"]
        assert db.execute("SELECT 1 FROM cmap.source WHERE id = %s", (ids[2],)).fetchone() is None
    assert db.execute("SELECT to_regclass('cmap.entity') IS NOT NULL").fetchone() == (True,)


def test_outbox_ambiguous_send_is_terminal(db):
    migrate()
    key = uuid4().hex
    calls = []

    def ambiguous():
        calls.append(key)
        raise TimeoutError

    try:
        assert deliver_once(db, key, ambiguous) == "unknown"
        assert deliver_once(db, key, ambiguous) == "duplicate"
        assert calls == [key]
    finally:
        with connect() as conn:
            conn.execute("DELETE FROM ops.alert_outbox WHERE alert_key = %s", (key,))


def _screened_span(key):
    with connect() as conn:
        evidence = conn.execute(
            "INSERT INTO ops.evidence_item (origin, external_id) VALUES ('workspace_doc', %s) RETURNING id",
            (key,),
        ).fetchone()[0]
        revision = conn.execute(
            """INSERT INTO ops.evidence_revision (evidence_id, revision_no, content_hash, body_text)
               VALUES (%s, 1, 'fixture', 'fixture') RETURNING id""", (evidence,),
        ).fetchone()[0]
        span = conn.execute(
            """INSERT INTO ops.evidence_span (evidence_id, revision_id, span_index, byte_start, byte_end, span_text, said_at)
               VALUES (%s, %s, 0, 0, 7, 'fixture', now()) RETURNING id""", (evidence, revision),
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO ops.triage_result (
                   evidence_id, revision_id, private_talk_verdict, is_operations,
                   business_domain, is_automated_alert, needs_span_cut, reading_tier, model_seat, host, prompt_hash
               ) VALUES (%s, %s, 'no', true, 'fixture', false, false, 'deep', 'fixture', 'fixture', 'fixture')""",
            (evidence, revision),
        )
    return evidence, revision, span


def test_unresolved_item_survives_restart_and_rights_are_rechecked():
    migrate()
    queue = Queue()
    key = uuid4().hex
    evidence, revision, span = _screened_span(key)
    lease = None
    try:
        queue.enqueue(key, "observations", "c" * 64, {"revision_id": revision})
        lease = queue.claim(fresh_only=True, stages=("observations",))
        assert lease is not None
        item = queue.begin_item(lease, span, "ops_extract", Decimal(10), Decimal(0))
        assert item is not None
        queue.release(lease)
        retry = queue.claim(fresh_only=True, stages=("observations",))
        assert retry is not None and retry.id == lease.id
        with pytest.raises(OutcomeUnknown):
            queue.begin_item(retry, span, "ops_extract", Decimal(10), Decimal(0))
        with connect() as conn:
            conn.execute("UPDATE ops.evidence_item SET retracted_at = now() WHERE id = %s", (evidence,))
        with connect() as conn, pytest.raises(RightsWithdrawn):
            check_rights(conn, retry, lock=True, span_id=span)
    finally:
        with connect() as conn:
            if lease:
                conn.execute("DELETE FROM ops.job_provider_attempt WHERE job_id = %s", (lease.id,))
            conn.execute("DELETE FROM ops.job WHERE work_piece_key = %s", (key,))
            conn.execute("DELETE FROM ops.evidence_item WHERE id = %s", (evidence,))

@pytest.mark.parametrize("withdraw_midflight", [False, True])
def test_real_worker_adopts_once_or_settles_after_withdrawal(monkeypatch, withdraw_midflight):
    migrate()
    queue = Queue()
    key = uuid4().hex
    evidence, revision, span = _screened_span(key)
    lease = None
    provider_calls = []
    monkeypatch.setenv("OPS_DAILY_LIMIT_USD", "10")
    monkeypatch.setattr(entry, "ops_seat", lambda *_: ("qualified/fixture", None))

    def send(_settings, _seat, model, _backup, _prompt, _input, adapter, before_send):
        before_send({})
        provider_calls.append(span)
        entry.llm.log_openrouter_call(
            model=model, caller="ops_extract", started=0,
            base_url=entry.llm.OPENROUTER_BASE_URL, data={"usage": {"cost": 0.12}},
        )
        if withdraw_midflight:
            with connect() as conn:
                conn.execute("UPDATE ops.evidence_item SET retracted_at = now() WHERE id = %s", (evidence,))
        return adapter.validate_python([{"clause_index": 0, "kind": "request_opened"}])

    monkeypatch.setattr(entry, "_ask_ops", send)
    try:
        queue.enqueue(key, "observations", "d" * 64, {"revision_id": revision})
        lease = queue.claim(fresh_only=True, stages=("observations",))
        assert lease is not None
        settings = entry.get_settings()
        assert entry._read_job(queue, settings, lease, Event(), Mock())
        if not withdraw_midflight:
            # Work stopped after the item commit but before the whole-job receipt.
            queue.release(lease)
            lease = queue.claim(fresh_only=True, stages=("observations",))
            assert lease is not None
            assert entry._read_job(queue, settings, lease, Event(), Mock())
            queue.complete(lease, lambda _: None)
        assert provider_calls == [span]
        with connect() as conn:
            expected = 0 if withdraw_midflight else 1
            assert conn.execute(
                "SELECT count(*) FROM ops.observation WHERE evidence_id = %s", (evidence,),
            ).fetchone() == (expected,)
            assert conn.execute(
                "SELECT actual_usd FROM ops.job_provider_attempt WHERE job_id = %s", (lease.id,),
            ).fetchone() == (Decimal("0.12"),)
    finally:
        with connect() as conn:
            if lease:
                conn.execute("DELETE FROM ops.job_provider_attempt WHERE job_id = %s", (lease.id,))
                conn.execute("DELETE FROM ops.job_completion_receipt WHERE job_id = %s", (lease.id,))
            conn.execute("DELETE FROM ops.job WHERE work_piece_key = %s", (key,))
            conn.execute("DELETE FROM ops.evidence_item WHERE id = %s", (evidence,))
            conn.execute(
                """DELETE FROM ops.daily_spend d WHERE NOT EXISTS (
                   SELECT FROM ops.job_provider_attempt a WHERE a.spend_day = d.spend_day)"""
            )
