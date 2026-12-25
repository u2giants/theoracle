"""Description-based candidate links (B4, #768): candidates, never proof."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from brain import item_candidates
from brain.item_candidates import (
    EMIT,
    classify_talk,
    find_candidates,
    product_key,
    score,
    window,
)
from brain.item_trace import _events, stage_proof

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
    assert "candidate_links" not in rows["design"]
    # Nothing supports the design stage, so the candidate bridges nothing.
    assert rows["idea"]["link_to_next"] == "missing"
    created = {"object": "task:1", "activity": "Task created", "event_id": "e1"}
    rows = {
        r["stage"]: r
        for r in stage_proof({"events": [created], "candidates": {"idea": [cand]}})
    }
    assert rows["idea"]["link_to_next"] == "candidate_by_description"


@pytest.mark.parametrize(
    ("passages", "stages"),
    [
        # The reply sits in its own passage and never repeats the name.
        (["Seller: Grogu MDF block", "Customer: We selected it."], {"customer_selection"}),
        # Another product's inspection in the same message or passage.
        (["Grogu MDF block attached. Spider-Man MDF block failed inspection."], set()),
        (["Grogu MDF block attached, but Elsa failed inspection."], set()),
        (["Grogu MDF block attached.", "The canvas failed inspection."], set()),
        (["Spider-Man MDF block attached.", "It passed inspection."], set()),
        (["Grogu MDF block, 6x5.3, passed AQL"], {"qc"}),
        (["Final inspection: Grogu MDF block failed"], {"qc"}),
        # A product named before a colon is not a speaker.
        (["Grogu MDF block: passed inspection"], {"qc"}),
        (["Grogu MDF block attached.", "Elsa canvas: passed inspection"], set()),
        # The talk turns to another product, or stays on this one.
        (["Grogu MDF block attached. Now Elsa. It failed inspection."], set()),
        (["Grogu MDF block attached. Thanks Karen. It failed inspection."], {"qc"}),
        (["Grogu MDF block attached. Now it passed inspection."], {"qc"}),
        # None: passages in between that were not read.
        (["Grogu MDF block attached.", None, "It passed inspection."], set()),
    ],
)
def test_wording_counts_only_for_the_product_it_is_about(
    passages: list[str | None], stages: set[str]
) -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    rows = [("email", "Weekly update", date(2024, 1, 5), passages)]
    assert set(classify_talk(key, rows)) == stages


def test_a_gap_ends_what_the_title_names_until_it_is_named_again() -> None:
    key = product_key(TITLE, "MTC6XSWMD01")
    for passages, stages in (
        (["Hello", None, "It passed inspection"], set()),
        (["Hello", "It passed inspection"], {"qc"}),
    ):
        rows = [("email", "Grogu MDF block", date(2024, 1, 5), passages)]
        assert set(classify_talk(key, rows)) == stages


def test_find_candidates_visibility_and_inspections_after_the_order(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def source(origin: str, ref: str, title: str, on: date, scope: str, *texts: str) -> str:
        sid = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
            "external_ref, read_state, effective_date, visibility_scope) "
            "VALUES ('transcript', %s, %s, %s, 1, %s, %s, 'read', %s, %s) RETURNING id",
            (title, ref, ref, origin, ref, on, scope),
        ).fetchone()[0]
        for n, text in enumerate(texts):
            db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, '{}', %s, 1)",
                (sid, n, text),
            )
        return str(sid)

    def idea(task: str, sid: str) -> None:
        event = db.execute(
            "INSERT INTO cmap.process_event (origin, scope_key, external_event_key, activity, "
            "occurred_at, source_id, chunk_id, quote) SELECT "
            "'clickup', 's', %s, 'design: idea', '2024-02-01', source_id, id, 'q' "
            "FROM cmap.chunk WHERE source_id = %s RETURNING id",
            (task, sid),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.process_object (scope_key, object_type, object_key) "
            "VALUES ('s', 'task', %s)",
            (task,),
        )
        db.execute(
            "INSERT INTO cmap.process_event_object (event_id, scope_key, object_type, "
            "object_key, qualifier) VALUES (%s, 's', 'task', %s, 'subject')",
            (event, task),
        )

    source("clickup", "own", TITLE, date(2024, 2, 1), "workspace")
    for scope in ("workspace", "restricted", "quarantined"):
        idea(scope, source("clickup", scope, "Grogu die-cut block", date(2024, 2, 1), scope, "x"))
        source("email", f"m-{scope}", "Update", date(2024, 7, 1), scope,
               "Grogu MDF block attached", "It passed inspection. The buyer selected it")
    data = {
        "tasks": ["own"],
        "events": [
            {"at": datetime(2024, 2, 20, tzinfo=UTC), "activity": "Task created"},
            {"at": datetime(2024, 6, 1, tzinfo=UTC), "activity": "Sales order line entered"},
        ],
    }
    shown = _events(db, "task", ["workspace", "restricted", "quarantined"])
    assert [e["object"] for e in shown] == ["task:workspace"]
    found = find_candidates(db, "MTC6XSWMD01", data)
    assert len(found["idea"]) == 1
    # Inspected a month after the order; a selection that late is not one.
    assert [c["date"] for c in found["qc"]] == ["2024-07-01"]
    assert "customer_selection" not in found
    # A long message is read around the product's name: words after a gap that
    # was not read are not about it.
    source("email", "long", "Weekly", date(2024, 7, 2), "workspace",
           "Grogu MDF block attached", "Thanks", "Elsa canvas next", "It passed inspection",
           "More on the Grogu MDF block")
    # The item's own files describe nothing, whatever their names say.
    db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref) VALUES ('pdf', 'ClickUp attachment: MTC6XSWMD01 Before mdf block "
        "sign canvas 6x5.pdf', 'f', 'f', 1, 'clickup', 'file')"
    )
    data["tasks"].append("file")
    assert find_candidates(db, "MTC6XSWMD01", data) == found
    # Only the subject names the kind of product; the reply names the character.
    source("email", "reply", "Grogu MDF block", date(2024, 7, 3), "workspace",
           "Grogu passed inspection")
    both = ["2024-07-01", "2024-07-03"]
    assert sorted(c["date"] for c in find_candidates(db, "MTC6XSWMD01", data)["qc"]) == both
    # Unread opening passages may have turned to another product.
    source("email", "late", "Grogu MDF block", date(2024, 7, 4), "workspace",
           "Hello", "Elsa next", "It passed inspection. Grogu too")
    assert sorted(c["date"] for c in find_candidates(db, "MTC6XSWMD01", data)["qc"]) == both
    # Enough records name the product: no second, wider search.
    monkeypatch.setattr(item_candidates, "TALK_RECORDS", 1)
    assert find_candidates(db, "MTC6XSWMD01", data) == found


def test_slow_talk_search_is_dropped_and_the_trace_goes_on(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(item_candidates, "TALK_SQL", "SELECT pg_sleep(5)")
    monkeypatch.setattr(item_candidates, "TALK_TIMEOUT", "50ms")
    db.execute("SET LOCAL statement_timeout = '7min'")
    assert item_candidates._talk(db, {}) is None
    assert db.execute("SHOW statement_timeout").fetchone() == ("7min",)
