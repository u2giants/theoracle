"""Step 0 gate: the health endpoint reports the database."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from brain import main as main_mod
from brain.main import app


@pytest.fixture(autouse=True)
def _clear_graph_health_cache() -> Iterator[None]:
    """Keep monkeypatched FalkorDB tests isolated from cached health clients."""
    main_mod._close_health_graph_clients()
    yield
    main_mod._close_health_graph_clients()


def test_health_reports_db() -> None:
    """GET /health must report ok true and db true against a live Postgres."""
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["db"] is True
    assert "graph" in body


def test_health_stays_open() -> None:
    """Monitoring reads /health without a key."""
    assert TestClient(app).get("/health").status_code == 200


def test_api_docs_are_off_by_default() -> None:
    """#2086: the public address does not publish the API guide."""
    client = TestClient(app)
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(path).status_code == 404


def test_check_graph_uses_bounded_socket_timeout(monkeypatch: Any) -> None:
    """Advisory /health FalkorDB probe never blocks without a socket timeout."""
    seen: dict[str, Any] = {}

    class _FakeClient:
        def execute_command(self, cmd: str) -> str:
            seen["cmd"] = cmd
            return "PONG"

    def _fake_from_url(url: str, **kwargs: Any) -> _FakeClient:
        seen["url"] = url
        seen["kwargs"] = kwargs
        return _FakeClient()

    monkeypatch.setattr(main_mod.FalkorDB, "from_url", _fake_from_url)
    assert main_mod.check_graph() is True
    assert seen["cmd"] == "PING"
    assert seen["kwargs"]["socket_timeout"] == 2.0
    assert seen["kwargs"]["socket_connect_timeout"] == 2.0
    assert seen["kwargs"]["max_connections"] == 8


def test_check_graph_reuses_cached_client_and_recovers_after_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached health client is reused, survives transient errors, and closes on shutdown."""
    created: list[Any] = []
    fail_next_ping = False

    class _FakePool:
        def __init__(self) -> None:
            self.disconnect_calls = 0

        def disconnect(self) -> None:
            self.disconnect_calls += 1

    class _FakeClient:
        def __init__(self) -> None:
            self.connection = SimpleNamespace(connection_pool=_FakePool())
            self.ping_calls = 0

        def execute_command(self, cmd: str) -> str:
            assert cmd == "PING"
            self.ping_calls += 1
            if fail_next_ping:
                raise ConnectionError("falkordb unavailable")
            return "PONG"

    def _fake_from_url(url: str, **kwargs: Any) -> _FakeClient:
        assert kwargs["socket_timeout"] == 2.0
        assert kwargs["socket_connect_timeout"] == 2.0
        assert kwargs["max_connections"] == 8
        client = _FakeClient()
        created.append(client)
        return client

    monkeypatch.setattr(main_mod.FalkorDB, "from_url", _fake_from_url)

    for _ in range(10):
        assert main_mod.check_graph() is True
    assert len(created) == 1
    assert created[0].ping_calls == 10
    assert created[0].connection.connection_pool.disconnect_calls == 0

    fail_next_ping = True
    assert main_mod.check_graph() is False
    assert created[0].connection.connection_pool.disconnect_calls == 0

    fail_next_ping = False
    assert main_mod.check_graph() is True
    assert main_mod.check_graph() is True
    assert len(created) == 1
    assert created[0].ping_calls == 13
    assert created[0].connection.connection_pool.disconnect_calls == 0

    monkeypatch.setattr(main_mod, "flush_observations", lambda: None)
    monkeypatch.setattr(main_mod.ai_cost, "flush", lambda: None)
    monkeypatch.setattr(main_mod, "page_connections", nullcontext)

    async def _shutdown() -> None:
        async with main_mod._lifespan(main_mod.app):
            pass

    asyncio.run(_shutdown())
    assert created[0].connection.connection_pool.disconnect_calls == 1

    assert main_mod.check_graph() is True
    assert len(created) == 2


def test_check_graph_concurrent_checks_and_isolated_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3+ simultaneous health checks succeed and one failing check does not disrupt siblings."""
    created: list[Any] = []
    call_lock = threading.Lock()
    in_flight_barrier = threading.Barrier(4)
    sibling_in_flight = threading.Event()
    sibling_release = threading.Event()

    class _FakePool:
        def __init__(self, max_connections: int) -> None:
            self.max_connections = max_connections
            self.active = 0
            self.disconnect_calls = 0

        def acquire(self) -> None:
            with call_lock:
                if self.active >= self.max_connections:
                    raise ConnectionError("Too many connections")
                self.active += 1

        def release(self) -> None:
            with call_lock:
                self.active -= 1

        def disconnect(self) -> None:
            self.disconnect_calls += 1

    class _FakeClient:
        def __init__(self, max_connections: int) -> None:
            self.pool = _FakePool(max_connections)
            self.connection = SimpleNamespace(connection_pool=self.pool)
            self.next_call = 0

        def execute_command(self, cmd: str) -> str:
            assert cmd == "PING"
            self.pool.acquire()
            try:
                with call_lock:
                    call_id = self.next_call
                    self.next_call += 1
                if call_id < 4:
                    in_flight_barrier.wait(timeout=5)
                elif call_id == 4:
                    sibling_in_flight.set()
                    assert sibling_release.wait(timeout=5)
                    if self.pool.disconnect_calls > 0:
                        raise ConnectionError("pool was disconnected mid-flight")
                else:
                    raise ConnectionError("single check failed")
                return "PONG"
            finally:
                self.pool.release()

    def _fake_from_url(url: str, **kwargs: Any) -> _FakeClient:
        client = _FakeClient(kwargs["max_connections"])
        created.append(client)
        return client

    monkeypatch.setattr(main_mod.FalkorDB, "from_url", _fake_from_url)

    # Phase 1: 4 simultaneous checks all succeed within max_connections.
    results: list[bool] = []
    results_lock = threading.Lock()

    def _run_probe() -> None:
        ok = main_mod.check_graph()
        with results_lock:
            results.append(ok)

    threads = [threading.Thread(target=_run_probe) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert results == [True, True, True, True]
    assert len(created) == 1

    # Phase 2: while a sibling check is in flight, a failing check does not disconnect it.
    sibling_result: list[bool] = []

    def _run_sibling() -> None:
        sibling_result.append(main_mod.check_graph())

    sibling_thread = threading.Thread(target=_run_sibling)
    sibling_thread.start()
    assert sibling_in_flight.wait(timeout=5)

    assert main_mod.check_graph() is False
    assert created[0].connection.connection_pool.disconnect_calls == 0

    sibling_release.set()
    sibling_thread.join(timeout=5)
    assert sibling_result == [True]
