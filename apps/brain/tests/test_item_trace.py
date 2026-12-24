"""#768: per-item DesignFlow licensing records and the item journey trace.

All identifiers are synthetic.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from brain import function_assign, item_trace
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
    assert dl.ingest_item(db, _item())["links"] == 1
    counts = dl.ingest_item(db, _item(unique=False))
    assert counts["links"] == 0
    assert not db.execute(
        "SELECT 1 FROM cmap.process_object_link WHERE retracted_at IS NULL"
    ).fetchone()
    assert dl.ingest_item(db, _item(unique=False))["skipped"] == 1
    assert dl.ingest_item(db, _item())["links"] == 1


def test_licensing_records_are_tagged_with_the_licensing_function(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fn = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Brand Approvals') "
        "RETURNING id::text"
    ).fetchone()[0]
    assert dl._function_id(db) == fn
    dl.ingest_item(db, _item())
    # The full rollup finished first, before the licensing tags were visible.
    fallback = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('executive-company-wide', 'Company') "
        "RETURNING id::text"
    ).fetchone()[0]
    function_assign._aggregate_sources(db, {"executive-company-wide": fallback})
    assert db.execute(
        "SELECT 1 FROM cmap.source_function WHERE function_id = %s", (fallback,)
    ).fetchone()
    assert dl.tag_licensing_function(db, fn) == 1
    assert not db.execute(
        "SELECT 1 FROM cmap.source_function WHERE function_id = %s", (fallback,)
    ).fetchone()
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
    # An aligned invoice shows proof of delivery arrived (OPS-3); never completion.
    assert trace["end_to_end"] is False
    assert trace["delivery_status"] == "pod_received"
    assert "Full received quantities are unverified" in trace["delivery_basis"]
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


def test_trace_never_names_a_task_an_employee_may_not_open(db: Any) -> None:
    db.execute(
        "INSERT INTO cmap.clickup_process_capture (task_id, context) VALUES ('t-1', %s)",
        (Jsonb({"name": f"{NUMBER} Synthetic lap desk"}),),
    )
    db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref) VALUES ('text', %s, '', %s, 1, 'clickup', 't-1')",
        (f"{NUMBER} Synthetic lap desk", "d" * 64),
    )
    assert item_trace.collect(db, NUMBER)["tasks"] == ["t-1"]
    for scope in ("restricted", "quarantined"):
        db.execute(
            "UPDATE cmap.source SET visibility_scope = %s WHERE external_ref = 't-1'",
            (scope,),
        )
        assert item_trace.collect(db, NUMBER)["tasks"] == []


def test_unknown_item_names_every_gap(db: Any) -> None:
    trace = build_item_trace("ZZ0NOTHING9", conn=db)
    assert trace["end_to_end"] is False
    assert trace["handoffs"] == []
    gaps = " ".join(trace["missing_evidence"])
    assert "No ClickUp design task" in gaps
    assert "No DesignFlow licensing records" in gaps
    assert "No customer sales order line" in gaps
    assert "no key linking RFQ style numbers to item numbers before the Item Details quoting stage" in gaps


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
                          "to_type": "order_line", "to_key": line, "qualifier": "bills",
                          "source_id": f"billing-source:{line}"})
        if "received_by" in quals:
            links.append({"from_type": "other", "from_key": f"receipt:{line}",
                          "to_type": "order_line", "to_key": line, "qualifier": "received_by"})
    return {
        "tasks": ["t1"],
        "submissions": [{"from_key": "rec-1", "quote": ""}],
        "lines": [{"from_key": k} for k in lines],
        "line_links": links,
        "events": [],
        "productions": [],
        "factories": [],
    }


def test_split_order_is_not_complete_when_only_part_is_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    split = _split_order({"SO1:1": {"allocated_to", "fulfills"}, "SO1:2": {"bills"}})
    monkeypatch.setattr(item_trace, "collect", lambda *_: split)
    monkeypatch.setattr(item_trace, "find_candidates", lambda *_: {})

    trace = build_item_trace(NUMBER, conn=object())

    assert trace["end_to_end"] is False
    assert any("split across lines" in gap for gap in trace["missing_evidence"])
    assert any("No customer-receipt record" in gap for gap in trace["missing_evidence"])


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
    # OPS-3: Coldlion bills only after proof of delivery arrives.
    assert {r["delivery_status"] for r in rows.values()} == {"pod_received"}
    assert rows["SO1:2"]["delivery"]["received_qty_verified"] is False
    assert rows["SO1:2"]["delivery"]["billed_qty"] is None


def test_line_without_invoice_or_receipt_stays_unknown() -> None:
    """Pick ticket alone never proves delivery."""
    from brain.item_trace import line_results

    rows = {r["order_line"]: r for r in line_results(_split_order({"SO1:1": {"fulfills"}}))}
    assert rows["SO1:1"]["delivery_status"] == "unknown"
    assert rows["SO1:1"]["delivery"] is None


def test_receipt_record_does_not_prove_full_delivery_or_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _split_order({"SO1:1": {"allocated_to", "fulfills", "bills", "received_by"}})
    data["events"] = [
        {
            "object": object_key, "activity": activity, "at": datetime(2026, 3, 3, tzinfo=UTC),
            "event_id": object_key, "attributes": {}, "who": None, "role": None,
            "source_id": "source", "quote": activity, "origin": "test",
        }
        for object_key, activity in (
            ("task:t1", "Task created"),
            ("order_line:SO1:1", "PO sent to factory"),
        )
    ]
    monkeypatch.setattr(item_trace, "collect", lambda *_: data)
    monkeypatch.setattr(item_trace, "find_candidates", lambda *_: {})

    trace = build_item_trace(NUMBER, conn=object())

    assert trace["end_to_end"] is False
    assert trace["delivery_status"] == "receipt_recorded"
    assert "Full delivery quantities are unverified" in trace["delivery_basis"]
    assert trace["lines"][0]["chain_complete"] is False
    assert trace["lines"][0]["delivery_status"] == "receipt_recorded"


def _proof_data() -> dict[str, Any]:
    data = _split_order({"SO1:1": {"allocated_to", "fulfills", "bills"}})
    data["events"] = [
        {"event_id": 1, "object": "task:t1", "activity": "Task created", "role": "Design"},
        {"event_id": 2, "object": "licensor_submission:rec-1",
         "activity": "Licensing: Concept Approved", "attributes": {}},
        {"event_id": 3, "object": "licensor_submission:rec-3",
         "activity": "Licensing: Pre-Pro Submitted", "attributes": {}},
        {"event_id": 4, "object": "licensor_submission:rec-4",
         "activity": "Licensing: Pre-pro Approved", "attributes": {}},
        {"event_id": 5, "object": "order_line:SO1:1", "activity": "Sales order line entered"},
        {"event_id": 6, "object": "order_line:SO1:1", "activity": "PO sent to factory"},
    ]
    return data


def test_stage_proof_covers_all_twelve_stages_with_missing_link_controls() -> None:
    """#768 B4 stage-by-stage proof: evidence per stage, unknown with a reason."""
    from brain.item_journey import STAGES
    from brain.item_trace import stage_proof

    rows = {r["stage"]: r for r in stage_proof(_proof_data())}
    assert list(rows) == [s.key for s in STAGES] and len(rows) == 12
    for key in ("design", "licensor_concept", "sampling", "licensor_sample",
                "purchase_order", "production"):
        assert rows[key]["status"] == "evidenced" and rows[key]["evidence_ids"], key
    for key in ("idea", "customer_selection", "costing", "packaging", "qc"):
        assert rows[key]["status"] == "unknown" and rows[key]["missing"], key
    # Invoice aligned to the line: proof of delivery arrived, quantity unverified.
    assert rows["handover"]["status"] == "pod_received"
    assert rows["handover"]["evidence_ids"] == ["invoice:SO1:1"]
    assert "not verified" in rows["handover"]["missing"]
    data = _proof_data()
    data["line_links"] = [r for r in data["line_links"] if r["qualifier"] != "bills"]
    handover = {r["stage"]: r for r in stage_proof(data)}["handover"]
    assert handover["status"] == "unknown" and "never prove handover" in handover["missing"]
    assert rows["purchase_order"]["link_to_next"] == "order_level_unproven_for_line"
    assert rows["design"]["link_to_next"] == "candidate_by_item_number"
    assert rows["production"]["link_to_next"] == "missing"


