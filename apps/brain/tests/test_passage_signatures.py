"""One search entry per distinct passage text (#1920, brain/passage_index.py)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from test_answer import _direction, _seed_functions, _seed_text

from brain import migrate, passage_index, worker
from brain.answer import answer as A
from brain.config import get_settings
from brain.db import run_sql
from brain.embed import vector_literal
from brain.intake.retract import retract_or_delete_source_data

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
        listing_where=where.replace(A._CURRENT_CHUNK, ""),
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


def test_copies_the_fill_and_reembedding_noise_never_rewrite_a_signature(db: Any) -> None:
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
    db.execute(
        "UPDATE cmap.passage_backfill SET done_at = NULL, "
        "last_chunk = '00000000-0000-0000-0000-000000000000'"
    )
    db.commit()
    while not passage_index.backfill_batch(db, size=1):
        pass

    assert _versions(db) == before


def test_backfill_resumes_and_search_waits_for_it(db: Any) -> None:
    db.execute("ALTER TABLE cmap.chunk DISABLE TRIGGER chunk_passage_sync")
    try:
        sources = {_passage(db, f"{SHARED} {n % 3}", f"early-{n}") for n in range(5)}
    finally:
        db.rollback()
        db.execute("ALTER TABLE cmap.chunk ENABLE TRIGGER chunk_passage_sync")
        db.commit()
    db.execute(
        "UPDATE cmap.passage_backfill SET done_at = NULL, "
        "last_chunk = '00000000-0000-0000-0000-000000000000'"
    )
    db.commit()

    assert passage_index.backfill_batch(db, size=2) is False
    assert passage_index.ready(db) is False
    db.rollback()
    assert _count(db, "chunk_passage") == 2

    stop = threading.Event()

    def draining() -> bool:
        stop.set()
        return True

    passage_index.run_backfill(stop, draining)
    assert _count(db, "chunk_passage") == 2
    passage_index.run_backfill(threading.Event(), lambda: False)
    assert passage_index.ready(db) is True
    db.rollback()
    assert _count(db, "chunk_passage") == 5
    assert _count(db, "passage_vector") == 3
    assert _seen(_search(db)) == sources
    passage_index.run_backfill(threading.Event(), lambda: False)  # nothing left: ends


def test_only_one_fill_runs_at_a_time(db: Any) -> None:
    db.execute("ALTER TABLE cmap.chunk DISABLE TRIGGER chunk_passage_sync")
    try:
        _passage(db, SHARED, "early")
    finally:
        db.rollback()
        db.execute("ALTER TABLE cmap.chunk ENABLE TRIGGER chunk_passage_sync")
        db.commit()
    db.execute(
        "UPDATE cmap.passage_backfill SET done_at = NULL, "
        "last_chunk = '00000000-0000-0000-0000-000000000000'"
    )
    db.commit()

    with psycopg.connect(get_settings().database_url) as other:
        db.execute("SELECT 1 FROM cmap.passage_backfill FOR UPDATE")  # a fill mid-batch
        second = threading.Thread(target=passage_index.backfill_batch, args=(other,))
        second.start()
        second.join(1.0)
        assert second.is_alive()  # it waits its turn
        db.commit()
        second.join(30)
        assert not second.is_alive()
    assert _count(db, "chunk_passage") == 1


def test_a_job_queued_before_the_thread_is_finished_with_nothing_to_do() -> None:
    assert worker.run_handler({"id": "old", "kind": "passage_index", "payload": {}}) is None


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


@pytest.mark.parametrize("pool", [1, 60])
def test_word_search_through_signatures_keeps_permissions(
    db: Any, monkeypatch: pytest.MonkeyPatch, pool: int
) -> None:
    """#1920: with a full pool the signature rows are used, else the exact search."""
    shared = _passage(db, "The deposit clears before release.", "lex-shared", 0.3)
    _passage(
        db, "The secret deposit terms.", "lex-hidden", 0.0,
        visibility_scope="restricted",
    )
    _passage(db, OTHER, "lex-other", 0.0)
    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", True)
    monkeypatch.setattr(A, "LEXICAL_CANDIDATE_POOL", pool)
    statements: list[str] = []
    real = A._bounded_rows

    def record(conn: Any, name: str, sql: str, params: Any, **kwargs: Any) -> list[Any]:
        if name == "lexical_en":
            statements.append(sql)
        return real(conn, name, sql, params, **kwargs)

    monkeypatch.setattr(A, "_bounded_rows", record)
    chunks = A._select_chunks(_direction(0.0), [], False, None, "deposit")

    assert [c["source_id"] for c in chunks if "lexical" in c["arms"]] == [shared]
    assert any("cmap.passage_signature" in sql for sql in statements)
    assert any("OFFSET 0) m" in sql for sql in statements) is (pool == 60)


