"""#1920: the department roll-ups recount only what changed, with no change of result.

Every test ends the same way: the rows left by the narrow roll-up are compared,
by count and hash, with those of a full recount run in a rolled-back
transaction.
"""

from __future__ import annotations

import random
import threading
import time
from datetime import datetime
from typing import Any

import psycopg
import pytest

from brain import function_assign as fa
from brain.config import get_settings
from brain.db import run_sql
from brain.migrate import SQL_DIR
from tests.test_functions import _seed_chunk, _seed_entity, _seed_mention, _seed_source
from tests.test_functions import seeded as seeded  # noqa: PLC0414 - the fixture


def _known(db: Any) -> dict[str, str]:
    return {row[0]: row[1] for row in db.execute("SELECT key, id::text FROM cmap.function")}


def _narrow(db: Any) -> None:
    fa._roll_up_sources(db, _known(db))
    db.commit()
    fa._roll_up_entities(db)
    db.commit()


def _snapshot(db: Any) -> list[tuple[int, str]]:
    return [
        tuple(
            db.execute(
                f"SELECT count(*), coalesce(md5(string_agg(line, ',' ORDER BY line)), '') "
                f"FROM (SELECT concat_ws('|', {column}, function_id, weight, origin) AS line "
                f"FROM cmap.{table}) x"
            ).fetchone()
        )
        for table, column in (("source_function", "source_id"), ("entity_function", "entity_id"))
    ]


def _same_as_full(db: Any) -> None:
    narrow = _snapshot(db)
    fa._aggregate_sources(db, _known(db))
    fa._aggregate_entities(db)
    full = _snapshot(db)
    db.rollback()
    assert narrow == full


def _function(db: Any, chunk: str, key: str, weight: float) -> None:
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, %s, 'auto') ON CONFLICT (chunk_id, function_id) DO NOTHING",
        (chunk, _known(db)[key], weight),
    )
    db.commit()


def _mention_id(db: Any, chunk: str, entity: str) -> str:
    return db.execute(
        "SELECT id::text FROM cmap.mention WHERE chunk_id = %s AND entity_id = %s",
        (chunk, entity),
    ).fetchone()[0]


@pytest.fixture()
def world(db: Any, seeded: list[dict[str, Any]]) -> dict[str, str]:
    """Two sources, three chunks and three names, already rolled up."""
    w: dict[str, str] = {}
    w["source"] = _seed_source(db, "Changes one")
    w["other_source"] = _seed_source(db, "Changes two")
    w["chunk"] = _seed_chunk(db, w["source"], "First passage")
    w["second"] = _seed_chunk(db, w["source"], "Second passage", ordinal=1)
    w["third"] = _seed_chunk(db, w["other_source"], "Third passage")
    for name in ("a", "b", "c"):
        w[name] = _seed_entity(db, f"Name {name}")
    _function(db, w["chunk"], "sampling", 0.9)
    _function(db, w["second"], "sampling", 0.4)
    _function(db, w["second"], "licensing", 0.6)
    _function(db, w["third"], "finance-accounting", 0.5)
    _seed_mention(db, w["chunk"], w["a"])
    _seed_mention(db, w["second"], w["a"])
    _seed_mention(db, w["third"], w["b"])
    _narrow(db)
    _same_as_full(db)
    return w


def _sql(db: Any, statement: str, *values: Any) -> None:
    db.execute(statement, values)
    db.commit()


CHANGES = {
    "new mention": lambda db, w: _seed_mention(db, w["chunk"], w["c"]),
    "department added": lambda db, w: _function(db, w["third"], "licensing", 0.7),
    "department raised elsewhere": lambda db, w: _function(db, w["chunk"], "licensing", 1.0),
    "department removed": lambda db, w: _sql(
        db, "DELETE FROM cmap.chunk_function WHERE chunk_id = %s", w["chunk"]
    ),
    "passage sorted again, lower": lambda db, w: (
        fa._write_chunk_functions(
            db, w["chunk"], {"sampling": 0.2}, _known(db), "again", "test", {}
        ),
        db.commit(),
    ),
    "mention removed": lambda db, w: _sql(
        db, "DELETE FROM cmap.mention WHERE chunk_id = %s", w["chunk"]
    ),
    "mention moved": lambda db, w: _sql(
        db,
        "UPDATE cmap.mention SET entity_id = %s WHERE id = %s",
        w["c"],
        _mention_id(db, w["chunk"], w["a"]),
    ),
    "mention unlinked": lambda db, w: _sql(
        db, "UPDATE cmap.mention SET entity_id = NULL WHERE entity_id = %s", w["a"]
    ),
    "passage removed": lambda db, w: _sql(db, "DELETE FROM cmap.chunk WHERE id = %s", w["chunk"]),
    "passage moved": lambda db, w: _sql(
        db,
        "UPDATE cmap.chunk SET source_id = %s, ordinal = 5 WHERE id = %s",
        w["other_source"],
        w["chunk"],
    ),
    "source withdrawn": lambda db, w: _sql(
        db, "UPDATE cmap.source SET retracted_at = now() WHERE id = %s", w["source"]
    ),
    "source removed": lambda db, w: _sql(
        db, "DELETE FROM cmap.source WHERE id = %s", w["source"]
    ),
    "source with no passage": lambda db, w: _seed_source(db, "Changes empty"),
    "name removed": lambda db, w: _sql(db, "DELETE FROM cmap.entity WHERE id = %s", w["b"]),
}


