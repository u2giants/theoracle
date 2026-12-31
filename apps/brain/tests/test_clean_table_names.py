"""The clean-up of old table names, and the way back (#2586)."""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest
from psycopg.types.json import Json
from test_old_table_names import HEADER, _file, _mention, _name

from brain.extract import clean_table_names, old_table_names, tables
from brain.extract.clean_table_names import Refused, act, count, undo

SAVED = ("removed_mention", "removed_entity", "removed_entity_alias", "removed_resolve_decision")


@pytest.fixture(autouse=True)
def _small_and_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(old_table_names, "KEEP_FIRST", 0)
    monkeypatch.setattr(clean_table_names, "PART", 3)
    monkeypatch.setattr(clean_table_names, "BUSY", 1000)


def _alias(db: Any, kind: str, name: str, entity_id: str) -> None:
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, %s, %s, 'resolve')",
        (entity_id, kind, name),
    )


def _sales(db: Any, tag: str = "clean-names") -> tuple[str, list[str], str]:
    """A long sales sheet with its column names stored: id, skipped passages, one that is read."""
    source_id, *chunks = _file(
        db, tag, [f"{HEADER}| ROSS | PO{n:05d} | VSZ16DY{n:04d} | 12 |" for n in range(60)]
    )
    db.commit()
    plan = tables.plan_table(
        db.execute(
            "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
            (source_id,),
        ).fetchall()
    )
    tables.save_plan(source_id, plan)
    return (
        source_id,
        [chunk for chunk in chunks if chunk in plan.skip],
        next(chunk for chunk in chunks if chunk not in plan.skip),
    )


def _state(db: Any) -> dict[str, list[str]]:
    """Every row the clean-up may touch, whole."""
    db.rollback()
    return {
        table: [
            row[0]
            for row in db.execute(
                f"SELECT to_jsonb(t)::text FROM cmap.{table} t ORDER BY 1"
            ).fetchall()
        ]
        for table in ("mention", "entity", "entity_alias", "resolve_decision", "relation", "chunk")
    }


def _names(db: Any) -> set[str]:
    db.rollback()
    return {row[0] for row in db.execute("SELECT canonical_name FROM cmap.entity").fetchall()}


def _saved(db: Any) -> list[int]:
    db.rollback()
    return [db.execute(f"SELECT count(*) FROM cmap.{t}").fetchone()[0] for t in SAVED]


def test_old_names_go_and_undo_puts_every_row_back(db: Any) -> None:
    source_id, skipped, read = _sales(db)
    goes = _name(db, "Metric", "twelve")
    also_there = _name(db, "Customer", "shop")
    db.execute(
        "UPDATE cmap.entity SET description = 'a number', embedding = "
        "(SELECT array_agg(0.5)::vector FROM generate_series(1, 1024)) WHERE id = %s",
        (goes,),
    )
    for chunk_id in skipped[:5]:
        _mention(db, chunk_id, "Metric", "twelve", goes)
    _mention(db, skipped[0], "Customer", "shop inc", also_there)
    _mention(db, skipped[1], "Metric", "not matched yet")
    _mention(db, read, "Customer", "shop", also_there)
    _alias(db, "Metric", "twelve", goes)
    _alias(db, "Customer", "shop", also_there)
    _alias(db, "Customer", "shop inc", also_there)
    # Verdicts on a mention that goes, and on one that stays about a name that goes.
    db.execute(
        "INSERT INTO cmap.resolve_decision (mention_id, candidate_entity_id, decided_same) "
        "SELECT id, %s, false FROM cmap.mention WHERE surface_name IN ('shop', 'shop inc')",
        (goes,),
    )
    db.commit()
    before = _state(db)

    found = count(source_id)
    assert found["would_remove_at_least"] == 7 and found["names_that_would_go"] == 1
    assert _state(db) == before, "a count writes nothing"

    done = act(source_id)
    assert (done["parts"], done["mentions"], done["names"]) == (3, 7, 1)
    assert done["saved_mentions"] == 7 and done["saved_bytes"] > 0
    after = _state(db)
    assert after["chunk"] == before["chunk"], "every row stays searchable"
    assert _names(db) >= {"shop"} and "twelve" not in _names(db)
    assert len(after["mention"]) == len(before["mention"]) - 7
    assert len(after["entity_alias"]) == len(before["entity_alias"]) - 2
    assert after["resolve_decision"] == []
    assert old_table_names.count_old_names(db, source_id)["column_names_missing"] == 0
    assert _saved(db) == [7, 1, 2, 2]

    assert "mentions" not in act(source_id), "a second run finds nothing left"

    back = undo(source_id)
    assert (back["mentions"], back["names"]) == (7, 1)
    assert (back["aliases"], back["match_decisions"]) == (2, 2)
    assert _state(db) == before
    assert _saved(db) == [0, 0, 0, 0]


