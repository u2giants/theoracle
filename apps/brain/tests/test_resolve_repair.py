"""The count of wrongly joined and parted names (#520 G3)."""

from __future__ import annotations

from typing import Any

from brain.corrections import record_correction
from brain.resolve import repair
from brain.resolve.resolve import handle_resolve
from tests.test_resolve import _admin_entity, _assigned, _seed_text, _unit


def _person(db: Any, name: str) -> str:
    return _admin_entity(db, "Person", name, _unit(name))


def _named(db: Any, source: str, name: str, entity_id: str, spelled: str = "") -> str:
    return _assigned(db, source, "Person", name, entity_id, _unit(spelled or name))


def _alias(db: Any, entity_id: str, name: str, source: str = "test") -> None:
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, 'Person', %s, 'en', %s) ON CONFLICT DO NOTHING",
        (entity_id, name, source),
    )
    db.commit()


def test_existing_duplicates_counted(db: Any) -> None:
    for name in ("Emma Li", "Emma  Li", "Bill", "Bill", "[withheld: private]", "[withheld: private]"):
        _person(db, name)
    for name in ("Approval", "Approval"):
        _admin_entity(db, "Step", name, _unit(name))
    groups, skipped = repair.same_name_groups(db)
    # One word may be two people, and an equal step name is no proof.
    assert [(g["type"], len(g["entries"])) for g in groups] == [("Person", 2)]
    assert not skipped


def test_names_kept_apart_are_not_counted(db: Any) -> None:
    first, second = _person(db, "Maria Lopez"), _person(db, "Maria Lopez")
    _alias(db, first, "staff one", repair.EMPLOYEE_ALIAS_SOURCE)
    _alias(db, second, "staff two", repair.EMPLOYEE_ALIAS_SOURCE)
    assert repair.same_name_groups(db) == ([], {"two_staff_records": 1})

    db.execute("DELETE FROM cmap.entity_alias")
    _alias(db, first, "maria l")
    _alias(db, second, "m lopez")
    assert len(repair.same_name_groups(db)[0]) == 1
    record_correction(
        db, target_kind="entity", target_key="maria l|Person", action="reject",
        payload={"pair": "m lopez|Person"}, reason=None, by=None,
    )
    db.commit()
    assert repair.same_name_groups(db) == ([], {"kept_apart_by_an_admin": 1})


def test_second_first_name_is_found_by_its_document(db: Any) -> None:
    holder, chen, yan = (_person(db, n) for n in ("Amy Frank", "Amy Chen", "Amy Yan"))
    twin = _person(db, "Amy Frank")  # the holder's double entry is not another Amy
    for entity_id, names in (
        (holder, ("amy", "amy frank")), (chen, ("amy chen",)), (yan, ("amy yan",)),
        (twin, ("amy frank jr",)),
    ):
        for name in names:
            _alias(db, entity_id, name)

    def document(*others: tuple[str, str]) -> str:
        names = ", ".join(name for name, _ in others)
        source = _seed_text(db, f"Amy wrote. {names}", f"doc-{names}")
        for name, entity_id in others:
            _named(db, source, name, entity_id)
        return _named(db, source, "Amy", holder)

    moved = document(("Amy Chen", chen))
    document()  # nobody named in full: left where it is
    document(("Amy Frank", holder), ("Amy Chen", chen))  # the holder is named too
    document(("Amy Frank Jr", twin))
    document(("Amy Chen", chen), ("Amy Yan", yan))  # no telling which

    report = repair.count_repairs()
    assert report["same_name"]["groups"] == 1
    first = report["first_name"]
    assert (first["moves"], first["several_named"], first["names_left"]) == (1, 1, 0)
    assert first["sample"] == [
        {
            "name": "amy",
            "held_by": "Amy Frank",
            "to": [{"person": "Amy Chen", "mentions": 1, "example_mention": moved}],
        }
    ]


def test_counting_changes_no_name_and_queues_nothing(db: Any) -> None:
    _person(db, "Emma Li"), _person(db, "Emma Li")
    db.execute("DELETE FROM cmap.job")
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) "
        "VALUES ('resolve', '{\"mode\": \"count_repairs\"}', 'running') RETURNING id"
    ).fetchone()[0]
    db.commit()
    handle_resolve({"id": job_id, "payload": {"mode": "count_repairs"}})
    db.commit()
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == 2
    rows = db.execute("SELECT payload->'report'->'same_name'->>'groups' FROM cmap.job").fetchall()
    assert rows == [("1",)]
