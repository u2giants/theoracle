"""The database health check logs once when it turns unhealthy, not on every probe."""

from __future__ import annotations

import logging
import threading
import time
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


def test_get_pool_concurrent_cold_start_creates_single_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """16 concurrent cold-start callers construct at most one pool per pool type."""
    constructed: list[Any] = []
    construct_lock = threading.Lock()

    class _SlowFakePool:
        def __init__(self, **kwargs: Any) -> None:
            time.sleep(0.02)
            self.kwargs = kwargs
            self.closed = False
            with construct_lock:
                constructed.append(self)

        def close(self) -> None:
            self.closed = True

    cfg = SimpleNamespace(
        database_url="postgresql://synthetic.example.test/brain",
        brain_db_pool_size=13,
        brain_db_question_pool_size=10,
        brain_db_page_pool_size=6,
    )
    monkeypatch.setattr(db, "ConnectionPool", _SlowFakePool)
    monkeypatch.setattr(db, "_SharedPool", _SlowFakePool)

    def _run_scope(pool_scope: str) -> list[Any]:
        barrier = threading.Barrier(16)
        results: list[Any] = []
        errors: list[BaseException] = []
        results_lock = threading.Lock()

        def _worker() -> None:
            try:
                ctx = (
                    db.question_connections()
                    if pool_scope == "questions"
                    else db.page_connections()
                    if pool_scope == "pages"
                    else None
                )
                barrier.wait(timeout=5)
                if ctx is None:
                    pool = db.get_pool(cfg)
                else:
                    with ctx:
                        pool = db.get_pool(cfg)
                with results_lock:
                    results.append(pool)
            except BaseException as exc:  # noqa: BLE001
                with results_lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        assert not errors
        return results

    db.close_pools()
    try:
        for scope in ("jobs", "questions", "pages"):
            db.close_pools()
            constructed.clear()
            results = _run_scope(scope)
            assert len(results) == 16
            assert len(constructed) == 1
            assert len({id(pool) for pool in results}) == 1

            db.close_pools()
            assert constructed[0].closed is True
    finally:
        db.close_pools()
