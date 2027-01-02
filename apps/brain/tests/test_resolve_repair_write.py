"""Joining double names and moving first names, and putting both back (#520 G3)."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Json

from brain import worker
from brain.corrections import record_correction
from brain.extract.normalize import normalize_name
from brain.function_assign import _roll_up_entities
from brain.resolve import repair, repair_write, waiting
from brain.resolve.resolve import handle_resolve
from brain.versions import recompute_relation_status
from brain.visibility import _set_visibility
from tests.test_resolve import _admin_entity, _mention, _seed_text, _unit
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


def _numbers(db: Any) -> dict[str, Any]:
    """Entries of short numbers as they were linked before the rule."""
    source = _seed_text(db, "a sheet with numbers", "old-numbers")
    made: dict[str, Any] = {"entries": {}, "mentions": {}}
    order = (("1264", "Listed under PO Number."), ("1264", None), ("$12.64", None),
             ("PO 1264", None))
    for key, shown, names in (
        ("order", "$12.64", order),
        ("position", "81.", (("81.", None), ("81", None))),
        ("long", "15133", (("15133", None),)),
        ("decided", "77", (("77", None),)),
    ):
        entity_id = _admin_entity(db, "Artifact", shown, _unit(shown))
        made["entries"][key] = entity_id
        for number, (surface, note) in enumerate(names):
            mention = _mention(db, source, "Artifact", surface, None)
            db.execute(
                "UPDATE cmap.mention SET description = %s, entity_id = %s WHERE id = %s",
                (note, entity_id, mention),
            )
            db.execute(
                "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, "
                "source) VALUES (%s, 'Artifact', %s, 'en', 'resolve') ON CONFLICT DO NOTHING",
                (entity_id, normalize_name(surface, "Artifact")),
            )
            made["mentions"][f"{key}{number}"] = str(mention)
        db.execute(
            "UPDATE cmap.entity SET mention_count = %s WHERE id = %s", (len(names), entity_id)
        )
    for about, text in (("order2", "The frame costs $12.64."), ("position1", "81 is a mat.")):
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
            "description, stance, confidence, quote) SELECT chunk_id, id, %s, 'APPLIES_TO', "
            "%s, 'practice', 0.9, 'q' FROM cmap.mention WHERE id = %s",
            (made["mentions"]["long0"], text, made["mentions"][about]),
        )
    # Read from both ends, one fact between two of the entries counts once.
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
        "description, stance, confidence, quote) SELECT chunk_id, id, %s, 'APPLIES_TO', "
        "'81 costs 1264.', 'practice', 0.9, 'q' FROM cmap.mention WHERE id = %s",
        (made["mentions"]["order1"], made["mentions"]["position0"]),
    )
    # A name from a private text must not become the shown one, however frequent.
    private = _seed_text(db, "a private sheet", "private-numbers")
    for number in range(3):
        mention = _mention(db, private, "Artifact", "private 1264", None)
        db.execute(
            "UPDATE cmap.mention SET entity_id = %s WHERE id = %s",
            (made["entries"]["order"], mention),
        )
        made["mentions"][f"private{number}"] = str(mention)
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (private,)
    )
    record_correction(
        db, target_kind="entity", target_key="77|Artifact", action="merge",
        payload={"pair": "po 77|Artifact"},
    )
    db.commit()
    _describe(db, made["entries"]["order"], made["entries"]["position"])
    return made


@pytest.fixture()
def numbers_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """As on the live database, where start-up has built the two indexes."""
    monkeypatch.setattr(waiting, "rare_names_may_wait", lambda: True)


def test_the_number_cleanup_only_counts_unless_told_to_apply(
    db: Any, numbers_wait: None
) -> None:
    made = _numbers(db)
    before = _state(db)
    result = _run(db, _job(db, step="numbers"))
    assert _state(db) == before
    assert _described(db, made["entries"]["order"])[0] == "Buys frames."
    assert db.execute("SELECT count(*) FROM cmap.entity_repair").fetchone() == (0,)
    db.commit()
    assert {k: v for k, v in result.items() if k not in ("facts_sample", "last_entry")} == {
        "applied": False, "entries": 2, "mentions": 4, "facts": 3,
        "entries_left_empty": 1, "entries_not_checked": 0,
    }
    assert sorted(result["facts_sample"]) == ["81 costs 1264.", "81 is a mat.", "The frame costs $12.64."]
    assert _run(db, _job(db, step="numbers", after=result["last_entry"]))["entries"] == 0


def test_the_number_cleanup_unlinks_and_is_undone(db: Any, numbers_wait: None) -> None:
    made = _numbers(db)
    before = _state(db)
    job_id = _job(db, step="numbers", apply=True)
    assert _run(db, job_id)["mentions"] == 4

    linked = dict(db.execute("SELECT id::text, entity_id::text FROM cmap.mention").fetchall())
    gone = {key for key, mention in made["mentions"].items() if linked[mention] is None}
    assert gone == {"order1", "order2", "position0", "position1"}
    names = dict(db.execute("SELECT id::text, canonical_name FROM cmap.entity").fetchall())
    # The order is no longer shown as the price that left it.
    assert names[made["entries"]["order"]] == "1264"
    assert db.execute(
        "SELECT mention_count, described_at_count FROM cmap.entity WHERE id = %s",
        (made["entries"]["position"],),
    ).fetchone() == (0, None)
    assert _described(db, made["entries"]["order"]) == (None, 0, 0)
    assert _run(db, _job(db, step="numbers", apply=True))["mentions"] == 0

    # Linked elsewhere since: the undo leaves that one alone.
    moved, elsewhere = made["mentions"]["position0"], made["entries"]["long"]
    link = "UPDATE cmap.mention SET entity_id = %s, waits_since = NULL WHERE id = %s"
    db.execute(link, (elsewhere, moved))
    db.commit()
    assert _run(db, _job(db, step="undo", of=job_id))["put_back"] == 3
    db.execute(link, (made["entries"]["position"], moved))
    db.commit()
    assert _state(db) == before
    assert db.execute("SELECT count(*) FROM cmap.entity_repair").fetchone() == (0,)
    assert db.execute(
        "SELECT count(*) FROM cmap.mention WHERE waits_since IS NOT NULL"
    ).fetchone() == (0,)
    db.commit()


def test_the_number_cleanup_still_counts_a_file_its_email_did_not_allow(
    db: Any, numbers_wait: None
) -> None:
    """Such a file's names wait, but what is linked already is shown and counted."""
    made = _numbers(db)
    db.execute(
        "UPDATE cmap.source SET read_state = 'skipped', read_error = 'skipped:email_text' "
        "WHERE visibility_scope = 'workspace'"
    )
    db.commit()
    result = _run(db, _job(db, step="numbers", apply=True))
    assert (result["mentions"], result["facts"]) == (4, 3)
    assert db.execute(
        "SELECT canonical_name FROM cmap.entity WHERE id = %s", (made["entries"]["order"],)
    ).fetchone() == ("1264",)
    db.commit()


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


