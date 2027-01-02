"""The daily limit for all AI together: old reading waits, and the owner gets the reasons.

Owner ruling Q202 (2026-12-30): the limit must not simply stop the work until the next
day; he wants to know why Oracle wants to spend more. ``check_daily_spending`` runs about
once a minute from the main worker. When the day's total reaches the limit it

- keeps old material from being read (``_hold``). Decisions, name matching and the like
  wait through ``llm.kinds_waiting_for_money``; reading has one queue for old and new, so
  its old jobs are moved to midnight instead. New messages never stand behind them;
- writes one report per New York day and sends it to the owner in Teams.

Every number comes from the tables; no model is asked. The report never names a person,
a file or a customer. An administrator can let the day go on (``go_on``).
"""

from __future__ import annotations

import logging
import statistics
import time
from collections import deque
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from brain import ai_cost, route_guard
from brain.config import Settings, get_settings
from brain.db import INTERVIEW_LANE, get_pool

logger = logging.getLogger(__name__)

_NEW_YORK = ZoneInfo("America/New_York")
READING_KINDS = ("read_source", "classify_extract", "relations")
OLD_AFTER_DAYS = 2
USUAL_DAYS = 14  # what is usual is the median of the days with records among these
WARN_AT = 0.8
SEND_TRIES = 30
MARK = "spending_wait"
BATCH = 500

# ``ai_cost_daily.stage`` in the words of the report. Anything else is "other work".
_WORK = {
    "reading files and messages": ("flat", "flat classify", "vision"),
    "finding facts": ("relations", "relations_messages"),
    "finding decisions": ("decisions",),
    "checking for private content": ("private paper check", "long files check", "private_talk"),
    # Together: before 2026-12-31 both were counted as "resolve", so apart they would have
    # no usual days to be compared with.
    "matching and describing names": ("resolve_match", "resolve"),
    "writing topic reports": ("reports",),
    "looking for contradictions": ("contradictions",),
    "sorting by business area": ("function assign", "function_assign"),
    "preparing the search": ("embed",),
    "answering staff": ("answer",),
}
OTHER = "other work"
_WORK_OF = {stage: work for work, stages in _WORK.items() for stage in stages}
# Which work the waiting jobs of a kind will cost.
_JOB_WORK = {
    "read_source": "preparing files for reading",
    "classify_extract": "reading files and messages",
    "relations": "finding facts",
    "decisions": "finding decisions",
}

# (clock, day, dollars) once a minute, for the pace of the last hour.
_readings: deque[tuple[float, date, float]] = deque(maxlen=90)
_warned: list[date] = []

Spent = dict[str, tuple[float, float]]  # work -> dollars, questions


def _day_start(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), _NEW_YORK)


def cost_by_purpose(conn: Any, first: date, last: date) -> list[tuple[date, str, float, float]]:
    """Actual costs only. Queue reservations are tracked separately from billed spend."""
    rows = list(conn.execute(
        """SELECT day, stage, sum(usd), sum(calls) FROM cmap.ai_cost_daily
           WHERE day BETWEEN %s AND %s GROUP BY 1, 2""", (first, last),
    )) if conn.execute("SELECT to_regclass('cmap.ai_cost_daily') IS NOT NULL").fetchone()[0] else []
    result = [(day, _WORK_OF.get(stage, OTHER), float(usd), float(calls))
              for day, stage, usd, calls in rows]
    if conn.execute(
        "SELECT to_regclass('ops.job_checkpoint') IS NOT NULL"
    ).fetchone()[0]:
        result.extend(
            (day, purpose, float(usd), float(calls))
            for day, purpose, usd, calls in conn.execute(
                """SELECT (recorded_at AT TIME ZONE 'America/New_York')::date AS day,
                          'answering staff', sum(token_cost_usd), count(*)
                   FROM ops.query_trace WHERE recorded_at >= %s AND recorded_at < %s GROUP BY 1
                   UNION ALL
                   SELECT a.spend_day, 'ops ' || j.stage, sum(a.actual_usd), count(*)
                   FROM ops.job_provider_attempt a JOIN ops.job j ON j.id = a.job_id
                   WHERE a.spend_day BETWEEN %s AND %s AND a.actual_usd IS NOT NULL
                   GROUP BY 1, 2""",
                (_day_start(first), _day_start(last + timedelta(days=1)), first, last),
            )
        )
    return result