def test_closest_texts_of_the_whole_brain_are_distinct_and_nearest_first(db: Any) -> None:
    for tag, text, theta in (("a", SHARED, 0.0), ("b", SHARED, 0.0), ("c", OTHER, 0.5)):
        _passage(db, text, f"closest-{tag}", theta)
    vector = _direction(0.0)

    found = passage_index.closest_texts(db, vector, vec=vector_literal(vector), limit=4)

    assert found == [SHARED, OTHER]


@pytest.mark.parametrize("hard_delete", [False, True])
def test_closest_texts_never_return_a_withdrawn_source(db: Any, hard_delete: bool) -> None:
    """The withdrawn texts are the nearest ones and must not take result places."""
    withdrawn = [
        _passage(db, f"Withdrawn note number {n}.", f"gone-{n}", 0.0) for n in range(4)
    ]
    _passage(db, SHARED, "kept-a", 0.5)
    _passage(db, OTHER, "kept-b", 0.8)
    retract_or_delete_source_data(db, withdrawn, hard_delete=hard_delete)
    db.commit()
    vector = _direction(0.0)

    found = passage_index.closest_texts(db, vector, vec=vector_literal(vector), limit=4)

    assert found == [SHARED, OTHER]


def test_word_search_in_a_small_function_looks_inside_the_function(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1920: nearer texts outside the function must not use up the candidates."""
    small, large = _seed_functions(db).values()
    monkeypatch.setattr(passage_index, "CANDIDATES", 2)
    inside = _passage(db, "Deposit rule of the small function.", "scope-in", 0.9)
    outside = [
        _passage(db, f"Deposit note {n} of another function.", f"scope-out-{n}", 0.0)
        for n in range(3)
    ]
    for source_id, function_id in [(inside, small), *((o, large) for o in outside)]:
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight) VALUES (%s, %s, 0.9)",
            (_chunk(db, source_id), function_id),
        )
    db.commit()
    superseded, where, params = A._retrieval_filters(False, [small])
    vector = _direction(0.0)
    sql, values = passage_index.matching(
        vector,
        vec=vector_literal(vector),
        word_column="fts_en",
        word_query="to_tsquery('english', %s)",
        word_params=["deposit"],
        where=where,
        where_params=params,
        scoped=True,
        limit=60,
    )

    found = [row[0] for row in db.execute(sql, values).fetchall()]

    assert found == [_chunk(db, inside)]


def test_the_word_search_reuses_the_permitted_texts_of_the_passage_search(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1920: listing a department's texts once must give the same word matches."""
    small, large = _seed_functions(db).values()
    inside = [
        _passage(db, f"Deposit rule number {n} of the small function.", f"held-in-{n}", n / 10)
        for n in range(3)
    ]
    outside = _passage(db, "Deposit note of another function.", "held-out", 0.0)
    for source_id, function_id in [*((i, small) for i in inside), (outside, large)]:
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight) VALUES (%s, %s, 0.9)",
            (_chunk(db, source_id), function_id),
        )
    db.commit()
    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", True)
    built: list[list[str] | None] = []
    plain = passage_index.matching

    def matching(*args: Any, **kwargs: Any) -> tuple[str, list[Any]]:
        built.append(kwargs.get("held"))
        return plain(*args, **kwargs)

    def select() -> list[tuple[str, tuple[str, ...]]]:
        chunks = A._select_chunks(_direction(0.0), [], False, [small], "deposit rule")
        return [(c["source_id"], tuple(c["arms"])) for c in chunks]

    monkeypatch.setattr(passage_index, "matching", matching)
    shared = select()
    reused = list(built)
    monkeypatch.setattr(
        passage_index, "matching", lambda *a, **k: plain(*a, **{**k, "held": None})
    )

    assert select() == shared
    assert reused and all(held for held in reused)
    assert outside not in {source for source, _ in shared}


