"""Exercise POE NJ delivery exposure and restricted graph hops in real Postgres."""

from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from psycopg.rows import TupleRow
from test_ops_bitemporal_beliefs import day, insert_id, node, recorded
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.analytics_igraph import (
    RoleMisroutes,
    analyze_workspace_snapshot,
    load_workspace_snapshot,
)
from ops.graph_store import Citation, SupportRef, record_edge
from ops.intake_adapter import Message, ingest_message
from ops.traversal import blast_radius_bfs


def restricted_sheet(conn: Connection[TupleRow], employee: UUID) -> SupportRef:
    item = insert_id(
        conn, """INSERT INTO ops.evidence_item (origin, external_id, allowed_employee_ids)
                 VALUES ('clickup_doc_restricted', 'fixture-private', ARRAY[%s]::uuid[]) RETURNING id""",
        employee,
    )
    row = insert_id(
        conn, """INSERT INTO ops.sheet_row
                     (workbook_item_id, sheet_name, row_num, headers_json, typed_cells_json)
                 VALUES (%s, 'Synthetic', 1, '[]', '{}') RETURNING id""",
        item,
    )
    return SupportRef("restricted-doc", Citation(sheet_row_id=row))


def restricted_doc_span(conn: Connection[TupleRow], employee: UUID) -> SupportRef:
    item = ingest_message(
        conn, Message(
            "clickup_doc_restricted", "fixture-doc", "Synthetic schedule change", "test", "copy",
            allowed_employee_ids=(employee,),
        ),
    )
    row = conn.execute(
        """SELECT s.id, o.independence_key FROM ops.evidence_span s
           JOIN ops.evidence_occurrence o ON o.evidence_id = s.evidence_id WHERE s.evidence_id = %s""",
        (item,),
    ).fetchone()
    assert row is not None
    return SupportRef(str(row[1]), Citation(evidence_span_id=int(row[0])))


def test_restricted_hop_invisible_no_side_channel(ops_db: Connection[TupleRow]) -> None:
    allowed, denied = uuid4(), uuid4()
    vendor, production, order, shipment = [
        node(ops_db, kind) for kind in ("vendor_factory", "production_po", "sales_order", "shipment")
    ]
    public = recorded(ops_db)
    private = restricted_doc_span(ops_db, allowed)
    first = record_edge(
        ops_db, vendor, "SUPPLIES", production, slack_days=0, deadline_known=True, supports=[public],
    )
    record_edge(
        ops_db, shipment, "FULFILLS", order, slack_days=0, deadline_known=True, supports=[public],
    )
    baseline = blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=denied)
    second = record_edge(
        ops_db, production, "LINKED_BY_CUSTOMER_PO", order, slack_days=0,
        deadline_known=True, supports=[private],
    )
    assert blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=denied) == baseline
    visible = blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=allowed)
    assert [hop.node_id for hop in visible] == [production, order, shipment]
    assert visible[1].edge_path == (first, second)
    assert [hop.citations for hop in visible] == [
        (public.citation,), (private.citation,), (public.citation,),
    ]

    ops_db.execute("SET LOCAL ROLE oracle_ops")
    ops_db.execute("SELECT set_config('ops.employee_id', %s, true)", (str(denied),))
    assert blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=denied) == baseline
    assert ops_db.execute("SELECT id FROM ops.edge WHERE id = %s", (second,)).fetchone() is None
    assert ops_db.execute(
        "SELECT id FROM ops.visible_edge_support(%s, %s)", (second, allowed),
    ).fetchone() is None
    ops_db.execute("SELECT set_config('ops.employee_id', %s, true)", (str(allowed),))
    assert blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=allowed) == visible


def test_mixed_edge_support_returns_only_authorized_citations(ops_db: Connection[TupleRow]) -> None:
    allowed, denied = uuid4(), uuid4()
    vendor, production = node(ops_db, "vendor_factory"), node(ops_db, "production_po")
    public, private = recorded(ops_db), restricted_sheet(ops_db, allowed)
    record_edge(
        ops_db, vendor, "SUPPLIES", production, slack_days=0, deadline_known=True,
        supports=[public, private],
    )
    hidden, = blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=denied)
    visible, = blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=allowed)
    assert hidden.citations == (public.citation,)
    assert visible.citations == (public.citation, private.citation)


