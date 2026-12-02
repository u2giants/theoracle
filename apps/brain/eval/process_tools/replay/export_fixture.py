"""Build the synthetic replay fixture and export it as OCEL 2.0 JSON.

Run in the brain environment against a disposable database:
  DATABASE_URL=... uv run python eval/process_tools/replay/export_fixture.py OUT.json
Synthetic data only: split deliveries, two orders sharing a customer PO and
SKU, a rework (second invoice), tied dates and one incomplete order.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, timedelta

import psycopg

from brain.config import get_settings
from brain.extract.events import export_ocel
from brain.extract.order_history import Order, ingest_order

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def build(conn: psycopg.Connection) -> None:
    for i in range(6):
        o = Order(key=f"F-{i}", customer="C1")  # one shared customer for all
        o.lines.append(
            {
                "id": f"l{i}",
                "line_no": 1,
                "sku": "S1",
                "po": "P1",
                "created": T0 + timedelta(days=i),
                "qty": 1,
                "prod_ref": f"PO{i}" if i != 5 else "",
            }
        )
        o.lines.append(
            {
                "id": f"m{i}",
                "line_no": 2,
                "sku": "S2",
                "po": "P1",
                "created": T0 + timedelta(days=i),
                "qty": 1,
                "prod_ref": "",
            }
        )
        o.picks[f"l{i}"] += [f"A{i}", f"B{i}"]  # split delivery
        if i != 4:  # F-4 has incomplete history (no invoice)
            o.invoices[f"l{i}"].append((f"I{i}", date(2026, 3, 1) + timedelta(days=i)))
        if i == 2:  # rework: a second invoice
            o.invoices[f"l{i}"].append((f"R{i}", date(2026, 3, 9)))
        if i == 3:  # tied: invoiced the same day the PO was sent
            o.invoices[f"m{i}"].append((f"T{i}", date(2026, 2, 1)))
        prod = {
            f"PO{i}": {
                "number": f"PO{i}",
                "sent_po_date": date(2026, 2, 1),
                "etd": date(2026, 2, 20),
                "eta": None,
                "warehouse_date": None,
                "actual_ship_date": None,
            }
        }
        ingest_order(conn, o, prod)
    conn.commit()


def main() -> None:
    with psycopg.connect(get_settings().database_url) as conn:
        conn.execute("TRUNCATE cmap.source CASCADE")
        conn.execute("TRUNCATE cmap.process_object CASCADE")
        build(conn)
        doc = export_ocel(conn)
    with open(sys.argv[1], "w") as fh:
        json.dump(doc, fh, sort_keys=True)


if __name__ == "__main__":
    main()