def test_stage_proof_removing_evidence_makes_stage_unknown() -> None:
    """Missing-link control: drop one stage's record and the stage and its links go."""
    from brain.item_trace import stage_proof

    data = _proof_data()
    data["events"] = [e for e in data["events"] if e["activity"] != "PO sent to factory"]
    rows = {r["stage"]: r for r in stage_proof(data)}
    assert rows["production"]["status"] == "unknown"
    assert rows["purchase_order"]["link_to_next"] == "missing"
    # A stage name in free text proves nothing.
    data["events"].append({"event_id": 9, "object": "other:x", "activity": "mass production"})
    assert {r["stage"]: r for r in stage_proof(data)}["production"]["status"] == "unknown"
    # Restoring a matching receipt evidences handover.
    data["line_links"].append({"from_type": "other", "from_key": "receipt:SO1:1",
                               "to_type": "order_line", "to_key": "SO1:1",
                               "qualifier": "received_by"})
    assert {r["stage"]: r for r in stage_proof(data)}["handover"]["status"] == "evidenced"


def test_stage_proof_reads_clickup_status_steps_on_the_item_task() -> None:
    """#768 B4: ClickUp idea, buyer-approval and costing steps evidence their stages."""
    from brain.item_trace import stage_proof

    data = _proof_data()
    data["events"] += [
        {"event_id": 11, "object": "task:t1", "activity": "Design: idea adopted"},
        {"event_id": 12, "object": "task:t1", "activity": "Customer: buyer approv"},
        {"event_id": 13, "object": "task:t1", "activity": "Sampling: costing sheet approval"},
        # A pitch is not a selection, and the step must sit on the item's task.
        {"event_id": 14, "object": "task:t1", "activity": "Customer: with buyer for approval"},
        {"event_id": 15, "object": "other:x", "activity": "Customer: buyer approv"},
    ]
    rows = {r["stage"]: r for r in stage_proof(data)}
    assert rows["idea"]["evidence_ids"] == ["11"]
    assert rows["customer_selection"]["evidence_ids"] == ["12"]
    assert rows["costing"]["evidence_ids"] == ["13"]
    for key in ("packaging", "qc"):
        assert rows[key]["status"] == "unknown", key
    assert rows["handover"]["status"] == "pod_received"


