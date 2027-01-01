"""Measure recorded stage attempts against effective-dated expectations."""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from math import comb
from statistics import median

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

SQL_VERSION = "stage-conformance-v2"
MIN_COHORT_SIZE = 10
SECONDS_PER_DAY = Decimal(86400)
type Cohort = tuple[str, str | None, int | None, int | None]
type Coverage = dict[str, str | bool]
type Window = tuple[int, str, str, datetime, datetime, int | None, int]


@dataclass(frozen=True)
class StageEvent:
    id: int
    node_id: int
    occurred_at: datetime
    stage: str
    attempt: str
    connector: str
    coverage_scope: str
    phase: str
    product_type: str | None
    vendor_factory: int | None
    licensor: int | None
    expectation_id: int | None
    budget: Decimal | None
    subject_name: str
    subject_active: bool

    @property
    def cohort(self) -> Cohort:
        return (self.stage, self.product_type, self.vendor_factory, self.licensor)


@dataclass(frozen=True)
class Span:
    start: StageEvent
    finish: StageEvent | None
    budget: Decimal
    days: Decimal
    coverage: Coverage

    @property
    def excess(self) -> Decimal:
        return self.days - self.budget


def _days(duration: timedelta) -> Decimal:
    return Decimal(duration.days) + (
        Decimal(duration.seconds) + Decimal(duration.microseconds).scaleb(-6)
    ) / SECONDS_PER_DAY


def _coverage(windows: list[Window], start: datetime, end: datetime) -> Coverage:
    """Require continuous reconciled coverage of the entire observed interval."""
    reached: datetime | None = None
    for _, _, _, left, right, upstream, held in windows:
        if upstream is None or upstream != held or right < start:
            continue
        if left > (reached or start):
            break
        reached = max(reached or start, right)
        if reached >= end:
            break
    return {
        "start": start.date().isoformat(), "end": end.date().isoformat(),
        "complete": reached is not None and reached >= end,
    }


def _load_events(conn: Connection[TupleRow], cutoff: datetime) -> list[StageEvent]:
    return [
        StageEvent(*row)
        for row in conn.execute(
            """
            SELECT e.id, s.node_id, e.occurred_at,
                   ref->>'stage_name', ref->>'attempt_key', ref->>'connector',
                   ref->>'coverage_scope', ref->>'phase', ref->>'product_type',
                   (ref->>'vendor_factory')::bigint, (ref->>'licensor')::bigint, x.id, x.budget_days,
                   n.display_name, n.active
            FROM ops.event e JOIN ops.event_subject s ON s.event_id = e.id AND s.qualifier = 'subject'
            JOIN ops.node n ON n.id = s.node_id
            CROSS JOIN LATERAL (SELECT e.record_ref_json AS ref) AS src
            LEFT JOIN ops.expectation_version x
              ON ref->>'phase' = 'started' AND x.expectation_kind = 'plm.stage_duration'
             AND x.scope_key = ref->>'expectation_scope' AND x.stage_name = ref->>'stage_name'
             AND e.occurred_at >= x.valid_from AND e.occurred_at < coalesce(x.valid_to, 'infinity')
            WHERE e.basis = 'recorded' AND e.evidence_span_id IS NULL AND e.occurred_at <= %s
              AND ref->>'active' IS DISTINCT FROM 'false'
              AND ref->>'phase' IN ('started', 'completed', 'cancelled')
              AND ref->>'attempt_key' IS NOT NULL AND ref->>'stage_name' IS NOT NULL
              AND ref->>'connector' IS NOT NULL AND ref->>'coverage_scope' IS NOT NULL
            ORDER BY e.occurred_at, e.id, s.node_id
            """,
            (cutoff,),
        )
    ]


def _spans(
    events: list[StageEvent], windows: list[Window], cutoff: datetime
) -> tuple[list[Span], int]:
    by_attempt: dict[tuple[str, int, str, str], list[StageEvent]] = defaultdict(list)
    by_scope: dict[tuple[str, str], list[Window]] = defaultdict(list)
    for window in windows:
        by_scope[window[1], window[2]].append(window)
    for event in events:
        by_attempt[event.connector, event.node_id, event.stage, event.attempt].append(event)

    spans = []
    unresolved = 0
    for attempt in by_attempt.values():
        starts = [event for event in attempt if event.phase == "started"]
        if len(starts) != 1 or starts[0].budget is None:
            unresolved += 1
            continue
        start = starts[0]
        budget = start.budget
        assert budget is not None
        terminals = [event for event in attempt if event.phase != "started"]
        finish = terminals[0] if terminals else None
        if finish is not None and finish.occurred_at < start.occurred_at:
            unresolved += 1
            continue
        if finish is not None and finish.phase == "cancelled":
            continue
        if finish is None and not start.subject_active:
            continue
        left = start.occurred_at.astimezone(UTC)
        end = finish.occurred_at.astimezone(UTC) if finish else cutoff
        spans.append(Span(
            start, finish, budget, _days(end - left),
            _coverage(by_scope[start.connector, start.coverage_scope], left, end),
        ))
    return spans, unresolved


