"""A concurrent index file rebuilds an index an interrupted build left invalid."""

from brain.db import get_pool, run_sql

_VALID = (
    "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
    "WHERE c.relname = 'process_event_activity_recent_idx'"
)


def test_invalid_concurrent_index_is_rebuilt(db, tmp_path):
    sql = tmp_path / "071.sql"
    sql.write_text(
        "-- test\nCREATE INDEX CONCURRENTLY IF NOT EXISTS process_event_activity_recent_idx\n"
        "  ON cmap.process_event (origin, activity, occurred_at DESC, id DESC)\n"
        "  WHERE retracted_at IS NULL;\n",
        encoding="utf-8",
    )
    run_sql(sql)
    with get_pool().connection() as conn:
        assert conn.execute(_VALID).fetchone()[0] is True
        conn.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = "
            "'cmap.process_event_activity_recent_idx'::regclass"
        )
        conn.commit()
        assert conn.execute(_VALID).fetchone()[0] is False

    run_sql(sql)

    with get_pool().connection() as conn:
        assert conn.execute(_VALID).fetchone()[0] is True


def test_start_up_defers_concurrent_index_files(monkeypatch):
    """Start-up never waits on a CONCURRENTLY build; the background step runs it."""
    from brain import migrate as migrate_mod

    ran: list[str] = []
    monkeypatch.setattr(migrate_mod, "run_sql", lambda path: ran.append(path.name))
    names = [p.name for p in sorted(migrate_mod.SQL_DIR.glob("*.sql"))]
    concurrent = [
        n for n in names if migrate_mod.is_concurrent_index(migrate_mod.SQL_DIR / n)
    ]
    assert "071_process_event_activity_index.sql" in concurrent

    for path in sorted(migrate_mod.SQL_DIR.glob("*.sql")):
        if not migrate_mod.is_concurrent_index(path):
            migrate_mod.run_sql(path)
    assert not set(ran) & set(concurrent)

    ran.clear()
    migrate_mod.build_concurrent_indexes()
    assert ran == concurrent


def test_timeout_repair_indexes_are_concurrent_and_build(db):
    from brain import migrate as migrate_mod

    names = (
        "085_extraction_function_prompt_chunk_index.sql",
        "086_mention_resolved_id_entity_index.sql",
    )
    for name in names:
        path = migrate_mod.SQL_DIR / name
        assert migrate_mod.is_concurrent_index(path)
        run_sql(path)
    with get_pool().connection() as conn:
        for index_name in (
            "extraction_function_prompt_chunk_idx",
            "mention_resolved_id_entity_idx",
        ):
            assert conn.execute(
                "SELECT i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = %s",
                (index_name,),
            ).fetchone() == (True,)
