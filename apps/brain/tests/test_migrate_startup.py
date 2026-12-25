"""Start-up must survive a timed-out relation-status recompute (#768)."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import psycopg
import pytest

import brain.migrate as migrate_mod


class _Conn:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def execute(self, sql: str, *args: Any) -> _Conn:
        self.calls.append(sql)
        return self

    def fetchone(self) -> None:
        return None  # no projection job is waiting

    def commit(self) -> None:
        self.calls.append("commit")

    def rollback(self) -> None:
        self.calls.append("rollback")


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    def connection(self) -> _Conn:
        return self.conn


def _timed_out(_conn: Any) -> dict[str, int]:
    raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")


def test_start_up_does_not_recompute_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1920: the whole-table recompute never comes before the API."""
    called: list[str] = []
    monkeypatch.setattr(migrate_mod, "run_sql", lambda path, **kw: None)
    monkeypatch.setattr(migrate_mod, "get_pool", lambda: _Pool(_Conn()))
    monkeypatch.setattr(migrate_mod, "_only_one_start_up", lambda: nullcontext({}))
    monkeypatch.setattr(
        migrate_mod, "recompute_relation_status", lambda c: called.append("recompute")
    )

    migrate_mod.migrate()

    assert called == []


def test_status_recompute_timeout_does_not_stop_start_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The background step logs a timeout; the indexes are already built."""
    built: list[str] = []
    monkeypatch.setattr(migrate_mod, "get_pool", lambda: _Pool(_Conn()))
    monkeypatch.setattr(migrate_mod, "bulk_read", lambda c: nullcontext())
    monkeypatch.setattr(migrate_mod, "recompute_relation_status", _timed_out)
    monkeypatch.setattr(
        migrate_mod, "build_concurrent_indexes", lambda: built.append("indexes")
    )

    migrate_mod.after_start_up()

    assert built == ["indexes"]


def test_indexes_are_built_before_the_recompute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1920: a slow recompute must not hold back the indexes."""
    done: list[str] = []
    monkeypatch.setattr(
        migrate_mod, "build_concurrent_indexes", lambda: done.append("indexes")
    )
    monkeypatch.setattr(
        migrate_mod, "refresh_relation_status", lambda: done.append("recompute")
    )

    migrate_mod.after_start_up()

    assert done == ["indexes", "recompute"]


def test_migrate_logs_each_file_time_and_total(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "001_tables.sql").write_text(
        "CREATE TABLE t (id int);", encoding="utf-8"
    )
    (tmp_path / "002_index.sql").write_text(
        "CREATE INDEX CONCURRENTLY ix_t ON t (id);", encoding="utf-8"
    )
    (tmp_path / "003_views.sql").write_text(
        "CREATE VIEW v AS SELECT 1;", encoding="utf-8"
    )
    ran: list[str] = []

    monkeypatch.setattr(migrate_mod, "SQL_DIR", tmp_path)
    monkeypatch.setattr(
        migrate_mod, "run_sql", lambda path, **kw: ran.append(path.name)
    )
    monkeypatch.setattr(migrate_mod, "get_pool", lambda: _Pool(_Conn()))
    monkeypatch.setattr(migrate_mod, "_only_one_start_up", lambda: nullcontext({}))
    monkeypatch.setattr(migrate_mod, "recompute_relation_status", lambda c: {})
    caplog.set_level(logging.INFO, logger="brain.migrate")

    migrate_mod.migrate()

    assert ran == ["001_tables.sql", "003_views.sql"]
    messages = [record.getMessage() for record in caplog.records]
    file_lines = [m for m in messages if m.startswith("migrate file:")]
    assert [line.split()[2] for line in file_lines] == [
        "001_tables.sql",
        "003_views.sql",
    ]
    total_lines = [m for m in messages if m.startswith("migrate files:")]
    assert len(total_lines) == 1
    assert total_lines[0].startswith("migrate files: 2 applied, 0 skipped in ")
    assert "002_index.sql" not in total_lines[0]
