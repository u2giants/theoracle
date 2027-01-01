"""Production-shaped rows reconcile through the Master Spine without legacy imports."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import TupleRow
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.answer_structured import overdue_answer
from ops.conformance import replay_conformance, run_conformance
from ops.events_sync import RecordedEvent, StageTransition, reconcile_events
from ops.spine import MasterRecord
from ops.spine.runner import _rule_versions, read_source, sync_once
from ops.spine.sync_clickup import TaskChange, sync_task_history
from ops.spine.sync_designflow import sync_designflow
from ops.spine.sync_directory_and_rules import Expectation, sync_expectations

NOW = datetime(2026, 12, 31, tzinfo=UTC)


def test_external_connection_defaults_to_read_only(ops_dsn: str) -> None:
    with read_source(ops_dsn) as source:
        assert source.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        assert source.execute("SHOW transaction_read_only").fetchone() == ("on",)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), source.transaction():
            source.execute("CREATE TABLE public.cannot_write_from_spine_source (id integer)")


def test_live_projections_reconcile_orders_and_switches(ops_db: psycopg.Connection[TupleRow]) -> None:
    ops_db.execute("""
        CREATE SCHEMA dflow_prod;
        CREATE SCHEMA coldlion;
        CREATE SCHEMA plm;
        CREATE SCHEMA IF NOT EXISTS cmap;
        CREATE TABLE dflow_prod."itemHeader" (
            item_id_pk int PRIMARY KEY, item_num_id text, item_descr_name text,
            item_active_status text, udf_merchgroup01_id int, lic_licensorcode text
        );
        CREATE TABLE dflow_prod."merchGroup" (
            mg_id int, mg_code text, mg_desc text, "mgTypeCode" text, "divisionCode_fk" text, is_active bool
        );
        INSERT INTO dflow_prod."merchGroup" VALUES
            (1, '001', 'Product Type', '01', 'CW001', true), (2, 'DN', 'Disney', '05', 'CW001', true);
        INSERT INTO dflow_prod."itemHeader" VALUES (1, '001-A', 'Item A', 'Y', 1, 'DN');
        CREATE TABLE dflow_prod.customers (customers_id int, customers_name text, customers_status text);
        INSERT INTO dflow_prod.customers VALUES (1, 'Fixture', 'ACTIVE');
        CREATE TABLE dflow_prod."RFQItem" (
            "rfqItem_id" int, "rfqItem_style_number" text, "rfqItem_customer" int,
            "rfqItem_date_modified" timestamp, "rfqItem_created_date" timestamptz,
            "rfqItem_archive" int, "rfqItem_active" int
        );
        INSERT INTO dflow_prod."RFQItem" VALUES (2, '001-A', 1, '2026-12-03', NULL, NULL, 1);
        CREATE TABLE dflow_prod."licensingStatus" (
            id int, itemheader_id_fk int, status text, date text, package bool, "from" text
        );
        INSERT INTO dflow_prod."licensingStatus" VALUES
            (1, 1, 'Concept Submitted', '2026-12-01', false, 'POP');
        CREATE TABLE dflow_prod."ProdOrderHeader" (
            id int, "prodOrderNo" text PRIMARY KEY, "prodOrderDate" text, "companyCode" text, "vendorCode" text
        );
        INSERT INTO dflow_prod."ProdOrderHeader" VALUES (1, 'PO01', '2026-12-11', 'POP', '01');
        CREATE TABLE dflow_prod."ProdOrderDetail" ("prodOrderNo" text, "CompanyCode" text, "itemNo" text);
        INSERT INTO dflow_prod."ProdOrderDetail" VALUES ('PO01', 'POP', '001-A'), ('PO01', 'POP', '001-A');
        CREATE TABLE dflow_prod."externalVendor" ("vendorCode" text, "vendorDesc" text);
        INSERT INTO dflow_prod."externalVendor" VALUES ('01', 'Factory'), ('01', 'Factory');
        CREATE TABLE public.style_tracker_rows (id int, sku text, row_data jsonb);
        INSERT INTO public.style_tracker_rows VALUES
            (1, '001-A', '{"request_pre_production_sample":"12/14/2026"}');
        CREATE TABLE plm.stage (id int, name text, list_id int, active bool);
        CREATE TABLE plm.stage_list (id int, key text, duration_unit text);
        CREATE TABLE plm.stage_duration (id int, stage_id int, scope_kind text, scope_value text, duration numeric);
        INSERT INTO plm.stage VALUES (1, 'Submission', 1, true);
        INSERT INTO plm.stage_list VALUES (1, 'licensing', 'days');
        INSERT INTO plm.stage_duration VALUES (1, 1, 'licensor', 'Disney', 15);
        CREATE TABLE coldlion.customer (
            company_code text, customer_code text, customer_desc text, active text
        );
        INSERT INTO coldlion.customer VALUES ('POP', '001', 'Customer', 'Y');
        CREATE TABLE coldlion.order_history_line (
            id text PRIMARY KEY, company_code text, sales_order_no int, master_item_no text,
            created_time timestamptz, line_qty numeric, prepack_qty numeric, pre_pack_code text
        );
        INSERT INTO coldlion.order_history_line VALUES
            ('valid', 'POP', 1, 'PACK', '2026-12-08Z', 120, 6, 'P'),
            ('bad', 'POP', 1, 'PACK', '2026-12-08Z', 120, 6, 'P'),
            ('fraction', 'POP', 2, 'PACK', '2026-12-08Z', 1, 2, 'P');
        CREATE TABLE coldlion.order_history_component (id text, line_id text, quantity numeric, order_qty numeric);
        INSERT INTO coldlion.order_history_component VALUES
            ('1', 'valid', 2, 40), ('2', 'valid', 4, 80),
            ('3', 'bad', 2, 45), ('4', 'bad', 4, 75),
            ('5', 'fraction', 1, 0), ('6', 'fraction', 1, 0);
        INSERT INTO public.employees (id, name, department)
        VALUES ('00000000-0000-4000-8000-000000000001', 'Fixture', 'Sales');
        INSERT INTO public.employee_directory_roles (employee_id, role_name)
        VALUES ('00000000-0000-4000-8000-000000000001', 'Sales assistant');
        DELETE FROM cmap.clickup_task_event;
        DELETE FROM cmap.intake_item WHERE origin = 'clickup';
        INSERT INTO cmap.clickup_task_event (event_key, task_id, kind, field, at, raw)
        VALUES ('status1', 'task1', 'webhook', 'status', now(), '{}');
        INSERT INTO cmap.intake_item (thread_key, origin, external_id, raw)
        VALUES ('task1', 'clickup', 'task:task1:header', '{"archived":true,"date_updated":"1798675200000"}');
        """)
    rule = Expectation("standard_term", "prepack", "https://github.com/popcre/shared-db/blob/test/terms", "Prepack")
    counts = sync_once(ops_db, ops_db, ops_db, ops_db, [rule])
    assert ops_db.execute("""
        SELECT stage.display_name FROM ops.edge e JOIN ops.node stage ON stage.id = e.to_node_id
        WHERE e.rel_type = 'REQUIRES_STAGE' AND e.status = 'current' AND stage.active
        """).fetchall() == [("concept approval",)]
    assert counts == sync_once(ops_db, ops_db, ops_db, ops_db, [rule])
    assert counts["coldlion_order_history"] == 3
    assert counts["clickup_history"] == 2
    assert counts["licensing_transitions"] == 1
    assert counts["style_tracker"] == 1
    assert ops_db.execute("""
        SELECT attributes_json->'factory_codes' FROM ops.node WHERE kind = 'production_po'
        """).fetchall() == [(["01"],)]
    assert ops_db.execute("SELECT count(*) FROM ops.event_subject WHERE qualifier = 'factory'").fetchone() == (1,)
    assert ops_db.execute("""
        SELECT record_ref_json #>> '{provenance,source_row_id}', record_ref_json->>'active',
               record_ref_json #>> '{provenance,component_order_qty}'
        FROM ops.event WHERE record_ref_json->>'coverage_scope' = 'order_history' ORDER BY 1
        """).fetchall() == [("bad", "false", "120"), ("fraction", "true", "0"), ("valid", "true", "120")]
    assert ops_db.execute("""
        SELECT namespace, raw_code FROM ops.identifier WHERE namespace IN ('designflow.sku', 'designflow.mg:CW001:05')
        ORDER BY namespace
        """).fetchall() == [("designflow.mg:CW001:05", "DN"), ("designflow.sku", "001-A")]
    ops_db.execute("""
        UPDATE dflow_prod.customers SET customers_status = 'INACTIVE';
        UPDATE coldlion.customer SET active = 'N';
        INSERT INTO dflow_prod."licensingStatus" VALUES
            (2, 1, 'Concept Approved', '2026-12-05', false, 'Disney');
        UPDATE plm.stage_duration SET duration = 19;
        DELETE FROM public.employee_directory_roles;
        """)
    sync_once(ops_db, ops_db, ops_db, ops_db, [rule])
    assert ops_db.execute("SELECT active FROM ops.node WHERE kind = 'customer_account'").fetchall() == [
        (False,), (False,),
    ]
    assert ops_db.execute("""
        SELECT record_ref_json->>'active' FROM ops.event WHERE record_ref_json->>'coverage_scope' = 'rfq'
        """).fetchall() == [("false",)]
    assert ops_db.execute("""
        SELECT record_ref_json #>> '{provenance,status}', record_ref_json->>'active' FROM ops.event
        WHERE record_ref_json->>'coverage_scope' = 'licensing_status' ORDER BY 1
        """).fetchall() == [("Concept Approved", "true"), ("Concept Submitted", "false")]
    assert ops_db.execute("""
        SELECT budget_days, valid_to IS NULL FROM ops.expectation_version
        WHERE expectation_kind = 'plm.stage_duration' ORDER BY valid_from
        """).fetchall() == [(15, False), (19, True)]
    assert ops_db.execute("SELECT count(*) FROM ops.role_assignment WHERE valid_to IS NULL").fetchone() == (0,)


def test_clickup_archive_and_delete_replay(ops_db: psycopg.Connection[TupleRow]) -> None:
    # OPS-11 includes archived tasks in company history and excludes explicitly deleted tasks.
    rows = [
        TaskChange("a", "archived", NOW, "status", "history"),
        TaskChange("b", "archived", NOW, "comment_reply", "webhook"),
        TaskChange("c", "archived", NOW, "custom_field", "inferred", "field-id"),
        TaskChange("d", "archived", NOW + timedelta(days=1), "archived", "snapshot"),
        TaskChange("e", "deleted", NOW, "status", "history"),
    ]
    assert sync_task_history(ops_db, rows) == 5
    assert sync_task_history(ops_db, [TaskChange("f", "deleted", NOW, "deleted", "webhook")]) == 0
    assert sync_task_history(ops_db, reversed(rows)) == 4
    assert ops_db.execute("""
        SELECT n.display_name, n.active, count(s.event_id)
        FROM ops.node n LEFT JOIN ops.event_subject s ON s.node_id = n.id
        GROUP BY n.id ORDER BY n.display_name
        """).fetchall() == [("archived", False, 4), ("deleted", False, 0)]
    assert ops_db.execute("""
        SELECT record_ref_json #>> '{provenance,confidence}', record_ref_json #>> '{provenance,field_id}'
        FROM ops.event WHERE activity = 'ClickUp custom_field'
        """).fetchone() == ("inferred", "field-id")


def test_worked_out_receipt_replays_after_late_updates(ops_db: psycopg.Connection[TupleRow]) -> None:
    start = NOW - timedelta(days=20)
    node = sync_designflow(ops_db, [MasterRecord("item", "i", "Original")])["item", "i"]
    sync_expectations(ops_db, [Expectation("plm.stage_duration", "scope", "test", "Sample", Decimal(5))])
    events = [(RecordedEvent("begin", "started", start, node,
                             stage=StageTransition("Sample", "one", "started", "scope")), True)]
    event_id, = reconcile_events(ops_db, "designflow", "operands", events)
    ops_db.execute("""
        INSERT INTO ops.coverage_window (connector, scope_key, window_start, window_end, upstream_count, held_count)
        VALUES ('designflow', 'operands', %s, %s, 1, 1)
        """, (start, NOW))
    run = run_conformance(ops_db, NOW)
    original = overdue_answer(ops_db, calc_run_id=run).text
    assert "Original" in original and "by 15 days" in original
    assert ops_db.execute("""
        SELECT (params_json->'event_operands'->0->>0)::bigint
        FROM ops.calc_run WHERE id = %s
        """, (run,)).fetchone() == (event_id,)
    reconcile_events(ops_db, "designflow", "operands", [])
    ops_db.execute("UPDATE ops.coverage_window SET held_count = 0")
    ops_db.execute("UPDATE ops.expectation_version SET budget_days = 18")
    ops_db.execute("UPDATE ops.node SET display_name = 'Changed'")
    assert "No overdue" in overdue_answer(ops_db, calc_run_id=run_conformance(ops_db, NOW)).text
    replay = replay_conformance(ops_db, run)
    assert overdue_answer(ops_db, calc_run_id=run).text == original
    assert overdue_answer(ops_db, calc_run_id=replay).text == original.replace(f"#{run},", f"#{replay},")
    assert ops_db.execute("""
        SELECT count(DISTINCT input_id_digest) FROM ops.calc_run WHERE id IN (%s, %s)
        """, (run, replay)).fetchone() == (1,)


def test_shared_db_includes_settled_rules_and_terms() -> None:
    rows = list(_rule_versions("fixture", {
        "operations.md": '''
<!-- kb-decision {"id":"archived","kind":"rule","status":"settled","source":"operations.md#archived"} -->
<!-- kb-decision {"id":"draft","kind":"rule","status":"proposed","source":"operations.md#draft"} -->
''',
        "standard-terms.md": "| Standard term | Meaning |\n|---|---|\n| **Prepack** | A manifest |\n",
    }))
    assert [(r.expectation_kind, r.scope_key) for r in rows] == [
        ("business_rule", "archived"), ("standard_term", "prepack"),
    ]
