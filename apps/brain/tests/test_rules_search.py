"""The rules' own search: from its small index, and honest when cut (#1920)."""

from __future__ import annotations

import json
from typing import Any

from brain.answer import answer as A
from brain.db import get_pool
from brain.embed import vector_literal
from brain.migrate import SQL_DIR

VECTOR = [1.0] + [0.0] * 1023


def _passage(db: Any, origin: str, text: str) -> tuple[str, str]:
    source = db.execute(
        "INSERT INTO cmap.source (origin, kind, title, sha256, storage_path, bytes) "
        "VALUES (%s, 'text', %s, %s, %s, 1) RETURNING id::text",
        (origin, text, text, text),
    ).fetchone()[0]
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, text, locator, embedding, token_count) "
        "VALUES (%s, 0, %s, %s::jsonb, %s::vector, 2) RETURNING id::text",
        (source, text, json.dumps({"origin": origin}), vector_literal(VECTOR)),
    ).fetchone()[0]
    return source, chunk


def _rules_found() -> list[str]:
    strategies: list[str] = []
    return [
        item["id"]
        for item in A._select_chunks(VECTOR, [], question="rule", strategies=strategies)
        if item.get("origin") == "business_rules"
    ]


def test_rules_come_from_their_index_and_a_withdrawn_one_is_gone_at_once(db: Any) -> None:
    from brain.db import run_sql

    kept_source, kept = _passage(db, "business_rules", "rule kept")
    gone_source, gone = _passage(db, "business_rules", "rule withdrawn")
    _passage(db, "email", "not a rule")
    db.commit()
    run_sql(SQL_DIR / "165_rule_chunk_embedding_index.sql")
    with get_pool().connection() as conn:
        assert A._rules_indexed(conn)
    assert set(_rules_found()) == {kept, gone}

    # Withdrawn, the vector still in the index: the source row alone decides.
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone_source,))
    db.commit()
    assert _rules_found() == [kept]


def test_a_cut_search_is_never_told_as_a_gap_in_the_records() -> None:
    cut = ["vector", "skipped_passages_rules_timeout"]
    assert "DID NOT FINISH" in A._cut_note(cut)
    assert A._cut_note(["vector"]) == ""

    empty = A._dont_know("What happened?", [], "local")
    assert A._say_search_cut(dict(empty))["unknowns"] == [
        "nothing in scope matched the question closely enough"
    ]
    empty["_trace"] = {"strategies_fired": cut}
    warned = A._say_search_cut(empty)
    assert warned["answer_md"] == A.SEARCH_CUT.strip()
    assert warned["unknowns"] == []

    def result(answered: bool, strategies: list[str]) -> dict[str, Any]:
        return {
            "answer_md": A.NOT_FULLY_ANSWERED + "Some background [1].",
            "answered": answered,
            "unknowns": [],
            "context_tokens": 100,
            "_trace": {"strategies_fired": strategies},
        }

    full = result(True, cut) | {"answer_md": "Both points are supported [1]."}
    assert A._say_search_cut(dict(full)) == full  # no gap, so nothing is added

    said = A._say_search_cut(result(True, cut))["answer_md"]
    assert said.startswith(A.SEARCH_CUT) and "records do not" not in said
    assert A._say_search_cut(result(True, ["vector"]))["answer_md"].startswith(
        A.NOT_FULLY_ANSWERED
    )