@pytest.mark.parametrize("change", list(CHANGES))
def test_each_change_leaves_the_rows_of_a_full_recount(
    db: Any, world: dict[str, str], change: str
) -> None:
    CHANGES[change](db, world)
    _narrow(db)
    _same_as_full(db)


def test_admin_choices_and_their_removal(db: Any, world: dict[str, str]) -> None:
    known = _known(db)
    for table, column, item in (
        ("source_function", "source_id", world["source"]),
        ("entity_function", "entity_id", world["a"]),
    ):
        _sql(
            db,
            f"INSERT INTO cmap.{table} ({column}, function_id, weight, origin) "
            "VALUES (%s, %s, 0.1, 'admin') "
            f"ON CONFLICT ({column}, function_id) DO UPDATE SET weight = 0.1, origin = 'admin'",
            item,
            known["sampling"],
        )
        _narrow(db)
        _same_as_full(db)
        _sql(db, f"DELETE FROM cmap.{table} WHERE {column} = %s AND origin = 'admin'", item)
        _narrow(db)
        _same_as_full(db)


def test_a_joined_and_an_undone_name(
    db: Any, world: dict[str, str], client: Any, admin_headers: dict[str, str]
) -> None:
    moved = _mention_id(db, world["third"], world["b"])
    merged = client.post(
        f"/entities/{world['b']}/merge", json={"into": world["a"]}, headers=admin_headers
    )
    assert merged.status_code == 200, merged.text
    _narrow(db)
    _same_as_full(db)

    split = client.post(
        f"/entities/{world['a']}/split",
        json={"mention_ids": [moved], "into": {"new_name": "Undone", "new_type": "Step"}},
        headers=admin_headers,
    )
    assert split.status_code == 200, split.text
    _narrow(db)
    _same_as_full(db)


