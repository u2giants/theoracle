"""#2263: words found only on a page some people may read reach nobody else."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import entity, make_flow, mention, relation, source

from brain.answer.impact import _flow_rows
from brain.extract.normalize import normalize_name
from brain.intake.retract import handle_entity_orphans
from brain.interview.followup import map_context
from brain.resolve.roles import lift_person_roles
from brain.visibility import _set_visibility, alias_visible_sql, visible_names

READER = "00000000-0000-4000-8000-0000000000a1"
OPEN, LIMITED = "Synthetic portal", "Synthetic portal inner"


def _seed(db: Any) -> tuple[str, str, str]:
    """A name an open and a limited page spell differently, shown as the limited one does."""
    limited, other = source(db, "Limited page"), source(db, "Open page")
    name = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, described_at_count, "
        "mention_count) VALUES ('System', %s, 'inner words', 2, 2) RETURNING id::text",
        (LIMITED,),
    ).fetchone()[0]
    for page, spelling in ((limited, LIMITED), (other, OPEN)):
        mention(db, page, name, spelling, "System", f"{spelling} is used.")
        _alias(db, name, spelling, "resolve")
    db.commit()
    return name, limited, other


def _alias(db: Any, name: str, spelling: str, origin: str | None) -> None:
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'System', %s, %s)",
        (name, normalize_name(spelling, "System"), origin),
    )


def _audience(db: Any, page: str, scope: str, allowed: list[str]) -> None:
    """Change who may read a page as the app does, with the job that follows."""
    _set_visibility(db, page, scope, allowed, None, scope == "workspace")
    _run_jobs(db)


def _run_jobs(db: Any) -> None:
    jobs = db.execute(
        "DELETE FROM cmap.job WHERE kind = 'entity_orphans' RETURNING payload"
    ).fetchall()
    db.commit()
    for (payload,) in jobs:
        handle_entity_orphans({"payload": payload})


def _spellings(db: Any, name: str, employee_id: str | None = None) -> set[str]:
    sql, params = alias_visible_sql("a", employee_id)
    rows = db.execute(
        f"SELECT a.normalized_name FROM cmap.entity_alias a WHERE a.entity_id = %s AND {sql}",
        [name, *params],
    ).fetchall()
    return {row[0] for row in rows}


def test_a_spelling_is_shown_to_who_may_read_a_page_that_uses_it(db: Any) -> None:
    name, limited, _ = _seed(db)
    opened, inner = (normalize_name(s, "System") for s in (OPEN, LIMITED))
    assert _spellings(db, name) == {opened, inner}
    _audience(db, limited, "restricted", [READER])
    assert _spellings(db, name) == {opened}
    assert _spellings(db, name, READER) == {opened, inner}
    _audience(db, limited, "quarantined", [])
    assert _spellings(db, name, READER) == {opened}
    _audience(db, limited, "workspace", [])
    assert _spellings(db, name) == {opened, inner}


def test_a_spelling_a_person_gave_needs_no_document(db: Any) -> None:
    name, limited, _ = _seed(db)
    _alias(db, name, "Portal by hand", "admin")
    db.execute(
        "UPDATE cmap.entity_alias SET source = 'admin' WHERE normalized_name = %s",
        (normalize_name(LIMITED, "System"),),
    )
    _audience(db, limited, "restricted", [READER])
    assert _spellings(db, name) == {
        normalize_name(s, "System") for s in (OPEN, "Portal by hand")
    }


def test_the_page_of_a_name_loses_the_limited_words(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    name, limited, _ = _seed(db)

    def page() -> str:
        reply = client.get(f"/entities/{name}", headers=user_headers)
        assert reply.status_code == 200, reply.text
        return reply.text.lower()

    assert "inner" in page()
    _audience(db, limited, "restricted", [READER])
    assert "inner" not in page() and OPEN.lower() in page()


def test_a_name_open_documents_use_keeps_its_spelling(db: Any) -> None:
    name, limited, other = _seed(db)
    mention(db, other, name, LIMITED, "System", f"{LIMITED} again.")
    db.commit()
    _audience(db, limited, "restricted", [READER])
    shown = db.execute("SELECT canonical_name FROM cmap.entity WHERE id = %s", (name,)).fetchone()
    assert shown[0] == LIMITED


def test_a_name_only_a_limited_page_uses_is_found_by_its_reader_only(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    from brain.api.map import _entity_search_sql
    from brain.visibility import source_visible_sql

    name, limited, other = _seed(db)
    db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (other,))
    db.commit()
    _audience(db, limited, "restricted", [READER])
    assert client.get(f"/entities/{name}", headers=user_headers).status_code == 404

    def found(employee_id: str | None) -> bool:
        sql, params = source_visible_sql("s", employee_id)
        alias_sql, alias_params = alias_visible_sql("a", employee_id)
        text = f"%{LIMITED}%"
        rows = db.execute(
            _entity_search_sql(sql, alias_sql),
            [text, text, text, *params, text, text, *alias_params],
        ).fetchall()
        return name in {str(row[0]) for row in rows}

    assert found(READER) and not found(None)


def _person_with_role(db: Any) -> tuple[str, str, str]:
    """A person whose role only one page states, and who does a step on an open one."""
    page, other = source(db, "Limited page"), source(db, "Open page")
    person, role = entity(db, "Pat Example", "Person"), entity(db, "Inner auditor", "Role")
    who = mention(db, page, person, "Pat Example", "Person", "Pat Example is Inner auditor.")
    what = mention(db, page, role, "Inner auditor", "Role", "Inner auditor")
    relation(db, who, what, "PERFORMS")
    mention(db, other, person, "Pat Example", "Person", "Pat Example orders paper.")
    db.commit()
    return person, role, page


def _lifted(db: Any, person: str) -> list[str]:
    rows = db.execute(
        "SELECT role_entity_id::text FROM cmap.person_role_map WHERE person_entity_id = %s",
        (person,),
    ).fetchall()
    return [row[0] for row in rows]


def test_a_role_only_a_limited_page_states_is_not_lifted(db: Any) -> None:
    person, role, page = _person_with_role(db)
    lift_person_roles(db)
    assert _lifted(db, person) == [role]
    _audience(db, page, "restricted", [READER])
    assert _lifted(db, person) == []
    lift_person_roles(db)
    assert _lifted(db, person) == []
    _audience(db, page, "workspace", [])
    lift_person_roles(db)
    assert _lifted(db, person) == [role]


def test_a_name_goes_by_id_only_to_who_may_read_it(db: Any) -> None:
    person, role, page = _person_with_role(db)
    staff = entity(db, "Staff list role", "Role")
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'Role', 'staff list role', 'directory')",
        (staff,),
    )
    ids = [person, role, staff, None]
    assert set(visible_names(db, ids)) == {person, role, staff}
    _audience(db, page, "restricted", [READER])
    assert set(visible_names(db, ids)) == {person, staff}
    assert set(visible_names(db, ids, READER)) == {person, role, staff}


def test_a_question_to_staff_names_nothing_from_a_limited_page(db: Any) -> None:
    _, _, page = _person_with_role(db)
    said = "I asked Pat Example, our Inner auditor."
    assert "Pat Example PERFORMS Inner auditor" in map_context(db, said)
    _audience(db, page, "restricted", [READER])
    assert map_context(db, said) == ["Pat Example (Person)"]


def test_a_flag_gives_no_name_of_a_limited_page(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    _, role, page = _person_with_role(db)

    def label() -> str:
        reply = client.post(
            "/flags", headers=user_headers, json={"item_type": "entity", "item_id": role}
        )
        assert reply.status_code == 200, reply.text
        return reply.json()["flag"]["label"]

    assert label() == "Inner auditor"
    _audience(db, page, "restricted", [READER])
    assert label() == role


def test_an_impact_answer_leaves_out_what_the_reader_may_not_read(db: Any) -> None:
    person, _, page = _person_with_role(db)
    other = source(db, "Second open page")
    step = entity(db, "Inner check", "Step")
    first = mention(db, page, step, "Inner check", "Step", "Inner check")
    second = mention(db, other, step, "Inner check", "Step", "Inner check")
    flow = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title, sources) "
        "VALUES (%s, 'Inner process', ARRAY[%s, %s]::uuid[]) RETURNING id::text",
        (entity(db, "Inner process", "Process"), page, other),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, step_entity_id, performer_entity_id, "
        "input, evidence_relation_ids) VALUES (%s, 1, %s, %s, 'inner words', %s::uuid[])",
        (flow, step, person, [first, second]),
    )
    # As right after the page is closed, before the stored process is cleaned.
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = %s::uuid[] WHERE id = %s",
        ([READER], page),
    )
    db.commit()
    assert _flow_rows(db, [person]) == []
    assert _flow_rows(db, [person], READER)[0][0:4] == (
        "Inner process", 1, "Inner check", "inner words"
    )


def test_names_and_steps_are_right_at_once_when_a_page_closes(db: Any) -> None:
    """No job in between: its spelling, a process named after it, a role it gave."""
    name, limited, other = _seed(db)
    flow = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title, sources) "
        "VALUES (%s, %s, ARRAY[%s, %s]::uuid[]) RETURNING id",
        (name, LIMITED, limited, other),
    ).fetchone()[0]
    person, role, page = _person_with_role(db)
    lift_person_roles(db)
    step = entity(db, "Order paper", "Step")
    said = mention(db, other, step, "Order paper", "Step", "Order paper")
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, step_entity_id, performer_entity_id, "
        "performer_role_entity_id, evidence_relation_ids) VALUES (%s, 1, %s, %s, %s, %s::uuid[])",
        (flow, step, person, role, [said]),
    )
    db.commit()
    for closed in (limited, page):
        _set_visibility(db, closed, "restricted", [READER], None, False)
    assert visible_names(db, [name]) == {name: OPEN}
    assert db.execute("SELECT title FROM cmap.process_flow").fetchall() == [(OPEN,)]
    assert db.execute(
        "SELECT performer_entity_id::text, performer_role_entity_id FROM cmap.flow_step"
    ).fetchall() == [(person, None)]


def test_a_name_left_by_a_deleted_document_is_not_shown(db: Any) -> None:
    name, limited, other = _seed(db)
    db.execute("DELETE FROM cmap.source WHERE id = ANY(%s::uuid[])", ([limited, other],))
    db.commit()
    assert visible_names(db, [name]) == {} and _spellings(db, name) == set()


def test_erasing_the_last_mention_does_not_publish_an_alias(db: Any) -> None:
    from brain.intake.retract import retract_or_delete_source_data

    name, limited, _ = _seed(db)
    _alias(db, name, "Independent", "admin")
    _audience(db, limited, "restricted", [READER])
    retract_or_delete_source_data(db, [limited], hard_delete=True)
    expected = {normalize_name(s, "System") for s in (OPEN, "Independent")}
    assert _spellings(db, name) == _spellings(db, name, READER) == expected


def test_graph_replaces_a_stale_name_after_cleanup(db: Any, monkeypatch: Any) -> None:
    from unittest.mock import Mock

    from brain.answer import answer as answer_mod
    from brain.config import get_settings

    name, limited, _ = _seed(db)
    _audience(db, limited, "restricted", [READER])
    graph = Mock()
    graph.query.return_value.result_set = []
    monkeypatch.setattr(answer_mod, "connect_graph", lambda settings: graph)
    stale = {"id": name, "type": "System", "name": LIMITED, "description": ""}
    nodes, _ = answer_mod._graph_context([stale], get_settings(), [0.0] * 1024)
    assert [node["name"] for node in nodes] == [OPEN]


def test_process_title_uses_the_remaining_documents_spelling(db: Any) -> None:
    flow = make_flow(db, LIMITED, [])
    other = source(db, "Other page")
    for page, spelling in ((flow["source"], LIMITED), (other, OPEN)):
        mention(db, page, flow["process"], spelling, "Process", spelling)
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_type, normalized_name, entity_id, source) "
            "VALUES ('Process', %s, %s, 'resolve') ON CONFLICT DO NOTHING",
            (normalize_name(spelling, "Process"), flow["process"]),
        )
    db.execute(
        "UPDATE cmap.process_flow SET sources = sources || %s::uuid WHERE id = %s",
        (other, flow["id"]),
    )
    db.commit()
    _set_visibility(db, flow["source"], "restricted", [READER], None, False)
    assert db.execute(
        "SELECT title FROM cmap.process_flow WHERE id = %s", (flow["id"],)
    ).fetchone() == (OPEN,)


def test_closing_a_role_source_clears_copies_on_other_steps(db: Any) -> None:
    _, role, page = _person_with_role(db)
    flow = make_flow(
        db,
        "Ordering",
        [
            {"name": "Order paper", "performer": "Pat Example", "performer_type": "Person"},
            {"name": "Check paper", "performer": "Inner auditor"},
        ],
    )
    lift_person_roles(db)

    def roles() -> list[str | None]:
        rows = db.execute(
            "SELECT performer_role_entity_id::text FROM cmap.flow_step "
            "WHERE flow_id = %s ORDER BY ordinal",
            (flow["id"],),
        ).fetchall()
        return [row[0] for row in rows]

    assert roles() == [role, role]
    _set_visibility(db, page, "restricted", [READER], None, False)
    assert roles() == [None, role]
    assert db.execute(
        "SELECT main_steps FROM cmap.process_flow WHERE id = %s", (flow["id"],)
    ).fetchone() == (None,)


def test_a_closing_out_of_time_still_closes_and_the_job_corrects(
    db: Any, monkeypatch: Any
) -> None:
    from brain.intake import retract

    name, limited, _ = _seed(db)
    real = retract._name_as_open_documents_do

    def slow(conn: Any, ids: list[str]) -> None:
        if ids:
            conn.execute("SELECT pg_sleep(5)")
        real(conn, ids)

    monkeypatch.setattr(retract, "AT_ONCE_MS", 300)
    monkeypatch.setattr(retract, "_name_as_open_documents_do", slow)
    before = db.execute("SHOW statement_timeout").fetchone()
    _set_visibility(db, limited, "restricted", [READER], None, False)
    assert db.execute("SHOW statement_timeout").fetchone() == before
    db.commit()
    assert db.execute(
        "SELECT visibility_scope FROM cmap.source WHERE id = %s", (limited,)
    ).fetchone() == ("restricted",)
    monkeypatch.setattr(retract, "_name_as_open_documents_do", real)
    # When its description came from elsewhere, only the closing itself asks for it.
    db.execute("DELETE FROM cmap.job WHERE kind = 'entity_orphans' AND payload ? 'entity_ids'")
    _run_jobs(db)
    assert _stored(db, name) == OPEN


def _stored(db: Any, name: str) -> str:
    return db.execute(
        "SELECT canonical_name FROM cmap.entity WHERE id = %s", (name,)
    ).fetchone()[0]


def test_roles_out_of_time_are_taken_by_the_job(db: Any, monkeypatch: Any) -> None:
    from brain import visibility

    _, role, page = _person_with_role(db)
    step = {"name": "Order", "performer": "Pat Example", "performer_type": "Person"}
    flow = make_flow(db, "Ordering", [step])
    lift_person_roles(db)
    db.execute(
        "UPDATE cmap.process_flow SET main_trigger = 'inner words' WHERE id = %s", (flow["id"],)
    )
    db.commit()

    def state() -> tuple[Any, ...]:
        return db.execute(
            "SELECT s.performer_role_entity_id::text, f.main_trigger FROM cmap.flow_step s "
            "JOIN cmap.process_flow f ON f.id = s.flow_id WHERE f.id = %s",
            (flow["id"],),
        ).fetchone()

    real = visibility.forget_read_roles
    monkeypatch.setattr(visibility, "AT_ONCE_MS", 200)
    monkeypatch.setattr(
        visibility, "forget_read_roles", lambda conn, _: conn.execute("SELECT pg_sleep(5)")
    )
    _set_visibility(db, page, "restricted", [READER], None, False)
    assert state() == (role, "inner words")
    # The names were done in time, so only the roles are left.
    assert db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'entity_orphans' AND NOT payload ? 'entity_ids'"
    ).fetchall() == [({"roles_of_source": page},)]
    monkeypatch.setattr(visibility, "forget_read_roles", real)
    _run_jobs(db)
    assert state() == (None, None)


@pytest.mark.parametrize("staff_name", [False, True])
@pytest.mark.parametrize("erase", [False, True])
def test_a_name_past_the_first_passages_is_corrected_by_the_job(
    db: Any, monkeypatch: Any, erase: bool, staff_name: bool
) -> None:
    from brain.intake import retract

    name, limited, _ = _seed(db)
    if staff_name:
        db.execute(
            "UPDATE cmap.entity_alias SET source = 'directory' WHERE normalized_name = %s",
            (normalize_name(LIMITED, "System"),),
        )
        db.commit()
    monkeypatch.setattr(retract, "RESPELL_PASSAGES", 0)
    if erase:
        retract.retract_or_delete_source_data(db, [limited], hard_delete=True)
    else:
        _set_visibility(db, limited, "restricted", [READER], None, False)
    assert _stored(db, name) == LIMITED
    _run_jobs(db)
    assert _stored(db, name) == (LIMITED if staff_name else OPEN)


def test_the_job_leaves_a_page_that_is_open_again(db: Any, monkeypatch: Any) -> None:
    from brain.intake import retract

    name, limited, _ = _seed(db)
    monkeypatch.setattr(retract, "RESPELL_PASSAGES", 0)
    _set_visibility(db, limited, "restricted", [READER], None, False)
    _set_visibility(db, limited, "workspace", [], None, True)
    _run_jobs(db)
    assert _stored(db, name) == LIMITED


def test_deleting_the_page_that_gave_the_name_takes_its_spelling(db: Any) -> None:
    from brain.intake.retract import retract_or_delete_source_data

    name, limited, _ = _seed(db)
    retract_or_delete_source_data(db, [limited], hard_delete=True)
    assert visible_names(db, [name]) == {name: OPEN}
