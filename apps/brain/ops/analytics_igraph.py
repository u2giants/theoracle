"""Offline igraph analytics for a single authorized workspace snapshot."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from uuid import UUID

import igraph
from psycopg import Connection
from psycopg.rows import TupleRow, class_row
from psycopg.types.json import Jsonb

from ops.graph_store import support_employee


@dataclass(frozen=True)
class SnapshotEdge:
    from_node_id: int
    to_node_id: int
    rel_type: str


@dataclass(frozen=True)
class NodeCentrality:
    node_id: int
    degree: int
    betweenness: float


@dataclass(frozen=True)
class RoleMisroutes:
    role_node_id: int
    source_node_ids: tuple[int, ...]


@dataclass(frozen=True)
class WorkspaceAnalytics:
    centrality: tuple[NodeCentrality, ...]
    cycle_components: tuple[tuple[int, ...], ...]
    role_misroutes: tuple[RoleMisroutes, ...]


def load_workspace_snapshot(
    conn: Connection[TupleRow], *, employee_id: UUID
) -> list[SnapshotEdge]:
    """Fetch only active, presently supported edges for the authorized workspace user."""
    with conn.cursor(row_factory=class_row(SnapshotEdge)) as cur:
        return cur.execute(
            """SELECT DISTINCT e.from_node_id, e.to_node_id, e.rel_type
               FROM ops.edge e
               JOIN ops.node src ON src.id = e.from_node_id AND src.active
               JOIN ops.node dst ON dst.id = e.to_node_id AND dst.active
               WHERE e.status = 'current' AND e.stance <> 'proposal'
                 AND e.valid_from <= statement_timestamp()
                 AND (e.valid_to IS NULL OR statement_timestamp() < e.valid_to)
                 AND e.recorded_at <= statement_timestamp()
                 AND (e.known_to IS NULL OR statement_timestamp() < e.known_to)
                 AND EXISTS (SELECT FROM ops.visible_edge_support(e.id, %s))
               ORDER BY e.from_node_id, e.to_node_id, e.rel_type""",
            (support_employee(employee_id),),
        ).fetchall()


def analyze_workspace_snapshot(edges: Sequence[SnapshotEdge]) -> WorkspaceAnalytics:
    """Run offline from a previously authorized snapshot, without database privileges."""
    endpoints = {(edge.from_node_id, edge.to_node_id) for edge in edges}
    nodes = sorted({node for pair in endpoints for node in pair})
    positions = {node: idx for idx, node in enumerate(nodes)}
    graph = igraph.Graph(
        n=len(nodes), edges=[(positions[src], positions[dst]) for src, dst in sorted(endpoints)],
        directed=True,
    )
    degrees: list[int] = graph.degree()
    betweenness: list[float] = graph.betweenness(directed=True)
    centrality = tuple(
        NodeCentrality(node, degree, score)
        for node, degree, score in zip(nodes, degrees, betweenness, strict=True)
    )
    components: list[list[int]] = list(graph.connected_components(mode="strong"))
    cycles = []
    for component in components:
        members = tuple(sorted(nodes[idx] for idx in component))
        if len(members) > 1 or (members[0], members[0]) in endpoints:
            cycles.append(members)

    misroutes: dict[int, set[int]] = defaultdict(set)
    for edge in edges:
        if edge.rel_type == "MISROUTED_TO":
            misroutes[edge.to_node_id].add(edge.from_node_id)
    return WorkspaceAnalytics(
        centrality,
        tuple(sorted(cycles)),
        tuple(RoleMisroutes(role, tuple(sorted(sources)))
              for role, sources in sorted(misroutes.items()) if len(sources) > 1),
    )

def refresh_workspace_analytics(conn: Connection[TupleRow], employee_id: UUID) -> bool:
    """Publish one private, employee-scoped snapshot only if its rights still match."""
    row = conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton").fetchone()
    assert row is not None
    version = row[0]
    snapshot = analyze_workspace_snapshot(load_workspace_snapshot(conn, employee_id=employee_id))
    conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton FOR SHARE")
    return conn.execute(
        """INSERT INTO ops.workspace_analytics (employee_id, rights_version, snapshot)
           SELECT %s, rights_version, %s FROM ops.privacy_state
           WHERE singleton AND rights_version = %s
           ON CONFLICT (employee_id) DO UPDATE SET rights_version = EXCLUDED.rights_version,
               snapshot = EXCLUDED.snapshot, refreshed_at = clock_timestamp()
           RETURNING employee_id""", (employee_id, Jsonb(asdict(snapshot)), version),
    ).fetchone() is not None
