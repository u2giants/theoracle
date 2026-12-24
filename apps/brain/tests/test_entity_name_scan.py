"""The names-written-in-the-question lookup reads an index and finds the same (#1920)."""

from __future__ import annotations

import psycopg

from brain.answer.lexical import NAMED_IN_QUESTION_SQL
from brain.db import run_sql
from brain.migrate import SQL_DIR

# The single statement the two indexed parts replaced.
_WHOLE_TABLE_SQL = (
    "SELECT id FROM cmap.entity WHERE canonical_name <> '' "
    "AND strpos(lower(%s), lower(canonical_name)) > 0"
)


def test_the_indexed_parts_find_exactly_what_the_whole_table_read_found(
    db: psycopg.Connection,
) -> None:
    long_name = "Very " * 500 + "Long Name"  # past what an index entry holds
    names = ["Acme Corp", "acme", "Corp", "迪士尼", "Zed Works", "art", "", long_name]
    for name in names:
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES ('company', %s)",
            (name,),
        )
    db.commit()
    # Start-up leaves CONCURRENTLY files to a background step; build them here.
    run_sql(SQL_DIR / "097_entity_name_scan_index.sql")
    run_sql(SQL_DIR / "098_entity_long_name_index.sql")
    for question in (
        "What did ACME CORP and 迪士尼 decide about the departments?",
        f"Tell me about {long_name.upper()} today",
        "Nothing matches here",
    ):
        expected = {row[0] for row in db.execute(_WHOLE_TABLE_SQL, (question,))}
        found = db.execute(
            " UNION ".join(NAMED_IN_QUESTION_SQL),
            [question] * len(NAMED_IN_QUESTION_SQL),
        ).fetchall()
        assert {row[0] for row in found} == expected

    db.execute("SET LOCAL enable_seqscan = off")
    db.execute("SET LOCAL enable_bitmapscan = off")
    plans = [
        "\n".join(row[0] for row in db.execute("EXPLAIN " + part, ("acme",)))
        for part in NAMED_IN_QUESTION_SQL
    ]
    assert "Index Only Scan using entity_name_scan_idx" in plans[0]
    assert "entity_long_name_idx" in plans[1]
    db.rollback()
