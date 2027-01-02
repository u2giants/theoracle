"""Stage 8 queue invariants against disposable PostgreSQL."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import Connection, errors, sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.backfill import Backfill, BlindTrial, HistoricalSnapshot
from ops.db import connect
from ops.migrate import SQL_DIR, migrate
from ops.queue import (
    BACKFILL_TIER,
    BudgetExceeded,
    JobLease,
    LeaseLost,
    OutcomeUnknown,
    PaidResult,
    Queue,
    Rejected,
)
from ops.triage import ModelProvenance


# Override the legacy autouse fixtures here. They migrate and truncate the
# application DSN before a queue test could isolate its own connections.
@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    pass


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    pass


@pytest.fixture
def ops_dsn() -> Iterator[str]:
    base = os.getenv("BRAIN_TEST_DATABASE_URL") or os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not base:
        pytest.skip("no PostgreSQL server configured")
    yield from _disposable_database(base)


def _disposable_database(base: str) -> Iterator[str]:
    name = f"oracle_queue_{uuid4().hex}"
    dsn = make_conninfo(base, dbname=name)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with connect(dsn) as conn:
                if conn.execute("SELECT current_database()").fetchone() != (name,):
                    pytest.fail("queue connections must target the disposable database")
            migrate(dsn)
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def test_queue_refuses_redirected_database() -> None:
    with (
        patch("psycopg.connect") as connect_db,
        patch(f"{__name__}.migrate") as migrate_db,
    ):
        conn = connect_db.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = ("application",)
        with pytest.raises(pytest.fail.Exception, match="disposable database"):
            next(_disposable_database("dbname=application"))
        migrate_db.assert_not_called()
        assert connect_db.call_args.args[0].startswith("dbname=oracle_queue_")


@pytest.fixture
def queue(ops_dsn: str) -> Queue:
    return Queue(ops_dsn)


def test_burst_priority_skip_locked_and_followup(queue: Queue, ops_dsn: str) -> None:
    queue.enqueue("bulk", "read", "a" * 64, {"mode": "backfill"}, priority_tier=BACKFILL_TIER)
    quiet = queue.enqueue("quiet", "read", "b" * 64, {})
    urgent = queue.enqueue("urgent", "read", "c" * 64, {"revision_id": 1})
    assert queue.enqueue(
        "urgent", "read", "d" * 64, {"revision_id": 2}, deadline_urgency_score=50,
    ) == urgent
    with connect(ops_dsn) as conn:
        conn.execute("SELECT id FROM ops.job WHERE id = %s FOR UPDATE", (urgent,))
        unlocked = queue.claim()
        assert unlocked is not None and unlocked.id == quiet
        queue.complete(unlocked, lambda _: None)
    lease = queue.claim(lease_seconds=900)
    assert lease is not None and lease.id == urgent and lease.payload == {"revision_id": 2}
    assert lease.input_fingerprint == "d" * 64
    followup = queue.enqueue("urgent", "read", "e" * 64, {"revision_id": 3})
    assert queue.enqueue("urgent", "read", "d" * 64, {"revision_id": 2}) is None
    bulk = queue.claim()
    assert bulk is not None and bulk.work_piece_key == "bulk"
    queue.complete(lease, lambda _: None)
    next_lease = queue.claim()
    assert next_lease is not None and next_lease.id == followup
    assert next_lease.input_fingerprint == "e" * 64


@pytest.mark.parametrize("payload", [
    {"body": "raw prose"}, {"quote": "raw prose"}, {"evidence_id": "raw prose"},
    {"batch_ids": [1, {"node_id": 1, "text": "raw prose"}]}, {"mode": "raw prose"},
    {"cutoff_iso": "raw prose"}, {"stage": "raw prose"}, {"node_id": True},
    {"revision_id": 2**63},
])
def test_payload_guards(queue: Queue, ops_dsn: str, payload: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        queue.enqueue("fixture", "read", "a" * 64, payload)
    with pytest.raises(errors.CheckViolation), connect(ops_dsn) as conn:
        conn.execute(
            """INSERT INTO ops.job
                   (work_piece_key, stage, input_fingerprint, payload_json,
                    priority_tier, deadline_urgency_score)
               VALUES ('fixture', 'read', %s, %s, 0, 0)""",
            ("a" * 64, Jsonb(payload)),
        )


@pytest.mark.parametrize("seconds", [0, 901, 1801])
def test_invalid_lease(queue: Queue, ops_dsn: str, seconds: int) -> None:
    queue.enqueue("fixture", "read", "a" * 64, {})
    with pytest.raises(ValueError):
        queue.claim(lease_seconds=seconds)
    with pytest.raises(errors.CheckViolation), connect(ops_dsn) as conn:
        conn.execute(
            """UPDATE ops.job SET status = 'leased', lease_token = gen_random_uuid(),
                   leased_at = now(), lease_expires_at = now() + %s * interval '1 second'""",
            (seconds,),
        )


def _expire(dsn: str, job: JobLease) -> None:
    with connect(dsn) as conn:
        conn.execute(
            """UPDATE ops.job SET leased_at = now() - interval '2 minutes',
                   lease_expires_at = now() - interval '1 minute' WHERE id = %s""",
            (job.id,),
        )


def test_crash_after_provider_before_receipt(queue: Queue, ops_dsn: str) -> None:
    queue.enqueue("fixture", "read", "a" * 64, {"evidence_id": 1})
    lease = queue.claim()
    assert lease is not None
    calls: dict[UUID, PaidResult[int]] = {}
    outputs = []

    def dispatch(_job: JobLease, seat: str, request: UUID, _maximum: Decimal) -> PaidResult[int]:
        calls[request] = PaidResult(42, ModelProvenance(seat, "actual host"), Decimal("0.30"))
        raise TimeoutError("simulated crash after billing")

    def apply(_conn: Connection[TupleRow], value: int) -> None:
        outputs.append(value)

    def run(job: JobLease, *, recover: bool) -> bool:
        return queue.run_paid(
            job, seats=("first", "second"), ceiling_usd=Decimal(1),
            max_cost_usd=lambda _: Decimal("0.50"), dispatch=dispatch,
            recover=lambda _, request: calls.get(request) if recover else None, apply=apply,
        )

    with pytest.raises(TimeoutError):
        run(lease, recover=False)
    _expire(ops_dsn, lease)
    recovered = queue.claim()
    assert recovered is not None and recovered.id == lease.id and recovered.token != lease.token
    with pytest.raises(LeaseLost):
        run(lease, recover=True)
    with pytest.raises(OutcomeUnknown):
        run(recovered, recover=False)
    assert run(recovered, recover=True)
    assert len(calls) == 1 and outputs == [42]
    assert queue.enqueue("fixture", "read", "a" * 64, {"evidence_id": 1}) is None
    with connect(ops_dsn) as conn:
        assert conn.execute("SELECT committed_usd FROM ops.daily_spend").fetchone() == (
            Decimal("0.30"),
        )
        assert conn.execute(
            "SELECT model_seat, host FROM ops.job_completion_receipt",
        ).fetchone() == ("first", "actual host")


def test_fallback_restarts_and_budget_counts_actual_spend(queue: Queue, ops_dsn: str) -> None:
    routes = []

    def dispatch(
        job: JobLease, seat: str, _request: UUID, _maximum: Decimal,
    ) -> PaidResult[int] | Rejected:
        routes.append(seat)
        if job.work_piece_key == "first" and seat == "preferred":
            return Rejected(ModelProvenance(seat, "unavailable host"))
        return PaidResult(7, ModelProvenance(seat, f"{seat} host"), Decimal("0.30"))

    def run(job: JobLease) -> bool:
        return queue.run_paid(
            job, seats=("preferred", "fallback"), ceiling_usd=Decimal(1),
            max_cost_usd=lambda _: Decimal("0.60"), dispatch=dispatch,
            recover=lambda *_: None, apply=lambda *_: None,
        )

    for key in ("first", "second", "budget"):
        queue.enqueue(key, "read", "a" * 64, {})
    first, second, budget = (queue.claim() for _ in range(3))
    assert first is not None and second is not None and budget is not None
    assert run(first) and run(second)
    with pytest.raises(BudgetExceeded):
        run(budget)
    assert routes == ["preferred", "fallback", "preferred"]
    with connect(ops_dsn) as conn:
        assert conn.execute(
            "SELECT status, model_seat, host FROM ops.job_provider_attempt ORDER BY job_id, status",
        ).fetchall() == [
            ("completed", "fallback", "fallback host"), ("rejected", "preferred", "unavailable host"),
            ("completed", "preferred", "preferred host"),
        ]


@pytest.mark.parametrize("trial", [
    BlindTrial(14, 10, .85, .80, 0, 0),
    BlindTrial(15, 9, .85, .80, 0, 0),
    BlindTrial(15, 10, .84, .80, 0, 0),
    BlindTrial(15, 10, .85, .79, 0, 0),
    BlindTrial(15, 10, .85, .80, 1, 0),
    BlindTrial(15, 10, .85, .80, 0, 1),
])
def test_roi_requires_all_thresholds(trial: BlindTrial) -> None:
    assert trial.decide() == "arm_c_forward_only"


def test_requested_backfill_cannot_override_recorded_trial() -> None:
    queue = Mock(spec=Queue)
    now = datetime.now(UTC)
    backfill = Backfill(queue, "arm_b_full_backfill", now, prepaid_colab=True)
    assert backfill.enqueue([HistoricalSnapshot("recent", 1, (1,), "a" * 64, now, True)]) == []
    assert backfill.emit_colab("batch", "embedding", (1,), input_fingerprint="a", approved=True) is None
    queue.enqueue.assert_not_called()


def test_backfill_scope_and_opt_in_colab(queue: Queue, monkeypatch: pytest.MonkeyPatch) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=30)
    old = cutoff - timedelta(days=1)
    candidates = [
        HistoricalSnapshot("recent", 1, (1,), "a" * 64, cutoff, True),
        HistoricalSnapshot("active", 2, (2,), "a" * 64, old, True, active=True),
        HistoricalSnapshot("inactive", 3, (3,), "a" * 64, old, True),
        HistoricalSnapshot("non-operational", 4, (4,), "a" * 64, cutoff, False),
    ]
    assert Backfill(queue, "arm_c_forward_only", cutoff).enqueue(candidates) == []
    decision = BlindTrial(15, 10, .85, .80, 0, 0).decide()
    assert decision == "arm_b_full_backfill"
    monkeypatch.setattr("ops.backfill.RECORDED_DECISION", decision)
    backfill = Backfill(queue, decision, cutoff, prepaid_colab=True)
    assert len(backfill.enqueue(candidates)) == 2
    assert backfill.emit_colab("test-batch", "embedding", (1,), input_fingerprint="a", approved=False) is None
    batch_id = backfill.emit_colab("test-batch", "embedding", (1,), input_fingerprint="a", approved=True)
    assert batch_id is not None
    claimed = []
    for _ in range(2):
        lease = queue.claim()
        assert lease is not None
        claimed.append(lease.work_piece_key)
    assert claimed == ["recent", "active"] and queue.claim() is None
    batch = queue.claim(colab=True)
    assert batch is not None and batch.id == batch_id and batch.payload["batch_ids"] == [1]


def test_migrate_preserves_legacy_and_decommission_is_opt_in(ops_dsn: str) -> None:
    with connect(ops_dsn) as conn:
        conn.execute("CREATE SCHEMA IF NOT EXISTS cmap")
        exists = conn.execute("SELECT to_regclass('cmap.entity') IS NOT NULL").fetchone() == (True,)
        if not exists:
            conn.execute("CREATE TABLE cmap.entity (id bigint)")
    try:
        migrate(ops_dsn, replay_all=True)
        with connect(ops_dsn) as conn:
            assert conn.execute("SELECT to_regclass('cmap.entity') IS NOT NULL").fetchone() == (True,)
            assert conn.execute(
                "SELECT count(*) FROM ops.schema_file WHERE name LIKE '010_drop_retired%'",
            ).fetchone() == (0,)
    finally:
        if not exists:
            with connect(ops_dsn) as conn:
                conn.execute("DROP TABLE cmap.entity")
    assert (SQL_DIR / "decommission" / "010_drop_retired_cmap_graphrag.sql").is_file()
