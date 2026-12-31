"""#1920: the word search over names tests department and evidence name by name."""

from __future__ import annotations

from typing import Any

from test_answer import _seed_functions
from test_hybrid_retrieval import FAR, _chunk, _q, _source

from brain.answer import answer as A
from brain.db import run_sql
from brain.embed import vector_literal
from brain.migrate import SQL_DIR

QUESTION = "Who handles the zephyrline countersignature?"


def _name(db: Any, label: str, function_id: str, chunk_id: str) -> str:
    """A name the words find and the vector does not (it has no embedding)."""
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
        "mention_count, source_count) VALUES ('Process', %s, '', 1, 1) "
        "RETURNING id::text",
        (f"zephyrline {label}",),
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
        (chunk_id, label, label, label, entity_id),
    )
    return entity_id


def test_word_search_keeps_to_the_department_and_to_open_evidence(db: Any) -> None:
    functions = _seed_functions(db)
    open_source = _source(db, "open-names")
    open_chunk = _chunk(db, open_source, "open", theta=FAR)
    closed_source = _source(db, "closed-names")
    closed_chunk = _chunk(db, closed_source, "closed", theta=FAR)
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = ARRAY[gen_random_uuid()] WHERE id = %s",
        (closed_source,),
    )
    ours = _name(db, "ours", functions["licensing"], open_chunk)
    theirs = _name(db, "theirs", functions["logistics"], open_chunk)
    closed = _name(db, "closed", functions["licensing"], closed_chunk)
    db.commit()

    strategies: list[str] = []
    found = A._select_entities(
        QUESTION, _q(), False, [functions["licensing"]], strategies
    )
    names = {item["id"] for item in found}

    assert "entity_lexical" in strategies
    assert ours in names
    assert theirs not in names and closed not in names


def test_renamed_names_are_found_through_the_index(db: Any) -> None:
    run_sql(SQL_DIR / "195_entity_alias_correction_idx.sql")
    functions = _seed_functions(db)
    source = _source(db, "renamed")
    chunk = _chunk(db, source, "renamed", theta=FAR)
    entity_id = _name(db, "renamed", functions["licensing"], chunk)
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
        "VALUES (%s, 'Process', 'old spelling', %s)",
        (entity_id, A._RENAME_ALIAS_SOURCE),
    )
    db.execute(
        "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_q()), entity_id),
    )
    db.commit()

    db.execute("SET LOCAL enable_seqscan = off")
    plan = "\n".join(
        row[0]
        for row in db.execute(
            "EXPLAIN SELECT entity_id FROM cmap.entity_alias "
            f"WHERE source = '{A._RENAME_ALIAS_SOURCE}'"
        ).fetchall()
    )
    db.rollback()

    assert "entity_alias_correction_idx" in plan
