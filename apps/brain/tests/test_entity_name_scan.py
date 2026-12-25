"""The names-written-in-the-question lookups read an index and find the same (#1920)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from brain.answer import answer as A
from brain.answer.lexical import (
    NAME_LOOKUP_INDEXES,
    NAME_LOOKUP_MAX_QUESTION,
    NAME_LOOKUP_SQL,
    NAME_SCAN_SQL,
    named_in_question_sql,
)
from brain.db import run_sql
from brain.migrate import SQL_DIR

# The single statement every lookup must agree with.
_WHOLE_TABLE_SQL = (
    "SELECT id FROM cmap.entity WHERE canonical_name <> '' "
    "AND strpos(lower(%s), lower(canonical_name)) > 0"
)
# Past the piece lookup, and past what an index entry holds.
_LONGER_NAME = "Long " * 50 + "Title"
_HUGE_NAME = "Very " * 500 + "Long Name"


def _add(db: psycopg.Connection, names: list[str]) -> dict[str, str]:
    ids = {}
    for name in names:
        ids[name] = str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES ('company', %s) RETURNING id",
                (name,),
            ).fetchone()[0]
        )
    db.commit()
    return ids


def _build() -> None:
    # Start-up leaves CONCURRENTLY files to a background step; build them here.
    for name in (
        "097_entity_name_scan_index.sql",
        "098_entity_long_name_index.sql",
        "143_entity_name_pieces_index.sql",
        "144_entity_name_over_200_index.sql",
    ):
        run_sql(SQL_DIR / name)


def _found(db: psycopg.Connection, parts: tuple[str, str], question: str) -> set[str]:
    rows = db.execute(" UNION ".join(parts), [question] * len(parts)).fetchall()
    return {str(row[0]) for row in rows}


def _agree(db: psycopg.Connection, question: str) -> set[str]:
    expected = {str(row[0]) for row in db.execute(_WHOLE_TABLE_SQL, (question,))}
    assert _found(db, NAME_LOOKUP_SQL, question) == expected
    assert _found(db, NAME_SCAN_SQL, question) == expected
    return expected


def test_names_with_punctuation_are_found(db: psycopg.Connection) -> None:
    ids = _add(db, ["A&B Toys, Inc.", "O'Neil", "50% Off (Kids)", "Wal*Mart", "x.y"])
    _build()
    found = _agree(db, "Did a&b toys, inc. and o'neil ship 50% off (kids) to WAL*MART?")
    assert found == {ids[n] for n in ids if n != "x.y"}


def test_chinese_names_without_spaces_are_found(db: psycopg.Connection) -> None:
    ids = _add(db, ["迪士尼", "士尼", "上海工厂", "宁波"])
    _build()
    found = _agree(db, "请问上海工厂给迪士尼的样品什么时候发货")
    assert found == {ids["迪士尼"], ids["士尼"], ids["上海工厂"]}


def test_a_single_short_word_name_is_found_inside_words_too(
    db: psycopg.Connection,
) -> None:
    ids = _add(db, ["art", "A", "Zed"])
    _build()
    assert _agree(db, "Which parts are late?") == {ids["art"], ids["A"]}


def test_long_names_and_no_match(db: psycopg.Connection) -> None:
    ids = _add(db, ["Acme Corp", "", _LONGER_NAME, _HUGE_NAME])
    _build()
    assert _agree(db, f"Tell me about {_LONGER_NAME.upper()} today") == {ids[_LONGER_NAME]}
    assert _agree(db, f"Tell me about {_HUGE_NAME.upper()} today") == {ids[_HUGE_NAME]}
    assert _agree(db, "Nothing matches here") == set()


def test_each_part_reads_its_index(db: psycopg.Connection) -> None:
    _add(db, ["acme"])
    _build()
    db.execute("SET LOCAL enable_seqscan = off")
    indexes = (
        ("entity_name_pieces_idx", NAME_LOOKUP_SQL[0]),
        ("entity_name_over_200_idx", NAME_LOOKUP_SQL[1]),
        ("entity_name_scan_idx", NAME_SCAN_SQL[0]),
        ("entity_long_name_idx", NAME_SCAN_SQL[1]),
    )
    for index, part in indexes:
        plan = "\n".join(row[0] for row in db.execute("EXPLAIN " + part, ("acme",)))
        assert index in plan
    db.rollback()


def test_the_old_search_stands_in_until_built_and_for_very_long_questions() -> None:
    long_question = "x" * (NAME_LOOKUP_MAX_QUESTION + 1)
    assert named_in_question_sql("short", False) == NAME_SCAN_SQL
    assert named_in_question_sql(long_question, True) == NAME_SCAN_SQL
    assert named_in_question_sql(long_question[:-1], True) == NAME_LOOKUP_SQL


def test_the_answer_uses_the_lookup_once_the_indexes_are_valid(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(db, ["Acme Corp"])
    seen: list[str] = []
    real = A._bounded_rows

    def record(conn: Any, name: str, sql: str, params: Any, **kwargs: Any) -> list[Any]:
        if name != "entity_lexical":
            return real(conn, name, sql, params, **kwargs)
        seen.append(sql)
        conn.execute(sql, params).fetchall()  # an error here must fail the test
        return []

    monkeypatch.setattr(A, "_bounded_rows", record)
    for index in NAME_LOOKUP_INDEXES:  # an earlier test may have built them
        db.execute(f"DROP INDEX IF EXISTS cmap.{index}")
    db.commit()
    vector = [1.0] + [0.0] * 1023
    A._select_entities("What did Acme Corp order?", vector)
    _build()
    A._select_entities("What did Acme Corp order?", vector)

    assert NAME_SCAN_SQL[0] in seen[0]
    assert NAME_LOOKUP_SQL[0] in seen[1]
