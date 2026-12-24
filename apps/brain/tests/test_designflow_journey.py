"""#768: DesignFlow design and licensing records become journey stage sources."""

from __future__ import annotations

from datetime import date

import psycopg

from brain.extract import designflow_journey as dj
from brain.extract import designflow_licensing as dl


class _Src:
    def __init__(self, *, rfq=None, quotes=None, examples=None, privilege=False):
        self.rfq = rfq or (0, 0, 0)
        self.quotes = quotes or (0, 0)
        self.examples = examples or []
        self.privilege = privilege
        self.rollbacks = 0

    def execute(self, sql, params=None):
        if 'FROM dflow_prod."RFQItem" r' in sql:
            rows = self.examples
        elif 'FROM dflow_prod."RFQItem"' in sql:
            if self.privilege:
                raise psycopg.errors.InsufficientPrivilege("synthetic restricted grant")
            rows = [self.rfq]
        elif 'FROM dflow_prod."RFQVendor"' in sql:
            rows = [self.quotes]
        elif 'FROM dflow_prod."itemHeader"' in sql and "count(*)" in sql:
            rows = [(10, 4, 6)]
        elif 'FROM dflow_prod."itemHeader"' in sql:
            rows = [("A100", date(2026, 11, 1), "REF-1")]
        elif "licensingFeedbackReply" in sql:
            rows = [(3, 2)]
        elif "licensingMilestone" in sql:
            rows = [("submission", 5)]
        elif "GROUP BY l.status" in sql:
            rows = [("Concept Approved", 7, 5)] if "concept" in params["re"] else []
        else:
            rows = [("A100", "Concept Approved", "11/2/2026")]
        return type("R", (), {"fetchall": lambda s: rows, "fetchone": lambda s: rows[0]})()

    def rollback(self):
        self.rollbacks += 1


def test_stage_documents_cover_design_and_concept_only_when_rows_exist():
    docs = dj.stage_documents(_Src())
    assert set(docs) == {"design", "licensor_concept"}
    assert "items created in the last 365 days: 10" in docs["design"]
    assert "Item A100 created 2026-11-01, design ref REF-1" in docs["design"]
    assert "Concept Approved: 7 records across 5 items" in docs["licensor_concept"]
    assert "feedback notes on file: 3" in docs["licensor_concept"]
    assert "submission 5" in docs["licensor_concept"]


def test_stage_documents_includes_costing_when_rfq_rows_exist():
    src = _Src(
        rfq=(5, 3, 2),
        quotes=(8, 6),
        examples=[("MQZ00-1234", 12.5, "Synthetic Vendor", date(2026, 12, 1)), (None, None, None, None)],
    )
    docs = dj.stage_documents(src)
    assert "5 RFQ items (3 with FOB cost, 2 with a chosen vendor); 8 vendor quote rows (6 quoted)" in docs["costing"]
    assert "RFQ MQZ00-1234, FOB 12.5, vendor Synthetic Vendor, quoted 2026-12-01" in docs["costing"]
    assert "RFQ unknown" in docs["costing"]
    assert "no key links RFQ records to item numbers" in docs["costing"]


def test_stage_documents_skips_costing_on_insufficient_privilege():
    src = _Src(privilege=True)
    docs = dj.stage_documents(src)
    assert src.rollbacks == 1
    assert "design" in docs and "licensor_concept" in docs
    assert "costing" not in docs


def test_design_and_licensing_read_live_tables_not_the_stopped_copies():
    live = (
        dj.DESIGN_COUNTS_SQL, dj.DESIGN_EXAMPLES_SQL, dj.STATUS_COUNTS_SQL,
        dj.STATUS_EXAMPLES_SQL, dj.FEEDBACK_SQL, dj.MILESTONE_SQL, dl.RECORDS_SQL,
    )
    for sql in live:
        assert "FROM dflow_prod." in sql
        assert "plm." not in sql
    assert 'FROM dflow_prod."itemHeader" h' in dl.ITEMS_SQL
    assert "nullif(btrim(stage), '') IS NOT NULL" in dj.MILESTONE_SQL


def test_costing_reads_designflow_live_tables_not_the_stopped_copy():
    for sql in (dj.COSTING_COUNTS_SQL, dj.COSTING_QUOTES_SQL, dj.COSTING_EXAMPLES_SQL):
        assert 'dflow_prod."RFQ' in sql
        assert 'plm."RFQ' not in sql


def test_sync_skips_without_url(monkeypatch):
    cfg = type("C", (), {
        "order_history_database_url": None,
        "dflow_directory_database_url": None,
        "designflow_journey_sync_enabled": True,
    })()
    assert dj.run_designflow_journey_sync(cfg)["enabled"] is False
