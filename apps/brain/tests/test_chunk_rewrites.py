"""Writing the same value leaves the passage row alone (#1920)."""

from __future__ import annotations

from typing import Any

from conftest import fake_embeddings
from test_flat import _seed_text

from brain.embed import embed_and_store
from brain.intake.business_rules import ORIGIN, mark_commit
from brain.intake.clickup_projection import _evidence_chunk


def _version(db: Any, chunk_id: str) -> str:
    """The row's physical version; any UPDATE changes it."""
    return str(
        db.execute(
            "SELECT ctid::text || '/' || xmin::text FROM cmap.chunk WHERE id = %s",
            (chunk_id,),
        ).fetchone()[0]
    )


def test_unchanged_activity_evidence_is_not_rewritten(db: Any) -> None:
    _, chunk_id = _evidence_chunk(db, "task-1", ["moved to review"])
    db.commit()
    before = _version(db, chunk_id)
    _evidence_chunk(db, "task-1", ["moved to review"])
    db.commit()
    assert _version(db, chunk_id) == before

    _evidence_chunk(db, "task-1", ["moved to review", "approved"])
    db.commit()
    assert _version(db, chunk_id) != before
    text = db.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s", (chunk_id,)
    ).fetchone()[0]
    assert text == "moved to review\napproved"


def test_unchanged_library_commit_is_not_rewritten(db: Any) -> None:
    source_id = _seed_text(db, "a rule", "rules")
    db.execute("UPDATE cmap.source SET origin = %s WHERE id = %s", (ORIGIN, source_id))
    chunk_id = str(
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 1, '{}', 'a rule', 2) RETURNING id",
            (source_id,),
        ).fetchone()[0]
    )
    mark_commit(db, "abc")
    db.commit()
    before = _version(db, chunk_id)
    mark_commit(db, "abc")
    db.commit()
    assert _version(db, chunk_id) == before
    mark_commit(db, "def")
    db.commit()
    assert _version(db, chunk_id) != before


def test_an_unchanged_embedding_is_not_rewritten(monkeypatch: Any, db: Any) -> None:
    fake_embeddings(monkeypatch)
    source_id = _seed_text(db, "a note", "embed")
    ids = [
        str(
            db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, '{}', %s, 2) RETURNING id",
                (source_id, ordinal, f"passage {ordinal}"),
            ).fetchone()[0]
        )
        for ordinal in (1, 2)
    ]
    db.commit()
    pairs = [(ids[0], "passage 1"), (ids[1], "passage 2")]
    for batch in (pairs, pairs[:1]):
        embed_and_store(batch)
        before = [_version(db, chunk_id) for chunk_id in ids]
        db.commit()
        embed_and_store(batch)
        assert [_version(db, chunk_id) for chunk_id in ids] == before
        db.commit()
