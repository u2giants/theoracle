"""Start-up must survive a timed-out relation-status recompute (#768)."""

from __future__ import annotations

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

    def execute(self, sql: str, *args: Any) -> None:
        self.calls.append(sql)

    def commit(self) -> None:
        self.calls.append("commit")

    def rollback(self) -> None:
        self.calls.append("rollback")


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    def connection(self) -> _Conn:
        return self.conn


def test_status_recompute_timeout_does_not_stop_start_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _Conn()

    def timed_out(_conn: Any) -> dict[str, int]:
        raise psycopg.errors.QueryCanceled(
            "canceling statement due to statement timeout"
        )

    monkeypatch.setattr(migrate_mod, "run_sql", lambda path: None)
    monkeypatch.setattr(migrate_mod, "get_pool", lambda: _Pool(conn))
    monkeypatch.setattr(migrate_mod, "migrate_review_flags", lambda c: {"migrated": 0})
    monkeypatch.setattr(migrate_mod, "recompute_relation_status", timed_out)

    migrate_mod.migrate()

    assert conn.calls[0] == "commit"
    assert conn.calls[-1] == "rollback"
