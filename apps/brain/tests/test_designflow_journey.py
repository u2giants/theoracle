"""#768: DesignFlow design and licensing records become journey stage sources."""

from __future__ import annotations

from datetime import date

from brain.extract import designflow_journey as dj


class _Src:
    def execute(self, sql, params=None):
        if "FROM plm.designflow_item" in sql and "count(*)" in sql:
            rows = [(10, 4, 6)]
        elif "FROM plm.designflow_item" in sql:
            rows = [("A100", date(2026, 11, 1), "REF-1")]
        elif "licensing_feedback" in sql:
            rows = [(3, 2)]
        elif "licensingMilestone" in sql:
            rows = [("submission", 5)]
        elif "GROUP BY status" in sql:
            rows = [("Concept Approved", 7, 5)] if "concept" in params["re"] else []
        else:
            rows = [("A100", "Concept Approved", "11/2/2026")]
        return type("R", (), {"fetchall": lambda s: rows, "fetchone": lambda s: rows[0]})()


def test_stage_documents_cover_design_and_concept_only_when_rows_exist():
    docs = dj.stage_documents(_Src())
    assert set(docs) == {"design", "licensor_concept"}
    assert "items created in the last 365 days: 10" in docs["design"]
    assert "Item A100 created 2026-11-01, design ref REF-1" in docs["design"]
    assert "Concept Approved: 7 records across 5 items" in docs["licensor_concept"]
    assert "feedback notes on file: 3" in docs["licensor_concept"]
    assert "submission 5" in docs["licensor_concept"]


def test_sync_skips_without_url(monkeypatch):
    cfg = type("C", (), {
        "order_history_database_url": None,
        "dflow_directory_database_url": None,
        "designflow_journey_sync_enabled": True,
    })()
    assert dj.run_designflow_journey_sync(cfg)["enabled"] is False
