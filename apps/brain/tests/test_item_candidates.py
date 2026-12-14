"""Description-based candidate links (B4, #768): candidates, never proof."""

from __future__ import annotations

from datetime import date, datetime

from brain.item_candidates import EMIT, classify_talk, find_candidates, product_key, score, window
from brain.item_trace import stage_proof

TITLE = 'MTC6XSWMD01 Star Wars die-cut MDF block Grogu cute vector art Precious Cargo 6x5.3"'


def test_key_splits_licensor_property_type_and_size() -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    assert key is not None
    assert key.licensor == {"star", "wars"}
    assert {"grogu", "precious", "cargo"} <= key.properties
    assert {"mdf", "block", "die-cut"} <= key.types
    assert key.size == "6x5.3"


def test_matching_description_is_a_candidate() -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    conf, basis = score(key, "2 Grogu Die-Cut 6x6")
    assert conf >= EMIT
    assert basis[:2] == ["property", "product_type"]


def test_negative_control_other_property_drops_to_zero() -> None:
    key = product_key(
        TITLE.replace("Grogu", "Spider-man").replace("Precious Cargo", "evergreen"),
        "MTC6XSWMD01",
    )
    assert score(key, "2 Grogu Die-Cut 6x6") == (0.0, [])
    assert score(product_key(TITLE, "MTC6XSWMD01"), "Spider-man clocks")[0] == 0.0


def test_property_without_product_type_is_below_threshold() -> None:
    assert score(product_key(TITLE, "MTC6XSWMD01"), "Grogu")[0] < EMIT


def test_talk_candidates_carry_no_text_and_split_by_wording() -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    rows = [
        (
            "email",
            "Grogu die-cut block",
            date(2024, 1, 5),
            ["buyer selected it"],
        ),
        (
            "teams_chat",
            "chat",
            date(2024, 3, 1),
            ["Grogu MDF block failed AQL inspection"],
        ),
    ]
    out = classify_talk(key, rows)
    assert [c["source_system"] for c in out["customer_selection"]] == ["mail"]
    assert [c["source_system"] for c in out["qc"]] == ["teams"]
    for cands in out.values():
        for c in cands:
            assert set(c) == {
                "source_system",
                "date",
                "confidence",
                "strength",
                "basis",
            }


def test_window_runs_from_before_first_event_to_first_order() -> None:
    data = {
        "events": [
            {"at": datetime(2024, 2, 20), "activity": "Task created"},
            {"at": datetime(2024, 6, 1), "activity": "Sales order line entered"},
            {"at": datetime(2024, 8, 1), "activity": "Invoiced"},
        ]
    }
    lo, hi = window(data)
    assert (lo, hi) == (date(2023, 10, 23), date(2024, 6, 1))


def test_candidates_never_evidence_a_stage() -> None:
    cand = {
        "source_system": "clickup",
        "date": "2024-01-01",
        "confidence": 0.8,
        "strength": "strong_candidate",
        "basis": ["property"],
    }
    rows = {
        r["stage"]: r
        for r in stage_proof({"events": [], "candidates": {"idea": [cand]}})
    }
    assert rows["idea"]["status"] == "unknown"
    assert rows["idea"]["evidence_ids"] == []
    assert rows["idea"]["candidate_links"] == [cand]
    assert rows["idea"]["link_to_next"] == "missing"
    assert "candidate_links" not in rows["design"]

    with_design = stage_proof({
        "events": [{"object": "task:1", "activity": "Task created", "event_id": "design"}],
        "candidates": {"idea": [cand]},
    })
    assert next(row for row in with_design if row["stage"] == "idea")[
        "link_to_next"
    ] == "candidate_by_description"


def test_reply_can_follow_the_matching_passage_without_borrowing_other_qc() -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    rows = [
        (
            "email", "Line review", date(2024, 1, 5),
            ["Seller: Grogu MDF block", "Buyer: We selected it. Spider-Man MDF block failed inspection."],
        ),
    ]
    assert set(classify_talk(key, rows)) == {"customer_selection"}


def test_later_inspection_is_in_scope_and_candidate_queries_use_workspace_sources() -> None:
    ordered = date(2024, 6, 1)
    inspected = date(2024, 7, 1)
    data = {
        "tasks": ["task"],
        "events": [
            {"at": datetime.combine(ordered, datetime.min.time()),
             "activity": "Sales order line entered"},
        ],
    }

    class Connection:
        def execute(self, sql, params):
            assert "s.visibility_scope = 'workspace'" in sql
            if "SELECT title FROM" in sql:
                rows = [(TITLE,)]
            elif "process_event" in sql:
                assert "es.visibility_scope = 'workspace'" in sql
                assert params["hi"] == ordered
                rows = []
            else:
                assert params["hi"] >= inspected
                rows = [("email", "Line review", inspected, ["Grogu MDF block passed inspection"])]
            return type("Result", (), {"fetchall": lambda self: rows})()

    assert find_candidates(Connection(), "MTC6XSWMD01", data)["qc"][0]["date"] == str(inspected)
