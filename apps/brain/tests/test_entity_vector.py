"""The narrow half-precision copy of entity vectors (brain/entity_vector.py, #1920)."""

from __future__ import annotations

import math
import threading
from contextlib import nullcontext
from typing import Any
from unittest.mock import Mock

import psycopg
import pytest
from test_answer import _direction

from brain import entity_vector, passage_index
from brain.answer import answer as answer_mod
from brain.config import get_settings
from brain.embed import vector_literal


@pytest.fixture(autouse=True)
def _empty_copy(db: Any) -> None:
    db.execute("TRUNCATE cmap.entity_vector")
    db.execute("DELETE FROM cmap.entity_vector_backfill")
    db.execute("INSERT INTO cmap.entity_vector_backfill (id) VALUES (true)")
    _no_signatures(db)


def _no_signatures(db: Any) -> None:
    db.execute("TRUNCATE cmap.entity_signature")
    db.execute("DELETE FROM cmap.entity_signature_backfill")
    db.execute("INSERT INTO cmap.entity_signature_backfill (id) VALUES (true)")
    db.commit()


def _signed(db: Any) -> dict[str, bool]:
    """Each signature, and whether it is the one of its entity's vector."""
    rows = db.execute(
        "SELECT s.entity_id::text, "
        "s.bits = binary_quantize(e.embedding::halfvec(1024))::bit(1024) "
        "FROM cmap.entity_signature s LEFT JOIN cmap.entity e ON e.id = s.entity_id"
    ).fetchall()
    db.commit()
    return {str(key): bool(same) for key, same in rows}


def _entity(db: Any, name: str, theta: float | None) -> str:
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, embedding) "
        "VALUES ('Concept', %s, %s::vector) RETURNING id::text",
        (name, None if theta is None else vector_literal(_direction(theta))),
    ).fetchone()
    db.commit()
    return str(row[0])


def _copies(db: Any) -> dict[str, bool]:
    """Each copy, and whether it matches its entity."""
    rows = db.execute(
        "SELECT v.entity_id::text, v.embedding = e.embedding::halfvec(1024) "
        "FROM cmap.entity_vector v JOIN cmap.entity e ON e.id = v.entity_id"
    ).fetchall()
    db.commit()
    return {str(key): bool(same) for key, same in rows}


def _fill(db: Any, size: int = 2) -> int:
    for batches in range(1, 40):
        if entity_vector.backfill_batch(db, size=size):
            return batches
    raise AssertionError("the fill did not finish")


@pytest.mark.parametrize("frozen", [False, True])
def test_post_drop_entity_backfill_and_signature_warming(
    db: Any, monkeypatch: pytest.MonkeyPatch, frozen: bool,
) -> None:
    settings = get_settings().model_copy(update={
        "brain_legacy_graphrag_frozen": frozen,
        "brain_passage_signature_search_enabled": True,
    })
    get_pool = Mock()
    get_pool.return_value.connection.return_value = nullcontext(db)
    for module in (entity_vector, passage_index):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
        monkeypatch.setattr(module, "get_pool", get_pool)

    try:
        db.execute(
            "DROP TABLE cmap.entity_vector_backfill, "
            "cmap.entity_signature_backfill, cmap.entity_signature"
        )
        assert not entity_vector.ready(db)
        assert not entity_vector.signatures_ready(db)
        entity_vector.keep_signatures_cached(db)

        stop = Mock()
        stop.is_set.side_effect = [False, True]
        entity_vector.run_backfill(stop, lambda: False)
        stop.wait.assert_not_called()
        assert get_pool.call_count == (0 if frozen else 1)

        warm_entities = Mock(wraps=entity_vector.keep_signatures_cached)
        monkeypatch.setattr(entity_vector, "keep_signatures_cached", warm_entities)
        passage_index.keep_signatures_cached()
        assert warm_entities.call_count == (0 if frozen else 1)
        assert db.execute("SELECT 1").fetchone() == (1,)
    finally:
        db.rollback()


def test_a_write_keeps_the_copy_of_that_entity(db: Any) -> None:
    kept = _entity(db, "kept", 0.1)
    cleared = _entity(db, "cleared", 0.2)
    deleted = _entity(db, "deleted", 0.3)
    none = _entity(db, "none", None)
    assert _copies(db) == {kept: True, cleared: True, deleted: True}
    db.execute(
        "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_direction(0.9)), kept),
    )
    db.execute("UPDATE cmap.entity SET embedding = NULL WHERE id = %s", (cleared,))
    db.execute("DELETE FROM cmap.entity WHERE id = %s", (deleted,))
    db.commit()
    assert _copies(db) == {kept: True}
    db.execute(
        "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_direction(0.4)), none),
    )
    db.commit()
    assert _copies(db) == {kept: True, none: True}


def test_the_fill_completes_only_with_nothing_missing_or_outdated(db: Any) -> None:
    ids = [_entity(db, f"e{number}", number / 10) for number in range(5)]
    none = _entity(db, "none", None)
    db.execute("TRUNCATE cmap.entity_vector")
    db.commit()
    assert not entity_vector.ready(db)
    # One copy is wrong and one is left over, as if written around the trigger.
    other = vector_literal(_direction(1.2))
    db.execute(
        "INSERT INTO cmap.entity_vector (entity_id, embedding) "
        "VALUES (%s, %s::halfvec(1024)), (%s, %s::halfvec(1024))",
        (ids[0], other, none, other),
    )
    db.commit()
    _fill(db)
    assert entity_vector.ready(db)
    assert _copies(db) == {key: True for key in ids}