def _sign_test(values: list[Decimal]) -> Decimal:
    """One-sided exact binomial sign test, excluding durations equal to budget."""
    positives = sum(value > 0 for value in values)
    n = sum(value != 0 for value in values)
    if positives == 0:
        return Decimal(1)
    # Build successive binomial coefficients in one pass.
    coefficient = comb(n, positives)
    tail = coefficient
    for k in range(positives, n):
        coefficient = coefficient * (n - k) // (k + 1)
        tail += coefficient
    return Decimal(tail) / Decimal(2**n)


def _bh(p_values: list[Decimal]) -> list[Decimal]:
    adjusted = [Decimal(1)] * len(p_values)
    lowest = Decimal(1)
    order = sorted(range(len(p_values)), key=p_values.__getitem__)
    for rank, index in reversed(list(enumerate(order, start=1))):
        lowest = min(lowest, p_values[index] * len(order) / rank)
        adjusted[index] = lowest
    return adjusted


def _quartile(ordered: list[Decimal], fraction: Decimal) -> Decimal:
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    return ordered[lower] + (ordered[lower + 1] - ordered[lower]) * (position - lower)


def _combine_coverage(spans: list[Span]) -> Coverage:
    return {
        "start": min((str(span.coverage["start"]) for span in spans), default="unknown"),
        "end": max((str(span.coverage["end"]) for span in spans), default="unknown"),
        "complete": bool(spans) and all(span.coverage["complete"] for span in spans),
    }


def run_conformance(
    conn: Connection[TupleRow], cutoff_at: datetime, *, fdr: Decimal = Decimal("0.05")
) -> int:
    """Persist one reproducible calculation using the owning connection.

    Apply the budget effective at the start of the attempt. Rank closed cohorts
    by the sum of positive excess days. Missing completion counts as open only
    when the transition feed is reconciled through the cutoff.
    """
    if cutoff_at.utcoffset() is None or not fdr.is_finite() or not 0 < fdr <= 1:
        raise ValueError("a timezone-aware cutoff and FDR in (0, 1] are required")
    cutoff = cutoff_at.astimezone(UTC)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.master_spine_runner'))")
        events = _load_events(conn, cutoff)
        windows: list[Window] = list(conn.execute(
            """
            SELECT id, connector, scope_key, window_start, window_end, upstream_count, held_count
            FROM ops.coverage_window
            WHERE window_start <= %s
            ORDER BY connector, scope_key, window_start, window_end, measured_at, id
            """,
            (cutoff,),
        ))
        return _store_run(conn, cutoff, fdr, events, windows)


def replay_conformance(conn: Connection[TupleRow], run_id: int) -> int:
    """Recalculate solely from the cited run's versioned operands."""
    with conn.transaction():
        row = conn.execute("""
            SELECT cutoff_at, params_json, coverage_summary_json
            FROM ops.calc_run WHERE id = %s AND sql_version = %s AND calc_kind = 'stage_conformance'
            """, (run_id, SQL_VERSION)).fetchone()
        if row is None:
            raise ValueError("calculation has no supported operand receipt")
        cutoff, params, coverage = row
        events = [
            StageEvent(
                event[0], event[1], datetime.fromisoformat(event[2]), event[3], event[4],
                event[5], event[6], event[7], event[8], event[9], event[10], event[11],
                Decimal(event[12]) if event[12] is not None else None, event[13], event[14],
            )
            for event in params["event_operands"]
        ]
        windows: list[Window] = [
            (key, connector, scope, datetime.fromisoformat(start), datetime.fromisoformat(end), upstream, held)
            for key, connector, scope, start, end, upstream, held in coverage["window_operands"]
        ]
        return _store_run(conn, cutoff.astimezone(UTC), Decimal(params["fdr"]), events, windows)