@pytest.mark.parametrize(
    ("activity", "stage", "precision"),
    [
        ("Status: buyer approv", "customer_selection", "unknown"),
        ("Status: costing sheet approval", "costing", "unknown"),
        ("Status: smpl recvd", "sampling", "unknown"),
        ("Design: design - done", "design", "day"),
        ("Sampling: smpl recv", "sampling", "day"),
    ],
)
def test_clickup_stage_evidence_and_date_precision(
    monkeypatch: pytest.MonkeyPatch, activity: str, stage: str, precision: str,
) -> None:
    data = _split_order({})
    data["events"] = [{
        "event_id": 1, "object": "task:t1", "activity": activity,
        "at": datetime(2026, 3, 3, tzinfo=UTC), "who": None, "role": None,
        "source_id": "source", "quote": activity, "origin": "clickup", "attributes": {},
    }]
    monkeypatch.setattr(item_trace, "collect", lambda *_: data)
    monkeypatch.setattr(item_trace, "find_candidates", lambda *_: {})

    trace = build_item_trace(NUMBER, conn=object())

    row = next(r for r in trace["stage_proof"] if r["stage"] == stage)
    assert row["status"] == "evidenced"
    assert row["evidence_ids"] == ["1"]
    assert row["time_precision"] == precision
    assert all("or costing record" not in gap for gap in trace["missing_evidence"])


def test_packaging_stage_is_the_licensor_packaging_approval_only() -> None:
    """#768 B4: packaging = licensor approval of the packaging design (owner ruling)."""
    from brain.item_trace import stage_proof

    data = _proof_data()
    data["events"] = [
        {"event_id": 21, "object": "licensor_submission:p1",
         "activity": "Licensing: Packaging Concept Submitted", "attributes": {}},
        {"event_id": 22, "object": "licensor_submission:p1",
         "activity": "Licensing: Packaging Concept Approved", "attributes": {}},
    ]
    rows = {r["stage"]: r for r in stage_proof(data)}
    assert rows["packaging"]["evidence_ids"] == ["22"]
    # A packaging submission or approval is not the product concept approval.
    assert rows["licensor_concept"]["status"] == "unknown"


