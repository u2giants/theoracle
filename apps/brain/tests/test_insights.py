"""#520 I1/I2: insights are counted from evidence, and patterns must truly span departments."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import entity, make_flow, mention, relation, source

from brain import insights
from brain.config import get_settings


def _found(db: Any, kind: str) -> list[dict[str, Any]]:
    insights.refresh_insights()
    db.rollback()
    return [i for i in insights.load_insights(db) if i["kind"] == kind]


def _second_source(db: Any, flow: dict[str, Any], title: str, kind: str = "text") -> str:
    """Attest every step of the flow in one more source."""
    src = source(db, title, kind=kind)
    for step in flow["steps"]:
        step_id = entity(db, step["name"], "Step")
        step["evidence_ids"].append(mention(db, src, step_id, step["name"], "Step", step["name"]))
    db.execute(
        "UPDATE cmap.process_flow SET main_steps = %s::jsonb WHERE id = %s",
        (json.dumps(flow["steps"]), flow["id"]),
    )
    db.commit()
    return src


def _blocked(db: Any, step_name: str, n: int) -> None:
    """``n`` sources that say the step was blocked."""
    for i in range(n):
        src = source(db, f"{step_name} trouble {i}")
        step = mention(db, src, entity(db, step_name, "Step"), step_name, "Step", f"{step_name} is stuck")
        issue = mention(db, src, entity(db, "Missing file", "Issue"), "Missing file", "Issue", "no file")
        relation(db, step, issue, "BLOCKED_BY")
    db.commit()


def test_key_person_needs_repeated_sole_evidence(db: Any) -> None:
    only = [{"name": f"Do {n}", "performer": "Kim", "performer_type": "Person"} for n in range(3)]
    flow = make_flow(db, "Close the books", only)
    assert _found(db, "key_person") == []  # one source proves nothing about others
    _second_source(db, flow, "More notes")
    role = make_flow(db, "Ship samples", [{"name": f"Pack {n}", "performer": "Clerk"} for n in range(3)])
    _second_source(db, role, "Packing notes")
    (found,) = _found(db, "key_person")
    assert found["title"] == "Work depends on one person: Kim"
    assert found["detail"].startswith("3 steps in 1 process were only ever seen done by Kim.")
    assert found["flows"] == [{"id": flow["id"], "title": "Close the books", "steps": [1, 2, 3]}]
    # A stand-in seen in a source outside the stored process ends the claim.
    src = source(db, "Holiday cover", kind="transcript")
    lee = mention(db, src, entity(db, "Lee", "Person"), "Lee", "Person", "Lee does it")
    relation(db, lee, mention(db, src, entity(db, "Do 1", "Step"), "Do 1", "Step", "x"), "PERFORMS")
    db.commit()
    assert _found(db, "key_person") == []


def test_one_withdrawn_source_hides_the_whole_insight(db: Any) -> None:
    only = [{"name": f"Do {n}", "performer": "Kim", "performer_type": "Person"} for n in range(3)]
    flow = make_flow(db, "Close the books", only)
    second = _second_source(db, flow, "More notes")
    assert len(_found(db, "key_person")) == 1
    db.execute("UPDATE cmap.source SET visibility_scope = 'quarantined' WHERE id = %s", (second,))
    db.commit()
    assert insights.load_insights(db) == []


def test_steps_on_different_branches_hand_nothing_over(db: Any) -> None:
    make_flow(db, "Check sample", [
        {"name": "Judge", "performer": "Manager", "decision": "Good?"},
        {"name": "Ship", "performer": "Clerk", "branch_of": 1, "branch_label": "yes"},
        {"name": "Redo", "performer": "Factory", "branch_of": 1, "branch_label": "no"},
    ])
    _blocked(db, "Ship", 2)
    _blocked(db, "Redo", 2)
    assert {f["title"].split(": ")[1] for f in _found(db, "handoff_hot_spot")} == {
        "Manager to Clerk", "Manager to Factory",
    }


def test_approval_chokepoint_counts_processes_and_trouble(db: Any) -> None:
    for title in ("Approve artwork", "Approve samples"):
        make_flow(db, title, [{"name": title, "performer": "Art Director", "decision": "Good?"}])
    make_flow(db, "Approve budget", [{"name": "Approve budget", "performer": "CFO", "decision": "OK?"}])
    _blocked(db, "Approve artwork", 2)
    (found,) = _found(db, "approval_chokepoint")
    assert found["title"].endswith("Art Director")
    assert "2 processes wait" in found["detail"]
    assert "2 sources report" in found["detail"]
    assert found["score"] == 24


def test_system_dependence_ignores_systems_with_an_owner(db: Any) -> None:
    for n in range(3):
        make_flow(db, f"Process {n}", [
            {"name": f"Enter {n}", "system": "Old Database"}, {"name": f"Send {n}", "system": "PLM"},
        ])
    src = source(db, "Who owns what")
    owner = mention(db, src, entity(db, "IT Manager", "Role"), "IT Manager", "Role", "IT owns PLM")
    plm = mention(db, src, entity(db, "PLM", "System"), "PLM", "System", "PLM")
    relation(db, owner, plm, "OWNS")
    db.commit()
    (found,) = _found(db, "system_dependence")
    assert found["title"].endswith("Old Database")


def test_handoff_hot_spot_needs_reported_trouble(db: Any) -> None:
    make_flow(db, "Make tech pack", [
        {"name": "Draw", "performer": "Designer"},
        {"name": "Cost it", "performer": "Sourcing"},
        {"name": "File it", "performer": "Sourcing"},
        {"name": "Order", "performer": "Buyer"},
    ])
    _blocked(db, "Cost it", 1)
    assert _found(db, "handoff_hot_spot") == []
    _blocked(db, "Draw", 1)
    (found,) = _found(db, "handoff_hot_spot")
    assert found["title"].endswith("Designer to Sourcing")
    assert found["flows"][0]["steps"] == [1, 2]


def test_undocumented_practice_clears_when_written_down(db: Any) -> None:
    flow = make_flow(db, "Rush order", [{"name": f"Rush {n}"} for n in range(4)])
    _second_source(db, flow, "Chat", kind="transcript")
    (found,) = _found(db, "undocumented_practice")
    assert found["title"] == "Written down nowhere: Rush order"
    first_seen = found["first_seen_at"]
    feed = _second_source(db, flow, "Order lines", kind="text")
    db.execute("UPDATE cmap.source SET origin = 'order_history' WHERE id = %s", (feed,))
    db.commit()
    assert len(_found(db, "undocumented_practice")) == 1
    document = _second_source(db, flow, "ClickUp Doc page", kind="text")
    assert _found(db, "undocumented_practice") == []
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (document,))
    db.commit()
    (again,) = _found(db, "undocumented_practice")
    assert again["first_seen_at"] == first_seen


def test_policy_practice_gap_from_open_contradiction(db: Any) -> None:
    ids = []
    for n in range(2):
        src = source(db, f"Rule {n}")
        a = mention(db, src, entity(db, "Buyer", "Role"), "Buyer", "Role", "x")
        b = mention(db, src, entity(db, f"Sign {n}", "Step"), f"Sign {n}", "Step", "y")
        ids.append(relation(db, a, b, "PERFORMS"))
    db.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, status) "
        "VALUES (%s, %s, 'policy_vs_practice', 'The rule says two approvals; one is given.', 'open')",
        ids,
    )
    db.commit()
    (found,) = _found(db, "policy_practice_gap")
    assert found["detail"] == "The rule says two approvals; one is given."
    db.execute("UPDATE cmap.contradiction SET status = 'resolved'")
    db.commit()
    assert _found(db, "policy_practice_gap") == []


def _issue(db: Any, name: str, function_key: str) -> str:
    issue = entity(db, name, "Issue")
    mention(db, source(db, f"{name} note"), issue, name, "Issue", name)
    db.execute("UPDATE cmap.entity SET source_count = 1 WHERE id = %s", (issue,))
    db.execute(
        "INSERT INTO cmap.function (key, name) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
        (function_key, function_key.title()),
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
        "SELECT %s, id, 1.0 FROM cmap.function WHERE key = %s",
        (issue, function_key),
    )
    db.commit()
    return issue


def _model(monkeypatch: pytest.MonkeyPatch, *groups: tuple[str, list[str]]) -> list[str]:
    """Reply with groups given by issue name; return the prompts that were sent."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    prompts: list[str] = []

    def post(messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        prompt = messages[-1]["content"]
        prompts.append(prompt)
        listed = json.loads(prompt.split("<<<", 1)[1].split(">>>", 1)[0])
        keys = {item["name"]: item["id"] for item in listed}
        patterns = [
            {"title": title, "why_same": "One cause.", "members": [keys.get(n, "i999") for n in names]}
            for title, names in groups
        ]
        return {"choices": [{"message": {"content": json.dumps({"patterns": patterns})}}]}

    monkeypatch.setattr(insights, "_post_chat", post)
    return prompts


def test_same_problem_three_departments_grouped(
    db: Any, monkeypatch: pytest.MonkeyPatch, client: TestClient, user_headers: dict[str, str]
) -> None:
    trio = ["Specs arrive incomplete", "Factory asks again", "Quotes redone"]
    for name, key in zip(trio, ["design", "production", "sourcing"], strict=True):
        _issue(db, name, key)
    _issue(db, "Late invoices", "design")
    _issue(db, "Wrong invoices", "finance")
    _model(
        monkeypatch,
        ("Work starts before the specification is complete", [*trio, "Invented problem"]),
        ("Invoices", ["Late invoices", "Wrong invoices"]),  # only two departments
    )
    assert insights.refresh_patterns()["patterns"] == 1
    (found,) = client.get("/insights", headers=user_headers).json()["insights"]
    assert found["title"] == "Work starts before the specification is complete"
    assert {m["name"]: m["function"] for m in found["members"]} == {
        "Specs arrive incomplete": "Design", "Factory asks again": "Production",
        "Quotes redone": "Sourcing",
    }
    assert len(found["sources"]) == 3
    # Another day, another wording: still the same insight.
    _model(monkeypatch, ("Unfinished specs", trio))
    insights.refresh_patterns()
    (again,) = client.get("/insights", headers=user_headers).json()["insights"]
    assert (again["id"], again["title"]) == (found["id"], "Unfinished specs")


def test_failed_pattern_call_keeps_what_was_known(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    trio = ["A late", "B wrong", "C lost"]
    for name, key in zip(trio, ["design", "production", "sourcing"], strict=True):
        _issue(db, name, key)
    _model(monkeypatch, ("Shared", trio))
    insights.refresh_patterns()

    def broken(*_: Any) -> None:
        raise insights.InsightError("no model")

    monkeypatch.setattr(insights, "_post_chat", broken)
    with pytest.raises(insights.InsightError):
        insights.refresh_patterns()
    insights.refresh_insights()
    db.rollback()
    assert [i["title"] for i in insights.load_insights(db)] == ["Shared"]
