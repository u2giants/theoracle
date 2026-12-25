"""relation_fact keeps each relation's fact key, so the recompute stays exact (#1920)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from test_flat import _seed_text

from brain import versions
from brain.config import get_settings
from brain.db import run_sql
from brain.migrate import SQL_DIR, refresh_relation_status
from brain.versions import recompute_relation_status

# The three values as they were read before: straight from mention and chunk.
_DERIVED = (
    "SELECT r.id AS relation_id, "
    "COALESCE(fm.entity_id::text, fm.normalized_name || '|' || fm.entity_type) AS from_key, "
    "COALESCE(tm.entity_id::text, tm.normalized_name || '|' || tm.entity_type) AS to_key, "
    "ch.source_id FROM cmap.relation r "
    "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
    "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
    "JOIN cmap.chunk ch ON ch.id = r.chunk_id"
)
_FULL_VERDICT = (
    "WITH fact AS (SELECT d.*, r.rel_type FROM (" + _DERIVED + ") d "
    "JOIN cmap.relation r ON r.id = d.relation_id), "
    "verdict AS (SELECT from_key, to_key, rel_type, CASE WHEN bool_and(source_id IN "
    "(SELECT supersedes_source_id FROM cmap.source_version WHERE decided_at IS NOT NULL)) "
    "THEN 'superseded' ELSE 'current' END AS status FROM fact "
    "GROUP BY from_key, to_key, rel_type) "
    "SELECT f.relation_id, v.status FROM fact f "
    "JOIN verdict v USING (from_key, to_key, rel_type)"
)


def _one(db: Any, sql: str, *params: Any) -> str:
    return str(db.execute(sql, params).fetchone()[0])


def _chunk(db: Any, source_id: str, ordinal: int) -> str:
    return _one(
        db,
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, %s, '{}', 'fact', 1) RETURNING id",
        source_id,
        ordinal,
    )


def _mention(db: Any, chunk_id: str, name: str, entity_id: str | None) -> str:
    return _one(
        db,
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "VALUES (%s, 'Rule', %s, %s, 'fact', %s) RETURNING id",
        chunk_id,
        name,
        name,
        entity_id,
    )


def _relation(db: Any, chunk_id: str, first: str, second: str) -> str:
    return _one(
        db,
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
        "rel_type, description, stance, confidence, quote) "
        "VALUES (%s, %s, %s, 'APPLIES_TO', 'd', 'policy', 0.9, 'fact') RETURNING id",
        chunk_id,
        first,
        second,
    )


def _check(db: Any) -> dict[str, str]:
    """After a recompute the table and the statuses match the sources."""
    recompute_relation_status(db)
    kept = db.execute(
        "SELECT relation_id, from_key, to_key, source_id FROM cmap.relation_fact"
    ).fetchall()
    assert sorted(kept) == sorted(db.execute(_DERIVED).fetchall())
    stored = db.execute("SELECT id, status FROM cmap.relation").fetchall()
    assert sorted(stored) == sorted(db.execute(_FULL_VERDICT).fetchall())
    db.commit()
    return {str(rel_id): status for rel_id, status in stored}


def test_every_change_keeps_the_table_and_the_statuses_exact(db: Any) -> None:
    old = _seed_text(db, "the old rule", "old")
    new = _seed_text(db, "the new rule", "new")
    rule, process, other = (
        _one(
            db,
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Rule', %s) RETURNING id",
            name,
        )
        for name in ("Rule A", "Process B", "Rule C")
    )
    old_chunk, new_chunk = _chunk(db, old, 1), _chunk(db, new, 1)
    old_from = _mention(db, old_chunk, "rule a", rule)
    old_to = _mention(db, old_chunk, "process b", process)
    new_from = _mention(db, new_chunk, "rule a", rule)
    new_to = _mention(db, new_chunk, "process b", None)  # not resolved yet
    old_rel = _relation(db, old_chunk, old_from, old_to)
    new_rel = _relation(db, new_chunk, new_from, new_to)
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, "
        "decided_at) VALUES (%s, %s, 'admin', now())",
        (new, old),
    )
    db.commit()
    assert _check(db)[old_rel] == "superseded"  # the live fact has another key

    # Resolution gives the live mention the same entity: one fact, still alive.
    db.execute("UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (process, new_to))
    assert _check(db)[old_rel] == "current"
    # Re-merged elsewhere, back to unresolved, then renamed.
    db.execute("UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (other, new_to))
    assert _check(db)[old_rel] == "superseded"
    db.execute("UPDATE cmap.mention SET entity_id = NULL WHERE id = %s", (new_to,))
    _check(db)
    db.execute(
        "UPDATE cmap.mention SET normalized_name = 'renamed' WHERE id = %s", (new_to,)
    )
    _check(db)
    # The relation is pointed at another mention, then moved to another chunk.
    db.execute(
        "UPDATE cmap.relation SET to_mention_id = %s WHERE id = %s", (old_to, new_rel)
    )
    assert _check(db)[old_rel] == "current"
    db.execute(
        "UPDATE cmap.relation SET chunk_id = %s WHERE id = %s", (old_chunk, new_rel)
    )
    assert _check(db)[old_rel] == "superseded"
    # The chunk moves to another source.
    db.execute(
        "UPDATE cmap.chunk SET source_id = %s, ordinal = 2 WHERE id = %s",
        (new, old_chunk),
    )
    assert _check(db)[old_rel] == "current"
    # Rows disappear through the cascades.
    db.execute("DELETE FROM cmap.mention WHERE id = %s", (old_from,))
    assert old_rel not in _check(db)

    # An existing database, and a bulk change: everything is read again.
    db.execute("DELETE FROM cmap.relation_fact")
    db.commit()
    run_sql(SQL_DIR / "113_relation_fact.sql")  # start-up creates, never fills
    assert not db.execute("SELECT 1 FROM cmap.relation_fact").fetchone()
    db.commit()
    refresh_relation_status()
    _check(db)


@pytest.mark.parametrize("bulk_rows", [0, 50_000])
def test_relation_writer_and_rekey_run_at_once(
    db: Any, monkeypatch: pytest.MonkeyPatch, bulk_rows: int
) -> None:
    """#1920: neither waits for the other, and the next recompute is exact."""
    monkeypatch.setattr(versions, "_BULK_REFRESH_ROWS", bulk_rows)
    source = _seed_text(db, "a rule", "race")
    chunk = _chunk(db, source, 1)
    first = _mention(db, chunk, "one", None)
    second = _mention(db, chunk, "two", None)
    _relation(db, chunk, second, first)
    db.commit()
    _check(db)
    url = get_settings().database_url
    with psycopg.connect(url) as writer, psycopg.connect(url) as resolver:
        for conn in (writer, resolver):
            conn.execute("SET lock_timeout = '1s'")
        _relation(writer, chunk, first, second)  # not committed yet
        rename = "UPDATE cmap.mention SET normalized_name = %s WHERE id = %s"
        resolver.execute(rename, ("three", second))
        _relation(writer, chunk, second, second)
        resolver.execute(rename, ("four", first))
        recompute_relation_status(db)  # runs beside both, sees neither
        db.commit()
        resolver.commit()
        recompute_relation_status(db)  # the writer's rows are still to come
        db.commit()
        writer.commit()
    _check(db)
    assert not db.execute("SELECT 1 FROM cmap.relation_fact_dirty").fetchone()