def test_dispatch_shows_partial_shipment_per_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """#768 B4: shipped quantity per line; a partial ship is not a full dispatch."""
    data = _split_order({"SO1:1": {"fulfills", "bills"}, "SO1:2": {"fulfills", "bills"}})
    data["events"] = [
        {"event_id": 31, "object": "order_line:SO1:1", "activity": "Shipped to customer",
         "attributes": {"ship_qty": 40.0, "ordered_qty": 100.0,
                        "date_basis": "aligned_invoice_date"}},
        {"event_id": 32, "object": "order_line:SO1:2", "activity": "Shipped to customer",
         "attributes": {"ship_qty": 50.0, "ordered_qty": 50.0}},
    ]
    for event in data["events"]:
        event.update(at=datetime(2026, 3, 3, tzinfo=UTC), who=None, role=None,
                     source_id="source", quote="shipped quantity", origin="order_history")
    monkeypatch.setattr(item_trace, "collect", lambda *_: data)
    monkeypatch.setattr(item_trace, "find_candidates", lambda *_: {})
    trace = build_item_trace(NUMBER, conn=object())
    assert trace["delivery_source_ids"] == ["billing-source:SO1:1", "billing-source:SO1:2"]
    assert "delivery_source_ids" not in item_trace.public_trace(trace)
    rows = {r["order_line"]: r for r in trace["lines"]}
    assert rows["SO1:1"]["dispatch"]["status"] == "partial"
    assert rows["SO1:2"]["dispatch"]["status"] == "full"
    # Dispatch never makes a line complete; the invoice shows POD with unknown billed quantity.
    assert not any(r["chain_complete"] for r in rows.values())
    assert {r["delivery_status"] for r in rows.values()} == {"pod_received"}
    assert rows["SO1:1"]["delivery"]["billed_qty"] is None
    assert rows["SO1:1"]["delivery"]["ordered_qty"] == 100.0
    assert [step["stage"] for step in trace["steps"]] == ["Shipping", "Shipping"]
    assert "No ship or port-departure date." not in trace["missing_evidence"]


@pytest.mark.parametrize("activity", ["Invoiced", "Sales order line entered"])
def test_invoiced_line_with_nothing_shipped_stays_unknown(
    activity: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auditor: a fully reversed or zero-quantity invoice is not POD evidence."""
    from brain.item_trace import line_results, stage_proof

    data = _split_order({"SO1:1": {"bills"}})
    data["events"] = [
        {"event_id": 41, "object": "order_line:SO1:1", "activity": activity,
         "attributes": {"line_shipped_qty": 0.0}},
    ]
    row = line_results(data)[0]
    assert row["delivery_status"] == "unknown" and row["delivery"] is None
    assert stage_proof(data)[-1]["status"] == "unknown"
    data["events"][0].update(
        at=datetime(2026, 3, 3, tzinfo=UTC), who=None, role=None,
        source_id="source", quote="shipped 0", origin="order_history",
    )
    monkeypatch.setattr(item_trace, "collect", lambda *_: data)
    monkeypatch.setattr(item_trace, "find_candidates", lambda *_: {})
    trace = build_item_trace(NUMBER, conn=object())
    assert "net shipped quantity is zero" in trace["delivery_basis"]


def test_licensing_tagging_covers_every_batch(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fn = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Brand Approvals') "
        "RETURNING id::text"
    ).fetchone()[0]
    for legacy_id, number in ((91001, NUMBER), (91002, "ZZ0TEST002")):
        item = _item(number)
        item.legacy_id = legacy_id
        item.records = [dict(rec, id=f"{legacy_id}-{rec['id']}") for rec in item.records]
        dl.ingest_item(db, item)
    monkeypatch.setattr(dl, "TAG_BATCH", 1)
    assert dl.tag_licensing_function(db, fn) == 2
    assert db.execute(
        "SELECT count(*) FROM cmap.source_function WHERE function_id = %s", (fn,)
    ).fetchone()[0] == 2
