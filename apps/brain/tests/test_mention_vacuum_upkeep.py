"""Autovacuum keeps mention's visibility map fresh (#1920)."""

from __future__ import annotations

from typing import Any

from brain.db import run_sql
from brain.migrate import SQL_DIR


def test_the_setting_is_applied_and_safe_to_replay(db: Any) -> None:
    run_sql(SQL_DIR / "104_mention_vacuum_upkeep.sql")
    options = db.execute(
        "SELECT reloptions FROM pg_class WHERE oid = 'cmap.mention'::regclass"
    ).fetchone()[0]
    assert "autovacuum_vacuum_insert_scale_factor=0.02" in options


def test_updates_are_vacuumed_early_and_slowly(db: Any) -> None:
    for _ in range(2):
        run_sql(SQL_DIR / "159_mention_vacuum_updates.sql")
    options = db.execute(
        "SELECT reloptions FROM pg_class WHERE oid = 'cmap.mention'::regclass"
    ).fetchone()[0]
    assert {
        "autovacuum_vacuum_scale_factor=0.02",
        "autovacuum_vacuum_cost_delay=10",
        "autovacuum_vacuum_cost_limit=200",
        "autovacuum_vacuum_insert_scale_factor=0.02",
    } <= set(options)
