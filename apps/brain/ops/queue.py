"""ID-only work scheduling with fenced leases and durable paid-call reservations."""

import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from threading import Event
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.db import connect
from ops.triage import ModelProvenance

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_CUTOFF = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)
BACKFILL_TIER = 100
COLAB_MODES = ("colab_embedding", "colab_reranking")


def _identifier(value: object) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _validate_payload(payload: Mapping[str, object], work_piece_key: str, stage: str) -> None:
    for key, value in payload.items():
        match key:
            case "evidence_id" | "revision_id" | "node_id":
                valid = _identifier(value)
            case "batch_ids":
                valid = isinstance(value, list) and all(_identifier(item) for item in value)
            case "work_piece_key":
                valid = value == work_piece_key
            case "stage":
                valid = value == stage
            case "mode":
                valid = value in ("live", "backfill", *COLAB_MODES)
            case "cutoff_iso":
                valid = isinstance(value, str) and _CUTOFF.fullmatch(value) is not None
                if valid and isinstance(value, str):
                    datetime.fromisoformat(value)
            case _:
                valid = False
        if not valid:
            raise ValueError("job payload must contain only supported references")


@dataclass(frozen=True)
class JobLease:
    id: int
    work_piece_key: str
    stage: str
    input_fingerprint: str
    payload: Mapping[str, object]
    token: UUID
    expires_at: datetime


@dataclass(frozen=True)
class PaidResult[T]:
    value: T
    provenance: ModelProvenance
    usd: Decimal


@dataclass(frozen=True)
class Rejected:
    """The configured route definitely incurred no charge and has no pending request."""

    provenance: ModelProvenance


@dataclass(frozen=True)
class _Attempt:
    request_id: UUID
    configured_seat: str
    spend_day: date
    reserved_usd: Decimal


class RightsWithdrawn(RuntimeError):
    pass


