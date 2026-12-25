"""POP Admin AI Settings is the only source of models, endpoints and keys (#1363)."""

from __future__ import annotations

import base64
import copy
import json
import logging
import os
import time
import urllib.error
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from brain import llm, seats, shared_ai_store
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


# Routes-read failures: the same three behaviours on the database path and the web path.
ROUTES_URL = "https://supabase.example.test/rest/v1/rpc/get_ai_model_routes"
SECRET_TEXT = "synthetic-secret-7f3a"
GOOD_ROUTES = [{"model_id": "gpt-6-luna", "provider_endpoint": "straitly-direct"}]
RUNTIME_CONFIG = {
    "assignments": [{"feature_key": "answer", "primary_model": "gpt-6-luna", "fallback_model": None}],
    "provider_rules": [
        {"model_id": "gpt-6-luna", "provider_slug": "straitly", "task_scope": "text", "status": "active"},
    ],
}
MISSING_ROUTES = {
    "database": lambda: psycopg.errors.UndefinedFunction("function core.get_oracle_ai_model_routes() does not exist"),
    "web": lambda: urllib.error.HTTPError(ROUTES_URL, 404, "Not Found", {}, None),
}
FAILING_ROUTES = {
    "database": lambda: psycopg.errors.QueryCanceled(f"canceling statement due to timeout {SECRET_TEXT}"),
    "web": lambda: TimeoutError(f"timed out {SECRET_TEXT}"),
}


class _Rows:
    def __init__(self, row: tuple[Any, ...]) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...]:
        return self._row


class _SharedDatabase:
    """Stands in for the shared database connection; the routes statement follows state."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.failed = False

    def execute(self, sql: str) -> _Rows:
        if "get_oracle_ai_routing" in sql:
            return _Rows((copy.deepcopy(RUNTIME_CONFIG),))
        if "get_oracle_ai_model_routes" in sql:
            outcome = self.state["routes"]
            if isinstance(outcome, BaseException):
                self.failed = True
                raise outcome
            return _Rows((copy.deepcopy(outcome),))
        if "get_oracle_ai_provider_keys" in sql:
            if self.failed:  # a failed statement must be rolled back before the next read
                self.state["violations"].append(sql)
            return _Rows(([],))
        raise AssertionError(f"unexpected statement: {sql}")

    def rollback(self) -> None:
        self.failed = False


class _Response:
    def __init__(self, body: Any) -> None:
        self._body = json.dumps(body).encode("utf-8")

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _state(routes: Any) -> dict[str, Any]:
    return {"routes": routes, "violations": []}


def _install(path: str, monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> Settings:
    """Point the real shared-settings read at a fake database ("database") or fake web API ("web")."""
    if path == "database":

        @contextmanager
        def connect(_url: str, *, read_only: bool = False) -> Iterator[_SharedDatabase]:
            yield _SharedDatabase(state)

        monkeypatch.setattr(shared_ai_store, "_connect", connect)
        return Settings(_env_file=None, shared_ai_database_url="postgresql://shared.example.test/synthetic")

    def urlopen(req: Any, timeout: float | None = None) -> _Response:
        if req.full_url.endswith("/rpc/get_app_ai_runtime_config"):
            return _Response(RUNTIME_CONFIG)
        outcome = state["routes"]
        if isinstance(outcome, BaseException):
            raise outcome
        return _Response(outcome)

    monkeypatch.setattr(seats.urllib.request, "urlopen", urlopen)
    return Settings(
        _env_file=None, shared_ai_database_url=None,
        supabase_url="https://supabase.example.test", supabase_service_role_key="synthetic-service-key",
    )


@pytest.fixture
def fresh_seats() -> Iterator[None]:
    seats.clear_cache()
    yield
    seats.clear_cache()


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.levelno >= logging.WARNING]


@pytest.mark.parametrize("path", ["database", "web"])
def test_missing_routes_function_is_quiet(
    path: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fresh_seats: None,
) -> None:
    state = _state(MISSING_ROUTES[path]())
    settings = _install(path, monkeypatch, state)
    assert seats.shared_model_routes(settings) == {}
    assert _warnings(caplog) == []
    assert state["violations"] == []
    assert seats._SHARED_CACHE_SECONDS - 100 < seats._shared_next_attempt_at - time.monotonic() <= 3600


@pytest.mark.parametrize("path", ["database", "web"])
def test_routes_failure_keeps_last_good_and_warns(
    path: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fresh_seats: None,
) -> None:
    state = _state(GOOD_ROUTES)
    settings = _install(path, monkeypatch, state)
    assert seats.shared_model_routes(settings) == {"gpt-6-luna": "straitly-direct"}
    state["routes"] = FAILING_ROUTES[path]()
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0.0)
    assert seats.shared_model_routes(settings) == {"gpt-6-luna": "straitly-direct"}
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "keeping last known routes" in warnings[0].getMessage()
    assert SECRET_TEXT not in caplog.text
    assert state["violations"] == []
    assert 55 < seats._shared_next_attempt_at - time.monotonic() <= 60


@pytest.mark.parametrize("path", ["database", "web"])
def test_routes_failure_retries_after_a_minute(
    path: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fresh_seats: None,
) -> None:
    state = _state(FAILING_ROUTES[path]())
    settings = _install(path, monkeypatch, state)
    assert seats.shared_model_routes(settings) == {}
    assert 55 < seats._shared_next_attempt_at - time.monotonic() <= 60
    state["routes"] = GOOD_ROUTES
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0.0)
    assert seats.shared_model_routes(settings) == {"gpt-6-luna": "straitly-direct"}
    assert state["violations"] == []
    assert SECRET_TEXT not in caplog.text
