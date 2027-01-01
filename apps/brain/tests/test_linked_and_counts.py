"""Linked passages in batches and recounts in batches (#1920)."""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

import pytest

from brain.answer import answer
from brain.read.cleanup import UNSUPPORTED_SQL, drop_orphaned
from brain.resolve import resolve


def _row(chunk: str, distance: float) -> tuple[Any, ...]:
    return (chunk, *[None] * 12, distance)


def test_batches_return_what_one_statement_would(monkeypatch: pytest.MonkeyPatch) -> None:
    sources = [f"s{n:03d}" for n in range(95)]
    seen: list[list[str]] = []

    def rows(conn: Any, name: str, sql: str, params: list[Any], **_: Any) -> list[Any]:
        seen.append(params[1])
        return [_row(f"c-{source}", int(source[1:]) % 37 / 100) for source in params[1]]

    monkeypatch.setattr(answer, "_bounded_rows", rows)
    got = answer._linked_rows(
        None, "sql", ["v", sources, "v"], deadline=time.monotonic() + 30, strategies=[]
    )
    assert [s for batch in seen for s in batch] == sources
    everything = sorted(
        (_row(f"c-{s}", int(s[1:]) % 37 / 100) for s in sources),
        key=lambda row: (row[13], row[0]),
    )
    assert got == everything[: answer.CHUNKS_RESTRICTED]


def test_a_timeout_keeps_what_finished(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger=answer.__name__)
    strategies: list[str] = []
    calls: list[int] = []

    def rows(conn: Any, name: str, sql: str, params: list[Any], **kw: Any) -> list[Any]:
        calls.append(1)
        if len(calls) == 1:
            return [_row("first", 0.1)]
        kw["strategies"].append("skipped_passages_linked_timeout")
        return []

    monkeypatch.setattr(answer, "_bounded_rows", rows)
    got = answer._linked_rows(
        None,
        "sql",
        ["v", [str(n) for n in range(200)], "v"],
        deadline=time.monotonic() + 30,
        strategies=strategies,
    )
    assert got == [_row("first", 0.1)]
    assert len(calls) == 2
    assert strategies == ["skipped_passages_linked_timeout"]
    assert "linked search read 40 of 200 documents" in caplog.text


def test_recount_batches_cover_every_name_once() -> None:
    size = resolve.REFRESH_COUNTS_BATCH
    ids = {f"{n:04d}" for n in range(2 * size + 3)}
    batches = resolve._count_batches(ids)
    assert [len(batch) for batch in batches] == [size, size, 3]
    assert set().union(*batches) == ids
    assert resolve._count_batches(set()) == []


def _mention(db: Any, entity: str) -> str:
    """One mention of ``entity`` in a source of its own; returns the source."""
    sid = str(uuid4())
    db.execute(
        "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes) "
        "VALUES (%s, 'text', 'seed', 'x', %s, 1)",
        (sid, sid),
    )
    db.execute(
        "WITH c AS (INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'seed', 1) RETURNING id) "
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "quote, entity_id) SELECT id, 'System', 'X', 'x', 'seed', %s FROM c",
        (sid, entity),
    )
    return sid




def test_unused_names_go_without_reading_every_mention_of_the_entry(db: Any) -> None:
    """#2586: a common entry with many recorded names stopped the clean-up at the time limit."""
    entity, other = (
        str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES ('System', %s) RETURNING id",
                (name,),
            ).fetchone()[0]
        )
        for name in ("Main", "Other")
    )
    for owner, name in ((entity, "used"), (other, "elsewhere")):
        source = _mention(db, owner)
        db.execute(
            "UPDATE cmap.mention SET entity_type = 'System', normalized_name = %s "
            "WHERE chunk_id IN (SELECT id FROM cmap.chunk WHERE source_id = %s)",
            (name, source),
        )
    for name, origin in (
        ("main", "resolve"),  # its own name
        ("used", "resolve"),
        ("elsewhere", "resolve"),  # only another entry is still called this
        ("unused", "resolve"),
        ("translated", "translation"),
    ):
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
            "VALUES (%s, 'System', %s, %s)",
            (entity, name, origin),
        )
    # What it costs: the mentions are found by name, never through the entry.
    db.execute("SET LOCAL enable_seqscan = off")
    plan = "\n".join(
        row[0] for row in db.execute("EXPLAIN " + UNSUPPORTED_SQL, ([entity],)).fetchall()
    )
    assert "mention_norm_idx" in plan
    assert "mention_entity_chunk_idx" not in plan

    assert drop_orphaned(db, {entity}) == {"entities": 0, "aliases": 2}
    left = db.execute(
        "SELECT normalized_name FROM cmap.entity_alias WHERE entity_id = %s ORDER BY 1", (entity,)
    ).fetchall()
    assert [row[0] for row in left] == ["main", "translated", "used"]
    db.commit()
