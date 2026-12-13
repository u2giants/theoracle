"""Description-based candidate links (B4, #768): candidates, never proof."""

from __future__ import annotations

from datetime import date, datetime

from brain.item_candidates import EMIT, classify_talk, product_key, score, window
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
            ["buyer selected the 6x5.3 block"],
        ),
        (
            "teams_chat",
            "chat",
            date(2024, 3, 1),
            ["Grogu MDF block failed AQL inspection"],
        ),
    ]
    out = classify_talk(key, rows, date(2024, 2, 1))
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


def test_selection_reply_survives_but_unrelated_qc_does_not_match() -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    rows = [
        (
            "email",
            "Updates",
            date(2024, 1, 5),
            ["Alice: Grogu die-cut block", "Bob: Buyer selected it.\nSue: Batman clock failed QC"],
        ),
    ]
    assert set(classify_talk(key, rows, date(2024, 2, 1))) == {"customer_selection"}


def test_window_includes_post_order_activity_for_qc() -> None:
    data = {
        "events": [
            {"at": datetime(2024, 2, 20), "activity": "Task created"},
            {"at": datetime(2024, 6, 1), "activity": "Sales order line entered"},
            {"at": datetime(2024, 8, 1), "activity": "Invoiced"},
        ]
    }
    assert window(data) == (date(2023, 10, 23), date(2024, 6, 1), date(2024, 8, 1))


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
    events = [{"object": "task:t1", "activity": "Task created", "event_id": "design"}]
    idea = stage_proof({"events": events, "candidates": {"idea": [cand]}})[0]
    assert idea["link_to_next"] == "candidate_by_description"
