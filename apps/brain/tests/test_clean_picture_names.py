"""The clean-up of picture codes stored as names, and the way back (#3071)."""

from __future__ import annotations

from typing import Any

import pytest
from test_clean_table_names import SAVED, _alias, _names, _saved, _state
from test_old_table_names import _file, _mention, _name

from brain.extract import clean_table_names
from brain.extract.clean_picture_names import act, count, undo

CODE = "image001.png@01DD97BE.CE398740"
KEYS = {
    CODE: "image001png01dd97bece398740",
    "image002.jpg": "image002jpg",
    "image003.gif": "image003gif",
    "20260614.png": "20260614png",
    "a panda.png": "a pandapng",
}


@pytest.fixture(autouse=True)
def _without_waiting(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    db.execute("TRUNCATE " + ", ".join(f"cmap.{table}" for table in SAVED))
    db.commit()
    monkeypatch.setattr(clean_table_names, "BUSY", 1000)


def _stored(db: Any, name: str, *chunks: str) -> str:
    """One name with its learned key, seen in these passages."""
    entity_id = _name(db, "Artifact", name)
    _alias(db, "Artifact", KEYS[name], entity_id)
    for chunk_id in chunks:
        _mention(db, chunk_id, "Artifact", name, entity_id)
    db.execute(
        "UPDATE cmap.mention SET normalized_name = %s WHERE entity_id = %s",
        (KEYS[name], entity_id),
    )
    return entity_id


def test_codes_go_from_open_files_and_undo_puts_them_back(db: Any) -> None:
    _one, first, second = _file(db, "picture-one", ["Mail one", "Mail two"])
    _two, third = _file(db, "picture-two", ["Mail three"])
    closed, fourth = _file(db, "picture-closed", ["Mail four"])
    _stored(db, CODE, first, second, third)
    _stored(db, "image002.jpg", fourth)
    _stored(db, "20260614.png", first)
    _stored(db, "a panda.png", first)
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (closed,))
    db.commit()
    before = _state(db)

    assert count() == {"files": 2, "mentions_that_may_go": 3, "mentions_in_closed_files": 1}
    assert act(rehearse=True)["mentions"] == 2, "the largest file"
    assert _state(db) == before and _saved(db) == [0, 0, 0, 0]

    done = act()
    assert (done["parts"], done["mentions"], done["names"]) == (2, 3, 1)
    names = _names(db)
    assert CODE not in names, "it goes with its last place, in the second file"
    assert names >= {"image002.jpg", "20260614.png", "a panda.png"}
    assert count()["mentions_that_may_go"] == 0

    back = undo()
    assert (back["mentions"], back["names"], back["aliases"]) == (3, 1, 1)
    assert _state(db) == before and _saved(db) == [0, 0, 0, 0]


def test_a_code_with_a_link_or_a_process_stays(db: Any) -> None:
    _source, first, second = _file(db, "picture-held", ["Mail one", "Mail two"])
    _stored(db, CODE, first)
    _stored(db, "a panda.png", first)
    step = _stored(db, "image003.gif", second)
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
        "description, stance, confidence, quote) SELECT f.chunk_id, f.id, t.id, 'APPLIES_TO', "
        "'x', 'report', 0.9, 'q' FROM cmap.mention f, cmap.mention t "
        "WHERE f.surface_name = %s AND t.surface_name = 'a panda.png'",
        (CODE,),
    )
    db.execute("INSERT INTO cmap.process_flow (process_entity_id, title) VALUES (%s, 't')", (step,))
    db.commit()
    before = _state(db)
    assert count()["mentions_that_may_go"] == 1, "the one with a link is not counted"
    assert act()["stayed"] == 1
    assert _state(db) == before


def test_a_file_closed_meanwhile_does_not_stop_the_others(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    closing, first, second = _file(db, "picture-closing", ["Mail one", "Mail two"])
    _open, third = _file(db, "picture-open", ["Mail three"])
    _stored(db, CODE, first, second, third)
    db.commit()
    hold = clean_table_names._hold_open

    def refuse_one(conn: Any, source_id: str) -> None:
        if source_id == closing:
            raise clean_table_names.Refused("this file is closed or withdrawn")
        hold(conn, source_id)

    monkeypatch.setattr(clean_table_names, "_hold_open", refuse_one)
    done = act()
    assert (done["files_closed_meanwhile"], done["mentions"]) == (1, 1)


def test_unresolved_code_without_an_alias(db: Any) -> None:
    _, chunk = _file(db, "picture-unresolved", ["Mail"])
    _stored(db, "a panda.png")
    _mention(db, chunk, "Artifact", CODE)
    db.execute("UPDATE cmap.mention SET normalized_name = %s", (KEYS[CODE],))
    db.commit()
    before = _state(db)

    assert count()["mentions_that_may_go"] == 1
    assert act()["mentions"] == 1
    assert count()["mentions_that_may_go"] == 0
    assert undo()["mentions"] == 1
    assert _state(db) == before


@pytest.mark.parametrize("picture_first", [True, False])
def test_each_undo_restores_only_its_own_codes(db: Any, picture_first: bool) -> None:
    source, first, second = _file(db, "picture-mixed", ["Table", "Mail"])
    _stored(db, CODE, first, second)
    db.commit()
    before = _state(db)
    mention = db.execute(
        "SELECT id::text FROM cmap.mention WHERE chunk_id = %s", (first,)
    ).fetchone()[0]
    clean_table_names._clean_part(db, source, frozenset(), [mention])
    db.commit()
    assert undo()["parts"] == 0
    assert act()["mentions"] == 1

    if picture_first:
        assert undo()["mentions"] == 1
    else:
        assert clean_table_names.undo(source)["mentions"] == 1
    assert db.execute("SELECT chunk_id::text FROM cmap.mention").fetchall() == [
        (second if picture_first else first,)
    ]
    if picture_first:
        assert clean_table_names.undo(source)["mentions"] == 1
    else:
        assert undo()["mentions"] == 1
    assert _state(db) == before and _saved(db) == [0, 0, 0, 0]
