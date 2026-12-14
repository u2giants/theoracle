"""Bounded evidence for aggregate ClickUp concept approval questions."""

from __future__ import annotations

import logging
import re
from typing import Any

import psycopg

from brain.answer.calc import Calculation, Input, register
from brain.db import get_pool
from brain.visibility import source_visible_sql

_LOG = logging.getLogger(__name__)
_SUBMITTED = "Licensing approval: concp subm"
_APPROVED = "Licensing approval: concp apprv"
_TASK_LIMIT = 400
_EVENT_LIMIT = 4_000
_SUBMISSION = re.compile(r"\b(?:concept|concp)[\s-]+subm(?:itted|ission|it)?\b", re.I)
_APPROVAL = re.compile(
    r"\b(?:concept|concp)[\s-]+appr(?:oved|oval|ove|v)\b|\b(?:and|to)\s+approval\b",
    re.I,
)
_AGGREGATE = re.compile(
    r"\b(?:how long|how much time|duration\w*|median|average|arithmetic mean|typically|typical|usually|"
    r"time\s+(?:between|from|to)|how complete|history coverage)\b",
    re.I,
)
_NOT_CLOSED = re.compile(r"\bnot\s+closed\b", re.I)
_OPEN = re.compile(r"\b(?:open|active|unclosed)\b", re.I)
_UNSUPPORTED_COHORT = re.compile(r"\b(?:closed|not\s+open|inactive)\b", re.I)
_MEAN = re.compile(r"\b(?:average|arithmetic mean)\b", re.I)


