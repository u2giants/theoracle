"""A rule-named origin is searched by key and returns what the index walk did (#1920)."""

from __future__ import annotations

from typing import Any

import pytest
from test_answer import _direction
from test_flat import _seed_text

from brain.answer import answer
from brain.embed import vector_literal

QUESTION = "Which shipment rule applies to order PO-7001?"


def _seed(db: Any, tag: str, origin: str, tier: str, theta: float | None) -> None:
    source_id = _seed_text(db, f"Shipment rule for order PO-7001, {tag}.", tag)
    db.execute(
        "UPDATE cmap.source SET origin = %s, ingest_tier = %s WHERE id = %s",
        (origin, tier, source_id),
    )
    if theta is not None:
        db.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
            (vector_literal(_direction(theta)), source_id),
        )
    db.commit()


def _search(db: Any, origins: list[str]) -> tuple[list[str], list[str]]:
    vectors, lexical_hits = answer._select_operational(
        QUESTION,
        vector_literal(_direction(0.0)),
        None,
        False,
        origins,
        db,
        include_general=False,
    )
    db.rollback()
    return (
        [item["id"] for item, _ in vectors],
        [item["id"] for item in lexical_hits],
    )


def test_reading_by_key_finds_exactly_what_the_index_walk_found(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(7):
        _seed(db, f"own{number}", "order_history", "rag_only", 0.1 * number)
    _seed(db, "far", "order_history", "rag_only", 1.5)  # below the floor
    _seed(db, "unembedded", "order_history", "rag_only", None)  # words only
    _seed(db, "plm", "designflow_plm", "rag_only", 0.05)
    _seed(db, "policy", "order_history", "full", 0.0)  # other tier
    _seed(db, "mail", "email", "rag_only", 0.0)  # other origin
    origins = ["order_history", "designflow_plm", "nothing_here"]

    by_key = _search(db, origins)
    monkeypatch.setattr(answer, "OPERATIONAL_EXACT_MAX_PASSAGES", 0)
    by_index = _search(db, origins)

    assert by_key == by_index
    vectors, words = by_key
    assert len(vectors) == answer.OPERATIONAL_CAP + 1  # five of one, one of the other
    assert words
