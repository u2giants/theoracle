"""One search entry per distinct passage text (#1920, brain/passage_index.py)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from test_answer import _direction, _seed_functions, _seed_text

from brain import passage_index, worker
from brain.answer import answer as A
from brain.config import get_settings
from brain.embed import vector_literal
from brain.migrate import migrate

ALICE = "11111111-1111-4111-8111-111111111111"
SHARED = "The warehouse releases a shipment only after the deposit clears."
OTHER = "Sample approval takes one week from the factory."


@pytest.fixture(autouse=True)
def _tables(db: Any) -> Iterator[None]:
    """Empty search tables with the one-time fill marked done."""
    db.execute("TRUNCATE cmap.passage_signature, cmap.passage_vector, cmap.chunk_passage")
    db.execute("UPDATE cmap.passage_backfill SET done_at = now()")
    db.commit()
    yield
    db.rollback()
    db.execute("UPDATE cmap.passage_backfill SET done_at = NULL")
    db.commit()


def _passage(db: Any, text: str, tag: str, theta: float = 0.0, **source: Any) -> str:
    """One source holding one embedded passage; returns the source id."""
    source_id = _seed_text(db, text, tag)
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
        (vector_literal(_direction(theta)), source_id),
    )
    for column, value in source.items():
        db.execute(f"UPDATE cmap.source SET {column} = %s WHERE id = %s", (value, source_id))
    db.commit()
    return str(source_id)


def _chunk(db: Any, source_id: str) -> str:
    return str(
        db.execute("SELECT id FROM cmap.chunk WHERE source_id = %s", (source_id,)).fetchone()[0]
    )


def _search(
    db: Any, employee: str | None = None, functions: list[str] | None = None, theta: float = 0.0
) -> dict[str, set[str]]:
    """Source of each passage found, with the other sources named for it."""
    superseded, where, params = A._retrieval_filters(False, functions, employee)
    columns = A._CHUNK_COLUMNS.format(superseded=superseded).replace(
        " FROM cmap.chunk c",
        ", (c.embedding <=> %s::vector) AS distance FROM cmap.chunk c",
        1,
    )
    vector = _direction(theta)
    rows, also = passage_index.search(
        lambda sql, values: db.execute(sql, values).fetchall(),
        vector,
        vec=vector_literal(vector),
        columns=columns,
        where=where,
        where_params=params,
        scoped=functions is not None,
        floor=A.SIMILARITY_FLOOR,
        limit=A.CHUNKS_UNRESTRICTED,
    )
    db.rollback()
    return {str(r[1]): {o["source_id"] for o in also.get(str(r[0]), [])} for r in rows}


def _seen(found: dict[str, set[str]]) -> set[str]:
    return set(found) | {other for others in found.values() for other in others}


def _count(db: Any, table: str) -> int:
    n = db.execute(f"SELECT count(*) FROM cmap.{table}").fetchone()[0]
    db.rollback()
    return n


def test_copies_share_one_entry_and_name_every_source(db: Any) -> None:
    copies = {_passage(db, SHARED, f"copy-{n}") for n in range(3)}
    other = _passage(db, OTHER, "other", theta=0.6)

    assert _count(db, "passage_vector") == 2
    assert _count(db, "passage_signature") == 2
    assert _count(db, "chunk_passage") == 4
    found = _search(db)
    assert len(found) == 2  # one row per distinct text
    assert _seen(found) == copies | {other}
    (shared,) = [source for source in found if source in copies]
    assert found[shared] == copies - {shared}


def test_closer_texts_are_found_behind_many_copies(db: Any) -> None:
    """#1976: copies filling every place must not hide the other close texts."""
    copies = {
        _passage(db, SHARED, f"copy-{n}", theta=0.1) for n in range(A.CHUNKS_UNRESTRICTED + 5)
    }
    others = [_passage(db, f"{OTHER} {n}", f"other-{n}", theta=0.2 + n / 10) for n in range(4)]

    # The nearest passages, copies counted one by one, are all the same text.
    nearest = db.execute(
        "SELECT source_id::text FROM cmap.chunk ORDER BY embedding <=> %s::vector LIMIT %s",
        (vector_literal(_direction(0.0)), A.CHUNKS_UNRESTRICTED),
    ).fetchall()
    db.rollback()
    assert {row[0] for row in nearest} <= copies

    found = list(_search(db))
    assert found[0] in copies
    assert found[1:] == others  # every other text, closest first


