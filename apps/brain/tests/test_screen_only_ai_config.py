"""POP Admin AI Settings is the only source of models, endpoints and keys (#1363)."""

from __future__ import annotations

import base64
import os
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from brain import llm, seats
from brain.config import Settings, meta_api_key, openai_api_key, openrouter_api_key
from brain.function_assign import message_function_model
from brain.read.attachment_batch import attachment_model

SECRET = "ab" * 32  # 64 hex characters -> raw key bytes


def _seal(value: str) -> dict[str, Any]:
    iv = os.urandom(12)
    sealed = AESGCM(bytes.fromhex(SECRET)).encrypt(iv, value.encode(), None)
    return {
        "iv_b64": base64.b64encode(iv).decode(),
        "ciphertext_b64": base64.b64encode(sealed[:-16]).decode(),
        "auth_tag_b64": base64.b64encode(sealed[-16:]).decode(),
    }


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch) -> Settings:
    snapshot = {
        "assignments": [
            {"feature_key": "vision", "primary_model": "openai-direct/gpt-6-luna"},
            {"feature_key": "decision", "primary_model": "liquid/d1.3-ultra"},
        ],
        "provider_rules": [],
        "model_routes": [{"model_id": "gpt-6-luna", "provider_endpoint": "straitly-direct"}],
        "provider_keys": [
            {"provider_id": "openai", **_seal("screen-openai")},
            {"provider_id": "openrouter", **_seal("screen-openrouter")},
        ],
    }
    monkeypatch.setattr(seats, "read_runtime_config", lambda _url: snapshot)
    monkeypatch.setattr(seats, "_db_seats", lambda: pytest.fail("cmap.model_seat must be ignored"))
    seats.clear_cache()
    yield Settings(
        _env_file=None,
        shared_ai_database_url="postgresql://shared",
        ai_key_encryption_secret=SECRET,
        openai_api_key="env-openai",
        openrouter_api_key="env-openrouter",
        brain_meta_api_key="env-meta",
        brain_vision_model="env-vision",
        brain_frontier_model="env-frontier",
        brain_flat_model="env-flat",
    )
    seats.clear_cache()


def test_keys_come_only_from_the_screen(screen: Settings) -> None:
    assert openai_api_key(screen) == "screen-openai"
    assert openrouter_api_key(screen) == "screen-openrouter"
    assert meta_api_key(screen) is None  # not on the screen: no env fallback


def test_models_come_only_from_the_screen(screen: Settings) -> None:
    assert seats.stage_model(screen, "vision") == "openai-direct/gpt-6-luna"
    assert seats.stage_model(screen, "decision") == "liquid/d1.3-ultra"
    assert seats.stage_model(screen, "flat") is None  # env model ignored
    assert seats.frontier_model(screen) is None
    assert seats.shared_model_routes(screen) == {"gpt-6-luna": "straitly-direct"}
    assert attachment_model(screen) == "gpt-6-luna"


def test_env_still_applies_without_the_shared_database() -> None:
    local = Settings(_env_file=None, openai_api_key="env-openai", brain_meta_api_key="env-meta")
    assert openai_api_key(local) == "env-openai"
    assert meta_api_key(local) == "env-meta"


def test_refresh_removes_deleted_keys(
    screen: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert openai_api_key(screen) == "screen-openai"
    snapshot = seats.read_runtime_config("postgresql://shared")
    snapshot["provider_keys"] = []
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert openai_api_key(screen) is None
    assert openrouter_api_key(screen) is None


def test_screen_assignments_use_only_their_seat_and_the_flat_fallback(
    screen: Settings,
) -> None:
    snapshot = seats.read_runtime_config("postgresql://shared")
    snapshot["assignments"] += [
        {"feature_key": stage, "primary_model": model}
        for stage, model in (
            ("answer", "answer-model"),
            ("relations_messages", "relations-model"),
            ("flat", "flat-model"),
        )
    ]
    assert seats.stage_model(screen, "answer_global") is None
    assert message_function_model(screen) == "flat-model"


def test_glm_respects_disabled_screen_fallback(screen: Settings) -> None:
    snapshot = seats.read_runtime_config("postgresql://shared")
    snapshot["provider_keys"].append({"provider_id": "zai", **_seal("screen-zai")})
    snapshot["model_routes"].append({
        "model_id": "glm-5.3-flash", "provider_endpoint": "zai-coding",
        "fallback_endpoint": None,
    })
    assert llm.provider_chain("z-ai/glm-5.3-flash", screen) == [
        (llm.GLM_BASE_URL, "screen-zai"),
    ]


def test_hkdf_secret_matches_central_admin_derivation() -> None:
    key = seats._encryption_key("not-hex-not-base64-32")
    assert len(key) == 32
    assert seats._encryption_key(SECRET) == bytes.fromhex(SECRET)
