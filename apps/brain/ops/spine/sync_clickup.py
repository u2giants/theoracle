"""ClickUp task identities from an approved structured projection."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.events_sync import RecordedEvent, sync_events
from ops.spine import MasterRecord, source_rows, sync_nodes


def sync_clickup(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
) -> dict[tuple[str, str], int]:
    """Load task IDs without copying private task titles or free text."""
    tasks = (MasterRecord("clickup_task", row.source_id, row.source_id, active=row.active)
             for row in source_rows(rows))
    return sync_nodes(conn, "clickup", tasks)


type Change = Literal["status", "comment_reply", "custom_field", "archived", "restored", "deleted"]


@dataclass(frozen=True)
class TaskChange:
    event_id: str
    task_id: str
    at: datetime
    change: Change
    origin: str
    field_id: str | None = None
    before_status: str | None = None
    after_status: str | None = None


def sync_task_history(conn: Connection[TupleRow], rows: Iterable[TaskChange]) -> int:
    """Apply OPS-11: archived work remains learnable history. Delete wins over replay."""
    history = sorted(rows, key=lambda row: (row.at, row.event_id))
    lifecycle = {"archived", "restored", "deleted"}
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.clickup_history'))")
        task_ids = sorted({row.task_id for row in history})
        existing = {
            code: (node, state, stamp, event)
            for code, node, state, stamp, event in conn.execute(
                """
                SELECT i.raw_code, n.id, n.attributes_json->>'task_state',
                       (n.attributes_json->>'state_at')::timestamptz, n.attributes_json->>'state_event'
                FROM ops.identifier i JOIN ops.node n ON n.id = i.node_id
                WHERE i.namespace = 'clickup.clickup_task' AND i.raw_code = ANY(%s)
                """,
                (task_ids,),
            )
        }
        states = {task: (state, at, key) for task, (_, state, at, key) in existing.items()}
        for row in history:
            if row.at.utcoffset() is None:
                raise ValueError("ClickUp history requires a timezone-aware date")
            state, at, key = states.get(row.task_id, (None, None, None))
            if state == "deleted" or row.change not in lifecycle:
                continue
            if row.change == "deleted" or at is None or (row.at, row.event_id) > (at, key or ""):
                states[row.task_id] = (row.change, row.at, row.event_id)
        records = []
        for task in task_ids:
            state, at, key = states.get(task, (None, None, None))
            records.append(MasterRecord(
                "clickup_task", task, task,
                {"task_state": state, "state_at": at.isoformat() if at else None, "state_event": key},
                state not in {"archived", "deleted"},
            ))
        nodes = sync_nodes(conn, "clickup", records)
        deleted_ids = [nodes["clickup_task", task] for task in task_ids
                       if states.get(task, (None, None, None))[0] == "deleted"]
        if deleted_ids:
            conn.execute(
                """
                DELETE FROM ops.event e USING ops.event_subject s
                WHERE e.id = s.event_id AND s.node_id = ANY(%s::bigint[])
                  AND e.record_ref_json->>'connector' = 'clickup'
                """,
                (deleted_ids,),
            )
        deleted = set(deleted_ids)
        return len(sync_events(conn, "clickup", (
            RecordedEvent(
                row.event_id, "ClickUp archive observed" if row.origin == "snapshot" else f"ClickUp {row.change}",
                row.at, nodes["clickup_task", row.task_id],
                coverage_scope="task_history",
                provenance={"source": "cmap.intake_item" if row.origin in {"snapshot", "collector"}
                            else "cmap.clickup_task_event", "origin": row.origin,
                            "confidence": "inferred" if row.origin in {"inferred", "snapshot"} else "recorded",
                            "field_id": row.field_id, "before_status": row.before_status,
                            "after_status": row.after_status},
            )
            for row in history if nodes["clickup_task", row.task_id] not in deleted
            and (row.origin != "snapshot" or row.change == "archived")
        )))