def test_named_pairs_join_without_a_count_and_can_be_put_back(db: Any) -> None:
    """A nickname and a full name are one person, but no count sees that."""
    nick, full, other = (_person(db, name) for name in ("Ann (Designer)", "Anna Li", "Ann Wu"))
    source = _seed_text(db, "Ann, Anna Li and Ann Wu.", "all three")
    for entity_id, name in ((nick, "Ann"), (full, "Anna Li"), (other, "Ann Wu")):
        _alias(db, entity_id, normalize_name(name, "Person"))
        _named(db, source, name, entity_id)
    before = _state(db)
    joined = _job(db, step="join", pairs=[[full, nick]])
    assert _run(db, joined) == {"joined": 1, "refused": {}, "left": 0}
    counts = db.execute(
        "SELECT entity_id::text, count(*) FROM cmap.mention GROUP BY 1"
    ).fetchall()
    db.commit()
    assert dict(counts) == {nick: 2, other: 1}
    _run(db, _job(db, step="undo", of=joined))
    assert _state(db) == before


def test_a_named_entry_cannot_both_go_and_stay(db: Any) -> None:
    one, two, three = (_person(db, name) for name in ("Ann", "Anna", "Annie"))
    job_id = _job(db, step="join", pairs=[[one, two], [two, three]])
    with pytest.raises(ValueError, match="both go and stay"):
        _run(db, job_id)
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == 3


def test_a_named_entry_cannot_have_two_destinations(db: Any) -> None:
    one, two, three = (_person(db, name) for name in ("Ann", "Anna", "Annie"))
    before = _state(db)
    job_id = _job(db, step="join", pairs=[[one, two], [one, three]], limit=1)
    with pytest.raises(ValueError, match="two destinations"):
        _run(db, job_id)
    assert _state(db) == before


def _two_products(db: Any) -> str:
    """One Product that wrongly holds two SKUs."""
    both = str(_admin_entity(db, "Product", "AAW62NBCK01 / MFW62NBCK01", _unit("AAW62NBCK01")))
    source = _seed_text(db, "AAW62NBCK01, MFW62NBCK01 and MFW62NBCK01 art.", "two SKUs")
    for name in ("aaw62nbck01", "mfw62nbck01", "mfw62nbck01 art"):
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
            "VALUES (%s, 'Product', %s, 'en', 'resolve')",
            (both, name),
        )
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, "
            "entity_id) SELECT id, 'Product', %s, %s, %s, %s FROM cmap.chunk WHERE source_id = %s",
            (name, name, name, both, source),
        )
    db.commit()
    return both


def test_a_split_gives_each_sku_its_entry_and_can_be_put_back(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repair_write, "BATCH", 1)
    both = _two_products(db)
    before = _state(db)
    job_id = _job(db, step="split", splits=[
        [both, "AAW62NBCK01", [["MFW62NBCK01", ["mfw62nbck01", "mfw62nbck01 art"]]]],
    ])
    result = _run(db, job_id)
    (new,) = result["split"][both]
    assert result == {"split": {both: {new: 2}}, "gone": [], "last_entry": both, "left": 0}
    names = db.execute("SELECT id::text, canonical_name FROM cmap.entity").fetchall()
    assert dict(names) == {both: "AAW62NBCK01", new: "MFW62NBCK01"}
    for table in ("mention", "entity_alias"):
        held = db.execute(
            f"SELECT entity_id::text, count(*) FROM cmap.{table} GROUP BY 1"
        ).fetchall()
        assert dict(held) == {both: 1, new: 2}
    after = _state(db)
    _run(db, job_id)  # a stopped job runs again: nothing doubles
    assert _state(db) == after
    assert _run(db, _job(db, step="undo", of=job_id)) == {"put_back": 2}
    assert _state(db) == before


