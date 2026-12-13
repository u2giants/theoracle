"""#768: per-item DesignFlow licensing records and the item journey trace.

All identifiers are synthetic.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from brain import function_assign
from brain.extract import designflow_licensing as dl
from brain.extract.events import upsert_event
from brain.extract.order_history import Order, ingest_order
from brain.item_trace import build_item_trace, item_numbers

NUMBER = "ZZ0TEST001"


def _item(number: str | None = NUMBER, unique: bool = True) -> dl.Item:
    item = dl.Item(91001, number=number, number_unique=unique, match="eligible",
                   description="Synthetic lap desk")
    item.records = [
        {"id": "rec-1", "status": "Concept Submitted", "when": "1/21/2025, 7:31:07 PM",
         "by": "POP", "package": False},
        {"id": "rec-2", "status": "Concept Approved", "when": "2/14/2025, 5:57:12 PM",
         "by": "LICENSORCO", "package": False},
        {"id": "rec-3", "status": "Pre-Pro Submitted", "when": "3/19/2025, 7:24:03 PM",
         "by": "POP", "package": False},
        {"id": "rec-4", "status": "Pre-pro Approved", "when": "garbled", "by": "LICENSORCO",
         "package": False},
    ]
    return item


def test_event_date_parsing():
    assert dl.parse_event_date("3/19/2025, 7:24:10 PM") == datetime(
        2025, 3, 19, 19, 24, 10, tzinfo=UTC
    )
    assert dl.parse_event_date("2025-03-19") == datetime(2025, 3, 19, 12, tzinfo=UTC)
    assert dl.parse_event_date("not a date") is None
    assert dl.parse_event_date(None) is None


def test_item_numbers_in_a_question():
    assert item_numbers(f"Trace {NUMBER} from idea to shipment") == [NUMBER]
    assert item_numbers("how does sampling work") == []


def test_build_item_trace_rejects_bad_numbers():
    with pytest.raises(ValueError):
        build_item_trace("x'; drop", conn=object())


def test_licensing_records_become_events_linked_by_item_number(db: Any) -> None:
    counts = dl.ingest_item(db, _item())
    db.commit()
    assert counts == {"events": 3, "links": 1, "skipped": 0, "undated": 1}
    assert db.execute(
        "SELECT from_key, to_key, qualifier FROM cmap.process_object_link "
        "WHERE retracted_at IS NULL"
    ).fetchall() == [("designflow_item:91001", NUMBER, "submitted_for")]
    bad = db.execute(
        "SELECT count(*) FROM cmap.process_event e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "WHERE position(e.quote in c.text) = 0"
    ).fetchone()[0]
    assert bad == 0
    # Unchanged rerun writes nothing.
    assert dl.ingest_item(db, _item())["skipped"] == 1


def test_shared_item_number_is_never_linked(db: Any) -> None:
    counts = dl.ingest_item(db, _item(unique=False))
    assert counts["links"] == 0


def test_licensing_records_are_tagged_with_the_licensing_function(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fn = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Brand Approvals') "
        "RETURNING id::text"
    ).fetchone()[0]
    assert dl._function_id(db) == fn
    dl.ingest_item(db, _item())
    # Stored before tagging existed: the sync's tag pass backfills it.
    assert dl.tag_licensing_function(db, fn) == 1
    assert dl.tag_licensing_function(db, fn) == 0
    changed = _item()
    changed.records = changed.records[:1]
    dl.ingest_item(db, changed)
    assert dl.tag_licensing_function(db, fn) == 1
    db.commit()

    def unexpected_model_call(*args: Any, **kwargs: Any) -> None:
        pytest.fail("DesignFlow licensing assignment must bypass the model")

    monkeypatch.setattr(function_assign, "stage_model", lambda *_: "test/model")
    monkeypatch.setattr(function_assign, "_call_decision_classify", unexpected_model_call)
    monkeypatch.setattr(function_assign, "_post_chat", unexpected_model_call)
    function_assign.handle_function_assign({})

    tags = db.execute(
        "SELECT count(*) FILTER (WHERE s.retracted_at IS NULL), "
        "count(*) FILTER (WHERE cf.weight >= 0.2) FROM cmap.chunk_function cf "
        "JOIN cmap.chunk c ON c.id = cf.chunk_id JOIN cmap.source s ON s.id = c.source_id "
        "WHERE cf.function_id = %s",
        (fn,),
    ).fetchone()
    live = db.execute(
        "SELECT count(*) FROM cmap.source WHERE origin = %s AND retracted_at IS NULL",
        (dl.ORIGIN,),
    ).fetchone()[0]
    assert tags[0] == live == 1
    assert db.execute(
        "SELECT count(*) FROM cmap.source_function sf JOIN cmap.source s "
        "ON s.id = sf.source_id WHERE sf.function_id = %s AND s.retracted_at IS NULL",
        (fn,),
    ).fetchone()[0] == 1
    assert dl.tag_licensing_function(db, None) == 0


def _seed_clickup_task(db: Any) -> None:
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw) "
        "VALUES ('clickup', 'task:t-1:header', 't-1', %s)",
        (Jsonb({"name": f"{NUMBER} Synthetic lap desk"}),),
    )
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref) VALUES ('text', %s, '', %s, 1, 'clickup', 't-1') RETURNING id::text",
        (f"{NUMBER} Synthetic lap desk", "c" * 64),
    ).fetchone()[0]
    text = "Task name: synthetic\nStatus: concp subm"
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', %s, 1) "
        "RETURNING id::text",
        (source_id, text),
    ).fetchone()[0]
    for key, activity, at, attrs in (
        ("created", "Task created", datetime(2025, 1, 14, tzinfo=UTC), {"field": "created"}),
        ("s1", "Licensing approval: concp subm", datetime(2025, 1, 21, tzinfo=UTC),
         {"field": "status", "journey_stage": "Licensing approval"}),
        ("s2", "Stage unknown", datetime(2025, 1, 22, tzinfo=UTC), {"field": "status"}),
    ):
        upsert_event(
            db, origin="clickup", scope="clickup:team:demo", external_event_key=key,
            activity=activity, occurred_at=at, source_id=source_id, chunk_id=chunk_id,
            quote="Status: concp subm", objects=[("task", "t-1", "subject")],
            attributes=attrs,
        )


def _order() -> Order:
    o = Order(key="ZZ-1", customer="CUST-1")
    o.lines.append({"id": "l1", "line_no": 1, "sku": NUMBER, "po": "CPO",
                    "created": datetime(2026, 2, 26, tzinfo=UTC), "qty": 240,
                    "prod_ref": "PX9"})
    o.picks["l1"].append("T9")
    o.invoices["l1"].append(("INV9", date(2026, 5, 11)))
    return o


PRODUCTION = {"PX9": {"number": "PX9", "factory": None, "sent_po_date": date(2026, 3, 3),
                      "etd": date(2026, 5, 11), "eta": None, "warehouse_date": None,
                      "actual_ship_date": None}}


def test_item_trace_end_to_end_with_citations_and_named_gaps(db: Any) -> None:
    _seed_clickup_task(db)
    dl.ingest_item(db, _item())
    ingest_order(db, _order(), PRODUCTION)
    db.commit()
    trace = build_item_trace(NUMBER.lower(), conn=db)
    # No customer-receipt record: a pick ticket and invoice never complete it.
    assert trace["end_to_end"] is False
    assert trace["delivery_status"] == "unknown"
    assert [h["to_stage"] for h in trace["handoffs"]] == [
        "Design", "Licensing approval", "Sampling", "Customer", "Production",
        "Shipping", "Customer",
    ]
    for handoff in trace["handoffs"]:
        cite = handoff["citation"]
        assert cite["source_id"] and cite["quote"] and cite["event_id"]
    gaps = " ".join(trace["missing_evidence"])
    assert "does not name the factory" in gaps
    assert "port-arrival" in gaps
    assert "No customer-receipt record" in gaps
    assert "1 ClickUp status changes have no known journey stage" in gaps
    assert trace["records"]["designflow_items"] == ["designflow_item:91001"]


def test_unknown_item_names_every_gap(db: Any) -> None:
    trace = build_item_trace("ZZ0NOTHING9", conn=db)
    assert trace["end_to_end"] is False
    assert trace["handoffs"] == []
    gaps = " ".join(trace["missing_evidence"])
    assert "No ClickUp design task" in gaps
    assert "No DesignFlow licensing records" in gaps
    assert "No customer sales order line" in gaps


def _split_order(lines: dict[str, set[str]]) -> dict[str, Any]:
    """Synthetic trace data: one item ordered on several lines of one order."""
    links: list[dict[str, Any]] = []
    for line, quals in lines.items():
        if "allocated_to" in quals:
            links.append({"from_type": "order_line", "from_key": line, "to_type": "other",
                          "to_key": f"production_order:{line}", "qualifier": "allocated_to"})
        if "fulfills" in quals:
            links.append({"from_type": "shipment", "from_key": f"pick:{line}",
                          "to_type": "order_line", "to_key": line, "qualifier": "fulfills"})
        if "bills" in quals:
            links.append({"from_type": "other", "from_key": f"invoice:{line}",
                          "to_type": "order_line", "to_key": line, "qualifier": "bills"})
        if "received_by" in quals:
            links.append({"from_type": "other", "from_key": f"receipt:{line}",
                          "to_type": "order_line", "to_key": line, "qualifier": "received_by"})
    return {
        "tasks": ["t1"],
        "submissions": [{"from_key": "rec-1", "quote": ""}],
        "lines": [{"from_key": k} for k in lines],
        "line_links": links,
        "events": [],
    }


def test_split_order_is_not_complete_when_only_part_is_through() -> None:
    """#768 B4: pooled qualifiers across lines must never mark a split order complete."""
    from brain.item_trace import is_end_to_end

    reached = {"Design", "Production"}
    # Line A was produced and shipped; line B was only invoiced. No single line
    # has a full chain, so the order is not complete.
    split = _split_order({"SO1:1": {"allocated_to", "fulfills"}, "SO1:2": {"bills"}})
    assert is_end_to_end(split, reached) is False
    # A known valid chain on one line still completes to its last evidenced stage.
    whole = _split_order(
        {"SO1:1": {"allocated_to", "fulfills", "bills", "received_by"}, "SO1:2": set()}
    )
    whole["events"] = [{"object": "order_line:SO1:1", "activity": "PO sent to factory"}]
    assert is_end_to_end(whole, reached) is True


