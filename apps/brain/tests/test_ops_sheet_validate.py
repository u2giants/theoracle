"""Quarantine misleading workbooks and cite recorded open stages."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
from psycopg.rows import TupleRow
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.answer_structured import overdue_answer
from ops.conformance import run_conformance
from ops.events_sync import RecordedEvent, StageTransition, sync_events
from ops.sheet_validate import validate_workbook
from ops.sheets import store_sheet_rows
from ops.spine import Identifier, MasterRecord, sync_identifiers
from ops.spine.sync_designflow import ITEM_SKU, sync_designflow
from ops.spine.sync_directory_and_rules import Expectation, sync_expectations


def _workbook(conn: psycopg.Connection[TupleRow], name: str, csv: str) -> int:
    row = conn.execute(
        "INSERT INTO ops.evidence_item (origin, external_id) VALUES ('upload', %s) RETURNING id",
        (name,),
    ).fetchone()
    assert row is not None
    workbook_id: int = row[0]
    store_sheet_rows(conn, workbook_id, csv.encode(), kind="csv", as_of_date=date(2026, 1, 1))
    return workbook_id


def test_mismatched_and_undecided_workbooks_quarantined(ops_db: psycopg.Connection[TupleRow]) -> None:
    nodes = sync_designflow(ops_db, [
        MasterRecord("item", str(index), f"Ceramic floral serving tray {index}")
        for index in range(84)
    ])
    sync_identifiers(ops_db, [
        Identifier(ITEM_SKU, f"{index:05d}", nodes["item", str(index)]) for index in range(84)
    ])
    lines = ["SKU,Item Description"]
    for index in range(84):
        description = f"Metal wall lamp {index}" if index < 82 else f"Ceramic floral serving tray {index}"
        lines.append(f"{index:05d},{description}")
    cost_sheet = _workbook(ops_db, "fixture-cost", "\n".join(lines))
    proposals = _workbook(ops_db, "fixture-proposals", "Item,Final decision\n" + "Fixture,\n" * 1124)
    report = validate_workbook(ops_db, cost_sheet)
    assert report.quarantined and report.matched_rows == 84 and report.disagreeing_rows == 82
    assert len(report.stale_row_ids) == 84
    assert not validate_workbook(ops_db, proposals).quarantined
    assert ops_db.execute(
        """
        SELECT workbook_item_id, row_status, count(*) FROM ops.sheet_row
        WHERE workbook_item_id IN (%s,%s) GROUP BY 1,2 ORDER BY 1
        """,
        (cost_sheet, proposals),
    ).fetchall() == [(cost_sheet, "mismatch", 84), (proposals, "proposed", 1124)]
    assert ops_db.execute(
        "SELECT sample_size FROM ops.finding WHERE calc_run_id = %s", (report.calc_run_id,)
    ).fetchone() == (84,)
    control = _workbook(
        ops_db, "fixture-control",
        "SKU,Item Description,Approved\n"
        "00000,wrong-title,true\n"
        "00001,Ceramic floral serving tray 1,true\n"
        "00002,Ceramic floral serving tray 2,true\n"
        "00003,Ceramic floral serving tray 3,true\n"
        "00004,Ceramic floral serving tray 4,true\n"
        "00005,Ceramic floral serving tray 5,=HYPERLINK(1)\n",
    )
    ops_db.execute(
        "UPDATE ops.sheet_row SET as_of_date = (now() AT TIME ZONE 'UTC')::date "
        "WHERE workbook_item_id = %s", (control,)
    )
    control_report = validate_workbook(ops_db, control)
    assert not control_report.quarantined and not control_report.stale_row_ids
    assert not control_report.unmatched_row_ids
    assert ops_db.execute(
        "SELECT row_status FROM ops.sheet_row WHERE workbook_item_id = %s ORDER BY row_num", (control,)
    ).fetchall() == [
        ("unverified",), ("final",), ("final",), ("final",), ("final",), ("proposed",),
    ]

    cutoff = datetime(2026, 12, 30, tzinfo=UTC)
    start = cutoff - timedelta(days=20)
    ops_db.execute(
        """
        INSERT INTO ops.coverage_window
            (connector, scope_key, window_start, window_end, upstream_count, held_count)
        VALUES ('designflow', 'stage_transitions', %s, %s, 2, 2)
        """,
        (start, cutoff),
    )
    sync_expectations(ops_db, [
        Expectation("plm.stage_duration", name, "fixture/plm", name, Decimal(15))
        for name in ("Sample", "buyer approval")
    ])
    sync_events(ops_db, "designflow", [
        RecordedEvent(name, name, start, nodes["item", "0"],
                      stage=StageTransition(name, "fixture", "started", name))
        for name in ("Sample", "buyer approval")
    ])
    run_id = run_conformance(ops_db, cutoff)
    ops_db.execute("SET LOCAL ROLE oracle_ops")
    assert ops_db.execute(
        "SELECT count(*) FROM ops.finding WHERE calc_run_id = %s", (report.calc_run_id,)
    ).fetchone() == (0,)
    answer = overdue_answer(ops_db)
    assert answer == overdue_answer(ops_db, calc_run_id=run_id)
    assert answer.calc_run_id == run_id
    citation = f"[WORKED OUT — calc_run #{run_id}, n=1, coverage=2026-12-10 to 2026-12-30]"
    assert answer.text.count(citation) == 2
    assert "Sample is overdue" in answer.text and "buyer approval is overdue" in answer.text
