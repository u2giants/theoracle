"""The rebuild's loads copy the big tables range by range (#1920).

The rows must be those of the single statement they replace.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from test_project import _entity, _mention, _relation, _seed_approval_map

from brain import questions
from brain.db import get_pool
from brain.graph import project as project_mod

# The two statements as they were before the copies.
OLD_NODES = (
    "WITH live_chunks AS MATERIALIZED ("
    "SELECT ch.id FROM cmap.chunk ch JOIN cmap.source s ON s.id = ch.source_id "
    "WHERE ch.token_count IS DISTINCT FROM -1 "
    "AND s.map_eligible = true AND s.retracted_at IS NULL "
    "AND s.visibility_scope = 'workspace' AND NOT EXISTS ("
    "SELECT 1 FROM cmap.source_version sv "
    "WHERE sv.supersedes_source_id = ch.source_id AND sv.decided_at IS NOT NULL)) "
    "SELECT e.id::text FROM cmap.entity e WHERE e.id IN ("
    "SELECT m.entity_id FROM live_chunks lc "
    "JOIN cmap.mention m ON m.chunk_id = lc.id "
    "WHERE m.entity_id IS NOT NULL) ORDER BY e.id"
)
OLD_RELATIONS = (
    "SELECT fm.entity_id, tm.entity_id, r.rel_type, ch.source_id, r.description, "
    "r.stance, r.confidence, r.quote, r.chunk_id, s.source_role, s.authority_tier, "
    "s.effective_date, s.origin, s.kind "
    "FROM cmap.relation r "
    "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
    "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
    "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
    "JOIN cmap.source s ON s.id = ch.source_id "
    "WHERE fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
    "AND s.map_eligible = true AND s.retracted_at IS NULL "
    "AND s.visibility_scope = 'workspace' AND r.status = 'current' "
    "AND r.valid_to IS NULL AND r.retracted_at IS NULL"
)


def _spread_over_blocks(db: Any) -> None:
    """Grow the chunk and mention heaps past several blocks, with more edges."""
    _seed_approval_map(db)
    source = str(db.execute("SELECT id FROM cmap.source LIMIT 1").fetchone()[0])
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, text, locator, token_count) "
        "SELECT %s, 1000 + n, repeat('x', 900), '{}'::jsonb, 10 "
        "FROM generate_series(1, 60) n",
        (source,),
    )
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote) SELECT c.id, 'Step', 'filler', 'filler', "
        "repeat('y', 900) FROM cmap.chunk c WHERE c.ordinal >= 1000"
    )
    db.commit()
    a = _entity(db, "Step", "late step", mentions=1, sources=1)
    b = _entity(db, "System", "late system", mentions=1, sources=1)
    from_mention = _mention(db, source, "Step", "late step", a)
    to_mention = _mention(db, source, "System", "late system", b)
    _relation(db, source, from_mention, to_mention, "USES", "uses it")


def test_copied_ranges_give_the_rows_of_the_single_statement(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spread_over_blocks(db)
    blocks = db.execute(
        "SELECT pg_relation_size('cmap.chunk') / 8192, "
        "pg_relation_size('cmap.mention') / 8192"
    ).fetchone()
    assert min(blocks) > 3
    monkeypatch.setattr(project_mod, "LOAD_BLOCKS", 2)
    pauses: list[float | None] = []
    monkeypatch.setattr(
        project_mod, "pause_job_thread", lambda limit: pauses.append(limit) or 0.0
    )
    old_nodes = [row[0] for row in db.execute(OLD_NODES).fetchall()]
    old_relations = sorted(map(repr, db.execute(OLD_RELATIONS).fetchall()))
    db.commit()
    with get_pool().connection() as conn:
        nodes = project_mod._load_entities(conn)
        conn.commit()
        # The chunk heap was copied in several ranges, not in one.
        assert len(pauses) > project_mod.LOAD_ID_RANGES + 3
        relations = project_mod._all_relation_rows(conn)
        conn.commit()
        # The temporary tables do not outlive the load.
        again = project_mod._all_relation_rows(conn)
        conn.commit()
    assert [node["id"] for node in nodes] == old_nodes
    assert sorted(map(repr, relations)) == old_relations == sorted(map(repr, again))
    assert len(old_nodes) == 5


def test_edges_do_not_follow_row_order(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spread_over_blocks(db)
    with get_pool().connection() as conn:
        rows = project_mod._all_relation_rows(conn)
        conn.commit()
        forward = project_mod._load_edges(conn)
        conn.commit()
        monkeypatch.setattr(
            project_mod, "_all_relation_rows", lambda _conn: rows[::-1]
        )
        assert project_mod._load_edges(conn) == forward
        conn.commit()


def test_a_load_stops_before_it_fills_the_disk(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_approval_map(db)
    monkeypatch.setattr(project_mod, "LOAD_MAX_TEMP_BYTES", 1)
    with get_pool().connection() as conn:
        with pytest.raises(project_mod.ProjectionError, match="over the limit"):
            project_mod._all_relation_rows(conn)
        conn.rollback()
        # Nothing is left behind, so the next rebuild starts clean.
        assert conn.execute("SELECT to_regclass('load_mention')").fetchone()[0] is None
        conn.commit()


def test_a_load_stops_waiting_at_its_limit() -> None:
    waited: list[float] = []

    def job() -> None:
        waited.append(questions.pause_job_thread(0.2))
        waited.append(questions.pause_job_thread(0.0))

    with questions.answering():
        thread = threading.Thread(target=job, name="brain-test", daemon=True)
        thread.start()
        thread.join(timeout=20)
    assert not thread.is_alive()
    assert waited[0] >= 0.2
    assert waited[1] < 0.2
