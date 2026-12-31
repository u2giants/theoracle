"""#1920: a spelling in the question counts only for a name of the department."""

from __future__ import annotations

from typing import Any

from test_answer import _seed_functions
from test_hybrid_retrieval import FAR, _chunk, _q, _source

from brain.answer import answer as A


def _spelled(db: Any, label: str, function_id: str, chunk_id: str) -> str:
    """A name only its other spelling finds: no vector, no words of the question."""
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
        "mention_count, source_count) VALUES ('Process', %s, '', 1, 1) "
        "RETURNING id::text",
        (f"quietname {label}",),
    ).fetchone()
    entity_id = str(row[0])
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
        "VALUES (%s, %s, 0.9)",
        (entity_id, function_id),
    )
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) VALUES (%s, 'Process', %s, %s, %s, %s)",
        (chunk_id, f"zq{label}", f"zq{label}", label, entity_id),
    )
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'Process', %s, 'resolve')",
        (entity_id, f"zq{label}"),
    )
    return entity_id


def test_other_spelling_keeps_to_the_department(db: Any) -> None:
    functions = _seed_functions(db)
    source = _source(db, "spellings")
    chunk = _chunk(db, source, "spelled", theta=FAR)
    ours = _spelled(db, "ours", functions["licensing"], chunk)
    theirs = _spelled(db, "theirs", functions["logistics"], chunk)
    db.commit()

    found = A._select_entities(
        "What are zqours and zqtheirs?", _q(), False, [functions["licensing"]]
    )
    names = {item["id"] for item in found}

    assert ours in names
    assert theirs not in names
