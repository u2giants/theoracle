"""Autovacuum keeps relation's and chunk_function's visibility maps fresh (#1920)."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.config import get_settings
from brain.db import run_sql
from brain.migrate import SQL_DIR

FILE = SQL_DIR / "163_relation_vacuum_updates.sql"
WANTED = {
    "autovacuum_vacuum_scale_factor=0.02",
    "autovacuum_vacuum_insert_scale_factor=0.02",
    "autovacuum_vacuum_cost_delay=10",
    "autovacuum_vacuum_cost_limit=200",
}


def _options(db: Any, table: str) -> set[str]:
    row = db.execute("SELECT reloptions FROM pg_class WHERE oid = %s::regclass", (table,))
    options = set(row.fetchone()[0] or [])
    db.rollback()
    return options


def _reset(db: Any) -> None:
    names = ", ".join(sorted(option.split("=")[0] for option in WANTED))
    for table in ("cmap.relation", "cmap.chunk_function"):
        db.execute(f"ALTER TABLE {table} RESET ({names})")
    db.commit()


def test_both_tables_are_set_and_a_replay_is_safe(db: Any) -> None:
    _reset(db)
    for _ in range(2):
        run_sql(FILE)
    assert WANTED <= _options(db, "cmap.relation")
    assert WANTED <= _options(db, "cmap.chunk_function")


def test_a_locked_table_does_not_stop_start_up(db: Any) -> None:
    _reset(db)
    with psycopg.connect(get_settings().database_url) as holder:
        holder.execute("LOCK TABLE cmap.relation IN SHARE UPDATE EXCLUSIVE MODE")
        run_sql(FILE)
        holder.rollback()
    assert not WANTED & _options(db, "cmap.relation")
    assert WANTED <= _options(db, "cmap.chunk_function")

    run_sql(FILE)
    assert WANTED <= _options(db, "cmap.relation")