def test_only_what_changed_is_recounted_and_full_recounts_all(
    db: Any, world: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute("SELECT set_config('brain.rollup', 'on', false)")
    _sql(db, "UPDATE cmap.entity_function SET weight = 0.01 WHERE entity_id = %s", world["b"])
    db.execute("SELECT set_config('brain.rollup', '', false)")
    _seed_mention(db, world["chunk"], world["c"])
    _narrow(db)
    weight = "SELECT weight FROM cmap.entity_function WHERE entity_id = %s"
    assert db.execute(weight, (world["b"],)).fetchone()[0] == pytest.approx(0.01)

    monkeypatch.setattr(fa, "_pending_chunks", lambda conn, prompt_hash: [])
    monkeypatch.setattr(fa, "decisions_available", lambda cfg: True)
    db.commit()
    fa.run_function_assign(full=True)
    assert db.execute(weight, (world["b"],)).fetchone()[0] == pytest.approx(0.5)
    _same_as_full(db)


def test_removing_weaker_evidence_rewrites_nothing(db: Any, world: dict[str, str]) -> None:
    """Name a's sampling weight is 0.9; dropping its 0.4 sampling passage leaves it."""
    row = (
        "SELECT xmin::text FROM cmap.entity_function WHERE entity_id = %s AND function_id = %s"
    )
    values = (world["a"], _known(db)["sampling"])
    before = db.execute(row, values).fetchone()[0]
    _sql(db, "DELETE FROM cmap.chunk WHERE id = %s", world["second"])
    _narrow(db)
    assert db.execute(row, values).fetchone()[0] == before
    _same_as_full(db)


def test_too_many_changes_become_one_full_recount(
    db: Any, world: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fa, "FULL_ABOVE_CHANGES", 0)
    _function(db, world["third"], "licensing", 0.7)
    _narrow(db)
    assert db.execute("SELECT count(*) FROM cmap.rollup_change").fetchone()[0] == 0
    _same_as_full(db)


def test_the_full_recount_is_queued_once_a_week(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monday = datetime(2027, 1, 4, 2, 0)
    saturday = datetime(2027, 1, 9, 2, 0)
    monkeypatch.setattr(fa, "_new_york_now", lambda: monday)
    assert not fa.queue_weekly_recount(db)
    monkeypatch.setattr(fa, "_new_york_now", lambda: saturday)
    assert fa.queue_weekly_recount(db)
    assert not fa.queue_weekly_recount(db)
    jobs = db.execute("SELECT payload FROM cmap.job WHERE kind = 'function_assign'").fetchall()
    assert jobs == [({"full": True},)]


def test_setup_waits_for_a_writer_without_deadlocking_it(db: Any, world: dict[str, str]) -> None:
    """A job still running writes one table, then another, while setup adds its triggers."""
    for table, name in db.execute(
        "SELECT tgrelid::regclass::text, tgname FROM pg_trigger WHERE tgname LIKE 'rollup%'"
    ).fetchall():
        db.execute(f'DROP TRIGGER "{name}" ON {table}')
    db.commit()
    failed: list[BaseException] = []

    def set_up() -> None:
        try:
            run_sql(SQL_DIR / "190_rollup_change.sql")
        except BaseException as exc:
            failed.append(exc)

    writer = psycopg.connect(get_settings().database_url)
    setup = threading.Thread(target=set_up)
    try:
        writer.execute("UPDATE cmap.chunk_function SET weight = weight")
        setup.start()
        time.sleep(2)
        assert setup.is_alive()
        writer.execute("UPDATE cmap.mention SET surface_name = surface_name")
        writer.commit()
    finally:
        writer.close()
        setup.join(60)
    assert not setup.is_alive() and not failed
    count = db.execute("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'rollup%'").fetchone()[0]
    assert count == 15


def test_a_failed_roll_up_keeps_its_changes(
    db: Any, world: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _sql(db, "DELETE FROM cmap.mention WHERE chunk_id = %s", world["chunk"])
    waiting = "SELECT count(*) FROM cmap.rollup_change WHERE kind LIKE 'entity%%'"
    before = db.execute(waiting).fetchone()[0]
    assert before

    def stop(conn: Any) -> Any:
        raise RuntimeError("stopped")

    with monkeypatch.context() as patched:
        patched.setattr(fa, "_own_writes", stop)
        with pytest.raises(RuntimeError):
            fa._roll_up_entities(db)
    db.rollback()
    assert db.execute(waiting).fetchone()[0] == before
    _narrow(db)
    _same_as_full(db)


def test_a_name_linked_while_its_passage_is_being_sorted_is_not_missed(
    db: Any, world: dict[str, str]
) -> None:
    """Neither open write sees the other, and the job runs between their commits."""
    other = psycopg.connect(get_settings().database_url)
    try:
        other.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.8, 'auto')",
            (world["third"], _known(db)["sampling"]),
        )
        _seed_mention(db, world["third"], world["c"])
        _narrow(db)
        other.commit()
    finally:
        other.close()
    _narrow(db)
    _same_as_full(db)


@pytest.mark.parametrize("move", [False, True], ids=["delete", "move"])
def test_department_counted_before_mention_removal_commits(
    db: Any, world: dict[str, str], move: bool
) -> None:
    mention = _mention_id(db, world["third"], world["b"])
    with psycopg.connect(get_settings().database_url) as other:
        if move:
            other.execute(
                "UPDATE cmap.mention SET entity_id = %s WHERE id = %s", (world["c"], mention)
            )
        else:
            other.execute("DELETE FROM cmap.mention WHERE id = %s", (mention,))
        _function(db, world["third"], "sampling", 0.8)
        _narrow(db)
        assert db.execute(
            "SELECT 1 FROM cmap.entity_function WHERE entity_id = %s AND function_id = %s",
            (world["b"], _known(db)["sampling"]),
        ).fetchone()
        db.commit()
    _narrow(db)
    _same_as_full(db)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_changes_match_a_full_recount(
    db: Any, seeded: list[dict[str, Any]], seed: int
) -> None:
    pick = random.Random(seed)
    keys = ["sampling", "licensing", "finance-accounting", "it-systems"]
    sources = [_seed_source(db, f"Random {seed} {n}") for n in range(4)]
    chunks = [
        _seed_chunk(db, pick.choice(sources), f"Passage {n}", ordinal=n) for n in range(10)
    ]
    names = [_seed_entity(db, f"Random {seed} name {n}") for n in range(5)]

    def step() -> None:
        kind = pick.randrange(9)
        chunk, name = pick.choice(chunks), pick.choice(names)
        if kind in (0, 1):
            _function(db, chunk, pick.choice(keys), pick.choice([0.2, 0.5, 0.9]))
        elif kind in (2, 3):
            _seed_mention(db, chunk, name, f"said {pick.random()}")
        elif kind == 4:
            _sql(db, "DELETE FROM cmap.chunk_function WHERE chunk_id = %s", chunk)
        elif kind == 5:
            _sql(
                db,
                "DELETE FROM cmap.mention WHERE chunk_id = %s AND entity_id = %s",
                chunk,
                name,
            )
        elif kind == 6:
            _sql(
                db,
                "UPDATE cmap.mention SET entity_id = %s WHERE entity_id = %s",
                pick.choice(names),
                name,
            )
        elif kind == 8:
            # A source read again: the passage goes, with its mentions and
            # departments, and another takes its place.
            _sql(db, "DELETE FROM cmap.chunk WHERE id = %s", chunk)
            chunks[chunks.index(chunk)] = _seed_chunk(
                db, pick.choice(sources), f"Again {pick.random()}", ordinal=pick.randrange(999999)
            )
        else:
            _sql(
                db,
                "UPDATE cmap.chunk_function SET weight = %s WHERE chunk_id = %s",
                pick.choice([0.1, 0.7, 1.0]),
                chunk,
            )

    for _ in range(15):
        for _ in range(pick.randrange(1, 12)):
            step()
        _narrow(db)
        _same_as_full(db)