def test_a_failed_signature_lookup_loses_only_its_own_arm(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database error there is logged and skipped, as for every word search."""
    coded = _passage(db, "Item MQZ48-001 ships after the deposit clears.", "fail-code", 0.4)
    other = _passage(db, OTHER, "fail-other", 0.0)
    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", True)
    monkeypatch.setattr(passage_index, "matching", lambda *a, **k: ("SELECT 1 / 0", []))

    chunks = A._select_chunks(_direction(0.0), [], False, None, "deposit for MQZ48-001")

    found = {c["source_id"]: c["arms"] for c in chunks}
    assert other in found
    assert "lexical" in found[coded]


def test_retracted_facts_are_tested_on_the_picked_texts_not_the_whole_listing(db: Any) -> None:
    """#1920: the listing skips that test, and no retracted passage comes back."""
    small = next(iter(_seed_functions(db).values()))
    current = _passage(db, "Deposit rule still in force.", "fact-now", 0.6)
    ended = [
        _passage(db, f"Deposit rule {n} since withdrawn.", f"fact-gone-{n}", 0.0) for n in range(12)
    ]
    for source_id in [current, *ended]:
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight) VALUES (%s, %s, 0.9)",
            (_chunk(db, source_id), small),
        )
    for source_id in ended:
        mention = db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
            "quote) VALUES (%s, 'Step', 'deposit', 'deposit', 'Deposit') RETURNING id",
            (_chunk(db, source_id),),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
            "description, stance, confidence, quote, retracted_at) "
            "VALUES (%s, %s, %s, 'DEPENDS_ON', '', 'practice', 0.9, 'Deposit', now())",
            (_chunk(db, source_id), mention, mention),
        )
    db.commit()
    superseded, where, params = A._retrieval_filters(False, [small])
    vector = _direction(0.0)
    ran: list[str] = []

    def run(sql: str, values: list[Any]) -> list[Any]:
        ran.append(sql)
        return db.execute(sql, values).fetchall()

    rows, _ = passage_index.search(
        run,
        vector,
        vec=vector_literal(vector),
        columns=A._CHUNK_COLUMNS.format(superseded=superseded).replace(
            " FROM cmap.chunk c", ", (c.embedding <=> %s::vector) AS distance FROM cmap.chunk c", 1
        ),
        where=where,
        where_params=params,
        scoped=True,
        floor=A.SIMILARITY_FLOOR,
        # Fewer places than there are withdrawn texts nearer than the current one.
        limit=1,
        listing_where=where.replace(A._CURRENT_CHUNK, ""),
    )
    db.rollback()

    assert [str(row[1]) for row in rows] == [current]
    assert "relation inactive" not in ran[0] and "relation inactive" in ran[1]