def test_a_person_never_gets_a_source_they_may_not_see(db: Any) -> None:
    public = _passage(db, SHARED, "public")
    private = _passage(
        db, SHARED, "private", visibility_scope="restricted", allowed_employee_ids=[ALICE]
    )
    hidden = _passage(db, SHARED, "quarantined", visibility_scope="quarantined")
    gone = _passage(db, SHARED, "withdrawn")
    old = _passage(db, SHARED, "old")
    records = _passage(db, SHARED, "records", ingest_tier="rag_only")
    secret = _passage(
        db, OTHER, "secret", theta=0.3, visibility_scope="restricted", allowed_employee_ids=[ALICE]
    )
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'admin', now())",
        (public, old),
    )
    db.commit()

    assert _seen(_search(db)) == {public}
    assert _seen(_search(db, ALICE)) == {public, private, secret}
    assert not {hidden, gone, old, records} & _seen(_search(db, ALICE))

    # Access taken away takes effect on the next question.
    db.execute("UPDATE cmap.source SET allowed_employee_ids = '{}' WHERE id = %s", (private,))
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (public,))
    db.commit()
    assert _seen(_search(db, ALICE)) == {secret}


def test_function_scope_is_read_at_question_time(db: Any) -> None:
    functions = _seed_functions(db)
    licensing = _passage(db, SHARED, "licensing")
    logistics = _passage(db, SHARED, "logistics")
    for source, key in ((licensing, "licensing"), (logistics, "logistics")):
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.9, 'auto')",
            (_chunk(db, source), functions[key]),
        )
    db.commit()

    assert _seen(_search(db, functions=[functions["licensing"]])) == {licensing}
    db.execute(
        "UPDATE cmap.chunk_function SET function_id = %s WHERE chunk_id = %s",
        (functions["licensing"], _chunk(db, logistics)),
    )
    db.commit()
    assert _seen(_search(db, functions=[functions["licensing"]])) == {licensing, logistics}
    assert _search(db, functions=[functions["logistics"]]) == {}


def test_changed_reembedded_and_deleted_copies_stay_correct(db: Any) -> None:
    first = _passage(db, SHARED, "first")
    second = _passage(db, SHARED, "second")

    db.execute("UPDATE cmap.chunk SET text = %s WHERE source_id = %s", (OTHER, second))
    db.commit()
    assert _count(db, "passage_vector") == 2
    assert _search(db) == {first: set(), second: set()}

    before = db.execute(
        "SELECT v.embedding::text, g.bits::text FROM cmap.passage_vector v "
        "JOIN cmap.passage_signature g USING (key) WHERE key = cmap.passage_key(%s)",
        (SHARED,),
    ).fetchone()
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
        (vector_literal(_direction(2.5)), first),
    )
    db.commit()
    after = db.execute(
        "SELECT v.embedding::text, g.bits::text FROM cmap.passage_vector v "
        "JOIN cmap.passage_signature g USING (key) WHERE key = cmap.passage_key(%s)",
        (SHARED,),
    ).fetchone()
    assert after != before
    assert first in _search(db, theta=2.5)

    db.execute("UPDATE cmap.chunk SET embedding = NULL WHERE source_id = %s", (first,))
    db.commit()
    assert _count(db, "chunk_passage") == 1
    db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (second,))
    db.commit()
    assert _count(db, "chunk_passage") == 0
    assert _search(db) == {}


def _versions(db: Any) -> list[tuple[str, str]]:
    """Where each stored signature row is; a rewrite moves it."""
    found = db.execute(
        "SELECT key::text, ctid::text || ':' || xmin::text FROM cmap.passage_signature ORDER BY 1"
    ).fetchall()
    db.rollback()
    return found


