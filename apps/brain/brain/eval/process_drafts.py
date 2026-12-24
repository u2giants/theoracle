"""Build source-linked licensing drafts from real, chronologically ordered events."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from brain.extract.designflow_licensing import ORIGIN

AUTHOR = "process_records"

# Every real submission or revision with the next recorded event on the same
# item and packaging track. Ties cannot establish which event came next. A
# date-only record is stored at noon, so on either event's day it could fall
# before or after that event: such pairs are left out. ``rank`` 1 marks the
# newest example of each kind of step.
PAIR_SQL = """
WITH events AS (
  SELECT e.source_id, s.title, e.function_id, e.attributes->>'item_number' AS number,
         e.attributes->>'designflow_item_id' AS item_id,
         e.attributes->>'status' AS status, e.attributes->>'acted_by' AS actor,
         e.attributes->>'packaging' AS packaging, e.occurred_at AT TIME ZONE 'UTC' AS at,
         e.quote ~ '[0-9]:[0-9]{2}:[0-9]{2}' AS clock_recorded,
         count(*) OVER (PARTITION BY e.source_id, e.attributes->>'packaging',
                                     e.occurred_at) AS peers
  FROM cmap.process_event e JOIN cmap.source s ON s.id = e.source_id
  WHERE e.origin = %s AND s.origin = %s AND e.retracted_at IS NULL
    AND s.retracted_at IS NULL AND e.occurred_at IS NOT NULL
    AND nullif(e.attributes->>'item_number', '') IS NOT NULL
), days AS (
  SELECT *, bool_and(clock_recorded) OVER (
    PARTITION BY source_id, packaging, at::date
  ) AS day_clocked
  FROM events
), pairs AS (
  SELECT *, lead(status) OVER w AS next_status, lead(at) OVER w AS next_at,
         lead(actor) OVER w AS next_actor, lead(peers) OVER w AS next_peers,
         lead(day_clocked) OVER w AS next_day_clocked
  FROM days WINDOW w AS (PARTITION BY source_id, packaging ORDER BY at)
)
SELECT title, function_id::text, number, item_id, status, packaging, at, next_status,
       next_actor, next_at, row_number() OVER (
         PARTITION BY status, next_status ORDER BY next_at DESC, source_id
       ) AS rank
FROM pairs WHERE day_clocked AND next_day_clocked
  AND peers = 1 AND next_peers = 1 AND next_at > at
  AND status IN ('Concept Submitted', 'Concept Needs Revisions',
                 'Concept Resubmitted', 'Packaging Concept Submitted',
                 'Pre-Pro Submitted')
  AND next_status <> status AND nullif(trim(next_actor), '') IS NOT NULL
