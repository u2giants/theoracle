"""A concurrent index file rebuilds an index an interrupted build left invalid."""

import pytest

from brain.config import get_settings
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


def test_start_up_defers_concurrent_index_files(db, monkeypatch):
    """Start-up never waits on a CONCURRENTLY build; the background step runs it."""
    from brain import migrate as migrate_mod

    ran: list[str] = []
    monkeypatch.setattr(
        migrate_mod, "run_sql", lambda path, **kw: ran.append(path.name)
    )
    names = [p.name for p in sorted(migrate_mod.SQL_DIR.glob("*.sql"))]
    concurrent = [
        n for n in names if migrate_mod.is_concurrent_index(migrate_mod.SQL_DIR / n)
    ]
    assert "071_process_event_activity_index.sql" in concurrent

    migrate_mod.migrate(replay_all=True)
    assert ran == [n for n in names if n not in concurrent]

    ran.clear()
    assert migrate_mod.build_concurrent_indexes() == []
    assert ran == concurrent

    # The standalone command has no background step, so it builds everything.
    ran.clear()
    monkeypatch.setenv("BRAIN_MIGRATE_REPLAY_ALL", "true")
    get_settings.cache_clear()
    migrate_mod.main()
    assert sorted(ran) == names


def test_standalone_migration_reports_a_failed_index(monkeypatch):
    from brain import migrate as migrate_mod

    def _fail(path):
        raise RuntimeError("timed out")

    monkeypatch.setattr(migrate_mod, "migrate", lambda: None)
    monkeypatch.setattr(migrate_mod, "run_sql", _fail)
    with pytest.raises(SystemExit, match="071_process_event_activity_index.sql"):
        migrate_mod.main()


def test_unique_concurrent_index_is_not_deferred(tmp_path):
    from brain.migrate import is_concurrent_index

    path = tmp_path / "x.sql"
    path.write_text("CREATE UNIQUE INDEX CONCURRENTLY a_idx ON t (a);", encoding="utf-8")
    assert not is_concurrent_index(path)
    path.write_text("CREATE INDEX CONCURRENTLY unique_a_idx ON t (a);", encoding="utf-8")
    assert is_concurrent_index(path)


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


def test_drop_index_concurrently_runs_autocommit(db, tmp_path):
    """Multi-statement DROP INDEX CONCURRENTLY runs outside a transaction."""
    from brain import migrate as migrate_mod

    with get_pool().connection() as conn:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS _test_drop_concurrent_a ON cmap.entity (entity_type)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS _test_drop_concurrent_b ON cmap.entity (canonical_name)"
        )
        conn.commit()

    sql = tmp_path / "167_drop_test.sql"
    sql.write_text(
        "-- comment; with semicolon\n"
        "DROP INDEX CONCURRENTLY IF EXISTS cmap._test_drop_concurrent_a;\n"
        "DROP INDEX CONCURRENTLY IF EXISTS cmap._test_drop_concurrent_b;\n",
        encoding="utf-8",
    )
    assert migrate_mod.is_concurrent_index(sql)
    assert migrate_mod.is_concurrent_index(
        migrate_mod.SQL_DIR / "167_retire_redundant_indexes.sql"
    )

    applied: list[bool] = []
    run_sql(sql, on_applied=lambda c: applied.append(c.autocommit))
    assert applied == [True]
    # Safe to repeat once the indexes are already gone.
    run_sql(sql)

    with get_pool().connection() as conn:
        assert conn.autocommit is False
        rows = conn.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'cmap' AND indexname = ANY(%s)",
            (["_test_drop_concurrent_a", "_test_drop_concurrent_b"],),
        ).fetchall()
    assert rows == []