def test_copies_and_reembedding_noise_never_rewrite_a_signature(db: Any) -> None:
    """Rewrites are what a long transaction would turn into growth."""
    first = _passage(db, SHARED, "first")
    before = _versions(db)

    _passage(db, SHARED, "copy", theta=0.02)  # another copy, embedded a little differently
    for theta in (0.01, 0.0):  # the same text embedded again, within noise
        db.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
            (vector_literal(_direction(theta)), first),
        )
        db.commit()
    assert _versions(db) == before


def test_search_waits_until_the_tables_are_full(db: Any) -> None:
    assert passage_index.ready(db) is True
    db.execute("UPDATE cmap.passage_backfill SET done_at = NULL")
    assert passage_index.ready(db) is False


def test_a_new_database_has_nothing_to_fill(db: Any) -> None:
    db.execute("DELETE FROM cmap.passage_backfill")
    db.execute("DELETE FROM cmap.chunk")
    db.commit()
    migrate()
    assert passage_index.ready(db) is True


def test_signatures_are_kept_in_memory_only_while_the_search_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unused() -> Any:
        raise AssertionError("read the database with the setting off")

    with monkeypatch.context() as off:
        off.setattr(get_settings(), "brain_passage_signature_search_enabled", False)
        off.setattr(passage_index, "get_pool", unused)
        passage_index.keep_signatures_cached()

    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", True)
    passage_index.keep_signatures_cached()  # the statement runs

    ran: list[bool] = []
    monkeypatch.setattr(worker, "keep_signatures_cached", lambda: ran.append(True))
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    worker._run_main_schedules()
    assert ran == [True]


@pytest.mark.parametrize("enabled", [True, False])
def test_setting_turns_the_search_on(
    db: Any, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    sources = {_passage(db, SHARED, f"setting-{n}") for n in range(2)}
    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", enabled)

    chunks = A._select_chunks(_direction(0.0), [], False, None, "zzzz")

    named = [chunk for chunk in chunks if chunk.get("also_in")]
    if not enabled:
        assert not named
        assert {chunk["source_id"] for chunk in chunks} == sources
        return
    (chunk,) = named
    assert {chunk["source_id"], chunk["also_in"][0]["source_id"]} == sources
    assert "The same passage also appears in:" in A._passage_text(chunk)


def test_found_first_elsewhere_still_names_and_records_every_source(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    official = _passage(db, SHARED, "official", authority_tier="authoritative")
    copy = _passage(db, SHARED, "working-copy")
    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", True)

    chunks = A._select_chunks(_direction(0.0), [], False, None, "zzzz")

    (first,) = [chunk for chunk in chunks if chunk["source_id"] == official]
    assert [other["source_id"] for other in first["also_in"]] == [copy]
    # A saved answer is removed when any source it names is withdrawn.
    assert A._trace_source_ids([first], []) == sorted([official, copy])


def test_rewriting_every_signature_does_not_grow_the_table(db: Any) -> None:
    """A new embedding model rewrites every row, in batches.

    Measured on a temporary table of the same shape: only this session's own
    transactions can hold its old row versions, whatever else the server runs.
    """
    (options,) = db.execute(
        "SELECT reloptions FROM pg_class WHERE oid = 'cmap.passage_signature'::regclass"
    ).fetchone()
    db.execute(
        "CREATE TEMP TABLE signatures (LIKE cmap.passage_signature INCLUDING ALL) "
        f"WITH ({', '.join(options)})"
    )
    db.execute(
        "INSERT INTO signatures (key, bits) "
        "SELECT md5(n::text)::uuid, B'0'::bit(1024) FROM generate_series(1, 20000) n"
    )
    db.commit()
    size = "SELECT pg_relation_size('signatures')"
    before = db.execute(size).fetchone()[0]
    keys = [r[0] for r in db.execute("SELECT key FROM signatures ORDER BY key")]
    db.commit()
    for start in range(0, len(keys), 100):
        db.execute(
            "UPDATE signatures SET bits = ~bits WHERE key = ANY(%s)",
            (keys[start : start + 100],),
        )
        db.commit()
    assert db.execute(size).fetchone()[0] <= before * 1.25