def test_factory_po_must_belong_to_the_line_with_all_three_records() -> None:
    from brain.item_trace import is_end_to_end

    data = _split_order({
        "SO1:1": {"allocated_to", "fulfills", "bills", "received_by"},
        "SO1:2": {"allocated_to"},
    })
    data["events"] = [{"object": "order_line:SO1:2", "activity": "PO sent to factory"}]
    assert is_end_to_end(data, {"Design", "Production"}) is False


def test_per_line_results_keep_delivery_unknown() -> None:
    """#768 B4: per-line chains are reported, and delivery is never inferred."""
    from brain.item_trace import line_results

    data = _split_order({"SO1:1": {"allocated_to", "fulfills", "bills"}, "SO1:2": {"bills"}})
    rows = {r["order_line"]: r for r in line_results(data)}
    # Pick ticket + invoice without receipt is never complete.
    assert rows["SO1:1"]["chain_complete"] is False
    assert rows["SO1:1"]["production_allocation"] == "order_level_unproven_for_line"
    assert rows["SO1:1"]["dispatch"] == "unproven"
    assert rows["SO1:2"]["chain_complete"] is False
    assert rows["SO1:2"]["invoices"] == ["invoice:SO1:2"]
    assert {r["delivery_status"] for r in rows.values()} == {"unknown"}


def test_no_line_is_complete_without_receipt_evidence() -> None:
    """#768 B4 auditor finding: completion requires the line's own receipt."""
    from brain.item_trace import is_end_to_end, line_results

    reached = {"Design", "Production"}
    without = _split_order({"SO1:1": {"allocated_to", "fulfills", "bills"}})
    without["events"] = [{"object": "order_line:SO1:1", "activity": "PO sent to factory"}]
    assert is_end_to_end(without, reached) is False
    assert line_results(without)[0]["chain_complete"] is False
    received = _split_order({"SO1:1": {"allocated_to", "fulfills", "bills", "received_by"}})
    received["events"] = without["events"]
    assert is_end_to_end(received, reached) is True
    row = line_results(received)[0]
    assert row["chain_complete"] is True
    assert row["delivery_status"] == "received"