def test_a_name_something_rests_on_keeps_its_last_place(db: Any) -> None:
    source_id, skipped, _read = _sales(db)
    other_id, _elsewhere = _file(db, "clean-names-other", ["Ordinary text"])
    stay = {
        "a licensor": _name(db, "Licensor", "a licensor"),
        "kenny kangaroo": _name(db, "Product", "kenny kangaroo"),
        "style guide": _name(db, "Artifact", "style guide"),
        "in a finding": _name(db, "Person", "in a finding"),
        "described elsewhere": _name(db, "Person", "described elsewhere"),
        "corrected": _name(db, "Vendor", "corrected"),
        "an order in an event": _name(db, "Artifact", "an order in an event"),
        "decided about": _name(db, "Product", "decided about"),
    }
    goes = _name(db, "Person", "a foreign shop")
    for name, entity_id in [*stay.items(), ("a foreign shop", goes)]:
        _mention(db, skipped[0], "Person", name, entity_id)
    _alias(db, "Licensor", "kenny kangaroo", _name(db, "Licensor", "Kenny Kangaroo"))
    db.execute(
        "INSERT INTO cmap.business_term (term, normalized_term, definition) "
        "VALUES ('Style guide', 'style guide', 'x')"
    )
    db.execute(
        "INSERT INTO cmap.community (level, title, findings, entity_ids, graph_version) "
        "VALUES (0, 't', %s, '{}', 1)",
        (Json([{"text": "x", "entity_ids": ["In a finding"], "source_ids": []}]),),
    )
    db.execute(
        "UPDATE cmap.entity SET description_sources = ARRAY[%s, %s]::uuid[] WHERE id = %s",
        (source_id, other_id, stay["described elsewhere"]),
    )
    db.execute(
        "INSERT INTO cmap.correction (target_kind, target_key, action) "
        "VALUES ('entity', 'corrected|Vendor', 'confirm')"
    )
    db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title) VALUES (%s, 't')",
        (stay["an order in an event"],),
    )
    db.execute(
        "INSERT INTO cmap.decision_record (kind, title, summary, subject_entity_id, source_id, "
        "chunk_id, quote, confidence) VALUES ('decision', 't', 's', %s, %s, %s, 'q', 0.9)",
        (stay["decided about"], source_id, skipped[0]),
    )
    db.commit()

    act(source_id)
    assert set(stay) <= _names(db)
    assert "a foreign shop" not in _names(db)


def test_links_and_the_rows_a_model_reads_are_left_alone(db: Any) -> None:
    source_id, skipped, read = _sales(db)
    for chunk_id, name in ((skipped[0], "from"), (skipped[0], "to"), (read, "in a read row")):
        _mention(db, chunk_id, "Artifact", name, _name(db, "Artifact", name))
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
        "description, stance, confidence, quote) SELECT f.chunk_id, f.id, t.id, 'APPLIES_TO', "
        "'x', 'report', 0.9, 'q' FROM cmap.mention f, cmap.mention t "
        "WHERE f.surface_name = 'from' AND t.surface_name = 'to'"
    )
    db.commit()
    before = _state(db)
    assert count(source_id)["mentions_a_link_or_rule_holds"] == 2
    act(source_id)
    assert _state(db) == before


def test_a_name_in_two_copies_goes_with_the_second(db: Any) -> None:
    files = [_sales(db, f"clean-names-copy-{n}") for n in (1, 2)]
    name = _name(db, "Person", "in both copies")
    for _source_id, skipped, _read in files:
        _mention(db, skipped[0], "Person", "in both copies", name)
    db.execute(
        "UPDATE cmap.entity SET description_sources = %s::uuid[] WHERE id = %s",
        ([source_id for source_id, _s, _r in files], name),
    )
    db.commit()
    act(files[0][0])
    assert "in both copies" in _names(db)
    act(files[1][0])
    assert "in both copies" not in _names(db)