def check_operational_spending(conn: Any, settings: Settings, limit: float) -> float:
    """Send separate daily warning and hard-stop receipts for reconciled spend."""
    from ops.fold_obligations import deliver_once

    day = datetime.now(_NEW_YORK).date()
    totals: dict[str, float] = {}
    with conn.transaction():
        for _, purpose, usd, _ in cost_by_purpose(conn, day, day):
            totals[purpose] = totals.get(purpose, 0.0) + usd
    spent = sum(totals.values())
    level = "hard stop" if spent >= limit else "warning" if spent >= WARN_AT * limit else None
    if level:
        breakdown = ", ".join(f"{purpose} ${usd:.2f}" for purpose, usd in sorted(totals.items()))
        message = f"Oracle AI spending {level}. Today ${spent:.2f} of ${limit:.2f}. {breakdown}."
        deliver_once(
            conn, f"spend:{day}:{level}", lambda: route_guard.send_to_owner(message, settings),
        )
    return spent


def check_daily_spending() -> None:
    settings = get_settings()
    limit = settings.brain_old_work_daily_limit_usd
    if limit is None:
        _release()  # the limit may have been taken away while jobs wait
        return
    now = datetime.now(_NEW_YORK)
    day = now.date()
    with get_pool().connection() as conn:
        spent = sum(row[2] for row in cost_by_purpose(conn, day, day))
    spent = max(spent, ai_cost.all_ai_today())
    _readings.append((time.monotonic(), day, spent))
    if spent < limit:
        if spent >= WARN_AT * limit and _warned != [day]:
            _warned[:] = [day]
            logger.warning("AI spending today is $%.2f, near the daily limit of $%.0f", spent, limit)
        _release()
        return
    # First what costs money, then the words about it.
    if spent < ai_cost.allowed_today():
        _release()
    else:
        _hold(_day_start(day + timedelta(days=1)))
    _report(settings, now, spent, limit)


# When a source was last added to: a conversation by its newest message, an attachment by
# the newest message that carries it. ``effective_date`` is no use: it is the day a
# conversation began, or a date inside the file.
_NEWEST_MESSAGE = (
    "CASE WHEN s.provider_item_type = 'attachment' THEN "
    "(SELECT max(i.sent_at) FROM cmap.source_parent_link l "
    "JOIN cmap.intake_item i ON i.origin = l.origin AND i.external_id = l.parent_id "
    "WHERE l.source_id = s.id AND l.retracted_at IS NULL) ELSE "
    "(SELECT max(i.sent_at) FROM cmap.intake_item i "
    "WHERE i.origin = s.origin AND i.thread_key = s.external_ref) END"
)

_OLD_READING = (
    "j.kind = ANY(%s) AND EXISTS (SELECT 1 FROM cmap.source s "
    "WHERE s.id = CASE WHEN j.payload->>'source_id' ~ '^[0-9a-fA-F-]{36}$' "
    "THEN (j.payload->>'source_id')::uuid END "
    f"AND LEAST(s.created_at, {_NEWEST_MESSAGE}) < now() - make_interval(days => %s))"
)


def reading_claim_filter(lane: str) -> tuple[str, tuple[Any, ...]]:
    """After today's analysis, skip old arrivals between the minute sweeps."""
    limit = get_settings().brain_old_work_daily_limit_usd
    if lane == INTERVIEW_LANE or limit is None or ai_cost.all_ai_today() < max(
        limit, ai_cost.allowed_today()
    ):
        return "", ()
    return (
        "AND NOT (EXISTS (SELECT 1 FROM cmap.spending_report "
        "WHERE day = (now() AT TIME ZONE 'America/New_York')::date AND body IS NOT NULL) "
        f"AND {_OLD_READING}) ",
        (list(READING_KINDS), OLD_AFTER_DAYS),
    )