@pytest.mark.parametrize("parts", [[["B", []]], [["B", ["x"]], ["C", ["x"]]]])
def test_an_unclear_split_is_refused(db: Any, parts: list[Any]) -> None:
    both = _two_products(db)
    before = _state(db)
    with pytest.raises(ValueError, match="a new entry has no spelling"):
        _run(db, _job(db, step="split", splits=[[both, "A", parts]]))
    db.rollback()
    assert _state(db) == before


@pytest.mark.parametrize(("parts", "error"), [
    ([["B", ["missing"]]], "no matching mention"),
    ([["B", ["mfw62nbck01", "missing"]]], "no matching mention"),
    ([["B", ["mfw62nbck01"]], ["C", ["missing"]]], "no matching mention"),
    ([["B", ["mfw62nbck01"]], ["B", ["mfw62nbck01 art"]]], "named twice"),
])
def test_invalid_split_leaves_everything_unchanged(
    db: Any, parts: list[Any], error: str
) -> None:
    both = _two_products(db)
    before = _state(db)
    job_id = _job(db, step="split", splits=[[both, "A", parts]])
    with pytest.raises(ValueError, match=error):
        _run(db, job_id)
    db.rollback()
    assert _state(db) == before
    assert not db.execute(
        "SELECT 1 FROM cmap.entity_repair WHERE job_id = %s", (job_id,)
    ).fetchone()


def test_what_is_said_of_a_sku_goes_with_it(db: Any) -> None:
    """Relations, decisions and departments of the split SKU, and all of it back."""
    both = _two_products(db)
    customer = str(_admin_entity(db, "Customer", "Ross", _unit("Ross")))
    chunk, source = db.execute("SELECT id, source_id FROM cmap.chunk").fetchone()
    skus = ("aaw62nbck01", "mfw62nbck01")
    ross = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, "
        "entity_id) VALUES (%s, 'Customer', 'Ross', 'ross', 'Ross', %s) RETURNING id",
        (chunk, customer),
    ).fetchone()[0]
    for sku in skus:
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
            "description, stance, confidence, quote) SELECT %s, id, %s, 'SOLD_TO', %s, "
            "'practice', 0.9, 'q' FROM cmap.mention WHERE normalized_name = %s",
            (chunk, ross, sku, sku),
        )
    subjects = ("AAW62NBCK01", "MFW62NBCK01", "AAW62NBCK01/MFW62NBCK01")
    for subject in subjects:
        db.execute(
            "INSERT INTO cmap.decision_record (kind, title, summary, subject_entity_id, "
            "subject_text, source_id, chunk_id, quote, confidence) "
            "VALUES ('decision', %s, 's', %s, %s, %s, %s, %s, 0.9)",
            (subject, both, subject, source, chunk, subject),
        )
    function = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('sales', 'Sales') RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.8, 'auto')", (chunk, function),
    )

    def held() -> tuple[dict[str, str], dict[str, str], set[str], set[str]]:
        """After the project job and the department job have done their part."""
        recompute_relation_status(db)
        _roll_up_entities(db)
        relations = db.execute(
            "SELECT r.description, m.entity_id::text, f.from_key FROM cmap.relation r "
            "JOIN cmap.mention m ON m.id = r.from_mention_id "
            "JOIN cmap.relation_fact f ON f.relation_id = r.id"
        ).fetchall()
        assert all(owner in key for _, owner, key in relations)
        decisions = db.execute(
            "SELECT subject_text, subject_entity_id::text FROM cmap.decision_record"
        ).fetchall()
        departments = db.execute("SELECT entity_id::text FROM cmap.entity_function").fetchall()
        entries = db.execute("SELECT id::text FROM cmap.entity").fetchall()
        db.commit()
        return (
            {sku: owner for sku, owner, _ in relations}, dict(decisions),
            {row[0] for row in departments}, {row[0] for row in entries},
        )

    before = held()
    assert before == (
        dict.fromkeys(skus, both), dict.fromkeys(subjects, both),
        {both, customer}, {both, customer},
    )
    job_id = _job(db, step="split", splits=[
        [both, "AAW62NBCK01", [["MFW62NBCK01", ["mfw62nbck01", "mfw62nbck01 art"]]]],
    ])
    (new,) = _run(db, job_id)["split"][both]
    assert held() == (
        dict(zip(skus, (both, new), strict=True)),
        dict(zip(subjects, (both, new, both), strict=True)),
        {both, new, customer}, {both, new, customer},
    )
    _run(db, _job(db, step="undo", of=job_id))
    assert held() == before
