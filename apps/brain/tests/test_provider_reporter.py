"""Provider outcome reporting: bounded, one connection, never blocking (popcre/shared-db#8153)."""

from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from brain import main, provider_registry, shared_ai_store
from brain.config import Settings
from brain.provider_reporter import ProviderReporter

_CONFIG = Settings(shared_ai_database_url="shared-db-test")


class _FakeConnection:
    """Records what is sent; ``error`` is raised once by the next batch."""

    def __init__(self) -> None:
        self.closed = False
        self.rows: list[tuple] = []
        self.statements: list[str] = []
        self.error: Exception | None = None

    def transaction(self):
        return nullcontext()

    def execute(self, sql, columns=None):
        self.statements.append(sql)
        if columns is None:
            return
        error, self.error = self.error, None
        if error:
            raise error
        if "poison" in columns[0]:
            raise psycopg.DataError("bad row")
        self.rows.extend(zip(*columns, strict=True))

    def close(self):
        self.closed = True


@pytest.fixture
def pooler(monkeypatch):
    """A fake shared database that counts how many connections were opened."""
    opened: list[_FakeConnection] = []

    def connect(*_args, **_kwargs):
        opened.append(_FakeConnection())
        return opened[-1]

    monkeypatch.setattr(shared_ai_store._SharedConnection, "connect", connect)
    monkeypatch.setattr(provider_registry, "get_settings", lambda: _CONFIG)
    monkeypatch.setattr(provider_registry, "provider_tag_for_name", lambda _model, name: name)
    monkeypatch.setattr(provider_registry, "_observation_store", shared_ai_store.ObservationStore())

    def reporter(**options):
        made = ProviderReporter(provider_registry._send_observations, **options)
        monkeypatch.setattr(provider_registry, "_reporter", made)
        return made

    return SimpleNamespace(opened=opened, reporter=reporter)


def _report(model="z-ai/test", scopes=("text",)):
    provider_registry.report_observation(model, "relace/fp4", scopes, "http_error", "other")


def test_5000_reports_use_one_connection(pooler):
    reporter = pooler.reporter(queue_size=5000)
    callers = [
        threading.Thread(target=lambda: [_report() for _ in range(250)]) for _ in range(20)
    ]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()
    assert reporter.flush(30)
    assert len(pooler.opened) == 1
    assert len(pooler.opened[0].rows) == 5000
    assert reporter.stats() == {"queued": 0, "sent": 5000, "failed": 0, "dropped": 0}


def test_report_observation_returns_without_waiting_on_the_database():
    release = threading.Event()
    reporter = ProviderReporter(lambda batch: release.wait(10) and len(batch))
    started = time.monotonic()
    for n in range(100):
        reporter.submit(n)
    assert time.monotonic() - started < 1
    assert reporter.stats()["sent"] == 0
    release.set()
    assert reporter.flush()
    assert reporter.stats()["sent"] == 100


def test_queue_overflow_drops_oldest_and_counts_it():
    started, release, saved = threading.Event(), threading.Event(), []

    def send(batch):
        started.set()
        release.wait(10)
        saved.extend(batch)
        return len(batch)

    reporter = ProviderReporter(send, queue_size=3, batch_size=1)
    reporter.submit(0)
    assert started.wait(5)
    for n in range(1, 6):
        reporter.submit(n)
    assert reporter.stats() == {"queued": 4, "sent": 0, "failed": 0, "dropped": 2}
    release.set()
    assert reporter.flush()
    assert saved == [0, 3, 4, 5]


def test_worker_reconnects_after_a_dropped_connection(pooler):
    waits = []
    reporter = pooler.reporter(sleep=waits.append)
    _report()
    assert reporter.flush()
    pooler.opened[0].error = psycopg.OperationalError("server closed the connection")
    _report("z-ai/after")
    assert reporter.flush()
    assert pooler.opened[0].closed
    assert len(pooler.opened) == 2
    assert [row[0] for row in pooler.opened[1].rows] == ["z-ai/after"]
    assert waits == [1.0]
    assert reporter.stats() == {"queued": 0, "sent": 2, "failed": 0, "dropped": 0}


def test_shutdown_flush_is_bounded():
    release = threading.Event()
    reporter = ProviderReporter(lambda batch: release.wait(10) and len(batch))
    for n in range(1000):
        reporter.submit(n)
    started = time.monotonic()
    assert reporter.flush(0.2) is False
    assert time.monotonic() - started < 2
    release.set()
    assert reporter.flush()


def test_reporter_drops_oldest_and_never_blocks_when_the_database_is_down():
    waits, recovered = [], threading.Event()

    def send(batch):
        if len(waits) < 10:
            raise psycopg.OperationalError("too many connections for role")
        recovered.wait(10)
        return len(batch)

    reporter = ProviderReporter(send, queue_size=20, batch_size=5, sleep=waits.append)
    started = time.monotonic()
    for n in range(500):
        reporter.submit(n)
    assert time.monotonic() - started < 1
    assert reporter.stats()["queued"] <= 25
    recovered.set()
    assert reporter.flush()
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60, 60, 60]
    stats = reporter.stats()
    assert stats["dropped"] >= 475
    assert stats["sent"] + stats["dropped"] == 500


def test_one_bad_report_does_not_lose_the_others(pooler, caplog):
    reporter = pooler.reporter()
    for model in ("a/1", "poison", "a/2"):
        reporter.submit((model, "relace/fp4", "text", "other", None))
    assert reporter.flush()
    assert reporter.stats() == {"queued": 0, "sent": 2, "failed": 1, "dropped": 0}
    assert {row[0] for conn in pooler.opened for row in conn.rows} == {"a/1", "a/2"}


def test_observation_detail_is_truncated_and_bound_as_a_parameter(pooler):
    hostile = "x'); DROP TABLE t; --\x00\n" + "y" * 1_000_000
    store = shared_ai_store.ObservationStore()
    store.append("shared-db-test", [("m", "p", "text", "other", hostile), ("m", "p", "text", "ok", None)])
    detail = pooler.opened[0].rows[0][4]
    assert detail == hostile[:500].replace("\x00", "")
    assert pooler.opened[0].rows[1][4] is None
    assert not any("DROP TABLE" in sql for sql in pooler.opened[0].statements)


def test_unconfigured_instance_queues_nothing(monkeypatch):
    monkeypatch.setattr(provider_registry, "get_settings", Settings)
    monkeypatch.setattr(
        provider_registry, "_reporter",
        SimpleNamespace(submit=lambda _item: pytest.fail("nothing to report to")),
    )
    _report()


def test_health_shows_report_totals_and_shutdown_flushes(monkeypatch):
    flushed = []
    monkeypatch.setattr(main, "check_database", lambda _settings: True)
    monkeypatch.setattr(main, "check_graph", lambda _settings: True)
    monkeypatch.setattr(main, "flush_observations", lambda: flushed.append(True))
    with TestClient(main.app) as client:
        reports = client.get("/health").json()["provider_reports"]
        assert set(reports) == {"queued", "sent", "failed", "dropped"}
        assert flushed == []
    assert flushed == [True]