ORDER BY status, next_status, source_id
"""


def _cases(conn: Any) -> list[tuple[int, tuple]]:
    """``(rank, (question, points, sources, department))`` for every pair."""
    cases = []
    for (
        title,
        dept,
        number,
        item,
        status,
        packaging,
        at,
        next_status,
        actor,
        next_at,
        rank,
    ) in conn.execute(PAIR_SQL, (ORIGIN, ORIGIN)):
        track = "packaging" if packaging == "true" else "product"
        # The importer preserves the local wall clock in UTC, without a known zone.
        question = (
            f"For item number {number} (DesignFlow item {item}), after {status} on "
            f"{at:%Y-%m-%d at %H:%M:%S} in the {track} licensing history, "
            "what was the next recorded status, which party did the entry name, and on what date?"
        )
        last = next_at.date().isoformat()
        if status in (
            "Concept Submitted",
            "Packaging Concept Submitted",
            "Pre-Pro Submitted",
        ):
            days = (next_at.date() - at.date()).days
            question = (
                f"For item number {number} (DesignFlow item {item}), {status} was recorded on "
                f"{at:%Y-%m-%d at %H:%M:%S}. What did the next {track} licensing entry "
                "record, which party did it name, and how many calendar days later was it?"
            )
            last = f"{days} {'day' if days == 1 else 'days'}"
        cases.append((rank, (question, [next_status, actor, last], [title], dept)))
    return cases


def process_examples(conn: Any) -> list[tuple]:
    return [case for rank, case in _cases(conn) if rank == 1]


def _evidence(question: str, points: list | None, sources: list, dept: str | None) -> dict:
    return {"question": question, "points": points, "sources": sources, "function_id": dept}


def _reconcile(conn: Any, current: dict[str, tuple]) -> int:
    """Bring earlier drafts in line with today's records; return how many retired.

    A draft nobody touched is corrected, or retired when the records no longer
    show its step. One a person edited, assigned or approved is only flagged.
    """
    retired = 0
    for key, evidence, untouched in conn.execute(
        "SELECT id, draft_evidence, approved_at IS NULL AND approved_by IS NULL "
        "AND question = draft_evidence->>'question' "
        "AND to_jsonb(expected_points) = draft_evidence->'points' "
        "AND to_jsonb(expected_source_titles) = draft_evidence->'sources' "
        "AND function_id::text IS NOT DISTINCT FROM draft_evidence->>'function_id' "
        "AND division IS NULL AND coalesce(cardinality(function), 0) = 0 "
        "AND recommendation IS NULL AND NOT abstention "
        "FROM cmap.eval_question "
        "WHERE author = %s AND retired_at IS NULL AND draft_evidence IS NOT NULL",
        (AUTHOR,),
    ).fetchall():
        case = current.get(evidence["question"])
        points, sources, dept = case[1:] if case else (None, evidence["sources"], None)
        moved = untouched and case and dept != evidence["function_id"]
        if points == evidence["points"] and sources == evidence["sources"] and not moved:
            continue
        if untouched and case:
            conn.execute(
                "UPDATE cmap.eval_question SET expected_points = %s, "
                "expected_source_titles = %s, function_id = %s WHERE id = %s",
                (points, sources, dept, key),
            )
        elif untouched:
            conn.execute(
                "UPDATE cmap.eval_question SET retired_at = now() WHERE id = %s", (key,)
            )
            retired += 1
            continue
        else:
            note = "Records changed since this question was drafted. " + (
                f"DesignFlow now shows: {'; '.join(points)}. Check the expected points."
                if case
                else "DesignFlow no longer shows this step. Check or retire the question."
            )
            conn.execute(
                "UPDATE cmap.eval_question SET "
                "recommendation = concat_ws(' ', recommendation, %s::text) WHERE id = %s",
                (note, key),
            )
        conn.execute(
            "UPDATE cmap.eval_question SET draft_evidence = %s WHERE id = %s",
            (Jsonb(_evidence(evidence["question"], points, sources, dept)), key),
        )
    return retired


def refresh(conn: Any, legacy_paths: tuple[Path, ...]) -> tuple[int, int]:
    # Serialize this maintenance operation; preserve approved and edited drafts.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oracle.process_eval_drafts'))")
    cases = _cases(conn)
    if not cases:
        return 0, 0
    retired = _reconcile(conn, {case[0]: case for _, case in cases})
    added = 0
    for question, points, sources, dept in (case for rank, case in cases if rank == 1):
        added += conn.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, expected_source_titles,"
            " author, function_id, draft_evidence) SELECT %s,%s,%s,%s,%s,%s "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.eval_question "
            "WHERE question=%s OR draft_evidence->>'question'=%s)",
            (
                question,
                points,
                sources,
                AUTHOR,
                dept,
                Jsonb(_evidence(question, points, sources, dept)),
                question,
                question,
            ),
        ).rowcount
    for path in legacy_paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data["questions"] + data.get("superseded_questions", []):
            # A department, function or division someone chose is an edit too. Only
            # the stock functions, or the one department they name, are automatic.
            retired += conn.execute(
                "UPDATE cmap.eval_question q SET retired_at=now() WHERE author='seed' "
                "AND approved_at IS NULL AND approved_by IS NULL AND retired_at IS NULL "
                "AND question=%s AND expected_points=%s AND expected_source_titles=%s "
                "AND abstention=%s AND recommendation IS NOT DISTINCT FROM %s "
                "AND division IS NULL "
                "AND (coalesce(cardinality(function), 0) = 0 OR function = %s::text[]) "
                "AND (function_id IS NULL OR (cardinality(function) = 1 AND EXISTS ("
                "SELECT 1 FROM cmap.function f WHERE f.id = q.function_id "
                "AND (f.key = q.function[1] OR lower(f.name) = lower(q.function[1])))))",
                (
                    item["question"],
                    item["expected_points"],
                    item["expected_source_titles"],
                    bool(item.get("abstention", False)),
                    item.get("recommendation"),
                    item.get("functions") or [],
                ),
            ).rowcount
    return added, retired
