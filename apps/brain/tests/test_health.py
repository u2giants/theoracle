"""Step 0 gate: the health endpoint reports the database."""

from __future__ import annotations

import asyncio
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
    assert seen["kwargs"]["max_connections"] == 2


def test_check_graph_reuses_cached_client_and_recovers_after_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached health client is reused, disconnected on error/shutdown, and recreated cleanly."""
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
        assert kwargs["max_connections"] == 2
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
    assert created[0].connection.connection_pool.disconnect_calls == 1

    fail_next_ping = False
    assert main_mod.check_graph() is True
    assert main_mod.check_graph() is True
    assert len(created) == 2
    assert created[1].ping_calls == 2
    assert created[1].connection.connection_pool.disconnect_calls == 0

    monkeypatch.setattr(main_mod, "flush_observations", lambda: None)
    monkeypatch.setattr(main_mod.ai_cost, "flush", lambda: None)
    monkeypatch.setattr(main_mod, "page_connections", nullcontext)

    async def _shutdown() -> None:
        async with main_mod._lifespan(main_mod.app):
            pass

    asyncio.run(_shutdown())
    assert created[1].connection.connection_pool.disconnect_calls == 1

    assert main_mod.check_graph() is True
    assert len(created) == 3
