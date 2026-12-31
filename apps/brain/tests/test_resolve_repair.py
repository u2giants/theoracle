"""The count of wrongly joined and parted names (#520 G3)."""

from __future__ import annotations

from typing import Any

import pytest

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
    for name, written in (
        ("Nora Li", "nora li"), ("Nora  Li (Buyer)", "nora"), ("Nora Li", "pedro"),
        ("Bill", "bill"), ("Bill (Buyer)", "bill buyer"),
        ("[withheld: private]", "x"), ("[withheld: private]", "y"),
    ):
        _alias(db, _person(db, name), written)
    for name in ("Approval", "Approval"):
        _admin_entity(db, "Step", name, _unit(name))
    groups, skipped, doubtful = repair.same_name_groups(db)
    # One word may be two people, and an equal step name is no proof.
    assert [(g["type"], len(g["entries"])) for g in groups] == [("Person", 2)]
    assert not skipped
    assert [d["written"] for d in doubtful] == [["pedro"]]


@pytest.mark.parametrize(
    ("kind", "shown", "written", "fits"),
    [
        ("Person", "Nora Li", ["nora"], True),
        ("Person", "Olivia Stone", ["ollivia"], True),
        ("Person", "Claire Stone", ["cstonestorecom"], True),
        ("Person", "Laura Perez (Coordinator)", ["laura pérez"], True),
        ("Person", "Nora Li", ["norapedro", "pedro"], False),
        ("Person", "Nora Li", ["nora lin"], False),
        ("Person", "Ann Stone", ["ann stoner"], False),
        ("Person", "Nora Li", ["norali"], True),
        ("Person", "Jennifer Stone", ["js"], False),
        ("Person", "Michael Smith", ["michael", "michael jones"], False),
        ("Customer", "Walmart Stores, Inc.", ["wal999"], True),
        ("Customer", "Walmart Stores, Inc.", ["walmart us"], True),
        ("Customer", "ROOMS TO GO FURNITURE CORP", ["rtg999"], True),
        ("Customer", "Walmart Stores, Inc.", ["wxy999"], False),
        ("Customer", "HOBBY LOBBY LLC", ["craft store"], False),
        ("Customer", "Alpha Retail Group LLC", ["xyz107"], False),
        ("Licensor", "Peanuts Worldwide LLC", ["peanut snoopy"], True),
        ("Licensor", "SEGA", ["se"], False),
        ("Vendor", "Qingdao Alpha Arts & Crafts Co., Ltd", ["qingdao china"], False),
        ("Vendor", "Qingdao Alpha Arts & Crafts Co., Ltd", ["qingdao alpha"], True),
        ("Vendor", "ALPHA BETA TRADING COMPANY", ["trading company"], False),
    ],
)
def test_a_shown_name_needs_the_written_names(
    kind: str, shown: str, written: list[str], fits: bool
) -> None:
    assert repair.borne_out(kind, shown, written) is fits


def test_names_kept_apart_are_not_counted(db: Any) -> None:
    first, second = _person(db, "Maria Lopez"), _person(db, "Maria Lopez")
    _alias(db, first, "maria l")
    _alias(db, second, "m lopez")
    assert len(repair.same_name_groups(db)[0]) == 1
    _alias(db, first, "staff one", repair.EMPLOYEE_ALIAS_SOURCE)
    _alias(db, second, "staff two", repair.EMPLOYEE_ALIAS_SOURCE)
    assert repair.same_name_groups(db)[:2] == ([], {"two_staff_records": 1})

    db.execute(
        "DELETE FROM cmap.entity_alias WHERE source = %s", (repair.EMPLOYEE_ALIAS_SOURCE,)
    )
    record_correction(
        db, target_kind="entity", target_key="maria l|Person", action="reject",
        payload={"pair": "m lopez|Person"}, reason=None, by=None,
    )
    db.commit()
    assert repair.same_name_groups(db)[:2] == ([], {"kept_apart_by_an_admin": 1})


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
    document(("Amy and Bob", yan))  # two people, not one of that name

    report = repair.count_repairs()
    assert report["same_name"]["groups"] == 1
    first = report["first_name"]
    assert (first["moves"], first["several_named"], first["names_left"]) == (1, 1, 0)
    assert first["sample"] == [
        {
            "name": "amy",
            "held_by": "Amy Frank",
            "held_by_id": first["sample"][0]["held_by_id"],
            "to": [
                {"person": "Amy Chen", "id": chen, "mentions": 1, "example_mention": moved}
            ],
        }
    ]


def test_counting_changes_no_name_and_queues_nothing(db: Any) -> None:
    for written in ("nora li", "nora"):
        _alias(db, _person(db, "Nora Li"), written)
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


def test_a_next_run_goes_on_where_the_last_one_stopped(db: Any) -> None:
    for first in ("amy", "bill"):
        _alias(db, _person(db, f"{first} One"), first)
        _alias(db, _person(db, f"{first} Two"), f"{first} two")
    _moves, stats = repair.first_name_moves(db, {}, 0.0)
    assert (stats["names_left"], stats["last_name"]) == (2, "")
    _moves, stats = repair.first_name_moves(db, {}, float("inf"), "amy")
    assert (stats["names_checked"], stats["last_name"]) == (1, "bill")


def test_only_documents_that_can_tell_are_read(db: Any) -> None:
    """Reading each document that names another Amy held up all linking for hours."""
    holder, chen = (_person(db, name) for name in ("Amy Frank", "Amy Chen"))
    _alias(db, holder, "amy")
    _alias(db, chen, "amy chen")
    both = _seed_text(db, "Amy wrote to Amy Chen.", "both")
    _named(db, both, "Amy", holder)
    _named(db, both, "Amy Chen", chen)
    _named(db, _seed_text(db, "Amy Chen wrote.", "full only"), "Amy Chen", chen)
    _named(db, _seed_text(db, "Amy wrote.", "bare only"), "Amy", holder)
    read: list[str] = []

    class Spy:
        def __getattr__(self, name: str) -> Any:
            return getattr(db, name)

        def execute(self, sql: str, params: Any = ()) -> Any:
            if "c.source_id = ANY" in sql:
                read.extend(params[0])
            return db.execute(sql, params)

    found, stats = repair.first_name_moves(Spy(), {}, float("inf"))
    assert read == [str(both)]
    assert (stats["moves"], found[0]["to"]) == (1, {chen: 1})