def test_a_stopped_run_goes_on_and_a_failing_part_changes_nothing(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id, skipped, _read = _sales(db)
    for n, chunk_id in enumerate(skipped[:7]):
        _mention(db, chunk_id, "Person", f"shop {n}", _name(db, "Person", f"shop {n}"))
    db.commit()
    before = _state(db)
    real = clean_table_names.drop_orphaned
    calls: list[int] = []

    def fails_the_second_time(conn: Any, touched: set[str]) -> dict[str, int]:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("stopped")
        return real(conn, touched)

    monkeypatch.setattr(clean_table_names, "drop_orphaned", fails_the_second_time)
    with pytest.raises(RuntimeError):
        act(source_id)
    assert _saved(db)[:2] == [3, 3], "the first part is done, the second taken back"
    assert act(source_id)["mentions"] == 4
    undo(source_id)
    assert _state(db) == before


def test_a_file_that_must_not_be_cleaned_is_refused(
    db: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bare, *_chunks = _file(
        db,
        "clean-names-bare",
        [f"{HEADER}| ROSS | PO{n:05d} | VSZ17DY{n:04d} | 12 |" for n in range(60)],
    )
    done, *_rest = _sales(db)
    db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('classify_extract', %s)",
        (Json({"source_id": done}),),
    )
    db.commit()
    with pytest.raises(Refused, match="column names"):
        act(bare)
    with pytest.raises(Refused, match="job"):
        act(done)
    assert len(clean_table_names.NEVER) == 4
    monkeypatch.setattr(sys, "argv", ["x", next(iter(clean_table_names.NEVER)), "--act"])
    with pytest.raises(SystemExit):
        clean_table_names.main()
    assert "never cleaned" in json.loads(capsys.readouterr().out)["refused"]


def test_a_saved_name_goes_with_its_passage(db: Any) -> None:
    source_id, skipped, _read = _sales(db)
    _mention(db, skipped[0], "Person", "private", _name(db, "Person", "private"))
    db.commit()
    act(source_id)
    assert _saved(db)[:2] == [1, 1]
    db.execute("DELETE FROM cmap.chunk WHERE id = %s", (skipped[0],))
    db.commit()
    assert _saved(db) == [0, 0, 0, 0]


def test_finding_id_and_both_correction_keys_keep_names(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id, skipped, _ = _sales(db)
    found = _name(db, "Person", "reported")
    renamed = _name(db, "Person", "new name")
    paired = _name(db, "Person", "counterpart")
    _alias(db, "Person", "old name", renamed)
    _mention(db, skipped[0], "Person", "reported", found)
    _mention(db, skipped[0], "Person", "old name", renamed)
    _mention(db, skipped[1], "Person", "new name", renamed)
    _mention(db, skipped[1], "Person", "counterpart", paired)
    db.execute(
        "INSERT INTO cmap.community (level, title, findings, entity_ids, graph_version) "
        "VALUES (0, 't', %s, '{}', 1)",
        (Json([{"text": "x", "entity_ids": [found], "source_ids": []}]),),
    )
    db.execute(
        "INSERT INTO cmap.correction (target_kind, target_key, action, payload) "
        "VALUES ('entity', 'old name|Person', 'split', %s)",
        (Json({"pair": "counterpart|Person"}),),
    )
    db.commit()
    assert count(source_id)["names_that_keep_a_last_place"] == 3
    monkeypatch.setattr(clean_table_names, "PART", 1)
    act(source_id)
    assert {"reported", "new name", "counterpart"} <= _names(db)
    assert db.execute(
        "SELECT 1 FROM cmap.entity_alias WHERE entity_id = %s AND normalized_name = 'old name'",
        (renamed,),
    ).fetchone()


@pytest.mark.parametrize("candidate_first", [False, True])
@pytest.mark.parametrize("reverse_undo", [False, True])
def test_match_decision_waits_for_both_files(
    db: Any, candidate_first: bool, reverse_undo: bool
) -> None:
    first, left, _ = _sales(db, "left")
    second, right, _ = _sales(db, "right")
    candidate = _name(db, "Person", "candidate")
    _mention(db, left[0], "Person", "unmatched")
    _mention(db, right[0], "Person", "candidate", candidate)
    db.execute(
        "INSERT INTO cmap.resolve_decision (mention_id, candidate_entity_id, decided_same) "
        "SELECT id, %s, false FROM cmap.mention WHERE surface_name = 'unmatched'",
        (candidate,),
    )
    db.commit()
    before = _state(db)
    if candidate_first:
        first, second = second, first
    act(first)
    act(second)
    if reverse_undo:
        first, second = second, first
    assert undo(first)["match_decisions"] == 0
    assert _saved(db)[3] == 1
    assert undo(second)["match_decisions"] == 1
    assert _state(db) == before
    assert _saved(db) == [0, 0, 0, 0]


def test_protected_file_ids_accept_no_spelling_bypass(db: Any) -> None:
    for source_id in clean_table_names.NEVER:
        for spelling in (source_id.upper(), source_id.replace("-", "")):
            with pytest.raises(Refused, match="never cleaned"):
                act(spelling)