def _in_batches(query: str, params: tuple[Any, ...]) -> int:
    """Run an update of at most ``BATCH`` jobs until none is left.

    Short locks, and never on a job a worker is just taking: claiming must not wait.
    """
    total = 0
    while True:
        with get_pool().connection() as conn:
            changed = conn.execute(query, params).rowcount
            conn.commit()
        total += changed
        if changed < BATCH:
            return total


def _hold(until: datetime) -> int:
    """Move the queued reading of old material to ``until``; the mark keeps its own date.

    Old is what arrived, or whose newest message was sent, over ``OLD_AFTER_DAYS`` ago.
    In every lane but the interviews: imports of old material have one of their own.
    Only jobs that are due: one parked for another reason keeps its date. A new message
    in a conversation is stored as a new version with its own job, so it never waits here.
    """
    held = _in_batches(
        "WITH old AS (SELECT j.id FROM cmap.job j "
        "WHERE j.state = 'queued' AND j.run_after <= now() AND j.lane <> %s "
        f"AND {_OLD_READING} "
        "LIMIT %s FOR UPDATE OF j SKIP LOCKED) "
        "UPDATE cmap.job j SET run_after = %s, "
        "payload = j.payload || jsonb_build_object(%s::text, j.run_after) "
        "FROM old WHERE j.id = old.id",
        (INTERVIEW_LANE, list(READING_KINDS), OLD_AFTER_DAYS, BATCH, until, MARK),
    )
    if held:
        logger.info("%d old reading jobs wait at the daily spending limit", held)
    return held


def _release() -> int:
    """Give what ``_hold`` moved its own date back; after midnight only the mark goes."""
    return _in_batches(
        "WITH held AS (SELECT id FROM cmap.job WHERE state = 'queued' AND payload ? %s "
        "LIMIT %s FOR UPDATE SKIP LOCKED) "
        "UPDATE cmap.job j SET run_after = LEAST(j.run_after, (j.payload->>%s)::timestamptz), "
        "payload = j.payload - %s FROM held WHERE j.id = held.id",
        (MARK, BATCH, MARK, MARK),
    )


def go_on(conn: Any, employee_id: str, usd: float | None) -> bool:
    """Let today go on, up to ``usd`` or without a limit. False: the limit is not reached."""
    row = conn.execute(
        "UPDATE cmap.spending_report SET allowed_at = now(), allowed_by = %s, allowed_usd = %s "
        "WHERE day = (now() AT TIME ZONE 'America/New_York')::date RETURNING 1",
        (employee_id, usd),
    ).fetchone()
    conn.commit()
    return row is not None


def report_today(conn: Any) -> dict[str, Any] | None:
    """Today's report for the health page."""
    row = conn.execute(
        "SELECT reached_at, limit_usd, body, sent_at, allowed_at, allowed_usd "
        "FROM cmap.spending_report WHERE day = (now() AT TIME ZONE 'America/New_York')::date"
    ).fetchone()
    if row is None:
        return None
    return {
        "reached_at": row[0].isoformat(),
        "limit_usd": float(row[1]),
        "text": row[2],
        "sent_at": row[3].isoformat() if row[3] else None,
        "allowed_at": row[4].isoformat() if row[4] else None,
        "allowed_usd": float(row[5]) if row[5] is not None else None,
    }


