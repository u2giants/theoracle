"""After a recommendation is carried out: did the problem get smaller? (#520 I3)

Marking a recommendation as done schedules checks after 30, 60 and 90 days.
Each check compares equal periods before and after that day. It counts only
sources of the linked weak point, by the day they are about, never by the day
Oracle read them. Too little evidence gives "unknown", never a guess.

When a stored number is linked (#520 J3), it decides instead: whole months
before against whole months after, leaving out the month of the change itself.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from psycopg.types.json import Json

from brain.db import LIVE_SOURCE_SQL, get_pool
from brain.metrics import load_metrics, month_name, monthly, plain
from brain.visibility import written_from_visible_sql

CHECK_DAYS = (30, 60, 90)
MIN_EVIDENCE = 4  # sources in both periods together
CLEAR_CHANGE = 0.3  # share by which the count must move to mean anything
CLEAR_NUMBER_CHANGE = 0.05  # the same for a stored number, which is not a sample


def card_shown_sql(alias: str, employee_id: str | None = None) -> tuple[str, list[Any]]:
    """True while this employee may read every source a recommendation came from.

    A card whose sources are not known is shown to nobody (#2263). Hiding never
    changes its status, so it returns when its sources can be read again.
    """
    shown, params = written_from_visible_sql(alias, employee_id)
    return f"(cardinality({alias}.source_ids) > 0 AND {shown})", params


def record_status(
    conn: Any,
    rec_id: str,
    status: str,
    *,
    note: str | None = None,
    by: str | None = None,
    owner: str | None = None,
    target_date: date | None = None,
) -> bool:
    """Set the status, keep its history and schedule the checks. No commit."""
    row = conn.execute(
        "UPDATE cmap.recommendation SET status = %(status)s, "
        "owner = COALESCE(%(owner)s, owner), "
        "target_date = COALESCE(%(target)s, target_date), "
        "decision_note = COALESCE(%(note)s, decision_note), "
        "decided_by = CASE WHEN %(decides)s THEN %(by)s::uuid ELSE decided_by END, "
        "decided_at = CASE WHEN %(decides)s THEN now() ELSE decided_at END, "
        "implemented_at = CASE %(status)s "
        "  WHEN 'implemented' THEN COALESCE(implemented_at, now()) "
        "  WHEN 'measured' THEN implemented_at END "
        "WHERE id = %(id)s RETURNING implemented_at",
        {
            "status": status,
            "decides": status in ("accepted", "rejected"),
            "owner": owner,
            "target": target_date,
            # Oracle's own result is history, not the decision's reason.
            "note": note if by else None,
            "by": by,
            "id": rec_id,
        },
    ).fetchone()
    if row is None:
        return False
    conn.execute(
        "INSERT INTO cmap.recommendation_event (recommendation_id, status, note, changed_by) "
        "VALUES (%s, %s, %s, %s)",
        (rec_id, status, note, by),
    )
    if row[0] is None:
        # Not carried out after all: checks of an earlier "done" mean nothing.
        conn.execute(
            "DELETE FROM cmap.recommendation_check WHERE recommendation_id = %s", (rec_id,)
        )
    elif status == "implemented":
        for days in CHECK_DAYS:
            conn.execute(
                "INSERT INTO cmap.recommendation_check (recommendation_id, after_days, due_at, measured) "
                "SELECT r.id, %s, %s, to_jsonb(i.source_ids) FROM cmap.recommendation r "
                "LEFT JOIN cmap.insight i ON i.id = r.insight_id WHERE r.id = %s "
                "ON CONFLICT (recommendation_id, after_days) DO NOTHING",
                (days, row[0] + timedelta(days=days), rec_id),
            )
    return True


def _evidence(
    conn: Any, insight_id: str | None, implemented_at: datetime, days: int,
    source_ids: list[str] | None,
) -> tuple[str, str, dict[str, Any]]:
    """Verdict, sentence and counts from the linked weak point's own sources."""
    if insight_id is None:
        return "unknown", "This recommendation is not linked to a weak point Oracle follows.", {}
    if source_ids is None:
        return "unknown", "No evidence history was saved when the change was made.", {}
    before, after = conn.execute(
        "SELECT count(*) FILTER (WHERE s.effective_date < %(day)s::date), "
        "count(*) FILTER (WHERE s.effective_date > %(day)s::date) "
        "FROM cmap.source s "
        f"WHERE s.id = ANY(%(sources)s::uuid[]) AND {LIVE_SOURCE_SQL} "
        "AND s.effective_date BETWEEN %(day)s::date - %(days)s::int "
        "AND %(day)s::date + %(days)s::int",
        {"sources": source_ids, "day": implemented_at, "days": days},
    ).fetchone()
    counts = {"evidence": {"before": before, "after": after}}
    said = (
        f"Sources showing this problem: {before} in the {days} days before the change, "
        f"{after} in the {days} days after."
    )
    if before + after < MIN_EVIDENCE:
        return "unknown", f"{said} Too few to tell.", counts
    if after <= before * (1 - CLEAR_CHANGE):
        return "better", said, counts
    if after >= before * (1 + CLEAR_CHANGE):
        return "worse", said, counts
    return "same", said, counts


def _span(months: list[tuple[str, float]]) -> str:
    first, last = month_name(months[0][0]), month_name(months[-1][0])
    return first if first == last else f"{first} to {last}"


def _number(
    metric: dict[str, Any], implemented_at: datetime, days: int
) -> tuple[str, str, dict[str, Any]]:
    """Verdict, sentence and values from the linked number."""
    changed = implemented_at.strftime("%Y-%m")
    due_month = (implemented_at + timedelta(days=days)).strftime("%Y-%m")
    count = max(days // 30, 1)
    months = monthly(metric)
    before = [m for m in months if m[0] < changed][-count:]
    after = [m for m in months if changed < m[0] < due_month][:count]
    if not before or not after:
        side = "after" if before else "before"
        return "unknown", f"{metric['name']} has no whole month {side} the change yet.", {}
    old, new = (sum(v for _p, v in side) / len(side) for side in (before, after))
    said = (
        f"{metric['name']} averaged {plain(old)} {metric['unit']} in {_span(before)} and "
        f"{plain(new)} in {_span(after)}, according to {metric['source_system']}."
    )
    values = {
        "number": {
            "metric": metric["key"], "unit": metric["unit"],
            "before": round(old, 2), "after": round(new, 2),
            "months_before": [p for p, _v in before], "months_after": [p for p, _v in after],
        }
    }
    if metric["better"] is None:
        return "unknown", said, values
    if abs(new - old) <= abs(old) * CLEAR_NUMBER_CHANGE:
        return "same", said, values
    return "better" if (new < old) == (metric["better"] == "lower") else "worse", said, values


def recent_results(conn: Any, hours: int = 24) -> list[dict[str, Any]]:
    """Checks finished lately, for the daily summary, which everyone shares."""
    shown_sql, _ = card_shown_sql("r")
    rows = conn.execute(
        "SELECT r.id::text, r.problem, c.after_days, c.verdict, c.summary, r.source_ids::text[] "
        "FROM cmap.recommendation_check c JOIN cmap.recommendation r ON r.id = c.recommendation_id "
        f"WHERE {shown_sql} AND c.checked_at > now() - make_interval(hours => %s) ORDER BY c.checked_at, c.after_days",
        (hours,),
    ).fetchall()
    return [
        {
            "type": "recommendation_result", "id": r[0], "verdict": r[3],
            "text": f"{r[1]} After {r[2]} days: {r[3]}. {r[4]}", "source_ids": r[5],
        }
        for r in rows
    ]


def run_due_checks(now: datetime | None = None) -> dict[str, int]:
    """Run every check that is due and write the result on the recommendation."""
    now = now or datetime.now(UTC)
    with get_pool().connection() as conn:
        due = conn.execute(
            "SELECT c.id::text, c.after_days, r.id::text, r.status, r.insight_id::text, "
            "r.implemented_at, r.metric_id::text, c.measured FROM cmap.recommendation_check c "
            "JOIN cmap.recommendation r ON r.id = c.recommendation_id "
            "WHERE c.checked_at IS NULL AND c.due_at <= %s AND r.implemented_at IS NOT NULL "
            "ORDER BY c.due_at, c.after_days",
            (now,),
        ).fetchall()
        metrics = {m["id"]: m for m in load_metrics(conn)} if due else {}
        for check_id, days, rec_id, status, insight_id, implemented_at, metric_id, sources in due:
            verdict, summary, measured = _evidence(conn, insight_id, implemented_at, days, sources)
            if metric_id is not None:
                if metric_id in metrics:
                    verdict, number_said, values = _number(metrics[metric_id], implemented_at, days)
                else:
                    verdict, number_said, values = "unknown", "The linked number is unavailable.", {}
                summary = f"{number_said} {summary}" if measured else number_said
                measured = {**values, **measured}
            conn.execute(
                "UPDATE cmap.recommendation_check SET checked_at = %s, verdict = %s, "
                "summary = %s, measured = %s WHERE id = %s",
                (now, verdict, summary, Json(measured), check_id),
            )
            if days == CHECK_DAYS[-1] and status == "implemented":
                record_status(conn, rec_id, "measured", note=summary)
        conn.commit()
    return {"checks": len(due)}
