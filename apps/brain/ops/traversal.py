"""Fixed, cited, downstream schedule traversal for one authenticated employee."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from psycopg import Connection
from psycopg.rows import TupleRow, class_row

from ops.graph_store import Citation, support_employee
from ops.privacy import Json

# Active is the Stage 4 spine's open-work signal. Absorbed slip never expands.
# Some relations are recorded dependent -> prerequisite, so their impact runs in reverse.
_BLAST_RADIUS = """
WITH RECURSIVE parameters AS (
    SELECT %s::uuid AS employee_id, coalesce(%s, statement_timestamp()) AS valid_at,
           coalesce(%s, statement_timestamp()) AS known_at, %s::integer AS max_hops
), walk(node_id, hop, edge_id, from_node_id, rel_type, condition_json,
        projected_slip, deadline_known, edge_path, citations) AS (
    SELECT %s::bigint, 0, NULL::bigint, NULL::bigint, NULL::text, NULL::jsonb,
           %s::numeric, true, ARRAY[]::bigint[], NULL::jsonb
    UNION ALL
    SELECT n.id, w.hop + 1, e.id, w.node_id, e.rel_type, e.condition_json,
           projection.slip, projection.slip IS NOT NULL,
           w.edge_path || e.id, support.citations
    FROM walk w
    CROSS JOIN parameters p
    CROSS JOIN LATERAL (
        SELECT e.*, e.to_node_id AS downstream
        FROM ops.edge e
        WHERE e.from_node_id = w.node_id
          -- Recorded lines also BLOCK the same order. Follow that path once.
          AND NOT (e.rel_type = 'FULFILLS' AND e.condition_json = '{"projection":"recorded_spine"}'::jsonb)
          AND e.rel_type IN ('SUPPLIES', 'BLOCKS', 'HANDS_OFF_TO', 'FULFILLS', 'LINKED_BY_CUSTOMER_PO')
          AND (e.status = 'current' AND e.valid_to IS NULL
               OR (e.status = 'superseded' OR e.status = 'current' AND e.valid_to > p.valid_at))
        UNION ALL
        SELECT e.*, e.from_node_id AS downstream
        FROM ops.edge e
        JOIN ops.node source ON source.id = e.from_node_id
        WHERE e.to_node_id = w.node_id AND e.rel_type IN ('DEPENDS_ON', 'REQUIRES_STAGE', 'FULFILLS')
          AND (e.rel_type <> 'FULFILLS' OR source.kind = 'shipment')
          AND (e.status = 'current' AND e.valid_to IS NULL
               OR (e.status = 'superseded' OR e.status = 'current' AND e.valid_to > p.valid_at))
    ) e
    JOIN ops.node n ON n.id = e.downstream AND n.active
    CROSS JOIN LATERAL (
        SELECT CASE WHEN w.deadline_known AND e.deadline_known
                    THEN greatest(0::numeric, w.projected_slip - e.slack_days) END AS slip
    ) projection
    -- ops.evidence_access runs on each source within this hop. No visible citation
    -- means no node, descendant or path count can enter the result.
    JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object(
            'evidence_span_id', s.evidence_span_id, 'sheet_row_id', s.sheet_row_id,
            'event_id', s.event_id
        ) ORDER BY s.id) AS citations
        FROM ops.visible_edge_support(e.id, p.employee_id) s
        HAVING count(*) > 0
    ) support ON true
    WHERE w.hop < p.max_hops AND (w.projected_slip > 0 OR NOT w.deadline_known)
      AND (projection.slip > 0 OR projection.slip IS NULL)
      AND e.stance <> 'proposal'
      AND e.valid_from <= p.valid_at AND (e.valid_to IS NULL OR p.valid_at < e.valid_to)
      AND e.recorded_at <= p.known_at AND (e.known_to IS NULL OR p.known_at < e.known_to)
) CYCLE node_id SET is_cycle USING path
SELECT node_id, hop, edge_id, from_node_id, rel_type, condition_json,
       projected_slip, deadline_known, edge_path, citations
FROM walk WHERE hop > 0 AND NOT is_cycle
ORDER BY hop, edge_path
"""


@dataclass(frozen=True)
class _PathRow:
    node_id: int
    hop: int
    edge_id: int
    from_node_id: int
    rel_type: str
    condition_json: dict[str, Json]
    projected_slip: Decimal | None
    deadline_known: bool
    edge_path: list[int]
    citations: list[dict[str, int | None]]


@dataclass(frozen=True)
class BlastRadiusHop:
    node_id: int
    hop: int
    edge_id: int
    from_node_id: int
    rel_type: str
    condition_json: dict[str, Json]
    projected_slip: Decimal | None
    deadline_known: bool
    edge_path: tuple[int, ...]
    citations: tuple[Citation, ...]

    @property
    def deadline_note(self) -> str | None:
        return None if self.deadline_known else "deadline not known"


def blast_radius_bfs(
    conn: Connection[TupleRow],
    start_node_id: int,
    *,
    upstream_slip_days: Decimal | int | float,
    employee_id: UUID,
    max_hops: int = 6,
    as_of: datetime | None = None,
    known_at: datetime | None = None,
) -> list[BlastRadiusHop]:
    """Return only exposed paths, with an authorized citation on each returned leg."""
    slip = Decimal(str(upstream_slip_days))
    if not slip.is_finite() or slip < 0:
        raise ValueError("upstream slip must be finite and nonnegative")
    if not 1 <= max_hops <= 6:
        raise ValueError("max_hops must be within 1–6")
    with conn.cursor(row_factory=class_row(_PathRow)) as cur:
        rows = cur.execute(
            _BLAST_RADIUS,
            (support_employee(employee_id), as_of, known_at, max_hops, start_node_id, slip),
        ).fetchall()
    return [
        BlastRadiusHop(
            row.node_id, row.hop, row.edge_id, row.from_node_id, row.rel_type,
            row.condition_json, row.projected_slip, row.deadline_known, tuple(row.edge_path),
            tuple(Citation(**ref) for ref in row.citations),
        )
        for row in rows
    ]
