"""The ClickUp catalog must not hold a pooled connection over HTTP (#768)."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

from brain.intake import clickup_projection as cp


class _Pool:
    def __init__(self) -> None:
        self.open = 0

    @contextmanager
    def connection(self):
        self.open += 1
        try:
            yield SimpleNamespace(execute=lambda *a, **k: [])
        finally:
            self.open -= 1


def test_clickup_catalog_releases_connection_before_http(monkeypatch):
    pool = _Pool()
    seen: list[int] = []

    def fake_get(_client: Any, path: str) -> dict:
        seen.append(pool.open)
        return {"teams": []} if path == "/team" else {}

    monkeypatch.setattr(cp, "_clickup_get", fake_get)
    monkeypatch.setattr(cp, "_load_identities", lambda *a, **k: None)
    cp._load_catalog(pool, "token")
    assert seen == [0]
    assert pool.open == 0
