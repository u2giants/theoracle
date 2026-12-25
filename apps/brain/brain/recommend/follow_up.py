"""After a recommendation is carried out: did the problem get smaller? (#520 I3)

Marking a recommendation as done schedules checks after 30, 60 and 90 days.
Each check compares equal periods before and after that day. It counts only
sources of the linked weak point, by the day they are about, never by the day
Oracle read them. Too little evidence gives "unknown", never a guess.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from psycopg.types.json import Json

from brain.db import LIVE_SOURCE_SQL, get_pool
from brain.visibility import written_from_visible_sql

CHECK_DAYS = (30, 60, 90)
MIN_EVIDENCE = 4  # sources in both periods together
CLEAR_CHANGE = 0.3  # share by which the count must move to mean anything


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
                "INSERT INTO cmap.recommendation_check (recommendation_id, after_days, due_at) "
                "VALUES (%s, %s, %s) ON CONFLICT (recommendation_id, after_days) DO NOTHING",
                (rec_id, days, row[0] + timedelta(days=days)),
            )
    return True


def _evidence(
    conn: Any, insight_id: str | None, implemented_at: datetime, days: int
) -> tuple[str, str, dict[str, Any]]:
    """Verdict, sentence and counts from the linked weak point's own sources."""
    if insight_id is None:
        return "unknown", "This recommendation is not linked to a weak point Oracle follows.", {}
    before, after = conn.execute(
        "SELECT count(*) FILTER (WHERE s.effective_date < %(day)s::date), "
        "count(*) FILTER (WHERE s.effective_date > %(day)s::date) "
        "FROM cmap.insight i JOIN cmap.source s ON s.id = ANY(i.source_ids) "
        f"WHERE i.id = %(insight)s AND {LIVE_SOURCE_SQL} "
        "AND s.effective_date BETWEEN %(day)s::date - %(days)s::int "
        "AND %(day)s::date + %(days)s::int",
        {"insight": insight_id, "day": implemented_at, "days": days},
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


def run_due_checks(now: datetime | None = None) -> dict[str, int]:
    """Run every check that is due and write the result on the recommendation."""
    now = now or datetime.now(UTC)
    with get_pool().connection() as conn:
        due = conn.execute(
            "SELECT c.id::text, c.after_days, r.id::text, r.status, r.insight_id::text, "
            "r.implemented_at FROM cmap.recommendation_check c "
            "JOIN cmap.recommendation r ON r.id = c.recommendation_id "
            "WHERE c.checked_at IS NULL AND c.due_at <= %s AND r.implemented_at IS NOT NULL "
            "ORDER BY c.due_at, c.after_days",
            (now,),
        ).fetchall()
        for check_id, days, rec_id, status, insight_id, implemented_at in due:
            verdict, summary, measured = _evidence(conn, insight_id, implemented_at, days)
            conn.execute(
                "UPDATE cmap.recommendation_check SET checked_at = %s, verdict = %s, "
                "summary = %s, measured = %s WHERE id = %s",
                (now, verdict, summary, Json(measured), check_id),
            )
            if days == CHECK_DAYS[-1] and status == "implemented":
                record_status(conn, rec_id, "measured", note=summary)
        conn.commit()
    return {"checks": len(due)}
