"""Load approved structured projections using source-scoped, exact identifiers."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

_NODE_BATCH_SIZE = 1000


@dataclass(frozen=True)
class MasterRecord:
    kind: str
    source_id: str
    display_name: str
    attributes: Mapping[str, object] = field(default_factory=dict)
    active: bool = True


@dataclass(frozen=True)
class Identifier:
    namespace: str
    code: str
    node_id: int
    valid_from: datetime | None = None
    valid_to: datetime | None = None


def sync_nodes(
    conn: Connection[TupleRow], source: str, rows: Iterable[MasterRecord]
) -> dict[tuple[str, str], int]:
    """Upsert approved projections by stable source ID in bounded batches."""
    batch: dict[tuple[str, str], MasterRecord] = {}
    for row in rows:
        if not isinstance(row.source_id, str) or not row.source_id.strip():
            raise ValueError("a stable text source ID is required")
        key = (row.kind, row.source_id)
        if key in batch and batch[key] != row:
            raise ValueError("conflicting master records in one source batch")
        batch[key] = row
    if not batch:
        return {}

    payload = [
        {
            "kind": kind, "namespace": f"{source}.{kind}", "code": code,
            "name": row.display_name, "attributes": dict(row.attributes), "active": row.active,
        }
        for (kind, code), row in sorted(batch.items())
    ]
    nodes: dict[tuple[str, str], int] = {}
    # A stable source key is a permanent identifier. Dated codes use separate namespaces.
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.spine'), hashtext(%s))", (source,))
        # PostgreSQL underestimates the size of jsonb_to_recordset in the joins below.
        for offset in range(0, len(payload), _NODE_BATCH_SIZE):
            result = conn.execute(
                """
                WITH incoming AS MATERIALIZED (
                    SELECT * FROM jsonb_to_recordset(%s) AS x(
                        kind text, namespace text, code text, name text, attributes jsonb, active bool
                    )
                ), existing AS MATERIALIZED (
                    SELECT x.*, i.node_id FROM incoming x JOIN ops.identifier i
                      ON i.namespace = x.namespace AND i.raw_code = x.code
                     AND i.valid_from = '-infinity' AND i.valid_to IS NULL
                ), fresh AS MATERIALIZED (
                    SELECT x.*, nextval(pg_get_serial_sequence('ops.node', 'id')) AS node_id
                    FROM incoming x LEFT JOIN existing e USING (namespace, code)
                    WHERE e.node_id IS NULL
                ), updated AS (
                    UPDATE ops.node n SET display_name = e.name, attributes_json = e.attributes,
                        active = e.active, updated_at = clock_timestamp()
                    FROM existing e
                    -- Bound the target scan even when the planner underestimates existing.
                    WHERE n.id = ANY (ARRAY(SELECT node_id FROM existing))
                    AND n.id = e.node_id
                    AND (n.display_name, n.attributes_json, n.active)
                        IS DISTINCT FROM (e.name, e.attributes, e.active)
                ), inserted AS (
                    INSERT INTO ops.node (id, kind, display_name, attributes_json, active)
                    OVERRIDING SYSTEM VALUE
                    SELECT node_id, kind, name, attributes, active FROM fresh RETURNING id
                ), identified AS (
                    INSERT INTO ops.identifier (namespace, raw_code, normalized_code, node_id)
                    SELECT namespace, code, lower(code), node_id FROM fresh JOIN inserted ON id = node_id
                )
                SELECT kind, code, node_id FROM existing UNION ALL
                SELECT kind, code, node_id FROM fresh
                """,
                (Jsonb(payload[offset:offset + _NODE_BATCH_SIZE]),),
            )
            nodes.update(((kind, code), node_id) for kind, code, node_id in result)
    return nodes


def sync_identifiers(conn: Connection[TupleRow], rows: Iterable[Identifier]) -> None:
    """Preserve punctuation and zeros. Close an open period before starting its successor."""
    periods = sorted(
        rows,
        key=lambda row: (
            row.valid_to is None, row.namespace, row.code,
            row.valid_from.isoformat() if row.valid_from else "",
        ),
    )
    if not periods:
        return
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ops.identifiers'))")
        cursor.executemany(
            """
            WITH prior AS (
                UPDATE ops.identifier SET valid_to = coalesce(valid_to, %(end)s)
                WHERE namespace = %(namespace)s AND raw_code = %(code)s
                  AND valid_from = coalesce(%(start)s::timestamptz, '-infinity') AND node_id = %(node)s
                  AND (valid_to IS NULL OR %(end)s::timestamptz IS NULL OR valid_to = %(end)s)
                RETURNING id
            )
            INSERT INTO ops.identifier
                (namespace, raw_code, normalized_code, node_id, valid_from, valid_to)
            SELECT %(namespace)s, %(code)s, lower(%(code)s), %(node)s,
                   coalesce(%(start)s::timestamptz, '-infinity'), %(end)s
            WHERE NOT EXISTS (SELECT 1 FROM prior)
            """,
            [
                {"namespace": r.namespace, "code": r.code, "node": r.node_id,
                 "start": r.valid_from, "end": r.valid_to}
                for r in periods
            ],
        )


def source_rows[T](rows: Iterable[T] | Callable[[], Iterable[T]]) -> Iterable[T]:
    """Consume rows or a callback backed by a read-only source cursor."""
    return rows() if callable(rows) else rows
