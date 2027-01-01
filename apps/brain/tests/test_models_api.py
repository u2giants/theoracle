"""GET /models reports the env-configured model seats to the admin model page."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from conftest import TEST_TOKEN
from fastapi.testclient import TestClient

from brain.api import models as models_api
from brain.config import get_settings
from brain.seats import OPS_V4_STAGES

SEAT_KEYS = (
    "vision",
    "embed",
    "embed_dims",
    "flat_fallback",
    "relations",
    "relations_messages",
    "intake_gate",
    "resolve",
    "reports",
    "answer",
    "recommend",
    "grade",
    "decision_model",
)


@pytest.fixture()
def fresh_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Rebuild the settings cache around each test so env edits land."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_models_requires_the_token(client: TestClient) -> None:
    assert client.get("/models").status_code == 401
    assert client.get("/models", headers={"x-brain-token": "wrong"}).status_code == 401


@pytest.mark.parametrize("stage", OPS_V4_STAGES)
def test_put_model_rejects_pop_admin_seats(
    client: TestClient, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch, stage: str,
) -> None:
    # Oracle v4 plan, step 7B.3: all v4 seats are owned by POP Admin AI Settings.
    def unexpected_pool() -> None:
        pytest.fail("Rejected seat edit tried to open the model database")

    monkeypatch.setattr(models_api, "get_pool", unexpected_pool)
    response = client.put(f"/models/{stage}", headers=admin_headers, json={"model": "openai/test"})
    assert response.status_code == 400
    assert response.json() == {"detail": "Oracle v4 seats are managed in POP Admin AI Settings"}


def test_models_need_admin_or_service(
    client: TestClient, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    """An ordinary employee may not read the model list (#2079)."""
    for path in ("/models", "/models/route-guards"):
        assert client.get(path, headers=user_headers).status_code == 403
        assert client.get(path, headers=admin_headers).status_code == 200
        service = client.get(path, headers={"x-brain-token": TEST_TOKEN})
        assert service.status_code == 200


def test_models_reports_env_seats(
    client: TestClient, fresh_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_VISION_MODEL", "openai/test-vision")
    monkeypatch.setenv("BRAIN_EMBED_MODEL", "openai/test-embed")
    monkeypatch.setenv("BRAIN_EMBED_DIMS", "1024")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "anthropic/test-frontier")
    monkeypatch.setenv("BRAIN_CHAT_MODEL", "anthropic/test-chat")
    monkeypatch.setenv("BRAIN_EVAL_MODEL", "anthropic/test-eval")
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    get_settings.cache_clear()

    response = client.get("/models", headers={"x-brain-token": TEST_TOKEN})
    assert response.status_code == 200
    models = response.json()["models"]
    assert set(models) == set(SEAT_KEYS)
    assert models["vision"] == "openai/test-vision"
    assert models["embed"] == "openai/test-embed"
    assert models["embed_dims"] == 1024
    assert models["flat_fallback"] == "anthropic/test-frontier"
    assert models["relations"] == "anthropic/test-frontier"
    assert models["resolve"] == "anthropic/test-frontier"
    assert models["reports"] == "anthropic/test-frontier"
    assert models["answer"] == "anthropic/test-chat"
    assert models["recommend"] == "anthropic/test-frontier"
    assert models["grade"] == "anthropic/test-eval"
    assert models["decision_model"] == "liquid/d1.3-ultra"


def test_models_chat_and_eval_fall_back_to_frontier(
    client: TestClient, fresh_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "anthropic/test-frontier")
    monkeypatch.delenv("BRAIN_CHAT_MODEL", raising=False)
    monkeypatch.delenv("BRAIN_EVAL_MODEL", raising=False)
    get_settings.cache_clear()

    response = client.get("/models", headers={"x-brain-token": TEST_TOKEN})
    assert response.status_code == 200
    models = response.json()["models"]
    assert models["answer"] == "anthropic/test-frontier"
    assert models["grade"] == "anthropic/test-frontier"


def test_models_reports_nulls_when_unset(
    client: TestClient, fresh_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "BRAIN_VISION_MODEL",
        "BRAIN_EMBED_MODEL",
        "BRAIN_FRONTIER_MODEL",
        "BRAIN_CHAT_MODEL",
        "BRAIN_EVAL_MODEL",
        "BRAIN_DECISION_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()

    response = client.get("/models", headers={"x-brain-token": TEST_TOKEN})
    assert response.status_code == 200
    models = response.json()["models"]
    assert models["vision"] is None
    assert models["embed"] is None
    assert models["flat_fallback"] is None
    assert models["relations"] is None
    assert models["answer"] is None
    assert models["grade"] is None
    assert models["decision_model"] is None
    assert models["embed_dims"] == 1024


def test_models_reports_flat_model_when_set(
    client: TestClient, fresh_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "anthropic/test-frontier")
    monkeypatch.setenv("BRAIN_FLAT_MODEL", "flat/test-flat")
    get_settings.cache_clear()

    response = client.get("/models", headers={"x-brain-token": TEST_TOKEN})
    assert response.status_code == 200
    models = response.json()["models"]
    assert models["flat_fallback"] == "flat/test-flat"
    assert models["relations"] == "anthropic/test-frontier"