def test_a_row_a_writer_holds_is_passed_over_and_checked_again(db: Any) -> None:
    ids = [_entity(db, f"e{number}", number / 10) for number in range(3)]
    db.execute("TRUNCATE cmap.entity_vector")
    db.commit()
    with psycopg.connect(get_settings().database_url) as writer:
        writer.execute(
            "UPDATE cmap.entity SET mention_count = 1 WHERE id = %s", (ids[1],)
        )
        for _ in range(6):
            db.execute("SET lock_timeout = '2s'")
            assert not entity_vector.backfill_batch(db, size=10)  # never waits
        writer.rollback()
    _fill(db, size=10)
    assert _copies(db) == {key: True for key in ids}


def test_two_writers_in_opposite_order_wait_only_on_the_entity_rows(db: Any) -> None:
    """The trigger adds no order of its own: whoever waits, waits on cmap.entity."""
    first, second = _entity(db, "first", 0.1), _entity(db, "second", 0.2)
    update = "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s"
    one = vector_literal(_direction(0.5))
    url = get_settings().database_url
    with psycopg.connect(url) as a, psycopg.connect(url) as b:
        a.execute(update, (one, first))
        b.execute(update, (one, second))  # neither blocks the other
        done = threading.Event()

        def wait_for_first() -> None:
            b.execute(update, (one, first))
            done.set()

        thread = threading.Thread(target=wait_for_first)
        thread.start()
        assert not done.wait(1.0)
        waiting = db.execute(
            "SELECT DISTINCT c.relname FROM pg_locks w "
            "JOIN pg_stat_activity s ON s.pid = w.pid "
            "LEFT JOIN pg_locks t ON t.pid = w.pid AND t.locktype = 'tuple' "
            "LEFT JOIN pg_class c ON c.oid = t.relation "
            "WHERE NOT w.granted"
        ).fetchall()
        db.commit()
        assert waiting == [("entity",)]
        a.commit()
        thread.join(timeout=10)
        assert done.is_set()
        b.commit()
    assert _copies(db) == {first: True, second: True}


def test_readers_use_the_copy_only_once_complete(db: Any) -> None:
    near, far = _entity(db, "near", 0.1), _entity(db, "far", math.pi / 2)
    before = answer_mod._pool_distances_sql(db)
    assert "cmap.entity e" in before
    _fill(db)
    after = answer_mod._pool_distances_sql(db)
    assert "cmap.entity_vector" in after
    question = vector_literal(_direction(0.0))
    results = []
    for sql in (before, after):
        rows = db.execute(sql + " ORDER BY distance", (question, [near, far]))
        results.append([(str(key), round(float(d), 3)) for key, d in rows.fetchall()])
    db.commit()
    assert results[0] == results[1]


def test_an_entity_without_a_vector_is_treated_the_same_from_either_table(
    db: Any,
) -> None:
    near, none = _entity(db, "near", 0.1), _entity(db, "none", None)
    before = answer_mod._pool_distances_sql(db)
    _fill(db)
    question = vector_literal(_direction(0.0))
    for sql in (before, answer_mod._pool_distances_sql(db)):
        rows = db.execute(sql, (question, [near, none])).fetchall()
        far = {str(key): distance for key, distance in rows}
        db.commit()
        # The name search keeps a candidate only above the floor: the old table
        # gave a NULL distance, the copy gives no row. Either way it is out.
        assert [
            key
            for key, d in far.items()
            if d is not None and 1 - d >= answer_mod.SIMILARITY_FLOOR
        ] == [near]
        # The graph step scores a NULL and a missing row alike: 0.
        sims = {key: 0.0 if d is None else 1 - d for key, d in far.items()}
        assert sims.get(none, 0.0) == 0.0


def test_a_write_keeps_the_signature_of_that_entity(db: Any) -> None:
    kept = _entity(db, "kept", 0.1)
    cleared = _entity(db, "cleared", 0.2)
    deleted = _entity(db, "deleted", 0.3)
    _entity(db, "none", None)
    assert _signed(db) == {kept: True, cleared: True, deleted: True}

    db.execute("UPDATE cmap.entity SET embedding = NULL WHERE id = %s", (cleared,))
    db.execute("DELETE FROM cmap.entity WHERE id = %s", (deleted,))
    db.execute(
        "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_direction(3.0)), kept),
    )
    db.commit()

    assert _signed(db) == {kept: True}


def test_the_fill_signs_the_copies_that_were_already_there(db: Any) -> None:
    entities = [_entity(db, f"old-{n}", n / 10) for n in range(5)]
    _no_signatures(db)
    assert not entity_vector.signatures_ready(db)

    batches = 1
    while not entity_vector.signature_batch(db, size=2):
        batches += 1

    assert batches == 3
    assert entity_vector.signatures_ready(db)
    assert _signed(db) == dict.fromkeys(entities, True)


def test_the_fill_gives_way_to_a_writer(db: Any) -> None:
    """A writer holding one of the batch's signatures is waited on only briefly."""
    entity = _entity(db, "busy", 0.4)
    _no_signatures(db)
    with psycopg.connect(get_settings().database_url) as writer:
        writer.execute(
            "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(3.0)), entity),
        )
        with pytest.raises(psycopg.errors.LockNotAvailable):
            entity_vector.signature_batch(db)
        db.rollback()
        writer.commit()

    while not entity_vector.signature_batch(db):
        pass

    assert _signed(db) == {entity: True}
