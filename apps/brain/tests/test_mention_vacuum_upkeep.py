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