@pytest.mark.parametrize(
    ("slack", "date_known", "expected"),
    [(20, True, 0), (3, True, 7), (None, False, None)],
)
def test_slack_for_open_sales_order_and_delivery_order(
    ops_db: Connection[TupleRow], slack: int | None, date_known: bool, expected: int | None,
) -> None:
    # shipping-terms-and-delivery-responsibility.md, “What counts as the delivery
    # date, by sales-order term”: POE NJ includes the Delivery Order (D.O.).
    # A sailing date alone is excluded; this forecast is for the D.O. window.
    vendor = node(ops_db, "vendor_factory")
    production = node(ops_db, "production_po")
    order = node(ops_db, "sales_order")
    closed = node(ops_db, "sales_order", active=False)
    shipment = node(ops_db, "shipment")
    support = recorded(ops_db)
    record_edge(
        ops_db, vendor, "SUPPLIES", production, supports=[support], deadline_known=True, slack_days=0,
    )
    for target in (order, closed):
        record_edge(
            ops_db, production, "LINKED_BY_CUSTOMER_PO", target, supports=[support],
            deadline_known=date_known, slack_days=slack,
        )
    window = {
        "shipping_term": "POE NJ",
        "milestone": "Delivery Order (D.O.)",
        "window_start": "2026-12-15",
        "window_end": "2026-12-19",
    }
    record_edge(
        ops_db, shipment, "FULFILLS", order, supports=[support], deadline_known=True, slack_days=0,
        condition_json=window,
    )
    hits = blast_radius_bfs(ops_db, vendor, upstream_slip_days=10, employee_id=uuid4())
    assert [hop.node_id for hop in hits] == ([production] if expected == 0 else [production, order, shipment])
    if expected != 0:
        assert [hop.projected_slip for hop in hits[1:]] == [expected, expected]
        assert hits[-1].condition_json == window
        assert hits[-1].deadline_note == (None if date_known else "deadline not known")
    assert all(hop.citations == (support.citation,) for hop in hits)


def test_bitemporal_edge_and_cycle_traversal(ops_db: Connection[TupleRow]) -> None:
    start, end = node(ops_db, "shipment"), node(ops_db, "shipment")
    support = recorded(ops_db)
    past = record_edge(
        ops_db, start, "BLOCKS", end, supports=[support], valid_from=day(12), valid_to=day(16),
        recorded_at=day(20), deadline_known=True, slack_days=0,
    )
    record_edge(
        ops_db, end, "BLOCKS", start, supports=[support], recorded_at=day(12),
        deadline_known=True, slack_days=0,
    )
    employee = uuid4()
    assert blast_radius_bfs(
        ops_db, start, upstream_slip_days=10, employee_id=employee, as_of=day(15), known_at=day(15),
    ) == []
    hits = blast_radius_bfs(
        ops_db, start, upstream_slip_days=10, employee_id=employee, as_of=day(15), known_at=day(25),
    )
    assert [hit.edge_id for hit in hits] == [past]
    assert blast_radius_bfs(
        ops_db, start, upstream_slip_days=10, employee_id=employee, as_of=day(16), known_at=day(25),
    ) == []


def test_igraph_only_uses_authorized_snapshot(ops_db: Connection[TupleRow]) -> None:
    allowed, denied = uuid4(), uuid4()
    roles = [node(ops_db, "role") for _ in range(3)]
    sources = [node(ops_db, "clickup_task") for _ in range(2)]
    ordinary = recorded(ops_db)
    restricted = restricted_sheet(ops_db, allowed)
    record_edge(ops_db, roles[0], "HANDS_OFF_TO", roles[1], supports=[ordinary])
    record_edge(ops_db, roles[1], "HANDS_OFF_TO", roles[0], supports=[restricted])
    record_edge(ops_db, roles[1], "HANDS_OFF_TO", roles[2], supports=[ordinary])
    record_edge(ops_db, sources[0], "MISROUTED_TO", roles[2], supports=[ordinary])
    record_edge(ops_db, sources[1], "MISROUTED_TO", roles[2], supports=[restricted])
    visible = analyze_workspace_snapshot(load_workspace_snapshot(ops_db, employee_id=allowed))
    hidden = analyze_workspace_snapshot(load_workspace_snapshot(ops_db, employee_id=denied))
    assert visible.cycle_components == (tuple(roles[:2]),)
    assert visible.role_misroutes == (RoleMisroutes(roles[2], tuple(sources)),)
    assert next(score for score in visible.centrality if score.node_id == roles[1]).betweenness == 1
    assert hidden.cycle_components == () and hidden.role_misroutes == ()
    assert sources[1] not in {entry.node_id for entry in hidden.centrality}
