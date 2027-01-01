"""Records searched through the small passage index, and common codes (#1920)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from test_answer import _direction, _seed_functions, _seed_text

from brain import passage_index
from brain.answer import answer as A
from brain.embed import vector_literal

ALICE = "11111111-1111-4111-8111-111111111111"
QUESTION = "Which shipment rule applies to order PO-7001?"


@pytest.fixture(autouse=True)
def _tables(db: Any) -> Iterator[None]:
    """Empty search tables with the one-time fill marked done."""
    db.execute("TRUNCATE cmap.passage_signature, cmap.passage_vector, cmap.chunk_passage")
    db.execute("UPDATE cmap.passage_backfill SET done_at = now()")
    db.commit()
    yield
    db.rollback()
    db.execute("UPDATE cmap.passage_backfill SET done_at = NULL")
    db.commit()


def _passage(db: Any, tag: str, theta: float = 0.0, text: str = "", **source: Any) -> str:
    """One embedded search-only record; returns its passage id."""
    source_id = _seed_text(db, text or f"Shipment rule for order PO-7001, {tag}.", tag)
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
        (vector_literal(_direction(theta)), source_id),
    )
    for column, value in {"ingest_tier": "rag_only", **source}.items():
        db.execute(f"UPDATE cmap.source SET {column} = %s WHERE id = %s", (value, source_id))
    db.commit()
    return str(
        db.execute("SELECT id FROM cmap.chunk WHERE source_id = %s", (source_id,)).fetchone()[0]
    )


def _search(
    db: Any,
    functions: list[str] | None = None,
    employee: str | None = None,
    origins: tuple[str, ...] = (),
    question: str = QUESTION,
) -> tuple[set[str], set[str]]:
    """Records found by meaning and by words, through the small index."""
    strategies: list[str] = []
    token = A._EMPLOYEE_ID.set(employee)
    try:
        vectors, words = A._select_operational(
            question,
            vector_literal(_direction(0.0)),
            functions,
            False,
            list(origins),
            db,
            include_general=not origins,
            strategies=strategies,
            by_text=_direction(0.0),
        )
    finally:
        A._EMPLOYEE_ID.reset(token)
        db.rollback()
    assert not [note for note in strategies if note.startswith("skipped_")]
    return {item["id"] for item, _ in vectors}, {item["id"] for item in words}


def test_records_are_found_and_ordinary_passages_are_not(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _passage(db, "record", 0.1)
    ordinary = _passage(db, "ordinary", 0.0, ingest_tier="full")
    used: list[bool] = []
    real = passage_index.search
    monkeypatch.setattr(
        passage_index,
        "search",
        lambda *args, **kwargs: used.append(kwargs["records"]) or real(*args, **kwargs),
    )

    meaning, words = _search(db)

    assert used == [True]  # through the small index, not the vector walk

    assert meaning == {record}
    assert words == {record}
    assert ordinary not in meaning | words


def test_a_named_systems_records_are_searched_for_a_rare_code(db: Any) -> None:
    """The origin filter has a value of its own; counting the code must get it too."""
    record = _passage(db, "named", 0.1, origin="coldlion")
    _passage(db, "elsewhere", 0.0, origin="clickup")

    two_codes = "Which MG06 does order PO-7001 have?"
    assert _search(db, origins=("coldlion",), question=two_codes) == ({record}, {record})


def test_a_record_someone_may_not_see_is_never_returned(db: Any) -> None:
    public = _passage(db, "public", 0.1)
    private = _passage(
        db, "private", 0.0, visibility_scope="restricted", allowed_employee_ids=[ALICE]
    )

    assert _search(db) == ({public}, {public})
    assert _search(db, employee=ALICE) == ({public, private}, {public, private})


def test_another_departments_record_is_never_returned(db: Any) -> None:
    functions = _seed_functions(db)
    mine = _passage(db, "mine", 0.1)
    theirs = _passage(db, "theirs", 0.0)
    for chunk, key in ((mine, "licensing"), (theirs, "logistics")):
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.9, 'auto')",
            (chunk, functions[key]),
        )
    db.commit()

    assert _search(db, [functions["licensing"]]) == ({mine}, {mine})


def test_a_superseded_or_retracted_record_is_never_returned(db: Any) -> None:
    current = _passage(db, "current", 0.2)
    old = _passage(db, "old", 0.0)
    gone = _passage(db, "gone", 0.05)
    source = "SELECT source_id FROM cmap.chunk WHERE id = %s"
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        f"VALUES (({source}), ({source}), 'admin', now())",
        (current, old),
    )
    db.execute(f"UPDATE cmap.source SET retracted_at = now() WHERE id = ({source})", (gone,))
    db.commit()

    assert _search(db) == ({current}, {current})


def test_a_copy_someone_may_not_see_does_not_lend_its_text(db: Any) -> None:
    """The same words in a private and a public record: only the public one returns."""
    text = "Shipment rule for order PO-7001."
    public = _passage(db, "copy-public", 0.0, text=text)
    _passage(
        db,
        "copy-private",
        0.0,
        text=text,
        visibility_scope="restricted",
        allowed_employee_ids=[ALICE],
    )

    assert _search(db) == ({public}, {public})


def _codes_searched(
    db: Any, question: str, monkeypatch: pytest.MonkeyPatch, employee: str | None = None
) -> list[str]:
    """The codes that got a search of their own."""
    searched: list[str] = []
    real = A._bounded_rows

    def watch(conn: Any, name: str, sql: str, params: Any, **kwargs: Any) -> list[Any]:
        if name == "lexical_simple":
            searched.extend(p for p in params if isinstance(p, str) and p[-1:].isdigit() and p != ALICE)
        return real(conn, name, sql, params, **kwargs)

    monkeypatch.setattr(A, "_bounded_rows", watch)
    monkeypatch.setattr(A, "LEXICAL_COMMON_CODE", 2)
    superseded, where, params = A._retrieval_filters(False, None, employee)
    A._lexical_arms(db, question, superseded, where, params, vec=vector_literal(_direction(0.0)))
    db.rollback()
    return sorted(set(searched))


def test_a_common_code_is_dropped_only_beside_a_rarer_one(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(4):
        _passage(db, f"label{number}", text=f"MG06 field, row {number}.", ingest_tier="full")
    _passage(db, "item", text="Item ZZ9ITEM01 carries MG06.", ingest_tier="full")

    both = "Which MG06 does ZZ9ITEM01 have?"
    assert _codes_searched(db, both, monkeypatch) == ["zz9item01"]
    assert _codes_searched(db, "What is MG06?", monkeypatch) == ["mg06"]
    # A number nothing holds is not a rarer record to lead with.
    unknown = "Which MG06 does QQ1NONE99 have?"
    assert _codes_searched(db, unknown, monkeypatch) == ["mg06", "qq1none99"]


def test_a_rarer_code_the_person_may_not_see_takes_no_search_away(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(4):
        _passage(db, f"label{number}", text=f"MG06 field, row {number}.", ingest_tier="full")
    _passage(
        db,
        "hidden",
        text="Item ZZ9HIDE01 carries MG06.",
        ingest_tier="full",
        visibility_scope="restricted",
        allowed_employee_ids=[ALICE],
    )
    gone = _passage(db, "gone", text="Item ZZ9GONE01 carries MG06.", ingest_tier="full")
    db.execute(
        "UPDATE cmap.source SET retracted_at = now() "
        "WHERE id = (SELECT source_id FROM cmap.chunk WHERE id = %s)",
        (gone,),
    )
    db.commit()

    hidden = "Which MG06 does ZZ9HIDE01 have?"
    assert _codes_searched(db, hidden, monkeypatch) == ["mg06", "zz9hide01"]
    assert _codes_searched(db, hidden, monkeypatch, employee=ALICE) == ["zz9hide01"]
    withdrawn = "Which MG06 does ZZ9GONE01 have?"
    assert _codes_searched(db, withdrawn, monkeypatch) == ["mg06", "zz9gone01"]


@pytest.mark.parametrize("tier", ["full", "rag_only"])
def test_chinese_words_are_found_among_the_closest_texts(
    db: Any, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    record = _passage(db, "chinese", text="大货下单之前样品确认。", ingest_tier=tier)
    _passage(db, "other", 0.1, text="Deposit first, then ship.", ingest_tier=tier)
    columns: list[str] = []
    real = passage_index.matching
    monkeypatch.setattr(
        passage_index,
        "matching",
        lambda *args, **kwargs: columns.append(kwargs["word_column"]) or real(*args, **kwargs),
    )
    superseded, where, params = A._retrieval_filters(False, None, None)

    hits, _ = A._lexical_arms(
        db,
        "大货下单之前要确认什么？",
        superseded,
        where,
        params,
        extra_where="" if tier == "full" else " AND s.ingest_tier = 'rag_only'",
        vec=vector_literal(_direction(0.0)),
        by_text=_direction(0.0),
        records=None if tier == "full" else "",
    )
    db.rollback()

    assert columns == ["fts_simple"]  # the small index, not the vector walk
    assert [hit["id"] for hit in hits] == [record]


def test_a_common_code_alone_is_found_through_the_small_index(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = {_passage(db, f"label{n}", text=f"MG06 field, row {n}.") for n in range(4)}
    monkeypatch.setattr(A, "LEXICAL_COMMON_CODE", 2)
    superseded, where, params = A._retrieval_filters(False, None, None)

    hits, _ = A._lexical_arms(
        db,
        "What is MG06?",
        superseded,
        where,
        params,
        extra_where=" AND s.ingest_tier = 'rag_only'",
        vec=vector_literal(_direction(0.0)),
        by_text=_direction(0.0),
        scoped=True,
        records="",
    )
    db.rollback()

    assert {hit["id"] for hit in hits} == held


def test_common_code_outside_the_closest_texts_is_still_found(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(passage_index, "CANDIDATES", 1)
    monkeypatch.setattr(A, "LEXICAL_COMMON_CODE", 1)
    closest = _passage(db, "near", text="Shipment instructions.")
    matches = {
        _passage(db, f"far{n}", 3.0, text=f"MG06 field, row {n}.") for n in range(2)
    }

    meaning, words = _search(db, question="MG06")

    assert meaning == {closest}
    assert words == matches


def test_only_searchable_holders_make_a_code_common(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(2):
        _passage(db, f"public{n}", text=f"ZZ9ITEM01 row {n}", ingest_tier="full")
    _passage(
        db,
        "restricted",
        text="ZZ9ITEM01 hidden",
        ingest_tier="full",
        visibility_scope="restricted",
        allowed_employee_ids=[ALICE],
    )
    _passage(db, "record", text="ZZ9ITEM01 elsewhere")
    for n in range(3):
        _passage(db, f"label{n}", text=f"MG06 row {n}", ingest_tier="full")

    assert _codes_searched(db, "MG06 ZZ9ITEM01", monkeypatch) == ["zz9item01"]
