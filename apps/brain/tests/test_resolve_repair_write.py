"""Joining double names and moving first names, and putting both back (#520 G3)."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Json

from brain import worker
from brain.resolve import repair, repair_write
from brain.resolve.resolve import handle_resolve
from brain.visibility import _set_visibility
from tests.test_resolve import _admin_entity, _seed_text, _unit
from tests.test_resolve_repair import _alias, _named, _person

ADMIN_ID = "00000000-0000-4000-8000-0000000000a1"


def _job(db: Any, **payload: Any) -> str:
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES ('resolve', %s, 'running') "
        "RETURNING id::text",
        (Json({"mode": "count_repairs", **payload}),),
    ).fetchone()[0]
    db.commit()
    return job_id


def _run(db: Any, job_id: str) -> dict[str, Any]:
    payload = db.execute("SELECT payload FROM cmap.job WHERE id = %s", (job_id,)).fetchone()[0]
    db.commit()
    handle_resolve({"id": job_id, "payload": payload})
    done = db.execute("SELECT payload FROM cmap.job WHERE id = %s", (job_id,)).fetchone()[0]
    db.commit()
    return done.get("result") or done["report"]


# Everything a repair may change, except derived counts and descriptions.
STATE = {
    "entity": "id, entity_type, canonical_name",
    "mention": "id, entity_id",
    "entity_alias": "entity_id, entity_type, normalized_name, source",
    "entity_function": "entity_id, function_id, weight, origin",
    "person_role_map": "person_entity_id, role_entity_id, origin",
    "decision_record": "id, decider_person_entity_id",
    "open_question": "id, entity_ids",
    "party": "identity_key, person_entity_id",
}


def _state(db: Any) -> dict[str, list[Any]]:
    state = {
        table: sorted(map(repr, db.execute(f"SELECT {cols} FROM cmap.{table}").fetchall()))
        for table, cols in STATE.items()
    }
    db.commit()
    return state


def _describe(db: Any, *entity_ids: str) -> None:
    for entity_id in entity_ids:
        db.execute(
            "UPDATE cmap.entity SET description = 'Buys frames.', described_at_count = 3 "
            "WHERE id = %s",
            (entity_id,),
        )
        db.execute(
            "INSERT INTO cmap.translation (kind, ref_id, field, lang, text) "
            "VALUES ('entity', %s, 'description', 'en', 'Buys frames.')",
            (entity_id,),
        )
    db.commit()


def _described(db: Any, entity_id: str) -> tuple[Any, ...]:
    row = db.execute(
        "SELECT description, described_at_count, (SELECT count(*) FROM cmap.translation "
        "WHERE ref_id = e.id) FROM cmap.entity e WHERE id = %s",
        (entity_id,),
    ).fetchone()
    db.commit()
    return row


def _twins(db: Any) -> tuple[str, str]:
    """Two entries of one person; the second has every kind of row that names it."""
    keep, twin = _person(db, "Nora Stone"), _person(db, "Nora Stone (Buyer)")
    for entity_id, names in ((keep, ("nora stone",)), (twin, ("nora", "nstone"))):
        for name in names:
            _alias(db, entity_id, name)
    source = _seed_text(db, "Nora Stone wrote.", "twins")
    for _ in range(3):
        _named(db, source, "Nora Stone", keep)
    for name in ("Nora", "Nstone"):
        _named(db, source, name, twin)
    role = _admin_entity(db, "Role", "Buyer", _unit("Buyer"))
    function = db.execute("INSERT INTO cmap.function (key, name) VALUES ('buying', 'Buying') RETURNING id").fetchone()[0]
    db.execute("UPDATE cmap.entity SET mention_count = 3 WHERE id = %s", (keep,))
    db.execute("UPDATE cmap.entity SET mention_count = 2 WHERE id = %s", (twin,))
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.5, 'admin'), (%s, %s, 0.2, 'auto')",
        (twin, function, keep, function),
    )
    db.execute(
        "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
        "VALUES (%s, %s, 'directory')",
        (twin, role),
    )
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids) "
        "VALUES ('q', 'w', ARRAY[%s, %s]::uuid[])",
        (keep, twin),
    )
    db.execute(
        "INSERT INTO cmap.party (identity_key, display_name, side, person_entity_id) "
        "VALUES ('nora@example.com', 'Nora', 'internal', %s)",
        (twin,),
    )
    db.commit()
    return keep, twin


def test_a_join_moves_everything_and_can_be_put_back(db: Any) -> None:
    keep, twin = _twins(db)
    _describe(db, keep, twin)
    before = _state(db)
    count = _job(db)
    assert _run(db, count)["same_name"]["entries_to_fold_in"] == 1

    joined = _job(db, step="join", report=count)
    assert _run(db, joined) == {"joined": 1, "refused": {}, "left": 0}
    after = _state(db)
    assert twin not in repr(after)
    assert {len(after[t]) for t in ("mention", "entity_alias")} == {5, 3}
    assert "admin" in after["entity_function"][0] and keep in after["person_role_map"][0]
    assert _described(db, keep) == ("Buys frames.", 3, 1)
    # The words written about the joined entry are not kept anywhere.
    log = db.execute("SELECT string_agg(old_row::text, '') FROM cmap.entity_repair").fetchone()[0]
    assert "frames" not in log

    undone = _job(db, step="undo", of=joined)
    assert _run(db, undone) == {"put_back": 2}
    assert _state(db) == before
    # The kept entry may have been described from the other's mentions since.
    assert _described(db, keep) == (None, 0, 0) == _described(db, twin)
    assert db.execute("SELECT count(*) FROM cmap.entity_repair").fetchone()[0] == 0


def test_a_first_name_moves_and_can_be_put_back(db: Any) -> None:
    holder, chen = _person(db, "Amy Frank"), _person(db, "Amy Chen")
    for entity_id, name in ((holder, "amy"), (holder, "amy frank"), (chen, "amy chen")):
        _alias(db, entity_id, name)
    source = _seed_text(db, "Amy wrote. Amy Chen", "one")
    _named(db, source, "Amy Chen", chen)
    moved = _named(db, source, "Amy", holder)
    other = _seed_text(db, "Amy called.", "two")
    stays = _named(db, other, "Amy", holder)
    for doc in (source, other):
        db.execute(
            "INSERT INTO cmap.decision_record (kind, title, summary, source_id, chunk_id, "
            "quote, confidence, decider_person_entity_id) "
            "SELECT 'exception', 't', 's', source_id, id, 'q', 0.9, %s FROM cmap.chunk WHERE source_id = %s",
            (holder, doc),
        )
    _describe(db, holder, chen)
    before = _state(db)
    count = _job(db)
    _run(db, count)

    skipped = _job(db, step="move", report=count, leave_out=[chen])
    assert _run(db, skipped)["moved"] == {}
    assert _state(db) == before

    done = _job(db, step="move", report=count)
    assert _run(db, done) == {"moved": {chen: 1}, "last_name": "amy", "left": 0}
    owners = dict(db.execute("SELECT id::text, entity_id::text FROM cmap.mention").fetchall())
    deciders = db.execute(
        "SELECT decider_person_entity_id::text FROM cmap.decision_record"
    ).fetchall()
    assert owners[moved] == chen and owners[stays] == holder
    assert sorted(deciders) == sorted([(chen,), (holder,)])
    # What was written about the holder may rest on the mention that left.
    assert _described(db, holder) == (None, 0, 0)
    assert _described(db, chen) == ("Buys frames.", 3, 1)

    assert _run(db, _job(db, step="undo", of=done)) == {"put_back": 1}
    assert _state(db) == before
    assert _described(db, chen) == (None, 0, 0)


@pytest.mark.parametrize("scope", ["restricted", "quarantined"])
def test_a_repair_shows_nobody_a_person_they_could_not_see(
    db: Any, client: Any, user_headers: dict[str, str], admin_headers: dict[str, str], scope: str
) -> None:
    holder, chen = _person(db, "Amy Frank"), _person(db, "Amy Chen")
    for entity_id, name in ((holder, "amy"), (chen, "amy chen")):
        _alias(db, entity_id, name)
    closed = _seed_text(db, "Amy wrote. Amy Chen", "Closed note")
    _named(db, closed, "Amy Chen", chen)
    _named(db, closed, "Amy", holder)
    _named(db, _seed_text(db, "Amy called.", "Open note"), "Amy", holder)
    _set_visibility(db, closed, scope, [ADMIN_ID] if scope == "restricted" else [], "test", False)
    db.commit()

    def seen(headers: dict[str, str]) -> tuple[int, int]:
        return tuple(
            client.get(f"/entities/{who}", headers=headers).status_code for who in (holder, chen)
        )

    before = seen(user_headers), seen(admin_headers)
    assert before[0] == (200, 404)
    count = _job(db)
    _run(db, count)
    assert _run(db, _job(db, step="move", report=count))["moved"] == {chen: 1}
    assert (seen(user_headers), seen(admin_headers)) == before
    page = client.get(f"/entities/{holder}", headers=user_headers).text
    assert "Closed note" not in page and "Chen" not in page


def test_a_stopped_join_goes_on_and_keeps_to_its_limit(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _seed_text(db, "Names.", "names")
    for name in ("Ann Stone", "Bea Stone"):
        for written in (name.lower(), name.split()[0].lower()):
            entity_id = _person(db, name)
            _alias(db, entity_id, written)
            _named(db, source, written, entity_id)
    before = _state(db)
    count = _job(db)
    _run(db, count)
    monkeypatch.setattr(repair_write, "BATCH", 1)
    job_id = _job(db, step="join", report=count, limit=1)
    with monkeypatch.context() as broken:
        broken.setattr(repair_write, "invalidate_function_counts", lambda *_a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            _run(db, job_id)
    assert len(_state(db)["entity"]) == 4
    first = _run(db, job_id)
    assert first == _run(db, job_id) == {"joined": 1, "refused": {}, "left": 1}
    assert len(_state(db)["entity"]) == 3
    assert _run(db, _job(db, step="undo", of=job_id)) == {"put_back": 1}
    assert _state(db) == before


def test_a_change_made_since_is_left_alone(db: Any) -> None:
    keep, twin = _twins(db)
    count = _job(db)
    _run(db, count)
    joined = _job(db, step="join", report=count)
    _run(db, joined)
    later = _person(db, "Someone Else")
    db.execute(
        "UPDATE cmap.mention SET entity_id = %s WHERE normalized_name = 'nstone'", (later,)
    )
    db.commit()
    assert _run(db, _job(db, step="undo", of=joined)) == {"put_back": 1}
    owner = db.execute(
        "SELECT entity_id::text FROM cmap.mention WHERE normalized_name = 'nstone'"
    ).fetchone()[0]
    assert owner == later


def test_a_misspelled_last_name_needs_the_same_conversations(db: Any) -> None:
    sure, other = _person(db, "Ann Stone"), _person(db, "Ann Stone")
    _alias(db, sure, "ann")
    for name in ("ann stone", "ann stonne", "ann sttone"):
        _alias(db, other, name)
    assert repair.borne_out("Person", "Ann Stone", ["ann stone", "ann stonne", "ann sttone"]) is False
    for n in range(5):
        source = _seed_text(db, f"Note {n}", f"apart-{n}")
        _named(db, source, "Ann Stone", other)
    assert repair.same_name_groups(db)[0] == []
    for row in db.execute("SELECT id::text FROM cmap.source").fetchall():
        _named(db, row[0], "Ann", sure)
    assert [len(g["entries"]) for g in repair.same_name_groups(db)[0]] == [2]
    assert repair.only_misspelled("Ann Stone", ["ann stone", "ann jones"]) is False


def _kept(db: Any) -> set[str]:
    rows = db.execute("SELECT DISTINCT job_id::text FROM cmap.entity_repair").fetchall()
    db.commit()
    return {row[0] for row in rows}


def test_what_is_kept_to_undo_goes_when_accepted_or_old(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _twins(db)
    count = _job(db)
    _run(db, count)
    joined = _job(db, step="join", report=count)
    _run(db, joined)
    kept = db.execute("SELECT count(*) FROM cmap.entity_repair").fetchone()[0]
    other = _job(db)
    for days in (15, 13):  # a job that went on for days goes as a whole
        db.execute(
            "INSERT INTO cmap.entity_repair (job_id, table_name, from_id, to_id, at) VALUES "
            "(%s, 'mention', %s, %s, now() - make_interval(days => %s))",
            (other, other, other, days),
        )
    db.commit()
    monkeypatch.setattr(repair_write, "_last_forget", float("-inf"))
    worker._run_main_schedules()  # the main worker does this by itself
    assert _kept(db) == {joined}
    db.execute("UPDATE cmap.entity_repair SET at = now() - interval '15 days'")
    db.commit()
    assert repair_write.forget_old_repairs() == 0  # looked less than an hour ago

    state = _state(db)
    assert _run(db, _job(db, step="accept", of=joined)) == {"forgotten": kept}
    assert _kept(db) == set()
    assert _state(db) == state
    assert _run(db, _job(db, step="undo", of=joined)) == {"put_back": 0}


@pytest.mark.parametrize(
    ("step", "cut"), [("join", "same_name"), ("move", "same_name"), ("move", "first_name")]
)
def test_a_cut_report_is_refused(db: Any, step: str, cut: str) -> None:
    _twins(db)
    holder, chen = _person(db, "Amy Frank"), _person(db, "Amy Chen")
    for entity_id, name in ((holder, "amy"), (chen, "amy chen")):
        _alias(db, entity_id, name)
    source = _seed_text(db, "Amy wrote. Amy Chen", "one")
    _named(db, source, "Amy Chen", chen)
    _named(db, source, "Amy", holder)
    report = _run(db, _job(db))
    report[cut]["sample"] = []
    count = _job(db, report=report)
    before = _state(db)
    with pytest.raises(ValueError, match="lists 0 of 1"):
        _run(db, _job(db, step=step, report=count))
    assert _state(db) == before


def test_an_undo_survives_a_recount_but_keeps_what_an_admin_set(db: Any) -> None:
    keep, twin = _person(db, "Nora Stone"), _person(db, "Nora Stone (Buyer)")
    _alias(db, keep, "nora stone")
    _alias(db, twin, "nora")
    source = _seed_text(db, "Nora Stone wrote.", "recount")
    for name, entity_id in (("Nora Stone", keep), ("Nora Stone", keep), ("Nora", twin)):
        _named(db, source, name, entity_id)
    db.execute("UPDATE cmap.entity SET mention_count = 2 WHERE id = %s", (keep,))
    ids = {
        key: db.execute(
            "INSERT INTO cmap.function (key, name) VALUES (%s, %s) RETURNING id::text", (key, key)
        ).fetchone()[0]
        for key in ("both", "twins", "keeps", "admins", "set", "removed")
    }
    for entity_id, key, weight, origin in (
        (keep, "both", 0.2, "auto"), (twin, "both", 0.4, "auto"),
        (twin, "twins", 0.4, "auto"), (keep, "keeps", 0.3, "auto"),
        (keep, "admins", 0.2, "auto"), (twin, "admins", 1, "admin"),
        (keep, "set", 0.2, "auto"), (keep, "removed", 1, "admin"),
    ):
        db.execute(
            "INSERT INTO cmap.entity_function VALUES (%s, %s, %s, %s)",
            (entity_id, ids[key], weight, origin),
        )
    roles = [_admin_entity(db, "Role", name, _unit(name)) for name in ("Buyer", "Planner")]
    for entity_id, role, origin in ((keep, roles[0], "extracted"), (twin, roles[1], "directory")):
        db.execute(
            "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
            "VALUES (%s, %s, %s)",
            (entity_id, role, origin),
        )
    db.commit()

    def rows() -> set[tuple[Any, ...]]:
        found = db.execute(
            "SELECT entity_id::text, f.key, round(weight::numeric, 2)::float, origin "
            "FROM cmap.entity_function JOIN cmap.function f ON f.id = function_id"
        ).fetchall()
        found += db.execute(
            "SELECT person_entity_id::text, role_entity_id::text, origin FROM cmap.person_role_map"
        ).fetchall()
        db.commit()
        return set(found)

    before = rows()
    count = _job(db)
    _run(db, count)
    joined = _job(db, step="join", report=count)
    assert _run(db, joined)["joined"] == 1
    # The roll-up works the machine's rows out again; "keeps" loses its evidence.
    db.execute("UPDATE cmap.entity_function SET weight = 0.9 WHERE origin = 'auto'")
    db.execute("DELETE FROM cmap.entity_function WHERE function_id = %s", (ids["keeps"],))
    db.execute(
        "UPDATE cmap.person_role_map SET role_entity_id = %s, updated_at = now() "
        "+ interval '1 day' WHERE person_entity_id = %s",
        (roles[0], keep),
    )
    # An administrator changed two.
    db.execute(
        "UPDATE cmap.entity_function SET weight = 1, origin = 'admin' WHERE function_id = %s",
        (ids["set"],),
    )
    db.execute("DELETE FROM cmap.entity_function WHERE function_id = %s", (ids["removed"],))
    db.commit()
    _run(db, _job(db, step="undo", of=joined))
    assert rows() == before - {(keep, "set", 0.2, "auto"), (keep, "removed", 1.0, "admin")} | {
        (keep, "set", 1.0, "admin")
    }


def test_a_join_leaves_dismissed_and_whole_area_questions(db: Any) -> None:
    keep, twin = _twins(db)
    for question, state, others in (("gone", "dismissed", 0), ("area", "open", 1000)):
        db.execute(
            "INSERT INTO cmap.open_question (question, why, state, entity_ids) SELECT %s, 'w', "
            "%s, ARRAY[%s]::uuid[] || ARRAY(SELECT gen_random_uuid() FROM generate_series(1, %s))",
            (question, state, twin, others),
        )
    db.commit()
    before = _state(db)
    count = _job(db)
    _run(db, count)
    joined = _job(db, step="join", report=count)
    assert _run(db, joined)["joined"] == 1
    named = dict(
        db.execute("SELECT question, %s::uuid = ANY(entity_ids) FROM cmap.open_question", (twin,))
        .fetchall()
    )
    assert named == {"q": False, "gone": True, "area": True}
    kept = db.execute(
        "SELECT count(*) FROM cmap.entity_repair WHERE table_name = 'open_question'"
    ).fetchone()[0]
    assert kept == 1
    db.commit()
    _run(db, _job(db, step="undo", of=joined))
    assert _state(db) == before
