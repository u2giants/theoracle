"""A withdrawn copy's facts stay on the Map (#520). Every name here is invented."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from conftest import fake_embeddings

from brain.intake import old_copies
from brain.intake.moved_facts import NOTE
from brain.intake.retract import retract_or_delete_source_data
from brain.reembed import handle_reembed

RULE = "Use only the round head on the small clock."
CODE = "Item AB12 has quote number 7731."


def _source(db: Any, *passages: str) -> str:
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "read_state, map_eligible) "
        "VALUES ('transcript', 't', 'x', %s, 1, 'email', 'read', true) RETURNING id::text",
        (uuid4().hex,),
    ).fetchone()[0]
    for ordinal, text in enumerate(passages):
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, '{}', %s, 1)",
            (source_id, ordinal, text),
        )
    return source_id


def _fact(db: Any, source_id: str, names: tuple[str, str], quote: str) -> None:
    passage = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal LIMIT 1", (source_id,)
    ).fetchone()[0]
    ends = [
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
            "quote) VALUES (%s, 'Product', %s, %s, 'only in the old copy') RETURNING id",
            (passage, name, name),
        ).fetchone()[0]
        for name in names
    ]
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
        "description, stance, confidence, quote) "
        "VALUES (%s, %s, %s, 'APPLIES_TO', 'd', 'policy', 0.9, %s)",
        (passage, *ends, quote),
    )


def _facts(db: Any, source_id: str) -> list[tuple[Any, ...]]:
    """Name, name, quote and passage number of every fact of one source."""
    return db.execute(
        "SELECT f.normalized_name, t.normalized_name, r.quote, c.ordinal "
        "FROM cmap.relation r JOIN cmap.chunk c ON c.id = r.chunk_id "
        "JOIN cmap.mention f ON f.id = r.from_mention_id "
        "JOIN cmap.mention t ON t.id = r.to_mention_id "
        "WHERE c.source_id = %s ORDER BY 1, 2",
        (source_id,),
    ).fetchall()


def _names(db: Any, source_id: str) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE c.source_id = %s",
        (source_id,),
    ).fetchone()[0]


@pytest.fixture()
def pair(db: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An old copy, the conversation that covers it, and how to withdraw the copy."""
    old = _source(db, f"{RULE} {CODE}")
    new = _source(db, "Hello.", CODE, f"{RULE} {CODE}")
    monkeypatch.setattr(old_copies, "_still_there", lambda *_a: True)
    monkeypatch.setattr(old_copies, "covering", lambda *_a: {old: new})
    yield old, new, lambda: old_copies._withdraw(db, old)
    db.rollback()


def test_a_fact_the_cover_lacks_moves_and_a_known_one_does_not(db: Any, pair: Any) -> None:
    old, new, withdraw = pair
    _fact(db, old, ("round head", "small clock"), RULE)
    _fact(db, old, ("ab12", "7731"), CODE)
    _fact(db, new, ("round head", "small clock"), "said in other words")
    assert withdraw() == "withdrawn"
    # In the first passage with the quote; the fact it had stays the only one.
    assert _facts(db, new) == [
        ("ab12", "7731", CODE, 1),
        ("round head", "small clock", "said in other words", 0),
    ]
    # One conversation, one source: the copy no longer counts.
    counted = db.execute(
        "SELECT count(DISTINCT s.id) FROM cmap.relation r "
        "JOIN cmap.chunk c ON c.id = r.chunk_id JOIN cmap.source s ON s.id = c.source_id "
        "WHERE r.quote = %s AND s.id = ANY(%s::uuid[]) "
        "AND s.retracted_at IS NULL AND r.retracted_at IS NULL",
        (CODE, [old, new]),
    )
    assert counted.fetchone()[0] == 1
    # The name's own quote is not in the new passage, so the fact's quote stands for it.
    quotes = db.execute(
        "SELECT DISTINCT m.quote FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE c.source_id = %s AND m.normalized_name = 'ab12'",
        (new,),
    )
    assert quotes.fetchall() == [(CODE,)]


def test_a_fact_with_no_single_passage_keeps_the_copy(db: Any, pair: Any) -> None:
    old, new, withdraw = pair
    _fact(db, old, ("ab12", "7731"), CODE)
    _fact(db, old, ("round head", "7731"), f"{CODE} {RULE}")  # runs over two passages
    assert withdraw() == "fact_without_a_place"
    assert _facts(db, new) == [] and len(_facts(db, old)) == 2
    kept = db.execute("SELECT retracted_at IS NULL FROM cmap.source WHERE id = %s", (old,))
    assert kept.fetchone()[0]


def test_a_withdrawal_can_be_undone(
    db: Any, pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new, withdraw = pair
    _fact(db, old, ("ab12", "7731"), CODE)
    _fact(db, old, ("ab12", "round head"), CODE)
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now())",
        (old, new),
    )
    assert withdraw() == "withdrawn"
    assert len(_facts(db, new)) == 2 and _names(db, new) == 3  # one name used twice
    newer = "SELECT count(*) FROM cmap.source_version WHERE source_id = %s"
    assert db.execute(newer, (old,)).fetchone()[0] == 0

    assert old_copies.bring_back(db, old) == "brought_back"
    assert _facts(db, new) == [] and _names(db, new) == 0
    assert db.execute(newer, (old,)).fetchone()[0] == 1
    row = db.execute(
        "SELECT retracted_at, replaced_by, read_state, read_notes ? %s FROM cmap.source "
        "WHERE id = %s",
        (NOTE, old),
    )
    assert row.fetchone() == (None, None, "read", False)
    # Finish the restoration job. No fresh extraction has to rediscover either fact.
    jobs = db.execute(
        "SELECT id, kind, payload FROM cmap.job WHERE payload->>'source_id' = %s",
        (old,),
    ).fetchall()
    assert [job[1] for job in jobs] == ["reembed"]
    db.commit()
    calls = fake_embeddings(monkeypatch)
    handle_reembed({"id": jobs[0][0], "payload": jobs[0][2]})
    assert calls == [[f"{RULE} {CODE}"]]
    assert _facts(db, old) == [("ab12", "7731", CODE, 0), ("ab12", "round head", CODE, 0)]
    assert db.execute(
        "SELECT count(*) FROM cmap.chunk c JOIN cmap.relation r ON r.chunk_id = c.id "
        "WHERE c.source_id = %s AND c.embedding IS NOT NULL AND r.retracted_at IS NULL",
        (old,),
    ).fetchone()[0] == 2
    assert old_copies.bring_back(db, old) == "not_withdrawn"


def test_a_version_replaced_by_a_cut_one_never_opens_again(db: Any, pair: Any) -> None:
    old, new, withdraw = pair
    private = _source(db, "A private line.")
    retract_or_delete_source_data(db, [private], cut_by={private: new})
    db.execute("UPDATE cmap.source SET replaced_by = %s WHERE id = %s", (new, private))
    assert old_copies.bring_back(db, private) == "not_a_covered_copy"
    closed = db.execute("SELECT retracted_at IS NULL FROM cmap.source WHERE id = %s", (private,))
    assert not closed.fetchone()[0]
    # A covered copy that had no fact to move still leaves its note.
    assert withdraw() == "withdrawn" and old_copies.bring_back(db, old) == "brought_back"