def test_the_linked_search_uses_the_ranking_and_keeps_closed_documents_out(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1920: being linked gives no document a way past the filter."""
    open_ = _passage(db, SHARED, "linked-open")
    private = _passage(
        db, "Private deposit terms.", "linked-private",
        visibility_scope="restricted", allowed_employee_ids=[ALICE],
    )
    hidden = _passage(db, "Held deposit note.", "linked-held", visibility_scope="quarantined")
    gone = _passage(db, "Withdrawn deposit note.", "linked-gone")
    elsewhere = _passage(db, OTHER, "linked-unlinked")
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    db.commit()
    monkeypatch.setattr(get_settings(), "brain_passage_signature_search_enabled", True)
    searched: list[tuple[Any, set[str]]] = []
    real = passage_index.search

    def seen(*args: Any, **kwargs: Any) -> Any:
        rows, also = real(*args, **kwargs)
        if kwargs["limit"] == A.CHUNKS_RESTRICTED:
            searched.append((kwargs["where_params"][-1], {str(row[1]) for row in rows}))
        return rows, also

    monkeypatch.setattr(passage_index, "search", seen)
    monkeypatch.setattr(A, "_linked_rows", lambda *a, **k: pytest.fail("read every document"))
    linked = [open_, private, hidden, gone]
    strategies: list[str] = []

    A._select_chunks(_direction(0.0), linked, False, None, "deposit", strategies)

    assert searched == [(linked, {open_})]
    assert elsewhere not in searched[0][1]
    assert not [note for note in strategies if note.startswith("skipped_")]


def _linked(
    db: Any, sources: list[str], employee: str | None, functions: list[str] | None
) -> tuple[list[str], dict[str, set[str]], list[str]]:
    """The linked search's passages in order, the other holders, and its statements."""
    superseded, where, params = A._retrieval_filters(False, functions, employee)
    columns = A._CHUNK_COLUMNS.format(superseded=superseded).replace(
        " FROM cmap.chunk c",
        ", (c.embedding <=> %s::vector) AS distance FROM cmap.chunk c",
        1,
    )
    ran: list[str] = []
    real = A._bounded_rows

    def seen(conn: Any, name: str, sql: str, values: Any, **kwargs: Any) -> Any:
        ran.append(sql)
        return real(conn, name, sql, values, **kwargs)

    also: dict[str, list[dict[str, str]]] = {}
    strategies: list[str] = []
    with pytest.MonkeyPatch.context() as watch:
        watch.setattr(A, "_bounded_rows", seen)
        rows = A._ranked_linked_rows(
            db,
            sources,
            _direction(0.0),
            columns=columns,
            where=where,
            function_params=params,
            deadline=time.monotonic() + 30,
            strategies=strategies,
            also_in=also,
        )
    db.rollback()
    assert not strategies
    held = {key: {other["source_id"] for other in value} for key, value in also.items()}
    return [str(row[1]) for row in rows], held, ran


@pytest.mark.parametrize("employee", [None, ALICE])
@pytest.mark.parametrize("department", [False, True])
def test_reaching_linked_passages_from_their_documents_finds_the_same(
    db: Any, monkeypatch: pytest.MonkeyPatch, employee: str | None, department: bool
) -> None:
    """#1920: few linked passages are reached by document; never a different result."""
    functions = _seed_functions(db)
    open_ = _passage(db, SHARED, "narrow-open")
    copy = _passage(db, SHARED, "narrow-copy")
    other = _passage(db, OTHER, "narrow-other", theta=0.4)
    private = _passage(
        db, "Private deposit terms.", "narrow-private", theta=0.1,
        visibility_scope="restricted", allowed_employee_ids=[ALICE],
    )
    hidden = _passage(db, "Held note.", "narrow-held", visibility_scope="quarantined")
    unlinked = _passage(db, "Unlinked note.", "narrow-unlinked")
    faint = _passage(db, "Barely tagged note.", "narrow-faint", theta=0.2)
    rule = _passage(db, "Company rule.", "narrow-rule", theta=0.3, origin="business_rules")
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.1, 'auto')",
        (_chunk(db, faint), functions["licensing"]),
    )
    for source, key in (
        (open_, "licensing"), (copy, "licensing"), (private, "licensing"),
        (other, "logistics"), (hidden, "licensing"), (unlinked, "licensing"),
    ):
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.9, 'auto')",
            (_chunk(db, source), functions[key]),
        )
    db.commit()
    linked = [open_, copy, other, private, hidden, faint, rule]
    scope = [functions["licensing"]] if department else None

    few_rows, few_also, few_ran = _linked(db, linked, employee, scope)
    monkeypatch.setattr(passage_index, "FEW_PASSAGES", 1)
    many_rows, many_also, many_ran = _linked(db, linked, employee, scope)

    by_document = "FROM cmap.chunk_passage WHERE source_id = ANY"
    assert by_document in few_ran[1] and by_document not in many_ran[1]
    assert (few_rows, few_also) == (many_rows, many_also)
    # The long list asks for the department's tagged passages once, as a set.
    assert all(("c.id IN (SELECT cf.chunk_id" in sql) is False for sql in few_ran)
    assert ("c.id IN (SELECT cf.chunk_id" in many_ran[1]) == department
    assert rule in few_rows and (faint in few_rows) == (not department)
    assert open_ in few_rows or copy in few_rows
    assert (private in few_rows) == (employee == ALICE)
    assert (other in few_rows) == (not department)
    assert hidden not in few_rows and unlinked not in few_rows


