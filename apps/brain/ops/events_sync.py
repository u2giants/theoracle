"""Synchronize structured source transitions without importing evidence prose."""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.spine import source_rows

type Connector = Literal["designflow", "coldlion", "clickup"]
type StagePhase = Literal["started", "completed", "cancelled"]

APPROVAL_STAGES = (
    "concept approval", "PPS approval", "pre-production approval",
    "production approval", "buyer approval",
)
_STAGE_NAMES = {name.casefold(): name for name in (*APPROVAL_STAGES, "Sample", "Group of Samples")}


@dataclass(frozen=True)
class StageTransition:
    stage: str
    attempt_key: str
    phase: StagePhase
    expectation_scope: str
    product_type: str | None = None
    vendor_factory: int | None = None
    licensor: int | None = None


@dataclass(frozen=True)
class RecordedEvent:
    source_event_id: str
    activity: str
    occurred_at: datetime
    subject_node_id: int
    actor_node_id: int | None = None
    stage: StageTransition | None = None
    coverage_scope: str = "stage_transitions"


def sync_events(
    conn: Connection[TupleRow],
    connector: Connector,
    rows: Iterable[RecordedEvent] | Callable[[], Iterable[RecordedEvent]],
) -> list[int]:
    """Replay an immutable event batch keyed by connector and source event ID.

    Supply the source lifecycle ID, including each resubmission or reopened attempt.
    A ClickUp status or ColdLion receipt only affects conformance if its source
    projection explicitly identifies a stage transition.
    """
    payload = []
    for row in source_rows(rows):
        if not row.source_event_id.strip() or row.occurred_at.utcoffset() is None:
            raise ValueError("events require a source ID and timezone-aware timestamp")
        activity = row.activity
        reference: dict[str, object] = {
            "connector": connector,
            "source_event_id": row.source_event_id,
            "coverage_scope": row.coverage_scope,
            "subject_node_id": row.subject_node_id,
        }
        if stage := row.stage:
            if not stage.attempt_key or not stage.expectation_scope or not stage.stage.strip():
                raise ValueError("stage transitions require a stage, attempt and expectation scope")
            name = _STAGE_NAMES.get(stage.stage.strip().casefold(), stage.stage.strip())
            activity = f"{name} {stage.phase}"
            reference.update(
                stage_name=name, attempt_key=stage.attempt_key, phase=stage.phase,
                expectation_scope=stage.expectation_scope, product_type=stage.product_type,
                vendor_factory=stage.vendor_factory, licensor=stage.licensor,
            )
        payload.append((
            activity, row.occurred_at, row.actor_node_id, Jsonb(reference),
            json.dumps([connector, row.source_event_id], separators=(",", ":")),
        ))
    with conn.transaction(), conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO ops.event
                (activity, occurred_at, actor_node_id, record_ref_json, external_event_key, basis)
            VALUES (%s, %s, %s, %s, %s, 'recorded')
            ON CONFLICT (external_event_key) DO UPDATE SET external_event_key = EXCLUDED.external_event_key
            WHERE ops.event.basis = 'recorded' AND ops.event.evidence_span_id IS NULL
              AND (ops.event.activity, ops.event.occurred_at, ops.event.actor_node_id,
                   ops.event.record_ref_json) IS NOT DISTINCT FROM
                  (EXCLUDED.activity, EXCLUDED.occurred_at, EXCLUDED.actor_node_id, EXCLUDED.record_ref_json)
            RETURNING id, (record_ref_json->>'subject_node_id')::bigint
            """,
            payload,
            returning=True,
        )
        ids: list[int] = []
        subjects = []
        for _ in payload:
            saved = cursor.fetchone()
            if saved is None:
                raise ValueError("source event ID was reused for a different event")
            event_id, subject_id = saved
            ids.append(event_id)
            subjects.append((event_id, subject_id))
            cursor.nextset()
        cursor.executemany(
            """
            INSERT INTO ops.event_subject (event_id, node_id) VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            subjects,
        )
    return ids
