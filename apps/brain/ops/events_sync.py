"""Synchronize structured source transitions without importing evidence prose."""

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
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
_EVENT_BATCH_SIZE = 1000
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
    provenance: Mapping[str, object] = field(default_factory=dict)
    related_subjects: tuple[tuple[int, str], ...] = ()


def sync_events(
    conn: Connection[TupleRow],
    connector: Connector,
    rows: Iterable[RecordedEvent] | Callable[[], Iterable[RecordedEvent]],
    *,
    _active: Mapping[str, bool] | None = None,
) -> list[int]:
    """Replay an immutable event batch keyed by connector and source event ID.

    Supply the source lifecycle ID, including each resubmission or reopened attempt.
    A ClickUp status or ColdLion receipt only affects conformance if its source
    projection explicitly identifies a stage transition.
    """
    payload: dict[str, dict[str, object]] = {}
    keys = []
    for row in source_rows(rows):
        if not row.source_event_id.strip() or row.occurred_at.utcoffset() is None:
            raise ValueError("events require a source ID and timezone-aware timestamp")
        activity = row.activity
        reference: dict[str, object] = {
            "connector": connector,
            "source_event_id": row.source_event_id,
            "coverage_scope": row.coverage_scope,
            "subject_node_id": row.subject_node_id,
            **({"provenance": dict(row.provenance)} if row.provenance else {}),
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
        if _active is not None:
            reference["active"] = _active[row.source_event_id]
        if row.related_subjects:
            reference["related_subjects"] = sorted(set(row.related_subjects))
        key = json.dumps([connector, row.source_event_id], separators=(",", ":"))
        item: dict[str, object] = {
            "activity": activity, "occurred_at": row.occurred_at.isoformat(), "actor": row.actor_node_id,
            "ref": reference, "event_key": key,
        }
        if key in payload and payload[key] != item:
            raise ValueError("source event ID was reused for a different event")
        payload[key] = item
        keys.append(key)
    if not payload:
        return []
    # Preserve a consistent order when locking event keys across batches.
    ordered_payload = [payload[key] for key in sorted(payload)]
    saved = []
    with conn.transaction():
        for offset in range(0, len(ordered_payload), _EVENT_BATCH_SIZE):
            batch = ordered_payload[offset:offset + _EVENT_BATCH_SIZE]
            batch_saved = conn.execute(
                """
                INSERT INTO ops.event
                    (activity, occurred_at, actor_node_id, record_ref_json, external_event_key, basis)
                SELECT activity, occurred_at, actor, ref, event_key, 'recorded'
                FROM jsonb_to_recordset(%s) AS x(
                    activity text, occurred_at timestamptz, actor bigint, ref jsonb, event_key text
                ) ORDER BY event_key COLLATE "C"
                ON CONFLICT (external_event_key) DO UPDATE SET record_ref_json = EXCLUDED.record_ref_json
                WHERE ops.event.basis = 'recorded' AND ops.event.evidence_span_id IS NULL
                  AND (ops.event.activity, ops.event.occurred_at, ops.event.actor_node_id)
                      IS NOT DISTINCT FROM (EXCLUDED.activity, EXCLUDED.occurred_at, EXCLUDED.actor_node_id)
                  AND (ops.event.record_ref_json - 'active' = EXCLUDED.record_ref_json - 'active'
                    OR (
                      -- Older ClickUp imports missed strings and mixed-case types. Only fill nulls.
                      EXCLUDED.activity = 'ClickUp status'
                      AND EXCLUDED.record_ref_json @> '{"connector":"clickup","coverage_scope":"task_history"}'
                      AND ops.event.record_ref_json IN (
                        jsonb_set(EXCLUDED.record_ref_json, '{provenance,before_status}', 'null', false),
                        jsonb_set(EXCLUDED.record_ref_json, '{provenance,after_status}', 'null', false),
                        jsonb_set(jsonb_set(EXCLUDED.record_ref_json, '{provenance,before_status}', 'null', false),
                                  '{provenance,after_status}', 'null', false)
                      )
                    ))
                RETURNING external_event_key, id, (record_ref_json->>'subject_node_id')::bigint,
                          record_ref_json->'related_subjects'
                """,
                (Jsonb(batch),),
            ).fetchall()
            if len(batch_saved) != len(batch):
                raise ValueError("source event ID was reused for a different event")
            saved.extend(batch_saved)
        subjects: list[tuple[int, int, str]] = []
        for _, event_id, subject_id, related in saved:
            subjects.append((event_id, subject_id, "subject"))
            subjects.extend((event_id, node_id, qualifier) for node_id, qualifier in related or [])
        conn.execute(
            """
            INSERT INTO ops.event_subject (event_id, node_id, qualifier)
            SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::text[])
            ON CONFLICT DO NOTHING
            """,
            ([event for event, _, _ in subjects], [node for _, node, _ in subjects],
             [qualifier for _, _, qualifier in subjects]),
        )
    ids: dict[str, int] = {key: event_id for key, event_id, _, _ in saved}
    return [ids[key] for key in keys]


def reconcile_events(
    conn: Connection[TupleRow], connector: Connector, scope: str,
    rows: Iterable[tuple[RecordedEvent, bool]],
) -> list[int]:
    """Install a complete source scope, retaining superseded versions as history."""
    versions: dict[str, tuple[RecordedEvent, bool]] = {}
    for event, active in rows:
        revision = sha256(json.dumps(
            [event.activity, event.occurred_at.astimezone(UTC).isoformat(), event.subject_node_id,
             event.actor_node_id, vars(event.stage) if event.stage else None, event.provenance,
             sorted(set(event.related_subjects))],
            sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        version_id = f"{scope}:{event.source_event_id}:{revision}"
        version = replace(
            event, source_event_id=version_id, coverage_scope=scope,
            provenance={**event.provenance, "source_row_id": event.source_event_id},
        )
        if version_id in versions and versions[version_id][1] != active:
            raise ValueError("conflicting active state for a source event version")
        versions[version_id] = (version, active)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.event'), hashtext(%s))",
                     (f"{connector}:{scope}",))
        ids = sync_events(
            conn, connector, (event for event, _ in versions.values()),
            _active={key: active for key, (_, active) in versions.items()},
        ) if versions else []
        conn.execute(
            """
            UPDATE ops.event SET record_ref_json = jsonb_set(record_ref_json, '{active}', 'false')
            WHERE record_ref_json->>'connector' = %s AND record_ref_json->>'coverage_scope' = %s
              AND record_ref_json ? 'active' AND record_ref_json->>'active' = 'true'
              AND NOT (id = ANY(%s::bigint[]))
            """,
            (connector, scope, ids),
        )
    return ids
