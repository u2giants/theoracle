"""#768 Step 3.1 gate: automatic Person-to-Role lifting (zero LLM).

Synthetic people only (``@test.invalid``); no real staff names.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from test_flows import _grounded_step, _pick, _seed_flow_source, fake_process_pass

from brain import contradictions as cx
from brain.config import get_settings
from brain.extract.normalize import normalize_name
from brain.migrate import build_concurrent_indexes
from brain.process_pass import handle_process_pass
from brain.resolve import roles
from brain.resolve.roles import lift_done, lift_due, lift_person_roles

PROCESS = "Artwork submission"
STEP = "Send artwork to licensor"


# ---------------------------------------------------------------- helpers


def _employee(db: Any, name: str, role: str, department: str | None = None) -> str:
    emp_id = str(uuid4())
    db.execute(
        "INSERT INTO public.employees (id, email, name, role) VALUES (%s, %s, %s, %s)",
        (emp_id, f"{uuid4().hex[:10]}@test.invalid", name, role),
    )
    if department is not None:
        db.execute(
            "INSERT INTO cmap.employee_flags (employee_id, department, job_title, interviews_paused) "
            "VALUES (%s, %s, %s, false)",
            (emp_id, department, role),
        )
    return emp_id


def _person(db: Any, name: str, *aliases: str) -> str:
    entity_id = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Person', %s) RETURNING id::text",
            (name,),
        ).fetchone()[0]
    )
    for alias in (name, *aliases):
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang) "
            "VALUES (%s, 'Person', %s, 'en') ON CONFLICT DO NOTHING",
            (entity_id, normalize_name(alias, "Person")),
        )
    return entity_id


def _cleanup(db: Any, emp_ids: list[str]) -> None:
    db.rollback()
    db.execute("DELETE FROM public.employees WHERE id = ANY(%s::uuid[])", (emp_ids,))
    db.commit()


def _add_person_mention(db: Any, source_id: str, person_id: str, surface: str) -> None:
    chunk_id = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal LIMIT 1",
        (source_id,),
    ).fetchone()[0]
    text = db.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s", (chunk_id,)
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention "
        "(chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
        "VALUES (%s, 'Person', %s, %s, %s, %s)",
        (chunk_id, surface, normalize_name(surface, "Person"), text, person_id),
    )
    db.commit()


def _flow_builder(person_surface: str):  # type: ignore[no-untyped-def]
    def builder(
        entities: list[dict], evidence: list[dict], prompt: str
    ) -> dict[str, Any]:
        del prompt
        return {
            "title": PROCESS,
            "process_key": _pick(entities, PROCESS)["key"],
            "trigger": "artwork is final",
            "outcome": "licensor has the artwork",
            "steps": [
                _grounded_step(
                    _pick(entities, STEP),
                    evidence,
                    1,
                    performer_key=_pick(entities, person_surface)["key"],
                )
            ],
        }

    return builder


def _role_id(db: Any, role: str) -> str:
    return str(
        db.execute(
            "SELECT entity_id::text FROM cmap.entity_alias "
            "WHERE entity_type = 'Role' AND normalized_name = %s",
            (normalize_name(role, "Role"),),
        ).fetchone()[0]
    )


# ------------------------------------------------------------------ tests


def test_person_lifted_to_directory_role_in_flow_step(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A messy thread's first name lands on the directory Role in the flow step."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    emp = _employee(db, "Quinn Sample", "Project Manager")
    try:
        person = _person(db, "Quinn Sample", "Quinn")
        db.commit()
        stats = lift_person_roles(db)
        db.commit()
        assert stats["directory"] == 1 and stats["inserted"] == 1
        role = _role_id(db, "Project Manager")
        row = db.execute(
            "SELECT role_entity_id::text, origin FROM cmap.person_role_map "
            "WHERE person_entity_id = %s",
            (person,),
        ).fetchone()
        assert row == (role, "directory")

        seeded = _seed_flow_source(db, "lift", PROCESS, [STEP])
        _add_person_mention(db, seeded["source_id"], person, "Quinn")
        fake_process_pass(monkeypatch, _flow_builder("Quinn"))
        handle_process_pass({"payload": {"source_id": seeded["source_id"]}})

        step = db.execute(
            "SELECT performer_entity_id::text, performer_role_entity_id::text, "
            "observed_person_entity_ids::text[] FROM cmap.flow_step"
        ).fetchone()
        assert step[0] == person, "performer_entity_id kept for compatibility"
        assert step[1] == role
        assert step[2] == [person]
    finally:
        _cleanup(db, [emp])


def test_two_people_same_role_merge_onto_one_role_step(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Two people in one Role doing one step agree: one step, both observed, no conflict."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    emps = [
        _employee(db, "Quinn Sample", "Project Manager"),
        _employee(db, "Rowan Example", "Project Manager"),
    ]
    try:
        quinn = _person(db, "Quinn Sample")
        rowan = _person(db, "Rowan Example")
        db.commit()
        lift_person_roles(db)
        db.commit()
        first = _seed_flow_source(db, "pm-a", PROCESS, [STEP])
        second = _seed_flow_source(
            db, "pm-b", PROCESS, [STEP], entity_ids=first["entity_ids"]
        )
        _add_person_mention(db, first["source_id"], quinn, "Quinn Sample")
        _add_person_mention(db, second["source_id"], rowan, "Rowan Example")
        fake_process_pass(monkeypatch, _flow_builder("Quinn Sample"))
        handle_process_pass({"payload": {"source_id": first["source_id"]}})
        fake_process_pass(monkeypatch, _flow_builder("Rowan Example"))
        handle_process_pass({"payload": {"source_id": second["source_id"]}})

        rows = db.execute(
            "SELECT performer_role_entity_id::text, observed_person_entity_ids::text[] "
            "FROM cmap.flow_step"
        ).fetchall()
        assert len(rows) == 1, "one role-level step, not one per person"
        assert rows[0][0] == _role_id(db, "Project Manager")
        assert sorted(rows[0][1]) == sorted([quinn, rowan])
        conflicts = db.execute("SELECT count(*) FROM cmap.contradiction").fetchone()[0]
        assert conflicts == 0, "same role is agreement, not a performer conflict"
    finally:
        _cleanup(db, emps)


def test_ambiguous_first_name_not_misassigned(db: Any) -> None:
    """A bare first name shared by two directory people is never auto-assigned."""
    emps = [
        _employee(db, "Jordan Alpha", "Designer"),
        _employee(db, "Jordan Beta", "Sales Manager"),
    ]
    try:
        bare = _person(db, "Jordan")
        full = _person(db, "Jordan Alpha")
        db.commit()
        lift_person_roles(db)
        db.commit()
        mapped = dict(
            db.execute(
                "SELECT person_entity_id::text, role_entity_id::text FROM cmap.person_role_map"
            ).fetchall()
        )
        assert bare not in mapped
        assert mapped.get(full) == _role_id(db, "Designer")
    finally:
        _cleanup(db, emps)


def test_exact_staff_identity_lifts_role_despite_duplicate_names(db: Any) -> None:
    """A Person tied to one staff record by identity alias gets that role,
    even when another Person shares the name and the record is disabled."""
    from brain.intake.clickup_projection import EMPLOYEE_ALIAS_SOURCE, _employee_alias

    emp = _employee(db, "Riley Former", "Audit Reviewer")
    try:
        db.execute(
            "UPDATE public.employees SET disabled_at = now() WHERE id = %s", (emp,)
        )
        tied = _person(db, "Riley Former")
        _person(db, "Riley Former")
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
            "VALUES (%s, 'Person', %s, %s)",
            (tied, _employee_alias(emp), EMPLOYEE_ALIAS_SOURCE),
        )
        db.commit()
        lift_person_roles(db)
        db.commit()
        mapped = dict(
            db.execute(
                "SELECT person_entity_id::text, role_entity_id::text FROM cmap.person_role_map"
            ).fetchall()
        )
        assert mapped.get(tied) == _role_id(db, "Audit Reviewer")
    finally:
        _cleanup(db, [emp])


def test_role_change_records_previous_role(db: Any) -> None:
    """A re-lift that changes the role keeps the old one; admin rows are never overwritten."""
    emp = _employee(db, "Quinn Sample", "Coordinator")
    try:
        person = _person(db, "Quinn Sample")
        db.commit()
        lift_person_roles(db)
        db.commit()
        old_role = _role_id(db, "Coordinator")
        db.execute("UPDATE public.employees SET role = 'Manager' WHERE id = %s", (emp,))
        stats = lift_person_roles(db)
        db.commit()
        assert stats["changed"] == 1
        row = db.execute(
            "SELECT role_entity_id::text, previous_role_entity_id::text, role_changed_at "
            "FROM cmap.person_role_map WHERE person_entity_id = %s",
            (person,),
        ).fetchone()
        assert row[0] == _role_id(db, "Manager")
        assert row[1] == old_role
        assert row[2] is not None
        # Idempotent: a second re-lift changes nothing.
        assert lift_person_roles(db)["changed"] == 0
        db.execute(
            "UPDATE cmap.person_role_map SET origin = 'admin', role_entity_id = %s "
            "WHERE person_entity_id = %s",
            (old_role, person),
        )
        assert lift_person_roles(db)["admin_kept"] == 1
        assert (
            db.execute(
                "SELECT role_entity_id::text FROM cmap.person_role_map "
                "WHERE person_entity_id = %s",
                (person,),
            ).fetchone()[0]
            == old_role
        )
        db.commit()
    finally:
        _cleanup(db, [emp])


def test_extracted_role_only_when_consistent(db: Any) -> None:
    """Without a directory match, consistent PERFORMS/OWNS edges to one Role lift."""
    seeded = _seed_flow_source(db, "ext", PROCESS, [STEP])
    chunk_id = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s", (seeded["source_id"],)
    ).fetchone()[0]
    person = _person(db, "Outside Contact")
    roles = [
        str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES ('Role', %s) RETURNING id::text",
                (name,),
            ).fetchone()[0]
        )
        for name in ("Agent", "Buyer")
    ]

    def mention(entity_id: str, entity_type: str) -> str:
        return str(
            db.execute(
                "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
                "normalized_name, quote, entity_id) VALUES (%s, %s, 'x', 'x', 'x', %s) "
                "RETURNING id",
                (chunk_id, entity_type, entity_id),
            ).fetchone()[0]
        )

    def edge(role: str) -> None:
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
            "rel_type, description, stance, confidence, quote) "
            "VALUES (%s, %s, %s, 'PERFORMS', '', 'report', 0.9, 'x')",
            (chunk_id, mention(person, "Person"), mention(role, "Role")),
        )

    edge(roles[0])
    edge(roles[0])
    db.commit()
    lift_person_roles(db)
    row = db.execute(
        "SELECT role_entity_id::text, origin FROM cmap.person_role_map "
        "WHERE person_entity_id = %s",
        (person,),
    ).fetchone()
    assert row == (roles[0], "extracted")
    edge(roles[1])  # now inconsistent
    lift_person_roles(db)
    assert (
        db.execute(
            "SELECT 1 FROM cmap.person_role_map WHERE person_entity_id = %s", (person,)
        ).fetchone()
        is None
    )
    db.commit()


def test_role_edges_read_by_their_index_give_the_same_lift(db: Any) -> None:
    """#1920 (sql/176): the edge types are written into the query; nothing else changes."""
    seeded = _seed_flow_source(db, "edge-index", PROCESS, [STEP])
    chunk_id = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s", (seeded["source_id"],)
    ).fetchone()[0]

    def entity(entity_type: str) -> str:
        return str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES (%s, %s) RETURNING id::text",
                (entity_type, uuid4().hex),
            ).fetchone()[0]
        )

    def mention(entity_id: str, entity_type: str) -> str:
        return str(
            db.execute(
                "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
                "normalized_name, quote, entity_id) VALUES (%s, %s, 'x', 'x', 'x', %s) "
                "RETURNING id",
                (chunk_id, entity_type, entity_id),
            ).fetchone()[0]
        )

    person, wanted, other = entity("Person"), entity("Role"), entity("Role")

    def edge(role: str, rel_type: str, status: str = "current", gone: bool = False) -> None:
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
            "rel_type, description, stance, confidence, quote, status, retracted_at) "
            "VALUES (%s, %s, %s, %s, '', 'report', 0.9, 'x', %s, "
            "CASE WHEN %s THEN now() END)",
            (chunk_id, mention(person, "Person"), mention(role, "Role"), rel_type, status, gone),
        )

    edge(wanted, "PERFORMS")
    edge(wanted, "OWNS")
    edge(wanted, "PERFORMS", gone=True)  # still 'current': counted, as before
    edge(other, "DEPENDS_ON")
    edge(other, "PERFORMS", status="superseded")
    before = db.execute(
        "SELECT fm.entity_id::text, array_agg(DISTINCT tm.entity_id::text) "
        "FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "WHERE r.rel_type = ANY(%s) AND r.status = 'current' AND fm.entity_id = %s "
        "GROUP BY fm.entity_id",
        (list(roles.ROLE_EDGE_TYPES), person),
    ).fetchall()
    assert before == [(person, [wanted])]
    assert roles._extracted_candidates(db)[person] == wanted

    db.rollback()
    build_concurrent_indexes()  # tests apply the schema without them
    db.execute("SET LOCAL enable_seqscan = off")
    plan = db.execute(
        "EXPLAIN SELECT r.to_mention_id, r.from_mention_id FROM cmap.relation r "
        f"WHERE {roles._ROLE_EDGES}"
    ).fetchall()
    assert any("relation_role_edge_idx" in line for (line,) in plan), plan
    db.rollback()


