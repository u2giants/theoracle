"""Whole-map reads that take their columns from a small index (#1920).

The rows must be those of the reads they replace, also while most of the new
rows are on pages no vacuum has marked all-visible.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_project_blocks import OLD_RELATIONS, _spread_over_blocks

from brain.db import bulk_read, get_pool, index_only_pass
from brain.graph import communities as communities_mod
from brain.graph import project as project_mod
from brain.resolve import bitemporal

OLD_ENTITY_SOURCES = (
    "SELECT DISTINCT m.entity_id::text, ch.source_id::text "
    "FROM cmap.chunk ch JOIN cmap.source s ON s.id = ch.source_id "
    "JOIN cmap.mention m ON m.chunk_id = ch.id "
    "WHERE s.map_eligible = true AND s.retracted_at IS NULL "
    "AND s.visibility_scope = 'workspace' AND m.entity_id IS NOT NULL"
)
OLD_OUT_OF_STEP = (
    "SELECT r.id::text, r.retracted_at IS DISTINCT FROM s.retracted_at, "
    "(r.valid_from IS NULL AND s.effective_date IS NOT NULL) "
    "FROM cmap.relation r JOIN cmap.chunk c ON c.id = r.chunk_id "
    "JOIN cmap.source s ON s.id = c.source_id"
)
INDEX_READS = ("enable_indexscan", "enable_indexonlyscan", "enable_mergejoin")


def _plan(conn: Any, sql: str) -> str:
    return "\n".join(row[0] for row in conn.execute("EXPLAIN " + sql).fetchall())


def _vacuumed_then_changed(db: Any) -> None:
    """Old pages all-visible, then many new and changed rows on pages that are not."""
    _spread_over_blocks(db)
    db.commit()
    db.autocommit = True
    db.execute("VACUUM ANALYZE cmap.chunk, cmap.mention")
    db.autocommit = False
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_id, entity_type, surface_name, "
        "normalized_name, quote) SELECT m.chunk_id, m.entity_id, m.entity_type, "
        "m.surface_name, m.normalized_name, m.quote "
        "FROM cmap.mention m, generate_series(1, 20)"
    )
    db.execute("UPDATE cmap.source SET effective_date = DATE '2026-01-01'")
    db.commit()


def test_index_reads_give_the_same_rows(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _vacuumed_then_changed(db)
    monkeypatch.setattr(project_mod, "pause_job_thread", lambda limit: 0.0)
    old_relations = sorted(map(repr, db.execute(OLD_RELATIONS).fetchall()))
    old_sources: dict[str, set[str]] = {}
    for entity_id, source_id in db.execute(OLD_ENTITY_SOURCES).fetchall():
        old_sources.setdefault(entity_id, set()).add(source_id)
    rows = db.execute(OLD_OUT_OF_STEP).fetchall()
    old_out = (
        sorted(row[0] for row in rows if row[1]),
        sorted(row[0] for row in rows if row[2]),
    )
    db.commit()
    assert old_relations and old_sources and old_out[1]
    with get_pool().connection() as conn:
        # On a test-sized table the planner would not bother with an index.
        conn.execute("SET enable_seqscan = off")
        conn.commit()
        try:
            relations = project_mod._all_relation_rows(conn)
            conn.commit()
            sources = communities_mod._entity_sources(conn)
            conn.commit()
            differing, undated = bitemporal._out_of_step(conn)
            conn.commit()
        finally:
            conn.rollback()
            conn.execute("RESET enable_seqscan")
            conn.commit()
    assert sorted(map(repr, relations)) == old_relations
    assert sources == old_sources
    assert (sorted(differing), sorted(undated)) == old_out


def test_only_the_named_statement_reads_an_index(db: Any) -> None:
    _vacuumed_then_changed(db)
    with get_pool().connection() as conn:
        conn.execute("SET LOCAL enable_seqscan = off")
        with bulk_read(conn):
            before = [conn.execute(f"SHOW {name}").fetchone()[0] for name in INDEX_READS]
            with index_only_pass(conn):
                plan = _plan(conn, OLD_OUT_OF_STEP)
                assert "Index Only Scan using chunk" in plan
                assert "Merge Join" not in plan
            after = [conn.execute(f"SHOW {name}").fetchone()[0] for name in INDEX_READS]
        conn.rollback()
    assert before == after
    assert before[:2] == ["off", "off"]
