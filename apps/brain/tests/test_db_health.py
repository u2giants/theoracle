"""The database health check logs once when it turns unhealthy, not on every probe."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from brain import db

SECRET_TEXT = "synthetic-secret-91c2"


class _Conn:
    def __init__(self, healthy: bool) -> None:
        self.healthy = healthy

    def execute(self, _sql: str) -> None:
        if not self.healthy:
            raise psycopg.OperationalError(f"server closed the connection {SECRET_TEXT}")


class _FakePool:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[_Conn]:
        yield _Conn(self.state["healthy"])


def test_database_check_logs_once_when_it_turns_unhealthy(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(db, "_database_unhealthy", False)
    state: dict[str, Any] = {"healthy": True}
    monkeypatch.setattr(db, "get_pool", lambda _settings=None: _FakePool(state))
    cfg = SimpleNamespace(database_url="postgresql://synthetic.example.test/brain")
    results = []
    with caplog.at_level(logging.WARNING):
        for healthy in (False, False, True, False):
            state["healthy"] = healthy
            results.append(db.check_database(cfg))
    assert results == [False, False, True, False]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == db.logger.name]
    assert len(warnings) == 2
    assert all("OperationalError" in r.getMessage() for r in warnings)
    assert SECRET_TEXT not in caplog.text
