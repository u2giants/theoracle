"""The clean-up of old table names, and the way back (#2586)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Json
from test_old_table_names import HEADER, _file, _mention, _name

from brain.extract import clean_table_names, old_table_names, tables
from brain.extract.clean_table_names import Refused, act, count, undo
from brain.function_assign import _roll_up_entities

SAVED = ("removed_mention", "removed_entity", "removed_entity_alias", "removed_resolve_decision")

TABLES = (
    "mention",
    "entity",
    "entity_alias",
    "entity_vector",
    "entity_function",
    "resolve_decision",
    "relation",
    "chunk",
)


@pytest.fixture(autouse=True)
def _small_and_without_waiting(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    db.execute("TRUNCATE " + ", ".join(f"cmap.{table}" for table in SAVED))
    db.commit()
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


def _departments(db: Any, chunks: list[str]) -> None:
    """Give these passages a department and let the regular job hand it to their names."""
    function_id = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('t2586', 'T2586') "
        "ON CONFLICT (key) DO UPDATE SET name = excluded.name RETURNING id"
    ).fetchone()[0]
    for n, chunk_id in enumerate(chunks):
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight) VALUES (%s, %s, %s)",
            (chunk_id, function_id, 0.5 + n / 100),
        )
    db.commit()
    _department_job(db)


def _department_job(db: Any) -> None:
    db.rollback()
    _roll_up_entities(db)
    db.commit()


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
        for table in TABLES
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
        "UPDATE cmap.entity SET description = 'a number', description_sources = ARRAY[%s]::uuid[], "
        "embedding = (SELECT array_agg(0.5)::vector FROM generate_series(1, 1024)) WHERE id = %s",
        (source_id, goes),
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
    _departments(db, [*skipped[:5], read])
    before = _state(db)
    assert len(before["entity_vector"]) >= 1 and len(before["entity_function"]) >= 2

    rehearsed = act(source_id, rehearse=True)
    assert rehearsed["taken_back"] and rehearsed["parts"] == 1 and rehearsed["mentions"] == 3
    assert _state(db) == before and _saved(db) == [0, 0, 0, 0], "a rehearsal is taken back"

    found = count(source_id)
    assert found["would_remove_at_least"] == 7 and found["names_that_would_go"] == 1
    assert _state(db) == before, "a count writes nothing"

    done = act(source_id)
    assert (done["parts"], done["mentions"], done["names"]) == (3, 7, 1)
    assert done["saved_mentions"] == 7 and done["saved_bytes"] > 0
    _department_job(db)
    after = _state(db)
    assert after["entity_vector"] == [], "deleted with its name"
    assert len(after["entity_function"]) == len(before["entity_function"]) - 1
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
    _department_job(db)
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
        "department chosen": _name(db, "Product", "department chosen"),
        "Kangaroo  Kim": _name(db, "Product", "Kangaroo  Kim"),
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
    _departments(db, [])
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "SELECT %s, id, 1, 'admin' FROM cmap.function WHERE key = 't2586'",
        (stay["department chosen"],),
    )
    db.commit()

    act(source_id, frozenset({"kangaroo kim"}))
    assert set(stay) <= _names(db)
    assert "a foreign shop" not in _names(db)


def test_finding_ids_and_both_keys_of_a_correction_keep_names(db: Any) -> None:
    source_id, skipped, _ = _sales(db)
    found = _name(db, "Person", "reported")
    renamed = _name(db, "Person", "renamed")
    paired = _name(db, "Person", "paired")
    for name, entity in [("reported", found), ("renamed", renamed), ("paired", paired)]:
        _mention(db, skipped[0], "Person", name, entity)
    _alias(db, "Person", "old name", renamed)
    db.execute(
        "INSERT INTO cmap.community (level, title, findings, entity_ids, graph_version) "
        "VALUES (0, 't', %s, '{}', 1)",
        (Json([{"text": "x", "entity_ids": [found], "source_ids": []}]),),
    )
    db.execute(
        "INSERT INTO cmap.correction (target_kind, target_key, action, payload) "
        "VALUES ('entity', 'old name|Person', 'split', %s)",
        (Json({"pair": "paired|Person"}),),
    )
    db.commit()
    assert count(source_id)["names_that_keep_a_last_place"] == 3
    act(source_id)
    assert {"reported", "renamed", "paired"} <= _names(db)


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
    db: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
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
    names = tmp_path / "names.txt"
    names.write_text("\n".join(f"name {n}" for n in range(1000)), encoding="utf-8")
    never = next(iter(clean_table_names.NEVER))
    with pytest.raises(Refused, match="never cleaned"):
        act(never.upper())
    monkeypatch.setattr(sys, "argv", ["x", never, "--act", "--keep-names", str(names)])
    with pytest.raises(SystemExit):
        clean_table_names.main()
    assert "never cleaned" in json.loads(capsys.readouterr().out)["refused"]


@pytest.mark.parametrize("how", [[], ["--rehearse"], ["--act"]])
def test_nothing_runs_without_the_real_list_of_licensed_names(
    how: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    def ran(*_args: Any, **_kw: Any) -> dict[str, Any]:
        raise AssertionError("it ran")

    monkeypatch.setattr(clean_table_names, "act", ran)
    monkeypatch.setattr(clean_table_names, "count", ran)
    names = tmp_path / "names.txt"
    same_name_and_blanks = "Stitch\n\n" * 2000
    for text, says in ((None, "missing"), ("", "0 names"), (same_name_and_blanks, "1 names")):
        given: list[str] = []
        if text is not None:
            names.write_text(text, encoding="utf-8")
            given = ["--keep-names", str(names)]
        monkeypatch.setattr(sys, "argv", ["x", "some-file", *how, *given])
        with pytest.raises(SystemExit):
            clean_table_names.main()
        assert says in json.loads(capsys.readouterr().out)["refused"]


def test_the_undo_needs_no_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(clean_table_names, "undo", lambda _id: {"undone": True})
    monkeypatch.setattr(sys, "argv", ["x", "some-file", "--undo"])
    clean_table_names.main()
    assert json.loads(capsys.readouterr().out)["undone"] is True


def test_a_saved_name_goes_with_its_passage(db: Any) -> None:
    source_id, skipped, _read = _sales(db)
    _mention(db, skipped[0], "Person", "private", _name(db, "Person", "private"))
    db.commit()
    act(source_id)
    assert _saved(db)[:2] == [1, 1]
    db.execute("DELETE FROM cmap.chunk WHERE id = %s", (skipped[0],))
    db.commit()
    assert _saved(db) == [0, 0, 0, 0]


@pytest.mark.parametrize("first", [0, 1])
def test_undo_of_two_files_in_either_order(db: Any, first: int) -> None:
    files = [_sales(db, f"clean-names-two-{n}") for n in (1, 2)]
    name = _name(db, "Customer", "shop")
    other = _name(db, "Customer", "another shop")
    db.execute(
        "UPDATE cmap.entity SET description = 'a shop', description_sources = %s::uuid[] "
        "WHERE id = %s",
        ([source_id for source_id, _s, _r in files], name),
    )
    for n, (_source_id, skipped, read) in enumerate(files):
        _mention(db, skipped[0], "Customer", f"shop {n}", name)
        _alias(db, "Customer", f"shop {n}", name)
        _mention(db, read, "Customer", "another shop", other)
    _alias(db, "Customer", "shop", name)
    db.execute(
        "INSERT INTO cmap.resolve_decision (mention_id, candidate_entity_id, decided_same, reason) "
        "SELECT m.id, e.id, false, 'x' FROM cmap.mention m, cmap.entity e "
        "WHERE m.entity_id <> e.id AND e.entity_type = 'Customer'"
    )
    db.commit()
    before = _state(db)
    for source_id, _skipped, _read in files:
        act(source_id)
    assert "shop" not in _names(db)

    undo(files[first][0])
    halfway = _state(db)
    aliases = {row.split('"normalized_name": "')[1].split('"')[0] for row in halfway["entity_alias"]}
    assert {"shop", f"shop {first}"} <= aliases and f"shop {1 - first}" not in aliases
    # Its own mention's verdict, and those of the two read rows about it.
    assert len(halfway["resolve_decision"]) == 3
    undo(files[1 - first][0])
    assert _state(db) == before
    assert _saved(db) == [0, 0, 0, 0]


def test_undo_waits_for_the_other_files_candidate(db: Any) -> None:
    first, skipped, _ = _sales(db, "decision-first")
    second, other, _ = _sales(db, "decision-second")
    shop = _name(db, "Customer", "shop")
    candidate = _name(db, "Customer", "candidate")
    _mention(db, skipped[0], "Customer", "shop", shop)
    _mention(db, other[0], "Customer", "candidate", candidate)
    db.execute(
        "INSERT INTO cmap.resolve_decision (mention_id, candidate_entity_id, decided_same) "
        "SELECT id, %s, false FROM cmap.mention WHERE entity_id = %s",
        (candidate, shop),
    )
    db.commit()
    before = _state(db)
    act(first)
    act(second)
    undo(first)
    assert _saved(db)[-1] == 1
    undo(second)
    assert _state(db) == before
    assert _saved(db) == [0, 0, 0, 0]


def _named_twice(db: Any, described: bool = True) -> tuple[str, list[str], str]:
    """A name in two skipped rows of a file, spelled in two ways."""
    source_id, skipped, _read = _sales(db)
    name = _name(db, "Person", "secret word")
    db.execute(
        "UPDATE cmap.entity SET description = 'says the secret word', described_at_count = 2, "
        "description_sources = %s::uuid[] WHERE id = %s",
        ([source_id] if described else None, name),
    )
    for chunk_id, spelling in zip(skipped, ("secret word", "plain word"), strict=False):
        _mention(db, chunk_id, "Person", spelling, name)
        _alias(db, "Person", spelling, name)
    db.commit()
    act(source_id)
    assert _saved(db) == [2, 1, 2, 0]
    return source_id, skipped, name


@pytest.mark.parametrize(
    "closing", ["retracted_at = now()", "visibility_scope = 'restricted'"]
)
def test_what_was_saved_from_a_closed_file_is_forgotten(db: Any, closing: str) -> None:
    source_id, _skipped, _name_id = _named_twice(db)
    db.execute(f"UPDATE cmap.source SET {closing} WHERE id = %s", (source_id,))
    db.commit()
    assert _saved(db) == [0, 0, 0, 0]
    for work in (undo, act):
        with pytest.raises(Refused, match="closed or withdrawn"):
            work(source_id)


@pytest.mark.parametrize("change", ["UPDATE cmap.chunk SET text = 'cut'", "DELETE FROM cmap.chunk"])
def test_words_taken_out_of_a_passage_do_not_come_back(db: Any, change: str) -> None:
    source_id, skipped, name = _named_twice(db)
    db.execute(f"{change} WHERE id = %s", (skipped[0],))
    db.commit()
    assert _saved(db) == [1, 1, 1, 0]
    undo(source_id)
    db.rollback()
    assert db.execute(
        "SELECT canonical_name, description, described_at_count FROM cmap.entity WHERE id = %s",
        (name,),
    ).fetchone() == ("plain word", None, 0)
    assert "secret" not in str([_state(db)[t] for t in ("mention", "entity", "entity_alias")])


def test_a_description_without_recorded_files_comes_back_empty(db: Any) -> None:
    source_id, _skipped, name = _named_twice(db, described=False)
    db.execute(
        "INSERT INTO cmap.translation (kind, ref_id, field, lang, text) "
        "VALUES ('entity', %s, 'description', 'zh-CN', 'x')",
        (name,),
    )
    db.commit()
    undo(source_id)
    db.rollback()
    assert db.execute(
        "SELECT canonical_name, description, described_at_count FROM cmap.entity WHERE id = %s",
        (name,),
    ).fetchone() == ("secret word", None, 0)
    assert not db.execute("SELECT 1 FROM cmap.translation WHERE ref_id = %s", (name,)).fetchone()


def test_a_name_a_later_document_brought_back_is_not_doubled(db: Any) -> None:
    source_id, _skipped, _old = _named_twice(db)
    newer = _name(db, "Person", "secret word")
    _alias(db, "Person", "secret word", newer)
    db.commit()
    undo(source_id)
    db.rollback()
    assert db.execute(
        "SELECT DISTINCT m.entity_id::text FROM cmap.mention m WHERE m.entity_type = 'Person'"
    ).fetchall() == [(newer,)]
    assert db.execute(
        "SELECT count(*) FROM cmap.entity WHERE entity_type = 'Person'"
    ).fetchone() == (1,)
    assert _saved(db)[:2] == [0, 0]


def test_it_says_how_often_it_waited(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id, skipped, _read = _sales(db)
    _mention(db, skipped[0], "Person", "a shop", _name(db, "Person", "a shop"))
    db.commit()
    monkeypatch.setattr(clean_table_names, "BUSY", -1)
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 2:
            monkeypatch.setattr(clean_table_names, "BUSY", 1000)

    monkeypatch.setattr(clean_table_names.time, "sleep", nap)
    done = act(source_id)
    assert done["times_it_waited_for_a_busy_database"] == 1
    assert done["seconds_waited_for_a_busy_database"] == 30
    monkeypatch.setattr(clean_table_names, "BUSY", -1)
    monkeypatch.setattr(clean_table_names, "LONGEST_WAIT", -1)
    _mention(db, skipped[1], "Person", "one more", _name(db, "Person", "one more"))
    db.commit()
    with pytest.raises(Refused, match="busy"):
        act(source_id)
