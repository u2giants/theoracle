"""Build source-linked licensing drafts from real, chronologically ordered events."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brain.extract.designflow_licensing import ORIGIN

# Select a real submission or revision and the next recorded event on the
# same item and packaging track. Ties cannot establish which event came next.
PAIR_SQL = """
WITH events AS (
  SELECT e.source_id, s.title, e.function_id, e.attributes->>'item_number' AS sku,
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
), pairs AS (
  SELECT *, lead(status) OVER w AS next_status, lead(at) OVER w AS next_at,
         lead(actor) OVER w AS next_actor, lead(peers) OVER w AS next_peers
  FROM events WINDOW w AS (PARTITION BY source_id, packaging ORDER BY at)
), examples AS (
  SELECT *, row_number() OVER (
    PARTITION BY status, next_status ORDER BY next_at DESC, source_id
  ) AS rank
  FROM pairs WHERE clock_recorded AND peers = 1 AND next_peers = 1 AND next_at > at
    AND status IN ('Concept Submitted', 'Concept Needs Revisions',
                   'Concept Resubmitted', 'Packaging Concept Submitted',
                   'Pre-Pro Submitted')
    AND next_status <> status AND nullif(trim(next_actor), '') IS NOT NULL
)
SELECT title, function_id, sku, item_id, status, packaging, at, next_status,
       next_actor, next_at
FROM examples WHERE rank = 1 ORDER BY status, next_status, source_id
"""


def process_examples(conn: Any) -> list[tuple]:
    examples = []
    for (
        title,
        dept,
        sku,
        item,
        status,
        packaging,
        at,
        next_status,
        actor,
        next_at,
    ) in conn.execute(PAIR_SQL, (ORIGIN, ORIGIN)):
        track = "packaging" if packaging == "true" else "product"
        # The importer preserves the local wall clock in UTC, without a known zone.
        question = (
            f"For SKU {sku} (DesignFlow item {item}), after {status} on "
            f"{at:%Y-%m-%d at %H:%M:%S} in the {track} licensing history, "
            "what was the next recorded status, which party did the entry name, and on what date?"
        )
        if status in (
            "Concept Submitted",
            "Packaging Concept Submitted",
            "Pre-Pro Submitted",
        ):
            days = (next_at.date() - at.date()).days
            question = (
                f"For SKU {sku} (DesignFlow item {item}), {status} was recorded on "
                f"{at:%Y-%m-%d at %H:%M:%S}. What did the next {track} licensing entry "
                "record, and how many calendar days later was it?"
            )
            unit = "day" if days == 1 else "days"
            examples.append((question, [next_status, f"{days} {unit}"], [title], dept))
            continue
        examples.append(
            (question, [next_status, actor, next_at.date().isoformat()], [title], dept)
        )
    return examples


def refresh(conn: Any, legacy_paths: tuple[Path, ...]) -> tuple[int, int]:
    # Serialize this maintenance operation; preserve approved and edited drafts.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('oracle.process_eval_drafts'))")
    cases = process_examples(conn)
    if not cases:
        return 0, 0
    added = 0
    for question, points, sources, dept in cases:
        added += conn.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, expected_source_titles,"
            " author, function_id) SELECT %s,%s,%s,'process_records',%s "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.eval_question WHERE question=%s)",
            (question, points, sources, dept, question),
        ).rowcount
    retired = 0
    for path in legacy_paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data["questions"] + data.get("superseded_questions", []):
            retired += conn.execute(
                "UPDATE cmap.eval_question SET retired_at=now() WHERE author='seed' "
                "AND approved_at IS NULL AND approved_by IS NULL AND retired_at IS NULL "
                "AND question=%s AND expected_points=%s AND expected_source_titles=%s "
                "AND abstention=%s AND recommendation IS NOT DISTINCT FROM %s",
                (
                    item["question"],
                    item["expected_points"],
                    item["expected_source_titles"],
                    bool(item.get("abstention", False)),
                    item.get("recommendation"),
                ),
            ).rowcount
    return added, retired
