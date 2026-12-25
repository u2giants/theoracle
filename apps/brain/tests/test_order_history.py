"""Order history → OCEL events and links (#768). All identifiers are synthetic."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from brain.extract import order_history as oh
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


def test_unchanged_zero_shipment_refreshes_missing_quantity_once() -> None:
    order = _order("01-100")
    order.lines[0]["shipped"] = 0
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [(1,), None]
    with (
        patch.object(oh, "_store", return_value=("source", "chunk", False)),
        patch.object(oh, "upsert_event") as event,
        patch.object(oh, "refresh_coverage"),
        patch.object(oh, "add_object_link", return_value=True),
    ):
        assert ingest_order(conn, order, PRODUCTION)["skipped"] == 0
        assert conn.execute.call_args.args[1] == (
            "source", ["01-100#1:entered", "01-100#1:invoice:INV1"]
        )
        invoice = next(c.kwargs for c in event.call_args_list if c.kwargs["activity"] == "Invoiced")
        assert invoice["attributes"]["line_shipped_qty"] == 0
        assert ingest_order(conn, order, PRODUCTION)["skipped"] == 1


def test_rerun_is_noop_and_change_retracts_old_version(db: Any) -> None:
    ingest_order(db, _order("01-100"), PRODUCTION)
    db.commit()
    again = ingest_order(db, _order("01-100"), PRODUCTION)
    assert again["skipped"] == 1
    # force re-writes events of an unchanged order (new attributes), same source.
    forced = ingest_order(db, _order("01-100"), PRODUCTION, force=True)
    assert forced["skipped"] == 0 and forced["events"] > 0
    changed = _order("01-100")
    changed.picks["01-100-l1"] = ["T1"]
    ingest_order(db, changed, PRODUCTION)
    db.commit()
    assert _links(db, "fulfills") == [("pick:T1", "01-100#1")]


def test_retraction_removes_events_and_coverage(db: Any) -> None:
    ingest_order(db, _order("01-100"), PRODUCTION)
    db.commit()
    assert any(s["cases"] for s in coverage_ledger(db))
    assert not any(s["complete_cases"] for s in coverage_ledger(db))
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
    assert not any(s["cases"] for s in coverage_ledger(db))


RUN = datetime(2026, 9, 1, tzinfo=UTC)
LATER = datetime(2026, 10, 1, tzinfo=UTC)


def _fetch(rows: list[tuple[Any, ...]], parts: Any, invoices: Any = (), picks: Any = ()) -> Order:
    """One order from source rows (id, line, item, line quantity, run) and their parts."""
    src = MagicMock()
    lines = [(i, "01", "10", ln, sku, "C", "PO", RUN, qty, "", run)
             for i, ln, sku, qty, run in rows]
    src.execute.side_effect = [
        MagicMock(fetchall=lambda r=list(r): r) for r in (lines, parts, picks, invoices)
    ]
    (order,), _ = oh.fetch_orders(src)
    return order


def test_a_pre_pack_line_counts_every_item() -> None:
    when = date(2026, 10, 2)
    order = _fetch(
        [("a", 1, "PACK", 300, RUN), ("b", 1, "PACK", 300, RUN), ("c", 1, "PACK", 300, RUN),
         ("d", 2, "ALONE", 40, RUN)],
        [("a", "X", 100, 100), ("b", "Y", 100, 100), ("c", "Z", 60, 100), ("d", "", 40, 40)],
        invoices=[("a", "I", when), ("b", "I", when), ("c", "I", when), ("d", "J", when)],
        picks=[("a", "T"), ("b", "T"), ("c", "T")],
    )
    pack, alone = order.lines
    assert (pack["qty"], pack["ordered"], pack["shipped"]) == (300, 300, 260)
    assert (alone["qty"], alone["ordered"], alone["shipped"]) == (40, 40, 40)
    assert order.invoices[pack["id"]] == [("I", when)]  # one invoice, not three
    assert order.picks[pack["id"]] == ["T"]
    text = oh.order_document(order, {})
    assert "line 1: item PACK" in text and "shipped 260, component ordered qty 300" in text
    assert "pre-pack of X ordered 100 shipped 100; Y ordered 100 shipped 100; Z ordered" in text
    assert text.count("pre-pack") == 1


def test_a_newer_copy_replaces_the_older_one() -> None:
    order = _fetch(
        [("a2", 1, "PACK", 200, LATER), ("b2", 1, "PACK", 200, LATER),
         ("a1", 1, "PACK", 200, RUN), ("old", 1, "PACK", 200, RUN)],
        [("a2", "X", 100, 100), ("b2", "Y", 100, 100), ("a1", "X", 0, 100), ("old", "W", 0, 100)],
    )
    line, = order.lines
    assert (line["ordered"], line["shipped"]) == (200, 200)  # W was replaced by Y
    assert [p[0] for p in line["pack"]] == ["X", "Y"]


def test_items_the_newest_run_did_not_rewrite_are_kept() -> None:
    order = _fetch(
        [("a2", 1, "PACK", 200, LATER), ("a1", 1, "PACK", 200, RUN), ("b1", 1, "PACK", 200, RUN)],
        [("a2", "X", 100, 100), ("a1", "X", 0, 100), ("b1", "Y", 0, 100)],
    )
    line, = order.lines
    assert (line["ordered"], line["shipped"]) == (200, 100)  # a part shipment, not a whole one


def test_an_item_replaced_long_ago_does_not_hide_a_part_shipment() -> None:
    first = datetime(2026, 8, 1, tzinfo=UTC)
    order = _fetch(
        [("a3", 1, "PACK", 200, LATER), ("a2", 1, "PACK", 200, RUN), ("b2", 1, "PACK", 200, RUN),
         ("a1", 1, "PACK", 200, first), ("w1", 1, "PACK", 200, first)],
        [("a3", "X", 100, 100), ("a2", "X", 0, 100), ("b2", "Y", 0, 100),
         ("a1", "X", 0, 100), ("w1", "W", 0, 100)],
    )
    line, = order.lines
    assert (line["ordered"], line["shipped"]) == (200, 100)
    assert [p[0] for p in line["pack"]] == ["X", "Y"]


def test_a_missing_quantity_is_not_zero() -> None:
    order = _fetch(
        [("a", 1, "PACK", 200, RUN), ("b", 1, "PACK", 200, RUN)],
        [("a", "X", 100, 100), ("b", "Y", None, 100)],
    )
    line, = order.lines
    assert (line["ordered"], line["shipped"]) == (200, None)


def test_two_items_on_one_line_number_are_both_read() -> None:
    order = _fetch(
        [("a", 6, "SKU-A", 24, RUN), ("b", 6, "SKU-B", 18, RUN), ("c", 7, "SKU-C", 1, RUN)],
        [("a", "", 24, 24), ("b", "", 18, 18), ("c", "", 0, 1)],
    )
    assert [(ln["ref"], ln["shipped"]) for ln in order.lines] == [
        ("6:SKU-A", 24), ("6:SKU-B", 18), ("7", 0),
    ]
    with (
        patch.object(oh, "_store", return_value=("source", "chunk")),
        patch.object(oh, "upsert_event") as event,
        patch.object(oh, "refresh_coverage"),
        patch.object(oh, "add_object_link"),
    ):
        ingest_order(None, order, {})
    keys = [c.kwargs["external_event_key"] for c in event.call_args_list]
    assert keys == ["01-10#6:SKU-A:entered", "01-10#6:SKU-B:entered", "01-10#7:entered"]


def test_fetch_groups_rows_and_validates_dates():
    src = MagicMock()
    rows = [
        ("a", "01", "10", 1, "sku", "A", None, None, 1, "P", RUN),
        ("b", "01", "10", 2, "sku", "B", None, "unknown", 1, "P", RUN),
    ]
    results = [rows, [("b", "", 1, 2)], [("a", "T")], [("a", "bad", date(2150, 1, 1)),
                                    ("b", "valid", date(2026, 1, 1))],
               [("P", None, None, None, None, None, None)]]
    src.execute.side_effect = [MagicMock(fetchall=lambda r=r: r) for r in results]
    orders, production = oh.fetch_orders(src, days=12)
    assert src.execute.call_args_list[0].args == (
        oh.LINES_SQL,
        {"days": 12, "only": None},
    )
    assert src.execute.call_args_list[-1].args == (oh.PRODUCTION_SQL, {"nums": ["P"]})
    order, = orders
    assert [ln.get("shipped") for ln in order.lines] == [None, 1]
    order.invoices["a"].append(("invalid", None))
    with (
        patch.object(oh, "_store", return_value=("source", "chunk")) as store,
        patch.object(oh, "upsert_event") as event,
        patch.object(oh, "refresh_coverage") as coverage,
        patch.object(oh, "add_object_link", return_value=True) as link,
    ):
        counts = ingest_order(None, order, production)
    # Line b: its shipped quantity (dated by its aligned invoice) and the invoice.
    assert counts["events"] == 2
    shipped, invoiced = (c.kwargs for c in event.call_args_list)
    assert shipped["activity"] == "Shipped to customer"
    assert shipped["attributes"]["ship_qty"] == 1.0
    assert ", shipped 1" in shipped["quote"]
    assert shipped["occurred_at"].date() == date(2026, 1, 1)
    assert invoiced["activity"] == "Invoiced"
    text = store.call_args.args[2]
    assert shipped["quote"] in text
    assert "component ordered qty 2" in text
    order.lines[1]["ordered"] = 1
    assert oh.order_document(order, production) != text
    bills = [c.kwargs for c in link.call_args_list if c.kwargs["qualifier"] == "bills"]
    assert {c["from_key"]: c["valid_from"] for c in bills} == {
        "invoice:bad": None,
        "invoice:invalid": None,
        "invoice:valid": invoiced["occurred_at"],
    }
    assert all(c["quote"] in text for c in bills)
    assert "2150" not in text
    assert text.count("entered -") == 2
    placed = [c.kwargs for c in link.call_args_list if c.kwargs["qualifier"] == "placed"]
    assert [(c["from_key"], c["quote"] in text) for c in placed] == [("A", True), ("B", True)]
    assert all(f"customer {c['from_key']}," in c["quote"] for c in placed)
    assert coverage.called
    assert all(c.kwargs["completeness_kind"] == "partial_snapshot" for c in coverage.call_args_list)


@pytest.mark.parametrize("second_date", [date(2026, 1, 2), None])
def test_split_invoices_do_not_date_total_shipped_quantity(second_date):
    order = _order("01-100")
    line = order.lines[0]
    line.update(shipped=3, ordered=5)
    with_one_invoice = oh.order_document(order, {})
    order.invoices[line["id"]].append(("second", second_date))
    assert oh.order_document(order, {}) != with_one_invoice
    with (
        patch.object(oh, "_store", return_value=("source", "chunk")),
        patch.object(oh, "upsert_event") as event,
        patch.object(oh, "refresh_coverage"),
        patch.object(oh, "add_object_link"),
    ):
        ingest_order(None, order, {})
    activities = [call.kwargs["activity"] for call in event.call_args_list]
    assert "Shipped to customer" not in activities
    assert activities.count("Invoiced") == (2 if second_date else 1)


def test_fetch_empty():
    src = MagicMock()
    src.execute.return_value.fetchall.return_value = []
    assert oh.fetch_orders(src) == ([], {})
    src.execute.assert_called_once()


@pytest.mark.parametrize("enabled,url,directory", [
    (False, "orders", "directory"), (True, None, None),
    (True, None, "directory"), (True, "orders", "directory"),
])
def test_sync_configuration(enabled, url, directory):
    cfg = MagicMock(order_history_sync_enabled=enabled, order_history_database_url=url,
                    dflow_directory_database_url=directory)
    active = bool(enabled and (url or directory))
    with (
        patch.object(oh, "get_pool") as pool,
        patch.object(oh.psycopg, "connect") as connect,
        patch.object(oh, "fetch_orders", return_value=([], {})),
    ):
        assert oh.maybe_queue_order_history_sync(cfg) is active
        assert pool.called is active
        assert oh.run_order_history_sync(cfg)["enabled"] is active
        if active:
            connect.assert_called_once_with(
                url or directory, connect_timeout=10, **oh.NETWORK_LIMITS
            )
        else:
            connect.assert_not_called()


@pytest.mark.parametrize(("selection", "expected"), [
    ({}, ["01-100", "01-200"]),
    ({"orders": []}, []),
    ({"orders": ["01-100"]}, ["01-100"]),
    ({"orders": ["01-999"]}, []),
])
def test_force_sync_scope(selection, expected):
    cfg = MagicMock(order_history_sync_enabled=True, order_history_database_url="orders")
    orders = [_order("01-100"), _order("01-200")]

    def fetch(_src, only=None):
        return [o for o in orders if only is None or o.key in only], PRODUCTION

    with (
        patch.object(oh, "get_settings", return_value=cfg),
        patch.object(oh, "get_pool") as pool,
        patch.object(oh.psycopg, "connect") as connect,
        patch.object(oh, "fetch_orders", side_effect=fetch),
        patch.object(oh, "_function_id"),
        patch.object(oh, "ingest_order") as ingest,
    ):
        ingest.return_value = {"events": 1, "links": 1, "skipped": 0}
        oh.handle_order_history_sync({"payload": {"force": True, **selection}})
        assert [call.args[1].key for call in ingest.call_args_list] == expected
        assert all(call.kwargs["force"] for call in ingest.call_args_list)
        if expected:
            conn = pool.return_value.connection.return_value.__enter__.return_value
            assert conn.execute.called is (not selection)
        else:
            pool.assert_not_called()
        if selection == {"orders": []}:
            connect.assert_not_called()


def test_fetch_reads_only_the_named_orders(db):
    db.execute("CREATE SCHEMA IF NOT EXISTS coldlion")
    db.execute(
        "CREATE TABLE coldlion.order_history_line (id uuid DEFAULT gen_random_uuid(), "
        "company_code text, sales_order_no text, sales_order_line_no int, "
        "master_item_no text, customer_code text, po_number text, "
        "created_time timestamptz DEFAULT now(), line_qty numeric, "
        "prod_reference_no text, fetched_at timestamptz DEFAULT now())"
    )
    db.execute(
        "INSERT INTO coldlion.order_history_line "
        "(company_code, sales_order_no, sales_order_line_no) "
        "VALUES ('01', '100', 1), ('01', '200', 1)"
    )

    def keys(only):
        return [
            f"{row[1]}-{row[2]}"
            for row in db.execute(oh.LINES_SQL, {"days": 365, "only": only}).fetchall()
        ]

    assert keys(None) == ["01-100", "01-200"]
    assert keys(["01-200"]) == ["01-200"]
    assert keys([]) == []


@pytest.mark.parametrize("selection", [None, "", "01-100", {}, 0, [1], [" "]])
def test_force_sync_rejects_malformed_selection(selection):
    with patch.object(oh, "run_order_history_sync") as sync:
        with pytest.raises(ValueError, match="orders must be a list"):
            oh.handle_order_history_sync({"payload": {"force": True, "orders": selection}})
    sync.assert_not_called()


def test_targeted_jobs_do_not_delay_full_sync(db):
    cfg = MagicMock(order_history_sync_enabled=True, order_history_database_url="orders")
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = db
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, finished_at) VALUES "
        "('order_history_sync', '{\"orders\":[]}', 'done', now()), "
        "('order_history_sync', '{\"orders\":[\"01-999\"]}', 'queued', NULL)"
    )
    with patch.object(oh, "get_pool", return_value=pool):
        assert oh.maybe_queue_order_history_sync(cfg)
        assert not oh.maybe_queue_order_history_sync(cfg)
        db.execute(
            "UPDATE cmap.job SET state = 'done', finished_at = now() "
            "WHERE kind = 'order_history_sync' AND payload = '{}'::jsonb"
        )
        assert not oh.maybe_queue_order_history_sync(cfg)


def test_unrelated_source_with_same_text_does_not_hide_order(db):
    order = _order("01-100")
    text = oh.order_document(order, PRODUCTION)
    first = oh._store(db, order, text)
    assert first
    # A pre-existing source from another record owns the raw content hash.
    db.execute(
        "UPDATE cmap.source SET external_ref = 'unrelated', sha256 = %s WHERE id = %s",
        (hashlib.sha256(text.encode()).hexdigest(), first[0]),
    )
    assert ingest_order(db, order, PRODUCTION)["events"] == 6
    assert ingest_order(db, order, PRODUCTION)["skipped"] == 1
    assert db.execute(
        "SELECT retracted_at FROM cmap.source WHERE id = %s", (first[0],)
    ).fetchone() == (None,)

def test_fetch_production_only_unique_live_numbers():
    with sqlite3.connect(":memory:") as src:
        src.execute("ATTACH DATABASE ':memory:' AS plm")
        src.execute(
            "CREATE TABLE plm.production_order (production_order_number, factory_id, "
            "sent_po_date, etd, eta, warehouse_date, actual_ship_date, voided_at)"
        )
        src.executemany(
            "INSERT INTO plm.production_order (production_order_number, voided_at) VALUES (?, ?)",
            [("duplicate", None), ("duplicate", None), ("unique", None), ("unique", "void")],
        )
        # Translate only the PostgreSQL parameter and cast for the offline fixture.
        sql = oh.PRODUCTION_SQL.replace("= ANY(%(nums)s)", "IN (?, ?)").replace("::text", "")
        assert [r[0] for r in src.execute(sql, ("duplicate", "unique"))] == ["unique"]
