"""Read-only formatters for Stage 4 answers using persisted calculation receipts."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.events_sync import APPROVAL_STAGES

type FindingKind = Literal["open_stage_overdue", "stage_overrun_cohort"]


@dataclass(frozen=True)
class StructuredAnswer:
    calc_run_id: int | None
    text: str


def _format(
    conn: Connection[TupleRow], kind: FindingKind, calc_run_id: int | None,
    stages: tuple[str, ...] | None, limit: int | None,
) -> StructuredAnswer:
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    rows = list(conn.execute(
        """
        WITH selected AS (
            SELECT id, coverage_summary_json FROM ops.calc_run
            WHERE calc_kind = 'stage_conformance' AND (%(run)s::bigint IS NULL OR id = %(run)s)
            ORDER BY cutoff_at DESC, id DESC LIMIT 1
        )
        SELECT r.id, coalesce(f.detail_json->'coverage', r.coverage_summary_json),
               f.sample_size, f.summary, f.total_days_lost, f.median_actual_days,
               coalesce(f.detail_json->>'subject_name', n.display_name)
        FROM selected r LEFT JOIN LATERAL (
            SELECT * FROM ops.finding WHERE calc_run_id = r.id AND finding_kind = %(kind)s
              AND (%(stages)s::text[] IS NULL OR stage_name = ANY(%(stages)s))
            ORDER BY total_days_lost DESC, id LIMIT %(limit)s
        ) f ON true
        LEFT JOIN ops.node n ON n.id = f.subject_node_id
        ORDER BY f.total_days_lost DESC, f.id
        """,
        {"run": calc_run_id, "kind": kind, "stages": list(stages) if stages else None, "limit": limit},
    ))
    if not rows:
        return StructuredAnswer(None, "Stage conformance has no calculated results.")
    lines = []
    for run_id, coverage, size, summary, days_lost, median_days, subject in rows:
        window = f"{coverage.get('start', 'unknown')} to {coverage.get('end', 'unknown')}"
        if not coverage.get("complete"):
            window += " (incomplete)"
        if summary is None:
            label = "overdue Samples or approvals" if kind == "open_stage_overdue" else "stage overruns"
            body = f"No {label} confirmed in this calculation."
        elif kind == "open_stage_overdue":
            subject_text = f" ({subject})" if subject else ""
            body = f"{summary.rstrip('.')}{subject_text} by {_days(days_lost)} days."
        else:
            body = f"{summary} Median {_days(median_days)} days. {_days(days_lost)} total days lost."
        lines.append(f"{body} [WORKED OUT — calc_run #{run_id}, n={size or 0}, coverage={window}]")
    return StructuredAnswer(rows[0][0], "\n".join(lines))


def _days(value: Decimal) -> str:
    return format(round(value, 2), "f").rstrip("0").rstrip(".") or "0"


def overdue_answer(conn: Connection[TupleRow], *, calc_run_id: int | None = None) -> StructuredAnswer:
    """Return confirmed overdue Samples and named approvals from the selected calculation."""
    return _format(
        conn, "open_stage_overdue", calc_run_id,
        ("Sample", "Group of Samples", "3D sampling", *APPROVAL_STAGES), None,
    )


def stage_variance_answer(
    conn: Connection[TupleRow], *, calc_run_id: int | None = None, limit: int = 5
) -> StructuredAnswer:
    """Return the stage cohorts ranked highest by total days lost."""
    return _format(conn, "stage_overrun_cohort", calc_run_id, None, limit)
