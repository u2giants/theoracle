"""Project graph relationships with receipts from the recorded Master Spine."""

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.graph_store import lock_graph_writes

_PROJECT = """
WITH recorded AS MATERIALIZED (
    SELECT id, activity, occurred_at, record_ref_json->>'connector' AS connector,
           lower(btrim(record_ref_json->>'stage_name')) AS stage_name
    FROM ops.event
    WHERE basis = 'recorded' AND evidence_span_id IS NULL AND occurred_at IS NOT NULL
      AND record_ref_json->>'connector' IN ('designflow', 'coldlion')
      AND record_ref_json->>'active' IS DISTINCT FROM 'false'
), subjects AS MATERIALIZED (
    SELECT s.event_id, s.node_id, s.qualifier, n.kind, lower(btrim(n.display_name)) AS name
    FROM recorded r JOIN ops.event_subject s ON s.event_id = r.id
    JOIN ops.node n ON n.id = s.node_id AND n.active
), order_receipts AS MATERIALIZED (
    SELECT r.id AS event_id, line.node_id AS line_id, line.name AS item_code, so.node_id AS order_id
    FROM recorded r
    JOIN subjects line ON line.event_id = r.id AND line.kind = 'order_line' AND line.qualifier = 'subject'
    JOIN subjects so ON so.event_id = r.id AND so.kind = 'sales_order' AND so.qualifier = 'sales_order'
    WHERE r.connector = 'coldlion' AND r.activity = 'Sales order receipt'
), item_codes AS (
    SELECT i.normalized_code, min(i.node_id) AS item_id
    FROM ops.identifier i JOIN ops.node n ON n.id = i.node_id AND n.active AND n.kind = 'item'
    WHERE i.namespace LIKE '%.sku' AND i.valid_from <= statement_timestamp()
      AND (i.valid_to IS NULL OR i.valid_to > statement_timestamp())
    GROUP BY i.normalized_code HAVING count(DISTINCT i.node_id) = 1
), stage_names AS (
    SELECT lower(btrim(display_name)) AS stage_name, min(id) AS stage_id
    FROM ops.node WHERE kind = 'stage_definition' AND active
    GROUP BY lower(btrim(display_name)) HAVING count(*) = 1
), receipts AS (
    SELECT factory.node_id AS src, 'SUPPLIES' AS rel, po.node_id AS dst, r.id AS event_id
    FROM recorded r
    JOIN subjects po ON po.event_id = r.id AND po.kind = 'production_po' AND po.qualifier = 'subject'
    JOIN subjects factory ON factory.event_id = r.id AND factory.kind = 'vendor_factory'
        AND factory.qualifier = 'factory'
    WHERE r.connector = 'designflow' AND r.activity = 'Production PO recorded'
    UNION
    SELECT receipt.line_id, relation.rel, receipt.order_id, receipt.event_id
    FROM order_receipts receipt CROSS JOIN (VALUES ('FULFILLS'), ('BLOCKS')) AS relation(rel)
    UNION
    SELECT item.item_id, 'BLOCKS', receipt.line_id, receipt.event_id
    FROM order_receipts receipt JOIN item_codes item ON item.normalized_code = receipt.item_code
    UNION
    SELECT item.node_id, 'REQUIRES_STAGE', stage.stage_id, r.id
    FROM recorded r JOIN stage_names stage ON stage.stage_name = r.stage_name
    JOIN subjects item ON item.event_id = r.id AND item.kind = 'item'
    WHERE r.stage_name <> ''
), wanted AS MATERIALIZED (
    -- The earliest live receipt establishes each relationship and its valid time.
    SELECT DISTINCT ON (src, rel, dst) src, rel, dst, r.occurred_at AS valid_from, event_id
    FROM receipts
    JOIN recorded r ON r.id = event_id
    JOIN ops.node source ON source.id = src
    JOIN ops.node target ON target.id = dst
    JOIN ops.edge_ontology o ON (o.from_kind, o.rel_type, o.to_kind) = (source.kind, rel, target.kind)
    ORDER BY src, rel, dst, r.occurred_at, event_id
), unchanged AS MATERIALIZED (
    SELECT e.id, w.src, w.rel, w.dst
    FROM ops.edge e JOIN wanted w ON (e.from_node_id, e.rel_type, e.to_node_id) = (w.src, w.rel, w.dst)
    JOIN ops.edge_support s ON s.edge_id = e.id AND s.event_id = w.event_id
    WHERE e.status = 'current' AND e.known_to IS NULL AND e.valid_to IS NULL
      AND e.condition_json = '{"projection":"recorded_spine"}'::jsonb
      AND e.valid_from = w.valid_from
), changed_at AS MATERIALIZED (
    SELECT clock_timestamp() AS stamp
), retired AS (
    UPDATE ops.edge e SET status = 'superseded', known_to = changed_at.stamp
    FROM changed_at
    WHERE e.status = 'current' AND e.known_to IS NULL
      AND e.condition_json = '{"projection":"recorded_spine"}'::jsonb
      AND NOT EXISTS (SELECT FROM unchanged u WHERE u.id = e.id)
), inserted AS (
    INSERT INTO ops.edge (from_node_id, rel_type, to_node_id, stance, valid_from, recorded_at, condition_json)
    SELECT w.src, w.rel, w.dst, 'practice', w.valid_from, changed_at.stamp, '{"projection":"recorded_spine"}'
    FROM wanted w CROSS JOIN changed_at
    WHERE NOT EXISTS (SELECT FROM unchanged u WHERE (u.src, u.rel, u.dst) = (w.src, w.rel, w.dst))
    ORDER BY w.src, w.rel, w.dst
    RETURNING id, from_node_id, rel_type, to_node_id
), supported AS (
    INSERT INTO ops.edge_support (edge_id, event_id, independence_key)
    SELECT i.id, w.event_id, 'recorded-spine:' || w.event_id
    FROM inserted i JOIN wanted w ON (i.from_node_id, i.rel_type, i.to_node_id) = (w.src, w.rel, w.dst)
)
SELECT (SELECT count(*) FROM inserted), (SELECT count(*) FROM wanted)
"""


def sync_recorded_edges(conn: Connection[TupleRow], *, total: bool = False) -> int:
    """Return new edge versions or the total snapshot size. Preserve earlier receipts when source links change."""
    with conn.transaction():
        lock_graph_writes(conn)
        # This runs before autovacuum can see the spine writes. Stale estimates
        # can turn joins between materialized batches into quadratic scans.
        plan = conn.execute("SHOW enable_nestloop").fetchone()
        assert plan is not None
        conn.execute("SET LOCAL enable_nestloop = off")
        row = conn.execute(_PROJECT).fetchone()
        conn.execute("SELECT set_config('enable_nestloop', %s, true)", (plan[0],))
        assert row is not None
        return int(row[1] if total else row[0])