def _report(settings: Settings, now: datetime, spent: float, limit: float) -> None:
    """Write today's report once, and send it until it has gone."""
    day = now.date()
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.spending_report (day, limit_usd) VALUES (%s, %s) "
            "ON CONFLICT (day) DO NOTHING",
            (day, limit),
        )
        row = conn.execute(
            "SELECT body, sent_at, send_tries FROM cmap.spending_report WHERE day = %s", (day,)
        ).fetchone()
        conn.commit()
    if row is None:
        return
    body, sent_at, tries = row
    if body is None:
        body = write_report(now, spent, limit, last_hour=_last_hour(day))
        with get_pool().connection() as conn:
            conn.execute("UPDATE cmap.spending_report SET body = %s WHERE day = %s", (body, day))
            conn.commit()
    if sent_at is not None or tries >= SEND_TRIES:
        return
    error = None
    try:
        base = str(settings.brain_web_base_url or "").rstrip("/")
        route_guard.send_to_owner(f"{body}\n\nTo let it go on today: {base}/map/sources", settings)
    except Exception as exc:  # noqa: BLE001 - tried again in a minute; the page shows it too
        error = f"{type(exc).__name__}: {exc}"[:400]
        logger.warning("the spending report was not sent: %s", error)
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.spending_report SET send_tries = send_tries + 1, send_error = %s, "
            "sent_at = CASE WHEN %s::text IS NULL THEN now() END WHERE day = %s",
            (error, error, day),
        )
        conn.commit()


def _last_hour(day: date) -> float | None:
    """Dollars an hour over the last hour; None while less than ten minutes are known."""
    known = [(at, usd) for at, on, usd in _readings if on == day and time.monotonic() - at <= 3600]
    if len(known) < 2 or known[-1][0] - known[0][0] < 600:
        return None
    return (known[-1][1] - known[0][1]) * 3600 / (known[-1][0] - known[0][0])


# ---------------------------------------------------------------- the report


def _dollars(usd: float) -> str:
    return f"${usd:,.0f}" if usd >= 10 else f"${usd:,.2f}"


def _times(now: float, usual: float) -> str:
    return f"{now / usual:.0f} times" if now >= 1.95 * usual else f"{now / usual:.1f} times"


def _work_of_day(conn: Any, day: date) -> tuple[Spent, Spent, float | None]:
    """Per work: of the day, and usual; and the dollars of a usual whole day, if known."""
    totals: dict[date, dict[str, list[float]]] = {}
    for on, purpose, usd, calls in cost_by_purpose(conn, day - timedelta(days=USUAL_DAYS), day):
        work = totals.setdefault(on, {}).setdefault(purpose, [0.0, 0.0])
        work[0] += float(usd)
        work[1] += float(calls)
    today = {work: (usd, calls) for work, (usd, calls) in totals.pop(day, {}).items()}
    if not totals:
        return today, {}, None
    nothing = [0.0, 0.0]
    usual = {
        work: (
            statistics.median(on.get(work, nothing)[0] for on in totals.values()),
            statistics.median(on.get(work, nothing)[1] for on in totals.values()),
        )
        for work in {name for on in totals.values() for name in on}
    }
    return today, usual, statistics.median(sum(w[0] for w in on.values()) for on in totals.values())


def _why(work: str, today: tuple[float, float], usual: tuple[float, float]) -> str:
    """More questions, dearer questions, or both."""
    (usd, calls), (usual_usd, usual_calls) = today, usual
    if not usual_calls or not usual_usd or not calls:
        return f"{work}: {_dollars(usd)}; on a usual day there is none of it."
    price, usual_price = usd / calls, usual_usd / usual_calls
    reasons = []
    if calls > 1.25 * usual_calls:
        reasons.append(f"{_times(calls, usual_calls)} as many questions to the AI")
    if price > 1.25 * usual_price:
        reasons.append(f"each question cost {_times(price, usual_price)} as much")
    return f"{work}: {_dollars(usd)}, usually {_dollars(usual_usd)}" + (
        f"; {' and '.join(reasons)}." if reasons else "."
    )


