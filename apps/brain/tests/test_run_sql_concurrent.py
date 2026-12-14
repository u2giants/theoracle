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