def test_gap_target_uses_evidence_contributor_not_mention_count(db: Any) -> None:
    """#474: the evidence contributor is suggested by name, not the most-mentioned person."""
    topic = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Process', 'Sample approval') RETURNING id::text"
        ).fetchone()[0]
    )
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description, aliases, sort) "
            "VALUES ('licensing', 'Licensing', 'Approvals', ARRAY['Licensing']::text[], 10) "
            "RETURNING id::text"
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s, %s, 1.0, 'auto')",
        (topic, function_id),
    )
    emps = [
        _employee(db, "Mentioned Often", "Licensing Lead", "Licensing"),
        _employee(db, "Quiet Contributor", "Licensing Coordinator", "Licensing"),
    ]
    try:

        def source_with_mentions(
            title: str, surfaces: list[tuple[str, str | None]]
        ) -> str:
            source_id = str(
                db.execute(
                    "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
                    "VALUES ('text', %s, %s, %s, 10) RETURNING id::text",
                    (title, f"cmap/test/{title}", f"sha-{title}"),
                ).fetchone()[0]
            )
            chunk_id = db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, 0, '{}'::jsonb, 'synthetic', 1) RETURNING id",
                (source_id,),
            ).fetchone()[0]
            for surface, entity_id in surfaces:
                db.execute(
                    "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
                    "normalized_name, quote, entity_id) VALUES (%s, 'Person', %s, %s, %s, %s)",
                    (chunk_id, surface, surface.lower(), surface, entity_id),
                )
            return source_id

        disputed = source_with_mentions(
            "disputed", [("Mentioned Often", None)] * 5 + [("Sample approval", topic)]
        )
        own = source_with_mentions("own-notes", [("Sample approval", topic)])
        db.execute(
            "INSERT INTO cmap.teams_intake (employee_id, source_id, state) "
            "VALUES (%s, %s, 'closed')",
            (emps[1], own),
        )
        db.commit()
        dept, person, target = cx.gap_target(db, [topic], [disputed])
        assert dept == "Licensing"
        assert person == "Quiet Contributor", "a name, never a job title"
        assert target == emps[1]

        db.execute("DELETE FROM cmap.teams_intake")
        db.commit()
        dept2, person2, target2 = cx.gap_target(db, [topic], [disputed])
        assert (dept2, person2, target2) == ("Licensing", None, None)
    finally:
        _cleanup(db, emps)