def _store_run(
    conn: Connection[TupleRow], cutoff: datetime, fdr: Decimal, events: list[StageEvent],
    windows: list[Window],
) -> int:
    with conn.transaction():
        spans, unresolved = _spans(events, windows, cutoff)
        cohorts: dict[Cohort, list[Span]] = defaultdict(list)
        for span in spans:
            if span.finish is not None:
                cohorts[span.start.cohort].append(span)
        tested = [group for group in cohorts.values() if len(group) >= MIN_COHORT_SIZE]
        p_values = [_sign_test([span.excess for span in group]) for group in tested]
        q_values = _bh(p_values)
        params = {
            "fdr": str(fdr), "minimum_n": MIN_COHORT_SIZE, "cutoff_at": cutoff.isoformat(),
            "inclusion_filters": {
                "basis": "recorded", "requires_source_record": True, "include_inactive_revisions": False,
                "subject_qualifier": "subject", "phase": ["started", "completed", "cancelled"],
                "required_fields": ["attempt_key", "stage_name", "connector", "coverage_scope"],
                "expectation": "plm.stage_duration effective at attempt start",
                "open_requires_continuous_reconciled_coverage": True,
                "open_requires_active_subject": True,
                "cohort_dimensions": ["stage", "product_type", "vendor_factory", "licensor"],
            },
            "event_operands": [
                [e.id, e.node_id, e.occurred_at.astimezone(UTC).isoformat(),
                 e.stage, e.attempt, e.connector, e.coverage_scope, e.phase, e.product_type,
                 e.vendor_factory, e.licensor, e.expectation_id,
                 str(e.budget) if e.budget is not None else None, e.subject_name, e.subject_active]
                for e in events
            ],
        }
        summary = _combine_coverage(spans)
        run_coverage = {
            **summary,
            "complete": bool(summary["complete"]) and unresolved == 0,
            "unresolved_attempts": unresolved,
            "uncovered_attempts": sum(not span.coverage["complete"] for span in spans),
            "tested_cohorts": len(tested),
            "window_operands": [
                [key, connector, scope, start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat(),
                 upstream, held]
                for key, connector, scope, start, end, upstream, held in windows
            ],
        }
        digest = sha256(json.dumps(
            [params, run_coverage["window_operands"]], separators=(",", ":"), sort_keys=True,
        ).encode()).hexdigest()
        row = conn.execute(
            """
            INSERT INTO ops.calc_run
                (calc_kind, sql_version, params_json, cutoff_at, input_id_digest, coverage_summary_json)
            VALUES ('stage_conformance', %s, %s, %s, %s, %s) RETURNING id
            """,
            (SQL_VERSION, Jsonb(params), cutoff, digest, Jsonb(run_coverage)),
        ).fetchone()
        assert row is not None
        run_id: int = row[0]
        findings: list[tuple[object, ...]] = []
        for group, p_value, q_value in zip(tested, p_values, q_values, strict=True):
            excess = [span.excess for span in group]
            if q_value > fdr or median(excess) <= 0:
                continue
            stage = group[0].start.stage
            _, product_type, vendor_factory, licensor = group[0].start.cohort
            ordered = sorted(span.days for span in group)
            budgets = sorted({span.budget for span in group})
            findings.append((
                run_id, "stage_overrun_cohort", None, stage,
                Jsonb(dict(product_type=product_type, vendor_factory=vendor_factory, licensor=licensor)),
                len(group), budgets[0] if len(budgets) == 1 else None,
                median(ordered), _quartile(ordered, Decimal("0.75")) - _quartile(ordered, Decimal("0.25")),
                p_value, q_value, sum(max(Decimal(0), value) for value in excess),
                f"{stage} exceeded its budget across {len(group)} completed attempts.",
                Jsonb({"coverage": _combine_coverage(group), "budgets": [str(b) for b in budgets],
                       "start_event_ids": [span.start.id for span in group]}),
            ))
        for span in spans:
            start = span.start
            if span.finish is not None or span.excess <= 0 or not span.coverage["complete"]:
                continue
            findings.append((
                run_id, "open_stage_overdue", start.node_id, start.stage, Jsonb({}), 1,
                span.budget, span.days, None, None, None, span.excess,
                f"{start.stage} is overdue.",
                Jsonb({"coverage": span.coverage, "start_event_id": start.id,
                       "expectation_version_id": start.expectation_id, "subject_name": start.subject_name}),
            ))

        findings.sort(key=lambda finding: Decimal(str(finding[11])), reverse=True)
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO ops.finding
                    (calc_run_id, finding_kind, subject_node_id, stage_name, cohort_json, sample_size,
                     budget_days, median_actual_days, iqr_days, p_value, bh_q_value, total_days_lost,
                     summary, detail_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                findings,
            )
    return run_id