def _finished_jobs(conn: Any, day: date) -> tuple[list[str], bool]:
    """How much was read and had been waiting; what failed, and whether that is a cause."""
    lines = []
    start, end = _day_start(day), _day_start(day + timedelta(days=1))
    per_day = {
        on: int(count)
        for on, count in conn.execute(
            "SELECT (finished_at AT TIME ZONE 'America/New_York')::date, count(*) FROM cmap.job "
            "WHERE kind = 'classify_extract' AND state = 'done' AND finished_at >= %s "
            "AND finished_at < %s GROUP BY 1",
            (_day_start(day - timedelta(days=USUAL_DAYS)), end),
        ).fetchall()
    }
    read = per_day.pop(day, 0)
    done, before, failed, again = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE kind = 'classify_extract' AND state = 'done' "
        "AND created_at < %s), count(*) FILTER (WHERE state = 'failed'), "
        "count(*) FILTER (WHERE attempts > 1) "
        "FROM cmap.job WHERE finished_at >= %s AND finished_at < %s",
        (start, start, end),
    ).fetchone()
    usual = statistics.median(per_day.values()) if per_day else 0
    if usual and read > 1.25 * usual:
        lines.append(
            f"{read:,} reading jobs finished, usually {usual:,.0f} on a whole day; "
            f"{before:,} of them were left over from the days before."
        )
    bad = failed > 20 and failed > 0.05 * done
    lines.append(
        f"{'Failures may be a cause' if bad else 'Failures are not the cause'}: {failed:,} of "
        f"{done:,} jobs failed and {again:,} were tried more than once."
    )
    return lines, bad


_ONE_FILE = (
    ("reading and fact questions", 1, (
        "SELECT (payload->>'source_id')::uuid, "
        "sum(COALESCE((payload#>>'{usage,frontier_calls}')::bigint, 0)) FROM cmap.job "
        "WHERE kind IN ('classify_extract', 'relations') AND finished_at >= %s "
        "AND finished_at < %s GROUP BY 1"
    )),
    # Ids are random, so the first sixty-fourth of the names is a fair sample.
    ("name questions", 64, (
        "SELECT c.source_id, count(*) FROM cmap.resolve_decision d "
        "JOIN cmap.mention m ON m.id = d.mention_id JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE d.mention_id < '04000000-0000-0000-0000-000000000000' "
        "AND d.created_at >= %s AND d.created_at < %s GROUP BY 1"
    )),
)


def _one_file(conn: Any, day: date) -> list[str]:
    """A single file or conversation behind much of the reading or the name matching."""
    lines = []
    span = (_day_start(day), _day_start(day + timedelta(days=1)))
    for what, factor, query in _ONE_FILE:
        rows = [(source, int(n)) for source, n in conn.execute(query, span).fetchall()]
        total = sum(n for _source, n in rows)
        source, most = max(rows, key=lambda row: row[1], default=(None, 0))
        if source is None or most * factor < 1000 or most < 0.2 * total:
            continue
        found = conn.execute(
            "SELECT kind, created_at FROM cmap.source WHERE id = %s", (source,)
        ).fetchone()
        if found is None:
            continue
        noun = {"xlsx": "spreadsheet", "transcript": "conversation"}.get(found[0], f"{found[0]} file")
        arrived = found[1].astimezone(_NEW_YORK)
        lines.append(
            f"One {noun} (it arrived {arrived:%B} {arrived.day}, number "
            f"{str(source)[:8]}) caused {100 * most / total:.0f}% of the {what}."
        )
    return lines