# The listing as it was: each passage of the documents reached by itself.
OLD_COPIES_OF = (
    "(SELECT p.chunk_id AS id, p.source_id, p.key FROM cmap.chunk k "
    "CROSS JOIN LATERAL (SELECT chunk_id, source_id, key FROM cmap.chunk_passage "
    "WHERE chunk_id = k.id OFFSET 0) p "
    "WHERE k.source_id = ANY(%s::uuid[])) c "
    "JOIN cmap.source s ON s.id = c.source_id"
)


@pytest.mark.parametrize("employee", [None, ALICE])
@pytest.mark.parametrize("department", [False, True])
def test_listing_by_document_gives_the_copies_of_the_listing_by_passage(
    db: Any, employee: str | None, department: bool
) -> None:
    """#1920: same copies, whoever asks, and also after a passage changes documents."""
    functions = _seed_functions(db)
    open_ = _passage(db, SHARED, "by-doc-open")
    other = _passage(db, OTHER, "by-doc-other")
    private = _passage(
        db, "Private deposit terms.", "by-doc-private",
        visibility_scope="restricted", allowed_employee_ids=[ALICE],
    )
    moved = _passage(db, "Moved note.", "by-doc-moved")
    emptied = _passage(db, "Emptied note.", "by-doc-emptied")
    unnamed = _passage(db, "Unnamed note.", "by-doc-unnamed")
    for source, key in (
        (open_, "licensing"), (private, "licensing"), (other, "logistics"),
        (moved, "licensing"), (unnamed, "licensing"),
    ):
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.9, 'auto')",
            (_chunk(db, source), functions[key]),
        )
    db.execute(
        "UPDATE cmap.chunk SET source_id = %s, ordinal = 9 WHERE id = %s",
        (open_, _chunk(db, moved)),
    )
    db.execute("UPDATE cmap.chunk SET embedding = NULL WHERE source_id = %s", (emptied,))
    db.commit()
    scope = [functions["licensing"]] if department else None
    _, where, params = A._retrieval_filters(False, scope, employee)
    named = [open_, other, private, moved, emptied]

    def copies(listing: str) -> list[tuple[str, ...]]:
        return sorted(
            tuple(str(v) for v in row)
            for row in db.execute(
                f"SELECT c.id, c.source_id, c.key FROM {listing} WHERE "
                f"{passage_index._OPEN_TIER}{where}",
                [named, *params],
            ).fetchall()
        )

    new, old = copies(passage_index._COPIES_OF), copies(OLD_COPIES_OF)
    db.rollback()
    assert new == old
    assert {row[1] for row in new} == (
        {str(open_)}
        | (set() if department else {str(other)})
        | ({str(private)} if employee == ALICE else set())
    )


@pytest.mark.parametrize("misled", [(), ("enable_nestloop",), ("enable_seqscan",)])
def test_named_documents_are_read_by_document(db: Any, misled: tuple[str, ...]) -> None:
    """#1920: index 196 holds every column, so a document's passages come together."""
    source = _passage(db, SHARED, "by-document")
    # Enough passages of other documents that the choice of index matters.
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, text, locator, token_count) "
        "SELECT %s, 100 + n, 'filler', '{}'::jsonb, 1 FROM generate_series(1, 20000) n",
        (source,),
    )
    db.execute(
        "INSERT INTO cmap.chunk_passage (chunk_id, key, source_id) "
        "SELECT id, gen_random_uuid(), md5((ordinal % 500)::text)::uuid "
        "FROM cmap.chunk WHERE ordinal > 100"
    )
    db.commit()
    # Tests build only the schema files start-up runs itself.
    run_sql(migrate.SQL_DIR / "196_chunk_passage_source_idx.sql")
    db.autocommit = True
    db.execute("VACUUM ANALYZE cmap.chunk_passage")
    db.autocommit = False
    for setting in misled:
        db.execute(f"SET LOCAL {setting} = off")
    plan = db.execute(
        "EXPLAIN (FORMAT JSON) SELECT DISTINCT c.key FROM " + passage_index._COPIES_OF,
        [[source]],
    ).fetchone()[0][0]["Plan"]

    def nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
        return [node] + [n for child in node.get("Plans", []) for n in nodes(child)]

    reads = nodes(plan)
    db.rollback()
    assert "chunk_passage_source_idx" in [n.get("Index Name") for n in reads]
    assert "chunk" not in [n.get("Relation Name") for n in reads]