def test_accountable_role_view_is_deterministic(db: Any) -> None:
    """Most frequent performing role per function; ties break by role name."""
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description, aliases, sort) "
            "VALUES ('design', 'Design', 'Art', ARRAY['Design']::text[], 10) RETURNING id::text"
        ).fetchone()[0]
    )
    process = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Process', 'Make art') RETURNING id::text"
        ).fetchone()[0]
    )
    roles = {
        name: str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES ('Role', %s) RETURNING id::text",
                (name,),
            ).fetchone()[0]
        )
        for name in ("Zeta Artist", "Alpha Artist")
    }
    person = _person(db, "Synthetic Person")
    db.execute(
        "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
        "VALUES (%s, %s, 'admin')",
        (person, roles["Alpha Artist"]),
    )
    flow = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, function_id, title, sources) "
        "VALUES (%s, %s, 'Make art', '{}') RETURNING id",
        (process, function_id),
    ).fetchone()[0]
    # Zeta: 1 direct step; Alpha: 1 step via a Person performer -> tie -> Alpha.
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, performer_role_entity_id) "
        "VALUES (%s, 1, %s)",
        (flow, roles["Zeta Artist"]),
    )
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, performer_entity_id) VALUES (%s, 2, %s)",
        (flow, person),
    )
    db.commit()
    query = (
        "SELECT role_entity_id::text, role_name, step_count FROM cmap.accountable_role_v "
        "WHERE function_id = %s"
    )
    first = db.execute(query, (function_id,)).fetchall()
    assert first == [(roles["Alpha Artist"], "Alpha Artist", 1)]
    assert db.execute(query, (function_id,)).fetchall() == first
    db.execute(
        "INSERT INTO cmap.flow_step (flow_id, ordinal, performer_role_entity_id) "
        "VALUES (%s, 3, %s)",
        (flow, roles["Zeta Artist"]),
    )
    db.commit()
    assert db.execute(query, (function_id,)).fetchall() == [
        (roles["Zeta Artist"], "Zeta Artist", 2)
    ]