def _waiting(conn: Any, day: date, today: Spent) -> tuple[list[str], float | None]:
    """What still wants to run today, and about what it costs."""
    end = _day_start(day + timedelta(days=1))
    done = dict(
        conn.execute(
            "SELECT kind, count(*) FROM cmap.job WHERE state = 'done' AND kind = ANY(%s) "
            "AND finished_at >= %s AND finished_at < %s GROUP BY 1",
            (list(_JOB_WORK), _day_start(day), end),
        ).fetchall()
    )
    unpriced = {
        _WORK_OF.get(stage, OTHER)
        for (stage,) in conn.execute(
            "SELECT DISTINCT stage FROM cmap.ai_cost_daily WHERE day = %s AND unpriced_calls > 0",
            (day,),
        ).fetchall()
    }
    lines, total = [], 0.0
    complete = True
    for kind, count in conn.execute(
        "SELECT kind, count(*) FROM cmap.job WHERE state = 'queued' AND kind = ANY(%s) "
        "AND run_after <= %s GROUP BY 1 ORDER BY 1",
        (list(_JOB_WORK), end),
    ).fetchall():
        work = _JOB_WORK[kind]
        if not done.get(kind) or work not in today or work in unpriced:
            complete = False
            lines.append(f"{work}: {count:,} files or conversations; the cost is not known.")
            continue
        usd = count * today[work][0] / done[kind]
        total += usd
        lines.append(f"{work}: {count:,} files or conversations, about {_dollars(usd)}.")
    if today.get("matching and describing names", (0.0, 0.0))[0] > 1:
        complete = False
        lines.append("matching and describing names: what is left of it is not known in dollars.")
    return lines, total if complete else None


def _part(name: str, read: Callable[[Any], Any], empty: Any) -> Any:
    """One part of the report; a slow or broken query must not stop the rest."""
    try:
        with get_pool().connection() as conn:
            return read(conn)
    except Exception:  # noqa: BLE001
        logger.warning("spending report: %s not read", name, exc_info=True)
        return empty


def _list(title: str, lines: list[str]) -> str:
    return f"{title}\n" + "\n".join(f"- {line[0].upper()}{line[1:]}" for line in lines)


def write_report(now: datetime, spent: float, limit: float, *, last_hour: float | None) -> str:
    """The report of the day of ``now``, for a reader who does not know the system."""
    day = now.date()
    today, usual, usual_day = _part("costs", lambda conn: _work_of_day(conn, day), ({}, {}, None))
    jobs, failures = _part("jobs", lambda conn: _finished_jobs(conn, day), ([], False))
    files = _part("files", lambda conn: _one_file(conn, day), [])
    waiting, rest = _part("waiting", lambda conn: _waiting(conn, day, today), ([], None))

    def more(work: str) -> float:
        return today[work][0] - usual.get(work, (0.0, 0.0))[0]

    order = sorted(today, key=lambda work: -today[work][0])
    grown = [w for w in sorted(order, key=more, reverse=True) if more(w) > 0.1 * spent][:3]
    first = f"Oracle has spent {_dollars(spent)} on AI today by {now.hour % 12 or 12}{now::%M %p %Z}"
    if usual_day is not None:
        first += f"; a usual whole day costs {_dollars(usual_day)}"
    first += f". The main reason is {grown[0]}." if grown else ". No single kind of work stands out."

    if usual_day is None:
        reasons = ["there are no earlier days to compare with."]
    else:
        reasons = [_why(work, today[work], usual.get(work, (0.0, 0.0))) for work in grown]
    hours = max((now - _day_start(day)).total_seconds() / 3600, 1.0)
    pace = last_hour if last_hour is not None else spent / hours
    estimate = (
        "The total cost of waiting work is unknown."
        if rest is None
        else f"All the waiting work costs about {_dollars(rest)}."
    )
    if files or failures:
        advice = "leave it waiting until someone has looked at the cause above."
    elif rest is None:
        advice = "leave it waiting until the remaining cost is known."
    elif rest <= limit:
        advice = f"let it go on today. The waiting work costs about {_dollars(rest)} more."
    else:
        advice = "leave it waiting. It goes on by itself at midnight, up to the limit again."
    return "\n\n".join([
        f"{first} Your daily limit is {_dollars(limit)}.",
        _list("What it went to", [
            f"{work}: {_dollars(today[work][0])}" for work in order if today[work][0] >= 0.5
        ]),
        _list("Why", [*reasons, *files, *jobs]),
        _list("What still waits", [
            *waiting,
            f"one more hour at the present pace costs about {_dollars(pace)}. {estimate}",
        ]),
        f"Recommendation: {advice}",
        "Until then old files, old messages and other old work wait. "
        "New messages and questions from staff go on.",
    ])
