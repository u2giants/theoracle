"""#520 F1/F6: gaps are structural, close only when filled, and are never pushed at anyone."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import entity, make_flow, mention, relation, source

from brain import gaps, insights

COMPLETE = [
    {"name": "Start", "performer": "Clerk"},
    {"name": "Check", "performer": "Boss", "decision": "Good?"},
    {"name": "Redo", "performer": "Clerk", "branch_of": 2, "branch_label": "No"},
    {"name": "Send", "performer": "Clerk", "ends_process": True},
]


def _gaps(db: Any, kind: str | None = None) -> list[dict[str, Any]]:
    gaps.refresh_gaps()
    db.rollback()
    return [g for g in gaps.load_gaps(db) if kind is None or g["kind"] == kind]


def _function(db: Any, key: str = "licensing") -> str:
    row = db.execute(
        "INSERT INTO cmap.function (key, name, active) VALUES (%s, %s, true) "
        "ON CONFLICT (key) DO UPDATE SET active = true RETURNING id::text",
        (key, key.title()),
    ).fetchone()
    db.commit()
    return row[0]


def _own(db: Any, entity_id: str, name: str, entity_type: str) -> None:
    src = source(db, f"{name} owner note")
    boss = mention(db, src, entity(db, "Boss", "Role"), "Boss", "Role", "Boss owns it")
    relation(db, boss, mention(db, src, entity_id, name, entity_type, name), "OWNS")
    db.commit()


def test_complete_process_has_no_gap_of_its_own(db: Any) -> None:
    flow = make_flow(db, "Ship order", COMPLETE, trigger="Order is ready")
    assert [g["kind"] for g in _gaps(db) if g["flow_id"] == flow["id"]] == ["flow_owner"]
    _own(db, flow["process"], "Ship order", "Process")
    assert [g for g in _gaps(db) if g["flow_id"] == flow["id"]] == []


@pytest.mark.parametrize(
    ("kind", "steps", "kw", "text"),
    [
        ("step_performer", [{"name": "Draw", "performer": "Artist"}, {"name": "Pack"}, {"name": "Ship"}],
         {}, "In “Work”, who does this: 2. Pack; 3. Ship?"),
        ("decision_branch", [{"name": "Review", "performer": "Boss", "decision": "Good?"}],
         {}, "what happens when the answer is not the usual one: 1. Review (Good?)?"),
        ("flow_start", COMPLETE, {}, "What makes “Work” start?"),
        ("flow_end", [{"name": "Draw", "performer": "Artist"}], {}, "When is “Work” finished"),
        ("flow_owner", COMPLETE, {}, "Who is responsible for “Work”?"),
    ],
)
def test_hole_in_a_process(
    db: Any, kind: str, steps: list[dict[str, Any]], kw: dict[str, Any], text: str
) -> None:
    make_flow(db, "Work", steps, **kw)
    (gap,) = _gaps(db, kind)
    assert text in gap["question"]


def test_stages_and_handoffs_nobody_described(db: Any) -> None:
    make_flow(db, "Artwork design", COMPLETE, trigger="Go")
    make_flow(db, "Licensor submission", COMPLETE, trigger="Mail arrives")
    assert [g["question"] for g in _gaps(db, "handoff_unknown")] == [
        "How does work get from “Design and artwork” to “Licensor concept approval”, "
        "and who receives it?"
    ]
    assert len(_gaps(db, "stage_unknown")) == 10


def test_function_without_a_process(db: Any) -> None:
    licensing, finance = _function(db), _function(db, "finance")
    make_flow(db, "Close books", COMPLETE, function_id=finance)
    unknown = {g["function_id"] for g in _gaps(db, "function_unknown")}
    assert licensing in unknown
    assert finance not in unknown


def test_system_without_owner(db: Any) -> None:
    for n in range(3):
        make_flow(db, f"Process {n}", [{"name": f"Enter {n}", "system": "Old Database"}])
    insights.refresh_insights()
    (gap,) = _gaps(db, "system_owner")
    assert gap["question"] == "Who is responsible for the system Old Database?"


def test_shared_problem_without_a_cause(db: Any) -> None:
    issue = entity(db, "Specs incomplete", "Issue")
    src = source(db, "Complaint")
    said = mention(db, src, issue, "Specs incomplete", "Issue", "Specs incomplete")
    db.execute(
        "INSERT INTO cmap.insight (key, kind, title, score, source_ids, entity_ids) "
        "VALUES ('company_pattern:x', 'company_pattern', 'Work starts too early', 40, "
        "ARRAY[%s]::uuid[], ARRAY[%s]::uuid[])", (src, issue),
    )
    db.commit()
    (gap,) = _gaps(db, "problem_cause")
    assert gap["question"] == "What causes this: Work starts too early"
    cause = mention(db, src, entity(db, "Rush orders", "Issue"), "Rush orders", "Issue", "Rush")
    relation(db, cause, said, "CAUSES")
    db.commit()
    assert _gaps(db, "problem_cause") == []


def test_open_contradiction_asks_which_is_right(db: Any) -> None:
    ids = []
    for n in range(2):
        src = source(db, f"Rule {n}")
        a = mention(db, src, entity(db, "Buyer", "Role"), "Buyer", "Role", "x")
        b = mention(db, src, entity(db, f"Sign {n}", "Step"), f"Sign {n}", "Step", "y")
        ids.append(relation(db, a, b, "PERFORMS"))
    db.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, status) "
        "VALUES (%s, %s, 'true_contradiction', 'Two approvals or one.', 'open')", ids,
    )
    db.commit()
    (gap,) = _gaps(db, "contradiction")
    assert gap["question"] == "Which is right today? Two approvals or one."


def test_exception_without_handling_and_single_source(db: Any) -> None:
    rush = entity(db, "Rush order", "Exception")
    db.execute("UPDATE cmap.entity SET source_count = 6 WHERE id = %s", (rush,))
    system = entity(db, "Label Printer", "System")
    db.execute(
        "UPDATE cmap.entity SET source_count = 1, mention_count = 12 WHERE id = %s", (system,)
    )
    db.commit()
    assert "Rush order" in _gaps(db, "exception_handling")[0]["question"]
    assert "Label Printer" in _gaps(db, "single_source")[0]["question"]


def test_employee_in_no_source(db: Any) -> None:
    db.execute("UPDATE public.employees SET department = 'Design' WHERE name = 'Test Employee'")
    db.commit()
    try:
        (gap,) = _gaps(db, "person_unknown")
        assert gap["question"] == "What does Test Employee do?"
        person = entity(db, "Test Employee", "Person")
        db.execute("UPDATE cmap.entity SET source_count = 1 WHERE id = %s", (person,))
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name) "
            "VALUES (%s, 'Person', 'test employee') ON CONFLICT DO NOTHING", (person,),
        )
        db.commit()
        assert _gaps(db, "person_unknown") == []
    finally:
        db.rollback()
        db.execute("UPDATE public.employees SET department = NULL WHERE name = 'Test Employee'")
        db.commit()


def test_dismissed_gap_not_resurrected(
    db: Any, client: TestClient, admin_headers: dict[str, str], user_headers: dict[str, str]
) -> None:
    flow = make_flow(db, "Work", [{"name": "Draw", "performer": "Artist"}, {"name": "Pack"}])
    (gap,) = _gaps(db, "step_performer")
    url = f"/gaps/{gap['id']}/dismiss"
    assert client.post(url, headers=user_headers).status_code == 403
    assert client.post(url, headers=admin_headers).status_code == 200
    assert client.post(url, headers=admin_headers).status_code == 404
    assert _gaps(db, "step_performer") == []
    # Something else is missing now: worth raising again, as the same gap.
    make_flow(db, "Other", [{"name": "x", "performer": "Clerk"}])
    steps = [dict(s) for s in flow["steps"]]
    steps[0]["performer_id"] = None
    db.execute(
        "UPDATE cmap.process_flow SET main_steps = %s::jsonb WHERE id = %s",
        (json.dumps(steps), flow["id"]),
    )
    db.commit()
    (again,) = _gaps(db, "step_performer")
    assert again["id"] == gap["id"]


def test_dismissed_gaps_take_no_place_and_hidden_sources_hide_the_question(
    db: Any, monkeypatch: pytest.MonkeyPatch, client: TestClient, admin_headers: dict[str, str]
) -> None:
    monkeypatch.setattr(gaps, "MAX_PER_KIND", 1)
    for title in ("One", "Two"):
        make_flow(db, title, COMPLETE)
    (first,) = _gaps(db, "flow_start")
    client.post(f"/gaps/{first['id']}/dismiss", headers=admin_headers)
    (second,) = _gaps(db, "flow_start")
    assert second["question"] != first["question"]
    db.execute("UPDATE cmap.source SET visibility_scope = 'quarantined'")
    db.commit()
    assert [g for g in gaps.load_gaps(db) if g["flow_id"]] == []


def test_gap_closes_only_when_filled(db: Any) -> None:
    flow = make_flow(db, "Work", COMPLETE)
    (gap,) = _gaps(db, "flow_start")
    # Somebody saying something changes nothing by itself.
    make_flow(db, "Chatter", COMPLETE, trigger="Mail")
    assert [g["id"] for g in _gaps(db, "flow_start")] == [gap["id"]]
    db.execute(
        "UPDATE cmap.process_flow SET main_trigger = 'Order arrives' WHERE id = %s", (flow["id"],)
    )
    db.commit()
    assert _gaps(db, "flow_start") == []
    state = db.execute("SELECT state FROM cmap.gap WHERE id = %s", (gap["id"],)).fetchone()[0]
    assert state == "filled"
    # Nothing found here ever enters the queue the interview bot sends from.
    assert db.execute("SELECT count(*) FROM cmap.open_question").fetchone()[0] == 0


def test_least_known_function_leads(db: Any) -> None:
    low, high = _function(db, "licensing"), _function(db, "finance")
    for function_id, title in ((high, "Close books"), (low, "Get approval")):
        make_flow(db, title, COMPLETE, function_id=function_id)
    db.execute(
        "INSERT INTO cmap.function_coverage (function_id, score, parts) "
        "VALUES (%s, 10, '[]'), (%s, 90, '[]')", (low, high),
    )
    db.commit()
    assert [g["function_id"] for g in _gaps(db, "flow_start")] == [low, high]


def test_coverage_score_components(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    today = date(2026, 12, 24)
    nothing = gaps.coverage_parts(
        flows=[], sources=0, people=0, holes=0, newest=None, today=today
    )
    assert [p["value"] for p in nothing] == [0, 0, 0, 0, 0, 0]
    function_id = _function(db)
    make_flow(
        db, "Get approval", [{"name": "Ask", "performer": "Clerk"}, {"name": "Wait"}],
        function_id=function_id, trigger="Artwork ready", outcome="Approved",
    )
    db.execute("INSERT INTO cmap.source_function (source_id, function_id, weight) "
               "SELECT id, %s, 1.0 FROM cmap.source", (function_id,))
    db.commit()
    gaps.refresh_gaps()
    gaps.refresh_coverage_scores()
    body = client.get("/coverage", headers=user_headers).json()
    (mine,) = [f for f in body["functions"] if f["function_id"] == function_id]
    parts = {p["key"]: p for p in mine["parts"]}
    assert parts["performers"] == {
        "key": "performers", "value": 0.5, "reason": "1 of 2 steps say who does them"
    }
    assert parts["ends"]["value"] == 1
    assert parts["processes"]["value"] == 0.2
    assert mine["score"] == round(100 * sum(p["value"] for p in mine["parts"]) / 6)
    (process,) = body["processes"]
    assert (process["title"], process["function_id"]) == ("Get approval", function_id)
    assert process["reasons"].startswith("1 sources · 1 of 2 steps say who does them")
    assert 0 < process["score"] < 100
    assert mine["open_gaps"] == len([g for g in body["gaps"] if g["function_id"] == function_id])