# The stale list as it was read before: every mark id passed as one array.
_STALE_BY_ARRAY = (
    "SELECT r.id FROM cmap.relation r WHERE NOT EXISTS ("
    "SELECT 1 FROM cmap.relation_fact f WHERE f.relation_id = r.id) "
    "UNION SELECT r.id FROM cmap.relation_fact_dirty d "
    "JOIN cmap.relation r ON r.id = d.relation_id WHERE d.id = ANY(%(marks)s) "
    "UNION SELECT r.id FROM cmap.relation_fact_dirty d "
    "JOIN cmap.relation r ON r.from_mention_id = d.mention_id "
    "WHERE d.id = ANY(%(marks)s) "
    "UNION SELECT r.id FROM cmap.relation_fact_dirty d "
    "JOIN cmap.relation r ON r.to_mention_id = d.mention_id "
    "WHERE d.id = ANY(%(marks)s) "
    "UNION SELECT r.id FROM cmap.relation_fact_dirty d "
    "JOIN cmap.relation r ON r.chunk_id = d.chunk_id WHERE d.id = ANY(%(marks)s)"
)


def test_joined_marks_find_the_same_stale_relations(db: Any) -> None:
    """#1920: all three kinds of mark, repeats and marks of rows that are gone."""
    source = _seed_text(db, "a rule", "marks")
    chunks = [_chunk(db, source, n) for n in (1, 2, 3, 4)]
    relations, mentions = [], []
    for number, chunk in enumerate(chunks):
        first = _mention(db, chunk, f"from {number}", None)
        second = _mention(db, chunk, f"to {number}", None)
        mentions.append((first, second))
        relations.append(_relation(db, chunk, first, second))
    _relation(db, chunks[0], mentions[0][0], mentions[0][1])  # never marked
    db.commit()
    _check(db)
    new_relation = _relation(db, chunks[3], mentions[3][1], mentions[3][0])
    gone = "00000000-0000-0000-0000-000000000000"
    for column, value in (
        ("relation_id", relations[0]),
        ("mention_id", mentions[1][0]),  # a from side
        ("mention_id", mentions[2][1]),  # a to side
        ("mention_id", mentions[2][1]),  # twice
        ("mention_id", gone),
        ("chunk_id", chunks[3]),
        ("chunk_id", gone),
    ):
        db.execute(
            f"INSERT INTO cmap.relation_fact_dirty ({column}) VALUES (%s)", (value,)
        )
    marks = [r[0] for r in db.execute("SELECT id FROM cmap.relation_fact_dirty")]
    expected = {r[0] for r in db.execute(_STALE_BY_ARRAY, {"marks": marks})}
    assert len(expected) == 5 and new_relation in {str(i) for i in expected}

    versions._refresh_relation_fact(db)

    assert {r[0] for r in db.execute("SELECT id FROM relation_fact_stale")} == expected
    assert not db.execute("SELECT 1 FROM cmap.relation_fact_dirty").fetchone()
    db.commit()
    _check(db)
