"""ColdLion ERP projections, with channel-specific customer accounts."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.events_sync import RecordedEvent, reconcile_events
from ops.spine import MasterRecord, source_rows, sync_nodes

CHANNELS = ("store", "website", "marketplace")


def _project(rows: Iterable[MasterRecord]) -> Iterator[MasterRecord]:
    for row in rows:
        if row.kind == "customer_account":
            channel = row.attributes.get("channel")
            if channel not in (*CHANNELS, "unclassified"):
                raise ValueError("ColdLion customer account requires an explicit channel")
            yield replace(row, source_id=f"{channel}:{row.source_id}")
        elif row.kind == "licensor" and row.source_id == "VM":
            yield replace(row, display_name="Paramount")
        else:
            yield row


def sync_coldlion(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
) -> dict[tuple[str, str], int]:
    """Load ERP records without collapsing customer accounts across channels."""
    return sync_nodes(conn, "coldlion", _project(source_rows(rows)))


def sync_order_history(conn: Connection[TupleRow], source: Connection[TupleRow]) -> int:
    """Check each landed parent independently and retain the component IDs used."""
    customers = [
        MasterRecord("customer_account", f"{company}:{code}", name or code,
                     {"channel": "unclassified"}, active)
        for company, code, name, active in source.execute(
            """
            SELECT company_code, customer_code, customer_desc, upper(coalesce(active, '')) = 'Y'
            FROM coldlion.customer
            """
        )
    ]
    lines: list[tuple[
        str, str, int, str, datetime | None, Decimal | None, Decimal | None, list[str],
        Decimal | None, Decimal | None, bool, bool,
    ]] = source.execute(
        """
        SELECT l.id::text, coalesce(l.company_code, ''), l.sales_order_no, l.master_item_no,
               l.created_time, l.line_qty, l.prepack_qty,
               coalesce(array_agg(c.id::text ORDER BY c.id) FILTER (WHERE c.id IS NOT NULL), '{}'),
               sum(c.quantity), sum(c.order_qty),
               coalesce(bool_and(
                   coalesce(c.order_qty = (l.line_qty * c.quantity) / nullif(l.prepack_qty, 0)
                     OR (c.order_qty = 0 AND abs(l.line_qty * c.quantity) < l.prepack_qty), false)
               ) FILTER (WHERE c.id IS NOT NULL), false),
               nullif(btrim(l.pre_pack_code), '') IS NOT NULL OR coalesce(l.prepack_qty > 1, false)
        FROM coldlion.order_history_line l
        LEFT JOIN coldlion.order_history_component c ON c.line_id = l.id
        GROUP BY l.id
        """
    ).fetchall()
    masters: dict[tuple[str, str], MasterRecord] = {}
    receipts = []
    for line, company, number, sku, at, total, pack, components, recipe, ordered, matches, is_prepack in lines:
        order = f"{company}:{number}"
        masters["sales_order", order] = MasterRecord("sales_order", order, str(number))
        reconciled = bool(pack is not None and pack > 0 and components and recipe == pack and matches)
        receipt = {
            "source": "coldlion.order_history_line", "sales_order": order, "component_ids": components,
            "line_qty": str(total) if total is not None else None,
            "component_order_qty": str(ordered) if ordered is not None else None,
            "prepack_qty": str(pack) if pack is not None else None,
            "prepack_check": ("reconciled" if reconciled else "mismatch") if is_prepack else "not_applicable",
        }
        masters["order_line", line] = MasterRecord(
            "order_line", line, sku, receipt, active=receipt["prepack_check"] != "mismatch",
        )
        if at is not None:
            receipts.append((line, order, at, receipt))
    with conn.transaction():
        nodes = sync_coldlion(conn, [*customers, *masters.values()])
        conn.execute(
            """
            UPDATE ops.node n SET active = false, updated_at = clock_timestamp()
            FROM ops.identifier i WHERE i.node_id = n.id AND i.namespace = 'coldlion.customer_account'
              AND n.active AND NOT (n.id = ANY(%s::bigint[]))
            """,
            ([node for (kind, _), node in nodes.items() if kind == "customer_account"],),
        )
        return len(reconcile_events(conn, "coldlion", "order_history", (
            (RecordedEvent(line, "Sales order receipt", at, nodes["order_line", line],
                           provenance=receipt, related_subjects=((nodes["sales_order", order], "sales_order"),)),
             receipt["prepack_check"] != "mismatch")
            for line, order, at, receipt in receipts
        )))
