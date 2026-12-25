"""#520 I6: a job's page is built from cited facts only, and is always current."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import entity, make_flow, mention, relation, source
from redis.exceptions import ConnectionError as RedisConnectionError

from brain import gaps, playbook
from brain.graph.project import run_project


@pytest.fixture()
def seeded(db: Any) -> dict[str, str]:
    flow = make_flow(
        db,
        "Get approval",
        [
            {"name": "Draw", "performer": "Designer", "output": "Artwork"},
            {"name": "Submit", "performer": "Coordinator", "system": "Portal"},
            {"name": "Record answer", "performer": "Coordinator"},
            {"name": "Release", "performer": "Buyer", "ends_process": True},
            {"name": "File", "ends_process": True},
        ],
    )
    make_flow(db, "Pay bills", [{"name": "Pay", "performer": "Clerk"}])
    src = source(db, "Licensor guide")
    process = mention(db, src, flow["process"], "Get approval", "Process", "Get approval")
    for name, kind, rel in (
        ("Two rounds only", "Rule", "APPLIES_TO"),
        ("Licensor is slow", "Issue", "CAUSES"),
    ):
        thing = mention(db, src, entity(db, name, kind), name, kind, f"{name}.")
        relation(db, thing, process, rel)
    rush = mention(db, src, entity(db, "Rush", "Exception"), "Rush", "Exception", "Rush.")
    relation(db, process, rush, "EXCEPT_WHEN")
    db.commit()
    gaps.refresh_gaps()
    run_project()
    return {
        "role": entity(db, "Coordinator", "Role"), "process": flow["process"], "guide": src,
    }


def _page(client: TestClient, headers: dict[str, str], entity_id: str) -> dict[str, Any]:
    response = client.get(f"/playbook/{entity_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_role_page_contents_cited(
    db: Any, client: TestClient, user_headers: dict[str, str], seeded: dict[str, str]
) -> None:
    page = _page(client, user_headers, seeded["role"])
    (process,) = page["processes"]
    assert process["title"] == "Get approval"
    submit, record = process["steps"]
    assert (submit["name"], submit["from"], submit["to"]) == ("Submit", "Designer", "")
    assert submit["system"] == "Portal"
    assert (record["from"], record["to"]) == ("", "Buyer")
    assert [r["name"] for r in page["rules"]] == ["Two rounds only"]
    assert [e["name"] for e in page["exceptions"]] == ["Rush"]
    assert [p["name"] for p in page["problems"]] == ["Licensor is slow"]
    assert any("who does this: 5. File?" in u["question"] for u in page["unknowns"])
    # Every stated fact carries a source.
    stated = [*process["steps"], *page["rules"], *page["exceptions"], *page["problems"]]
    assert stated and all(item["sources"] for item in stated)
    # Another job's work never appears.
    assert "Pay bills" not in str(page)


def test_page_follows_its_sources(
    db: Any, client: TestClient, user_headers: dict[str, str], seeded: dict[str, str]
) -> None:
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (seeded["guide"],))
    db.commit()
    page = _page(client, user_headers, seeded["role"])
    assert page["rules"] == page["exceptions"] == page["problems"] == []
    assert page["processes"]


def test_person_page_covers_their_role(
    db: Any, client: TestClient, user_headers: dict[str, str], seeded: dict[str, str]
) -> None:
    person = entity(db, "Ann Example", "Person")
    src = source(db, "Staff list")
    mention(db, src, person, "Ann Example", "Person", "Ann Example is the coordinator.")
    db.execute(
        "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
        "VALUES (%s, %s, 'admin')",
        (person, seeded["role"]),
    )
    db.commit()
    page = _page(client, user_headers, person)
    assert page["job"]["linked"] == [{"id": seeded["role"], "name": "Coordinator"}]
    assert [p["title"] for p in page["processes"]] == ["Get approval"]
    assert [p["name"] for p in _page(client, user_headers, seeded["role"])["job"]["linked"]] == [
        "Ann Example"
    ]

    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (src,))
    db.commit()
    assert client.get(f"/playbook/{person}", headers=user_headers).status_code == 404
    assert _page(client, user_headers, seeded["role"])["job"]["linked"] == []


def test_alternative_handoffs() -> None:
    steps = [
        {
            "n": n, "name": name, "performer": {"id": role, "name": role},
            "branch_of": 1 if condition else None, "branch_label": condition,
            "decision": "" if condition else "Good?", "ends_process": False,
            "input": "", "output": "", "system": None, "sources": [], "last_confirmed": "",
        }
        for n, name, role, condition in (
            (1, "Judge", "Manager", ""),
            (2, "Ship", "Clerk", "yes"),
            (3, "Redo", "Factory", "no"),
        )
    ]
    flow = {"id": "1", "title": "Check sample", "trigger": "", "outcome": "", "steps": steps}

    def instruction(role: str) -> dict[str, Any]:
        part = playbook._part_in(flow, {role})
        assert part is not None
        return part["steps"][0]

    assert instruction("Manager")["to"] == "Clerk (if yes); Factory (if no)"
    for role, condition in (("Clerk", "yes"), ("Factory", "no")):
        step = instruction(role)
        assert (step["from"], step["to"]) == ("Manager", "")
        assert f"Good? If {condition}:" in step["name"]


def test_jobs_listed_and_other_things_have_no_page(
    client: TestClient, user_headers: dict[str, str], seeded: dict[str, str]
) -> None:
    jobs = client.get("/playbook", headers=user_headers).json()["jobs"]
    assert [j["name"] for j in jobs] == ["Buyer", "Clerk", "Coordinator", "Designer"]
    missing = client.get(f"/playbook/{seeded['process']}", headers=user_headers)
    assert missing.status_code == 404
    assert client.get("/playbook").status_code == 401


def test_steps_still_show_when_the_graph_is_down(
    client: TestClient,
    user_headers: dict[str, str],
    seeded: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _page(client, user_headers, seeded["role"])["links_missing"] is False

    def down(*_args: Any) -> None:
        raise RedisConnectionError("refused")

    monkeypatch.setattr(playbook, "linked_things", down)
    page = _page(client, user_headers, seeded["role"])
    assert page["processes"] and page["links_missing"] is True and page["rules"] == []