def clickup_duration_items(
    question: str,
) -> tuple[list[str], list[dict[str, Any]]]:
    if not (
        _AGGREGATE.search(question)
        and _SUBMISSION.search(question)
        and _APPROVAL.search(question)
    ):
        return [], []

    if _UNSUPPORTED_COHORT.search(_NOT_CLOSED.sub("", question)):
        return [], []

    open_only = bool(_OPEN.search(question) or _NOT_CLOSED.search(question))
    mean_requested = bool(_MEAN.search(question))
    statistic_label = "Arithmetic mean" if mean_requested else "Median"
    # Shared workspace evidence gives every employee the same eligible cohort
    # and keeps restricted material out of aggregate counts as well as citations.
    event_visibility, _ = source_visible_sql("s")
    task_visibility, _ = source_visible_sql("task_source")
    # A complete creation boundary is not required to subtract two observed
    # timestamps. Keep it as a separate coverage measure instead.
    # Recovery rows describe an earlier incomplete capture, so use the current receipt.
    # Compute the windowed duration pairs once before joining the cohort back.
    # Inlining that CTE can run the pairing plan once for every cohort row.
    sql = f"""
        WITH recent_events AS MATERIALIZED (
            SELECT source_id, occurred_at
            FROM cmap.process_event
            WHERE retracted_at IS NULL AND origin = 'clickup' AND activity IN (%s, %s)
            ORDER BY occurred_at DESC, id DESC
            LIMIT %s
        ), recent_tasks AS MATERIALIZED (
            SELECT cap.task_id, e.source_id, max(e.occurred_at) AS last_seen
            FROM recent_events e
            JOIN cmap.clickup_process_capture cap ON cap.source_id = e.source_id
                AND cap.suppressed IS NOT TRUE
            JOIN cmap.source s ON s.id = e.source_id AND {event_visibility}
            GROUP BY cap.task_id, e.source_id
            ORDER BY last_seen DESC, task_id
            LIMIT %s
        ), cohort AS MATERIALIZED (
            SELECT r.*, cap.complete
            FROM recent_tasks r
            LEFT JOIN cmap.clickup_process_capture cap ON cap.task_id = r.task_id
            LEFT JOIN LATERAL (
                SELECT raw #>> '{{status,type}}' AS status_type,
                       raw->>'archived' AS archived, retracted_at
                FROM cmap.intake_item
                WHERE origin = 'clickup' AND external_id = 'task:' || r.task_id || ':header'
                LIMIT 1
            ) h ON true
            WHERE h.retracted_at IS NULL AND h.archived IS DISTINCT FROM 'true'
              AND (NOT %s OR coalesce(h.status_type, cap.context #>> '{{status,type}}')
                   IN ('open', 'custom'))
              AND NOT EXISTS (
                  SELECT 1 FROM cmap.intake_thread t
                  JOIN cmap.source task_source ON task_source.id = t.source_id
                  WHERE t.origin = 'clickup' AND t.thread_key = r.task_id
                    AND NOT ({task_visibility})
              )
        ), events AS (
            SELECT c.task_id, e.scope_key, e.id, e.activity, e.occurred_at,
                   (e.attributes->>'source_kind' = 'activity'
                    AND e.attributes->>'timestamp_semantics' IN ('exact', 'observed_minute')
                    AND e.attributes->>'ordering_uncertain' = 'false'
                    AND e.attributes->>'tied_timestamp' = 'false') AS usable
            FROM cohort c
            JOIN cmap.process_event e ON e.source_id = c.source_id
            WHERE e.retracted_at IS NULL AND e.origin = 'clickup' AND e.activity IN (%s, %s)
        ), steps AS (
            SELECT e.*,
                   lag(activity) OVER timeline AS previous_activity,
                   lag(occurred_at) OVER timeline AS previous_at,
                   lag(usable) OVER timeline AS previous_usable
            FROM events e
            WINDOW timeline AS (PARTITION BY task_id, scope_key ORDER BY occurred_at, id)
        ), durations AS MATERIALIZED (
            SELECT DISTINCT ON (task_id) task_id,
                   extract(epoch FROM (occurred_at - previous_at)) / 3600 AS hours
            FROM steps
            WHERE activity = %s AND previous_activity = %s AND usable AND previous_usable
              AND occurred_at > previous_at
            ORDER BY task_id, occurred_at DESC, id DESC
        ), samples AS MATERIALIZED (
            SELECT c.task_id, d.hours, c.source_id, c.last_seen,
                   (c.complete IS NOT TRUE) AS incomplete
            FROM cohort c LEFT JOIN durations d USING (task_id)
        )
        SELECT task_id, hours::float8, source_id::text, incomplete
        FROM samples
        ORDER BY (hours IS NULL), last_seen DESC, source_id
    """
    params = [
        _SUBMITTED,
        _APPROVED,
        _EVENT_LIMIT,
        _TASK_LIMIT,
        open_only,
        _SUBMITTED,
        _APPROVED,
        _APPROVED,
        _SUBMITTED,
    ]
    try:
        with get_pool().connection() as conn, conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            rows = conn.execute(sql, params).fetchall()
    except psycopg.Error as exc:
        _LOG.warning("ClickUp duration evidence unavailable (%s)", exc.sqlstate)
        return [], []

    if not rows:
        return [], []
    total = len(rows)
    measured = sum(1 for _task, hours, _src, _inc in rows if hours is not None)
    incomplete = sum(1 for *_rest, inc in rows if inc)
    measured_incomplete = sum(
        1 for _task, hours, _src, inc in rows if inc and hours is not None
    )
    sources = [src for _task, _hours, src, _inc in rows[:3]]
    population = "open licensing tasks" if open_only else "licensing tasks"
    calculation = (
        Calculation(
            kind="mean" if mean_requested else "median",
            unit="hours",
            population=population,
            inputs=[
                Input(str(task), float(hours), (src,))
                for task, hours, src, _inc in rows
                if hours is not None
            ],
        )
        if measured
        else None
    )
    elapsed = calculation.result if calculation else None
    scope = "recorded as open " if open_only else ""
    findings = [
        f"ClickUp concept submission to approval cohort: {total:,} licensing tasks {scope}"
        f"from the {_TASK_LIMIT:,} most recent candidates in Oracle's latest "
        f"{_EVENT_LIMIT:,} matching status events.",
        f"ClickUp coverage: {incomplete:,} of {total:,} histories ({incomplete / total:.1%}) "
        "have an incomplete or unverified oldest boundary.",
    ]
    timings = f"ClickUp timing: {measured:,} of {total:,} had a usable submission-to-approval interval."
    timings += f" {total - measured:,} of {total:,} had no usable interval."
    if measured:
        timings += f" {statistic_label} observed elapsed time: {elapsed:,.1f} hours."
        marker = register(calculation)
        p90 = Calculation(
            kind="p90",
            unit="hours",
            population=population,
            inputs=calculation.inputs,
        )
        p90_marker = register(p90)
        findings.append(
            f"ClickUp measured intervals: {measured_incomplete:,} of {measured:,} measured tasks "
            f"({measured_incomplete / measured:.1%}) have an incomplete or unverified oldest boundary."
        )
    findings.insert(0, timings)
    findings.extend(
        [
            "ClickUp timing uses one observed pair per task, the latest measurable approval and its "
            "preceding submission. Elapsed time can include intermediate statuses or revisions.",
            "ClickUp timing excludes tasks without usable pairs. The timestamps establish no task "
            "creation boundary. The cited activity records are examples from the cohort.",
        ]
    )
    lines = [f"{text} (sources: {', '.join(sources)})" for text in findings]
    if measured:
        # C1: the verified calculation; cite its marker to state the result
        # without a quote. Name the population and denominator with the units.
        lines.append(
            f"VERIFIED CALCULATION {marker}: {statistic_label.lower()} "
            f"{elapsed:,.1f} hours across {measured:,} {population} with a usable "
            "submission-to-approval interval. Cite as "
            f"\"... {elapsed:,.1f} hours ... {measured:,} {population} ... {marker}\".",
        )
        lines.append(
            f"VERIFIED CALCULATION {p90_marker}: 90th percentile {p90.result:,.1f} hours "
            f"across {measured:,} {population} with a usable submission-to-approval interval. "
            "Cite as "
            f"\"... {p90.result:,.1f} hours ... {measured:,} {population} ... {p90_marker}\".",
        )
    return lines, [{"text": text, "source_ids": sources} for text in findings] + [
        None
    ] * (len(lines) - len(findings))