class LeaseLost(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


class OutcomeUnknown(RuntimeError):
    pass


def _money(value: Decimal) -> None:
    if not value.is_finite() or value < 0:
        raise ValueError("USD must be finite and nonnegative")


def _check_lease(conn: Connection[TupleRow], lease: JobLease) -> None:
    if conn.execute(
        """SELECT 1 FROM ops.job WHERE id = %s AND lease_token = %s
           AND lease_expires_at > clock_timestamp() FOR UPDATE""",
        (lease.id, lease.token),
    ).fetchone() is None:
        raise LeaseLost("job lease is stale")


def _end(conn: Connection[TupleRow], lease: JobLease, status: str = "done") -> None:
    conn.execute(
        """UPDATE ops.job SET status = %s, lease_token = NULL, leased_at = NULL,
           lease_expires_at = NULL WHERE id = %s""",
        (status, lease.id),
    )


def enqueue_on_conn(
    conn: Connection[TupleRow],
    work_piece_key: str,
    stage: str,
    input_fingerprint: str,
    payload: Mapping[str, object],
    *,
    priority_tier: int = 0,
    deadline_urgency_score: int = 0,
) -> int | None:
    """Coalesce queued snapshots on an existing connection. A leased snapshot remains immutable."""
    if not _TOKEN.fullmatch(work_piece_key) or not _TOKEN.fullmatch(stage):
        raise ValueError("work piece and stage must be identifier tokens")
    if not _FINGERPRINT.fullmatch(input_fingerprint):
        raise ValueError("expected a lowercase SHA-256 input fingerprint")
    _validate_payload(payload, work_piece_key, stage)
    live = payload.get("mode", "live") == "live"
    if (live and not 0 <= priority_tier < BACKFILL_TIER) or (
        not live and priority_tier != BACKFILL_TIER
    ):
        raise ValueError("live jobs must outrank historical and Colab work")
    row = conn.execute(
        """INSERT INTO ops.job AS j
               (work_piece_key, stage, input_fingerprint, payload_json,
                priority_tier, deadline_urgency_score)
           SELECT %s, %s, %s, %s, %s, %s
           WHERE NOT EXISTS (
               SELECT FROM ops.job_completion_receipt
               WHERE (work_piece_key, stage, input_fingerprint) = (%s, %s, %s)
           ) AND NOT EXISTS (
               SELECT FROM ops.job WHERE status = 'leased'
               AND (work_piece_key, stage, input_fingerprint) = (%s, %s, %s)
           )
           ON CONFLICT (work_piece_key, stage) WHERE status = 'queued' DO UPDATE
           SET input_fingerprint = EXCLUDED.input_fingerprint,
               payload_json = EXCLUDED.payload_json,
               priority_tier = LEAST(j.priority_tier, EXCLUDED.priority_tier),
               deadline_urgency_score = GREATEST(j.deadline_urgency_score,
                                                 EXCLUDED.deadline_urgency_score)
           WHERE NOT (j.priority_tier < %s AND EXCLUDED.priority_tier = %s)
           RETURNING id""",
        (work_piece_key, stage, input_fingerprint, Jsonb(dict(payload)), priority_tier,
         deadline_urgency_score, work_piece_key, stage, input_fingerprint,
         work_piece_key, stage, input_fingerprint, BACKFILL_TIER, BACKFILL_TIER),
    ).fetchone()
    return int(row[0]) if row else None


class Queue:
    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn

    def enqueue(
        self, work_piece_key: str, stage: str, input_fingerprint: str,
        payload: Mapping[str, object], *, priority_tier: int = 0,
        deadline_urgency_score: int = 0,
    ) -> int | None:
        """Coalesce queued snapshots. A leased snapshot remains immutable."""
        with connect(self.dsn) as conn:
            return enqueue_on_conn(
                conn,
                work_piece_key,
                stage,
                input_fingerprint,
                payload,
                priority_tier=priority_tier,
                deadline_urgency_score=deadline_urgency_score,
            )

    def claim(
        self, *, lease_seconds: int = 900, colab: bool = False, fresh_only: bool = False,
        stages: Sequence[str] | None = None,
    ) -> JobLease | None:
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 900:
            raise ValueError("lease_seconds must be between 1 and 900")
        token = uuid4()
        allowed_stages = list(stages) if stages is not None else None
        with connect(self.dsn) as conn:
            row = conn.execute(
                """WITH candidate AS (
                       SELECT j.id FROM ops.job j
                       WHERE (COALESCE(j.payload_json ->> 'mode', 'live') = ANY(%s)) = %s
                         AND (NOT %s OR j.priority_tier < %s)
                         AND (%s::text[] IS NULL OR j.stage = ANY(%s))
                         AND (j.status = 'leased' AND j.lease_expires_at <= clock_timestamp()
                           OR j.status = 'queued' AND NOT EXISTS (
                               SELECT FROM ops.job active WHERE active.status = 'leased'
                               AND (active.work_piece_key, active.stage) = (j.work_piece_key, j.stage)
                           ))
                       ORDER BY j.priority_tier, j.deadline_urgency_score DESC, j.created_at, j.id
                       FOR UPDATE OF j SKIP LOCKED LIMIT 1
                   ), tick AS MATERIALIZED (SELECT clock_timestamp() AS now)
                   UPDATE ops.job j SET status = 'leased', lease_token = %s,
                       leased_at = tick.now, lease_expires_at = tick.now + %s * interval '1 second'
                   FROM candidate, tick WHERE j.id = candidate.id
                   RETURNING j.id, j.work_piece_key, j.stage, j.input_fingerprint,
                             j.payload_json, j.lease_expires_at""",
                (list(COLAB_MODES), colab, fresh_only, BACKFILL_TIER, allowed_stages, allowed_stages, token, lease_seconds),
            ).fetchone()
            return JobLease(row[0], row[1], row[2], row[3], row[4], token, row[5]) if row else None

    def release(self, lease: JobLease) -> None:
        """Make interrupted work claimable immediately without colliding with a newer snapshot."""
        with connect(self.dsn) as conn:
            _check_lease(conn, lease)
            conn.execute(
                "UPDATE ops.job SET lease_expires_at = clock_timestamp() "
                "WHERE id = %s AND leased_at < clock_timestamp()",
                (lease.id,),
            )

    def fail(self, lease: JobLease) -> None:
        with connect(self.dsn) as conn:
            _check_lease(conn, lease)
            _end(conn, lease, "failed")

    def complete(
        self, lease: JobLease, apply: Callable[[Connection[TupleRow]], None],
    ) -> None:
        """Commit local work and its receipt together (no provider call)."""
        with connect(self.dsn) as conn:
            _check_lease(conn, lease)
            if conn.execute(
                """SELECT 1 FROM ops.job_provider_attempt WHERE job_id = %s AND NOT EXISTS (
                    SELECT 1 FROM ops.job_checkpoint WHERE job_id = %s)""", (lease.id, lease.id),
            ).fetchone() is not None:
                raise ValueError("paid work must complete through run_paid")
            if self._record_completion(conn, lease, None):
                if lease.stage == "observations":
                    check_rights(conn, lease, lock=True)
                apply(conn)
            _end(conn, lease)

    @staticmethod
    def _record_completion(
        conn: Connection[TupleRow], lease: JobLease, provenance: ModelProvenance | None,
    ) -> bool:
        return conn.execute(
            """INSERT INTO ops.job_completion_receipt
                   (work_piece_key, stage, input_fingerprint, job_id, model_seat, host)
               SELECT work_piece_key, stage, input_fingerprint, id, %s, %s
               FROM ops.job WHERE id = %s ON CONFLICT DO NOTHING RETURNING job_id""",
            (provenance.model_seat if provenance else None, provenance.host if provenance else None,
             lease.id),
        ).fetchone() is not None

    @staticmethod
    def _reserve(
        conn: Connection[TupleRow], job_id: int, seat: str, ceiling: Decimal, cost: Decimal,
    ) -> _Attempt:
        request_id = uuid4()
        row = conn.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/New_York')::date").fetchone()
        assert row is not None
        spend_day: date = row[0]
        conn.execute(
            """INSERT INTO ops.daily_spend (spend_day, ceiling_usd) VALUES (%s, %s)
               ON CONFLICT (spend_day) DO NOTHING""",
            (spend_day, ceiling),
        )
        if conn.execute(
            """UPDATE ops.daily_spend SET committed_usd = committed_usd + %s
               WHERE spend_day = %s AND committed_usd + %s <= LEAST(ceiling_usd, %s)
               RETURNING spend_day""",
            (cost, spend_day, cost, ceiling),
        ).fetchone() is None:
            raise BudgetExceeded("paid attempt would exceed the daily USD ceiling")
        conn.execute(
            """INSERT INTO ops.job_provider_attempt
                   (request_id, job_id, configured_seat, spend_day, reserved_usd)
               VALUES (%s, %s, %s, %s, %s)""",
            (request_id, job_id, seat, spend_day, cost),
        )
        return _Attempt(request_id, seat, spend_day, cost)

    @staticmethod
    def reserve_verification(
        conn: Connection[TupleRow], seat: str, ceiling: Decimal, maximum: Decimal,
    ) -> tuple[int, _Attempt]:
        # A synchronous check is never claimable by a consumer. Only a known
        # result promotes it to done. A crash leaves its reservation intact.
        key = uuid4().hex
        row = conn.execute(
            """INSERT INTO ops.job (work_piece_key, stage, input_fingerprint,
                                    priority_tier, deadline_urgency_score, status)
               VALUES (%s, %s, %s, 0, 0, 'failed') RETURNING id""",
            (key, seat, key + uuid4().hex),
        ).fetchone()
        assert row is not None
        return row[0], Queue._reserve(conn, row[0], seat, ceiling, maximum)

    def begin_item(
        self, lease: JobLease, span_id: int, seat: str, ceiling: Decimal, maximum: Decimal,
    ) -> tuple[_Attempt, int] | None:
        with connect(self.dsn) as conn:
            _check_lease(conn, lease)
            version = check_rights(conn, lease, lock=True, span_id=span_id)
            state = conn.execute(
                """SELECT c.outcome FROM ops.job_checkpoint c JOIN ops.job j ON j.id = c.job_id
                   WHERE (j.work_piece_key, j.stage, j.input_fingerprint) = (%s, %s, %s)
                     AND c.span_id = %s ORDER BY j.id LIMIT 1""",
                (lease.work_piece_key, lease.stage, lease.input_fingerprint, span_id),
            ).fetchone()
            if state:
                if state[0] == "dispatching":
                    raise OutcomeUnknown("checkpoint has an unresolved paid request")
                return None
            attempt = self._reserve(conn, lease.id, f"{seat}:{span_id}:{uuid4().hex}", ceiling, maximum)
            conn.execute(
                "INSERT INTO ops.job_checkpoint (job_id, span_id, outcome) VALUES (%s, %s, 'dispatching')",
                (lease.id, span_id),
            )
            return attempt, version

    def record_interrupted_item(
        self, lease: JobLease, span_id: int, attempt: _Attempt, cost: Decimal, *, rejected: bool,
    ) -> None:
        """Reconcile known billed replies. Release the reservation only on a definite rejection."""
        _money(cost)
        with connect(self.dsn) as conn:
            _check_lease(conn, lease)
            if rejected and cost == 0:
                conn.execute(
                    "DELETE FROM ops.job_checkpoint WHERE job_id = %s AND span_id = %s",
                    (lease.id, span_id),
                )
                conn.execute("DELETE FROM ops.job_provider_attempt WHERE request_id = %s", (attempt.request_id,))
                conn.execute(
                    "UPDATE ops.daily_spend SET committed_usd = committed_usd - %s WHERE spend_day = %s",
                    (attempt.reserved_usd, attempt.spend_day),
                )
            elif cost:
                conn.execute(
                    "UPDATE ops.job_provider_attempt SET actual_usd = %s WHERE request_id = %s",
                    (cost, attempt.request_id),
                )

    def finish_item(
        self, lease: JobLease, span_id: int, attempt: _Attempt, version: int,
        cost: Decimal, model: ModelProvenance, apply: Callable[[Connection[TupleRow]], bool],
        *, keep_reservation: bool = False,
    ) -> bool:
        _money(cost)
        with connect(self.dsn) as conn:
            _check_lease(conn, lease)
            try:
                valid = check_rights(conn, lease, lock=True, span_id=span_id) == version
            except RightsWithdrawn:
                valid = False
            retry = valid and not apply(conn)
            self.settle(conn, attempt, cost, model, keep_reservation=keep_reservation)
            if retry:
                # Retain the charge, but allow a new read of the changed input.
                conn.execute(
                    "DELETE FROM ops.job_checkpoint WHERE job_id = %s AND span_id = %s",
                    (lease.id, span_id),
                )
                return False
            conn.execute(
                "UPDATE ops.job_checkpoint SET outcome = %s WHERE job_id = %s AND span_id = %s",
                ("done" if valid else "withdrawn", lease.id, span_id),
            )

            return True

    @staticmethod
    def settle(
        conn: Connection[TupleRow], attempt: _Attempt, cost: Decimal, model: ModelProvenance,
        *, keep_reservation: bool,
    ) -> None:
        _money(cost)
        conn.execute(
            """UPDATE ops.job_provider_attempt SET status = 'completed',
               model_seat = %s, host = %s, actual_usd = %s WHERE request_id = %s""",
            (model.model_seat, model.host, cost, attempt.request_id),
        )
        if not keep_reservation:
            conn.execute(
                """UPDATE ops.daily_spend
                   SET committed_usd = LEAST(ceiling_usd, committed_usd - %s + %s)
                   WHERE spend_day = %s""",
                (attempt.reserved_usd, cost, attempt.spend_day),
            )

    def run_paid[T](
        self, lease: JobLease, *, seats: Sequence[str], ceiling_usd: Decimal,
        max_cost_usd: Callable[[str], Decimal],
        dispatch: Callable[[JobLease, str, UUID, Decimal], PaidResult[T] | Rejected],
        recover: Callable[[str, UUID], PaidResult[T] | Rejected | None],
        apply: Callable[[Connection[TupleRow], T], None],
    ) -> bool:
        """Run configured seats in order. Return true for a completed fingerprint.

        Dispatch must enforce the reserved maximum and return Rejected only for
        a definitive zero-charge failure. Recover is a read-only lookup of the
        original request/result. A timeout, crash, or missing lookup never
        authorizes a fresh paid call. Apply writes derived rows in the receipt
        transaction and must not perform external side effects.
        """
        _money(ceiling_usd)
        chain = tuple(dict.fromkeys(seats))
        if not chain or any(not seat.strip() for seat in chain):
            raise ValueError("at least one configured seat is required")
        rights_version: int | None = None
        while True:
            with connect(self.dsn) as conn:
                _check_lease(conn, lease)
                if conn.execute(
                    """SELECT 1 FROM ops.job_completion_receipt r JOIN ops.job j
                       USING (work_piece_key, stage, input_fingerprint) WHERE j.id = %s""",
                    (lease.id,),
                ).fetchone():
                    _end(conn, lease)
                    return True
                attempts = conn.execute(
                    """SELECT request_id, configured_seat, spend_day, reserved_usd, status
                       FROM ops.job_provider_attempt WHERE job_id = %s""",
                    (lease.id,),
                ).fetchall()
                pending = next((row for row in attempts if row[4] == "pending"), None)
                if pending is None:
                    tried = {row[1] for row in attempts}
                    seat = next((name for name in chain if name not in tried), None)
                    if seat is None:
                        _end(conn, lease, "failed")
                        return False
                    maximum = max_cost_usd(seat)
                    _money(maximum)
                    if lease.stage == "observations":
                        check_rights(conn, lease, lock=False)
                    attempt = self._reserve(conn, lease.id, seat, ceiling_usd, maximum)
                else:
                    attempt = _Attempt(*pending[:4])
            result: PaidResult[T] | Rejected | None
            if lease.stage == "observations":
                with connect(self.dsn) as conn:
                    _check_lease(conn, lease)
                    rights_version = check_rights(conn, lease, lock=False)
            if pending is None:
                result = dispatch(lease, attempt.configured_seat, attempt.request_id,
                                  attempt.reserved_usd)
            else:
                result = recover(attempt.configured_seat, attempt.request_id)
            if result is None:
                raise OutcomeUnknown("paid request outcome is unresolved")
            cost = result.usd if isinstance(result, PaidResult) else Decimal(0)
            _money(cost)
            if cost > attempt.reserved_usd:
                raise ValueError("provider exceeded its reserved maximum")
            success = isinstance(result, PaidResult)
            with connect(self.dsn) as conn:
                _check_lease(conn, lease)
                updated = conn.execute(
                    """UPDATE ops.job_provider_attempt SET status = %s, model_seat = %s, host = %s, actual_usd = %s
                       WHERE request_id = %s AND status = 'pending' RETURNING request_id""",
                    ("completed" if success else "rejected", result.provenance.model_seat,
                     result.provenance.host, cost, attempt.request_id),
                ).fetchone()
                if updated is None:
                    raise LeaseLost("provider attempt already settled")
                conn.execute(
                    """UPDATE ops.daily_spend SET committed_usd = committed_usd - %s + %s
                       WHERE spend_day = %s""",
                    (attempt.reserved_usd, cost, attempt.spend_day),
                )
                if isinstance(result, PaidResult):
                    try:
                        if (lease.stage == "observations"
                                and check_rights(conn, lease, lock=True) != rights_version):
                            raise RightsWithdrawn("rights changed during provider dispatch")
                    except RightsWithdrawn:
                        _end(conn, lease, "failed")
                        return False
                    if self._record_completion(conn, lease, result.provenance):
                        apply(conn, result.value)
                    _end(conn, lease)
                    return True

def check_rights(
    conn: Connection[TupleRow], lease: JobLease, *, lock: bool, span_id: int | None = None,
) -> int:
    """Use the evidence predicate and fence commits against concurrent withdrawal."""
    if lock:
        conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton FOR SHARE")
    revision = lease.payload.get("revision_id")
    revisions = [revision] if revision is not None else lease.payload.get("batch_ids", [])
    evidence = lease.payload.get("evidence_id")
    # Colab batch IDs belong to the offload adapter, rather than to evidence revisions.
    if lease.payload.get("mode") in COLAB_MODES:
        revisions = []
    row = conn.execute(
        """SELECT rights_version,
               (%s::bigint IS NULL OR EXISTS (
                    SELECT FROM ops.evidence_access(%s, NULL) WHERE usable_for_reasoning)),
               NOT EXISTS (
                   SELECT FROM unnest(%s::bigint[]) requested(id)
                   LEFT JOIN ops.evidence_revision r USING (id)
                   WHERE r.id IS NULL OR r.erased_at IS NOT NULL
                      OR (%s::bigint IS NOT NULL AND r.evidence_id <> %s)
                      OR NOT EXISTS (SELECT FROM ops.evidence_access(r.evidence_id, NULL)
                                     WHERE usable_for_reasoning)
               ),
               (%s::bigint IS NULL OR EXISTS (
                   SELECT FROM ops.readable_obligation_span WHERE id = %s))
           FROM ops.privacy_state WHERE singleton""",
        (evidence, evidence, revisions, evidence, evidence, span_id, span_id),
    ).fetchone()
    if row is None or not all(row[1:]):
        raise RightsWithdrawn("job evidence is unavailable")
    return int(row[0])


def heartbeat(
    conn: Connection[TupleRow], instance: UUID, lane: str,
) -> None:
    conn.execute(
        """INSERT INTO ops.worker_heartbeat (instance, lane, image_sha) VALUES (%s, %s, %s)
           ON CONFLICT (instance, lane) DO UPDATE SET checked_at = clock_timestamp()""",
        (instance, lane, os.getenv('ORACLE_IMAGE_SHA', '')),
    )


def worker_ready(conn: Connection[TupleRow], instance: UUID) -> bool:
    row = conn.execute(
        """SELECT count(*) = 2 FROM ops.worker_heartbeat
           WHERE instance = %s AND checked_at >= clock_timestamp() - interval '90 seconds'""",
        (instance,),
    ).fetchone()
    return row is not None and bool(row[0])


def consume(
    queue: Queue, stop: Event, instance: UUID, lane: str,
    run: Callable[[JobLease, Event, Callable[[], None]], bool],
) -> None:
    """A dedicated fresh lane never claims historical work."""
    logger = logging.getLogger(__name__)

    def tick() -> None:
        with connect(queue.dsn) as conn:
            heartbeat(conn, instance, lane)

    while not stop.is_set():
        lease = None
        try:
            lease = queue.claim(fresh_only=lane == "fresh", stages=("observations",))
            tick()
            if lease is None:
                stop.wait(2)
                continue
            finished = run(lease, stop, tick)
            if finished:
                queue.complete(lease, lambda _conn: None)
            else:
                queue.release(lease)
        except (RightsWithdrawn, OutcomeUnknown) as exc:
            if lease is not None:
                try:
                    queue.fail(lease)
                except LeaseLost:
                    pass
            logger.warning("Operational job stopped: %s", type(exc).__name__)
        except Exception as exc:
            logger.warning("Operational queue %s: %s", lane, type(exc).__name__)
            stop.wait(5)