def test_directory_sync_lifts_roles(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The 15-minute directory sync re-lifts roles even when resolve cannot run."""
    import contextlib

    from brain import directory_sync as ds
    from brain.config import Settings

    rows = [
        {
            "email": f"{uuid4().hex[:10]}@test.invalid",
            "name": "Sky",
            "lastname": "Synthetic",
            "status": "active",
            "roles": [],
            "title": "Art Director",
            "department": "Design",
        }
    ]
    monkeypatch.setattr(ds, "fetch_directory_rows", lambda conn: rows)
    monkeypatch.setattr(
        ds.psycopg, "connect", lambda *a, **k: contextlib.nullcontext(None)
    )
    cfg = Settings(
        dflow_directory_sync_enabled=True,
        dflow_directory_database_url="postgresql://unused.invalid/db",
        database_url=get_settings().database_url,
    )
    try:
        result = ds.run_directory_sync(cfg)
        assert result["roles_lifted"] == 1
        person = db.execute(
            "SELECT entity_id::text FROM cmap.entity_alias "
            "WHERE entity_type = 'Person' AND normalized_name = %s",
            (normalize_name("Sky Synthetic", "Person"),),
        ).fetchone()[0]
        assert db.execute(
            "SELECT role_entity_id::text, origin FROM cmap.person_role_map "
            "WHERE person_entity_id = %s",
            (person,),
        ).fetchone() == (_role_id(db, "Art Director"), "directory")
    finally:
        db.execute("DELETE FROM public.employees WHERE email = %s", (rows[0]["email"],))
        db.commit()


def _commit(db: Any) -> None:
    """Commit and publish this session's write counters at once."""
    db.execute("SELECT pg_stat_force_next_flush()")
    db.commit()


def _settle(db: Any) -> None:
    """Lift until nothing is due: the lift's own writes count as one more change."""
    for _ in range(3):
        stamp = lift_due(db)
        if stamp is None:
            db.commit()
            return
        lift_person_roles(db)
        _commit(db)
        lift_done(stamp)
    raise AssertionError("an unchanged database keeps asking for a lift")


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE public.employees SET role = 'Buyer' WHERE id = %(employee)s",
        "UPDATE public.employees SET disabled_at = now() WHERE id = %(employee)s",
        "INSERT INTO cmap.employee_flags (employee_id, job_title) VALUES (%(employee)s, 'Buyer')",
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang) "
        "VALUES (%(person)s, 'Person', 'synthetic nickname', 'en')",
        "DELETE FROM cmap.entity_alias WHERE entity_id = %(person)s",
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES ('Person', 'Synthetic Other')",
        "UPDATE cmap.mention SET entity_id = NULL WHERE entity_id = %(person)s",
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, description, stance, confidence, quote) "
        "SELECT chunk_id, id, id, 'OWNS', '', 'policy', 0.9, '' FROM cmap.mention WHERE entity_id = %(person)s",
        "UPDATE cmap.relation SET valid_to = now()",
        "DELETE FROM cmap.relation",
        "DELETE FROM cmap.person_role_map WHERE person_entity_id = %(person)s",
    ],
)
def test_lift_is_due_only_after_an_input_changes(db: Any, change: str) -> None:
    emp = _employee(db, "Robin Synthetic", "Designer")
    try:
        person = _person(db, "Robin Synthetic")
        source_id = _seed_flow_source(db, "due", PROCESS, [STEP])["source_id"]
        _add_person_mention(db, source_id, person, "Robin Synthetic")
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, description, stance, confidence, quote) "
            "SELECT chunk_id, id, id, 'PERFORMS', '', 'policy', 0.9, '' FROM cmap.mention WHERE entity_id = %s",
            (person,),
        )
        _commit(db)
        _settle(db)
        assert lift_due(db) is None
        db.commit()

        db.execute(change, {"employee": emp, "person": person})
        _commit(db)
        assert lift_due(db) is not None
        db.commit()
    finally:
        _cleanup(db, [emp])


def test_lift_is_due_again_after_the_safety_time(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settle(db)
    assert lift_due(db) is None
    monkeypatch.setattr(roles, "SAFETY_LIFT_SECONDS", 0)
    assert lift_due(db) is not None
    db.commit()


def test_unchanged_directory_sync_reads_no_relations(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    from brain import directory_sync as ds
    from brain.config import Settings

    monkeypatch.setattr(ds, "fetch_directory_rows", lambda conn: [])
    monkeypatch.setattr(ds.psycopg, "connect", lambda *a, **k: contextlib.nullcontext(None))
    lifts: list[int] = []
    real = lift_person_roles
    monkeypatch.setattr(roles, "lift_person_roles", lambda conn: lifts.append(1) or real(conn))
    cfg = Settings(
        dflow_directory_sync_enabled=True,
        dflow_directory_database_url="postgresql://unused.invalid/db",
        database_url=get_settings().database_url,
    )
    monkeypatch.setattr(roles, "_lifted", None)
    for _ in range(4):
        ds.run_directory_sync(cfg)
    assert 1 <= len(lifts) <= 2
