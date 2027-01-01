"""Step 0 gate: the health endpoint reports the database."""

from __future__ import annotations

from fastapi.testclient import TestClient

from brain.main import app


def test_health_reports_db() -> None:
    """GET /health must report ok true and db true against a live Postgres."""
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["db"] is True
    assert "graph" not in body


def test_health_stays_open() -> None:
    """Monitoring reads /health without a key."""
    assert TestClient(app).get("/health").status_code == 200


def test_api_docs_are_off_by_default() -> None:
    """#2086: the public address does not publish the API guide."""
    client = TestClient(app)
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(path).status_code == 404
