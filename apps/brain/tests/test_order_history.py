"""Order history → OCEL events and links (#768). All identifiers are synthetic."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import patch

import pytest

from brain.extract.events import coverage_ledger, journey
from brain.extract.order_history import SCOPE, Order, ingest_order
from brain.intake.retract import retract_or_delete_source_data


def _order(
    key: str, prod_ref: str = "PX1", sku: str = "SKU-A", po: str = "CPO-1"
) -> Order:
    o = Order(key=key, customer="CUST-1")
    o.lines.append(
        {
            "id": f"{key}-l1",
            "line_no": 1,
            "sku": sku,
            "po": po,
            "created": datetime(2026, 3, 1, tzinfo=UTC),
            "qty": 10,
            "prod_ref": prod_ref,
        }
    )
    o.lines.append(
        {
            "id": f"{key}-l2",
            "line_no": 2,
            "sku": "SKU-B",
            "po": po,
            "created": datetime(2026, 3, 1, tzinfo=UTC),
            "qty": 5,
            "prod_ref": "",
        }
    )
    o.picks[f"{key}-l1"] += ["T1", "T2"]  # split shipment
    o.invoices[f"{key}-l1"].append(("INV1", date(2026, 5, 2)))
    return o


PRODUCTION = {
    "PX1": {
        "number": "PX1",
        "factory": "fac-1",
        "sent_po_date": date(2026, 3, 5),
        "etd": date(2026, 4, 1),
        "eta": None,
        "warehouse_date": date(2026, 4, 20),
        "actual_ship_date": None,
    }
}


def _links(db: Any, qualifier: str) -> list[tuple[str, str]]:
    return db.execute(
        "SELECT from_key, to_key FROM cmap.process_object_link WHERE qualifier = %s "
        "AND retracted_at IS NULL ORDER BY 1, 2",
        (qualifier,),
    ).fetchall()


def test_order_events_links_and_split_shipment(db: Any) -> None:
    counts = ingest_order(db, _order("01-100"), PRODUCTION)
    db.commit()
    # 2 line entries + 3 dated milestones + 1 invoice
    assert counts["events"] == 6
    assert _links(db, "fulfills") == [("pick:T1", "01-100#1"), ("pick:T2", "01-100#1")]
    assert _links(db, "allocated_to") == [("01-100#1", "production_order:PX1")]
    assert _links(db, "bills") == [("invoice:INV1", "01-100#1")]
    assert _links(db, "made_by") == [("production_order:PX1", "factory:fac-1")]
    j = journey(db, SCOPE, "01-100")
    assert {ln["order_line"] for ln in j["lines"]} == {"01-100#1", "01-100#2"}
    # every quote is the exact stored row text
    bad = db.execute(
        "SELECT count(*) FROM cmap.process_event e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "WHERE position(e.quote in c.text) = 0"
    ).fetchone()[0]
    assert bad == 0


@pytest.mark.parametrize("factory", ["fac-1", None])
def test_shared_production_order_factory(factory: str | None) -> None:
    order = _order("01-100")
    order.lines[1]["prod_ref"] = "PX1"
    production = {"PX1": {**PRODUCTION["PX1"], "factory": factory}}
    with (
        patch("brain.extract.order_history._store", return_value=("source", "chunk")),
        patch("brain.extract.order_history.upsert_event"),
        patch("brain.extract.order_history.refresh_coverage"),
        patch("brain.extract.order_history.add_object_link", return_value=True) as link,
    ):
        counts = ingest_order(None, order, production)

    calls = [call.kwargs for call in link.call_args_list]
    assert counts["links"] == 11 + int(factory is not None)
    assert [c["from_key"] for c in calls if c["qualifier"] == "allocated_to"] == [
        "01-100#1",
        "01-100#2",
    ]
    factories = [(c["from_key"], c["to_key"]) for c in calls if c["qualifier"] == "made_by"]
    assert factories == ([("production_order:PX1", "factory:fac-1")] if factory else [])


def test_shared_po_and_sku_never_cross_orders(db: Any) -> None:
    ingest_order(db, _order("01-100"), PRODUCTION)
    # Same customer PO and SKU, but names no production order: no allocation.
    ingest_order(db, _order("01-200", prod_ref=""), PRODUCTION)
    db.commit()
    assert _links(db, "allocated_to") == [("01-100#1", "production_order:PX1")]
    j = journey(db, SCOPE, "01-200")
    assert all(
        not ln["shipments"]
        or all(s["to_key"].startswith("01-200#") for s in ln["shipments"])
        for ln in j["lines"]
    )


def test_rerun_is_noop_and_change_retracts_old_version(db: Any) -> None:
    ingest_order(db, _order("01-100"), PRODUCTION)
    db.commit()
    again = ingest_order(db, _order("01-100"), PRODUCTION)
    assert again["skipped"] == 1
    changed = _order("01-100")
    changed.picks["01-100-l1"] = ["T1"]
    ingest_order(db, changed, PRODUCTION)
    db.commit()
    assert _links(db, "fulfills") == [("pick:T1", "01-100#1")]


def test_retraction_removes_events_and_coverage(db: Any) -> None:
    ingest_order(db, _order("01-100"), PRODUCTION)
    db.commit()
    assert any(s["complete_cases"] for s in coverage_ledger(db))
    ids = [
        r[0]
        for r in db.execute(
            "SELECT id::text FROM cmap.source WHERE origin = 'order_history'"
        ).fetchall()
    ]
    retract_or_delete_source_data(db, ids)
    db.commit()
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_event WHERE origin = 'order_history'"
        ).fetchone()[0]
        == 0
    )
    assert not any(s["complete_cases"] for s in coverage_ledger(db))
