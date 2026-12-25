"""Tests for correction triage fallback deduplication, error handling, and 502 responses."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import httpx
import pytest

from brain import correction_triage, llm
from brain import seats as seats_mod
from brain.config import Settings, get_settings
from brain.correction_triage import (
    CorrectionTriageError,
    _candidate_models,
    triage_correction_note,
)
from brain.provider_registry import ProviderRegistryUnavailable
from brain.seats import clear_cache as clear_seat_cache

EMPLOYEE_ID = "00000000-0000-4000-8000-0000000000b1"


@pytest.fixture(autouse=True)
def _isolate_seat_and_settings_cache() -> Iterator[None]:
    """Ensure seat and settings caches never leak across test orderings."""
    clear_seat_cache()
    get_settings.cache_clear()
    yield
    clear_seat_cache()
    get_settings.cache_clear()


class _FakeResult:
    def __init__(self, row: tuple[Any, ...] | None = None) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _FakeConn:
    def __init__(self, note_id: str) -> None:
        self.note_id = note_id
        self.recorded_errors: list[str] = []
        self.triaged: list[tuple[str, str, str]] = []
        self.commits = 0

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeResult:
        if "FROM cmap.correction_note cn" in sql:
            return _FakeResult(
                (
                    self.note_id,
                    None,
                    "Company-wide",
                    "/map/overview",
                    "Wrong owner listed",
                    "Compliance owns factory audits.",
                )
            )
        if "SET ai_triage_error = %s" in sql:
            self.recorded_errors.append(str(params[0]))
            return _FakeResult()
        if "SET ai_summary = %s" in sql:
            self.triaged.append((str(params[0]), str(params[1]), str(params[2])))
            return _FakeResult()
        return _FakeResult()

    def commit(self) -> None:
        self.commits += 1


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    @contextmanager
    def connection(self) -> Iterator[_FakeConn]:
        yield self._conn


def _install_fake_pool(monkeypatch: pytest.MonkeyPatch, note_id: str) -> _FakeConn:
    conn = _FakeConn(note_id)
    pool = _FakePool(conn)
    monkeypatch.setattr(correction_triage, "get_pool", lambda settings=None: pool)
    return conn


def test_candidate_models_deduplicates_equivalent_provider_and_model_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No DB seats and all stage-specific env vars unset: every fallback stage
    # resolves to brain_frontier_model, so only one candidate is returned.
    monkeypatch.setattr(seats_mod, "_db_seats", lambda: {})
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    default_cfg = Settings(brain_frontier_model="anthropic/claude-sonnet-4")
    assert _candidate_models(default_cfg) == [("intake_gate", "anthropic/claude-sonnet-4")]

    # When openai_api_key IS set (even alongside openrouter_api_key), both
    # openai/<id> and openai-api/<id> resolve to (OPENAI_BASE_URL, <id>).
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-5-mini",
            "flat": "openai-api/gpt-5-mini",
            "relations": "z-ai/glm-5.3-flash",
        },
    )
    direct_cfg = Settings(
        openrouter_api_key="or-key",
        openai_api_key="sk-direct",
    )
    assert _candidate_models(direct_cfg) == [
        ("intake_gate", "openai/gpt-5-mini"),
        ("relations", "z-ai/glm-5.3-flash"),
    ]

    # When only openrouter_api_key is set (no direct OpenAI key), openai/gpt-5-mini
    # falls back to OpenRouter while openai-api/gpt-5-mini targets OpenAI direct.
    or_fallback_cfg = Settings(
        openrouter_api_key="or-key",
        openai_api_key=None,
    )
    assert _candidate_models(or_fallback_cfg) == [
        ("intake_gate", "openai/gpt-5-mini"),
        ("flat", "openai-api/gpt-5-mini"),
        ("relations", "z-ai/glm-5.3-flash"),
    ]


def test_candidate_models_raises_when_no_model_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(seats_mod, "_db_seats", lambda: {})
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    with pytest.raises(CorrectionTriageError, match="no model configured"):
        _candidate_models(Settings())


def test_triage_same_provider_target_across_stages_attempted_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_id = str(uuid4())
    conn = _install_fake_pool(monkeypatch, note_id)
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-5-mini",
            "flat": "openai-api/gpt-5-mini",
            "relations": "openai/gpt-5-mini",
        },
    )
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    cfg = Settings(openrouter_api_key=None, openai_api_key="sk-direct")

    tried: list[str] = []

    def fail_once(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        tried.append(str(payload["model"]))
        raise CorrectionTriageError("HTTP 429 rate limited")

    monkeypatch.setattr(llm, "post_chat_json_body", fail_once)
    with pytest.raises(CorrectionTriageError, match="HTTP 429 rate limited"):
        triage_correction_note(note_id, settings=cfg)

    assert tried == ["openai/gpt-5-mini"]
    assert conn.recorded_errors == ["openai/gpt-5-mini: HTTP 429 rate limited"]


def test_triage_all_candidates_fail_records_combined_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_id = str(uuid4())
    conn = _install_fake_pool(monkeypatch, note_id)
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-6-luna",
            "flat": "z-ai/glm-5.3-flash",
            "relations": "meta-model-api/muse-spark-1.3-contributor",
        },
    )
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    cfg = Settings(openrouter_api_key="or-key")

    tried: list[str] = []

    def fail_every_model(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        model = str(payload["model"])
        tried.append(model)
        if model == "openai/gpt-6-luna":
            raise CorrectionTriageError("HTTP 403 daily limit exceeded")
        if model == "z-ai/glm-5.3-flash":
            raise httpx.ReadTimeout("timed out")
        raise CorrectionTriageError("correction triage reply missing summary")

    monkeypatch.setattr(llm, "post_chat_json_body", fail_every_model)
    with pytest.raises(CorrectionTriageError) as exc_info:
        triage_correction_note(note_id, settings=cfg)

    assert tried == [
        "openai/gpt-6-luna",
        "z-ai/glm-5.3-flash",
        "meta-model-api/muse-spark-1.3-contributor",
    ]
    assert len(conn.recorded_errors) == 1
    recorded = conn.recorded_errors[0]
    assert len(recorded) <= 500
    assert "openai/gpt-6-luna: HTTP 403 daily limit exceeded" in recorded
    assert "z-ai/glm-5.3-flash: timed out" in recorded
    assert (
        "meta-model-api/muse-spark-1.3-contributor: correction triage reply missing summary"
        in recorded
    )
    assert recorded == str(exc_info.value)


def test_triage_combined_error_truncates_per_attempt_and_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_id = str(uuid4())
    conn = _install_fake_pool(monkeypatch, note_id)
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-6-luna",
            "flat": "z-ai/glm-5.3-flash",
            "relations": "meta-model-api/muse-spark-1.3-contributor",
        },
    )
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    cfg = Settings(openrouter_api_key="or-key")

    def fail_long(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        model = str(payload["model"])
        if model == "openai/gpt-6-luna":
            raise CorrectionTriageError("403-budget-" + ("x" * 300))
        if model == "z-ai/glm-5.3-flash":
            raise httpx.ReadTimeout("")
        raise CorrectionTriageError("validation-" + ("y" * 300))

    monkeypatch.setattr(llm, "post_chat_json_body", fail_long)
    with pytest.raises(CorrectionTriageError):
        triage_correction_note(note_id, settings=cfg)

    recorded = conn.recorded_errors[0]
    assert len(recorded) <= 500
    assert "openai/gpt-6-luna: 403-budget-" in recorded
    assert "z-ai/glm-5.3-flash: ReadTimeout" in recorded
    assert "meta-model-api/muse-spark-1.3-contributor: validation-" in recorded


def test_triage_provider_registry_unavailable_triggers_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_id = str(uuid4())
    conn = _install_fake_pool(monkeypatch, note_id)
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-6-luna",
            "flat": "z-ai/glm-5.3-flash",
        },
    )
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    cfg = Settings(openrouter_api_key="or-key")

    tried: list[str] = []

    def fallback_on_registry(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        model = str(payload["model"])
        tried.append(model)
        if model == "openai/gpt-6-luna":
            raise ProviderRegistryUnavailable("registry snapshot unavailable")
        return {
            "choices": [
                {
                    "message": {
                        "content": (
                            '{"summary": "Compliance owns factory audits.", '
                            '"suggested_action": "apply_ideal_policy", '
                            '"reason": "Clarifies authoritative owner."}'
                        )
                    }
                }
            ]
        }

    monkeypatch.setattr(llm, "post_chat_json_body", fallback_on_registry)
    result = triage_correction_note(note_id, settings=cfg)
    assert tried == ["openai/gpt-6-luna", "z-ai/glm-5.3-flash"]
    assert result["suggested_action"] == "apply_ideal_policy"
    assert conn.recorded_errors == []
    assert len(conn.triaged) == 1


def test_triage_unexpected_exception_does_not_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_id = str(uuid4())
    conn = _install_fake_pool(monkeypatch, note_id)
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-6-luna",
            "flat": "z-ai/glm-5.3-flash",
            "relations": "meta-model-api/muse-spark-1.3-contributor",
        },
    )
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    cfg = Settings(openrouter_api_key="or-key")

    tried: list[str] = []

    def raise_bug_on_second(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        model = str(payload["model"])
        tried.append(model)
        if model == "openai/gpt-6-luna":
            raise CorrectionTriageError("HTTP 403 daily limit exceeded")
        raise TypeError("unexpected payload bug")

    monkeypatch.setattr(llm, "post_chat_json_body", raise_bug_on_second)
    with pytest.raises(TypeError, match="unexpected payload bug"):
        triage_correction_note(note_id, settings=cfg)

    # Must stop on TypeError without trying the 3rd candidate.
    assert tried == ["openai/gpt-6-luna", "z-ai/glm-5.3-flash"]
    assert len(conn.recorded_errors) == 1
    assert "openai/gpt-6-luna: HTTP 403 daily limit exceeded" in conn.recorded_errors[0]
    assert "z-ai/glm-5.3-flash: TypeError: unexpected payload bug" in conn.recorded_errors[0]


def test_triage_endpoint_returns_502_when_all_fallback_candidates_fail_db(
    client: Any,
    db: Any,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for stage, model in (
        ("intake_gate", "openai/gpt-6-luna"),
        ("flat", "z-ai/glm-5.3-flash"),
        ("relations", "meta-model-api/muse-spark-1.3-contributor"),
    ):
        db.execute(
            "INSERT INTO cmap.model_seat (stage, model) VALUES (%s, %s) "
            "ON CONFLICT (stage) DO UPDATE SET model = EXCLUDED.model",
            (stage, model),
        )
    db.commit()
    clear_seat_cache()

    client.put(
        f"/corrections/permissions/{EMPLOYEE_ID}",
        headers=admin_headers,
        json={"can_correct": True},
    )
    note_id = client.post(
        "/corrections/notes",
        headers=user_headers,
        json={
            "what_is_wrong": "Wrong audit owner",
            "correction_text": "Compliance handles factory audits before shipment.",
        },
    ).json()["note"]["id"]

    tried: list[str] = []

    def fail_all(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        model = str(payload["model"])
        tried.append(model)
        if model == "openai/gpt-6-luna":
            raise CorrectionTriageError("HTTP 403 daily limit exceeded")
        if model == "z-ai/glm-5.3-flash":
            raise httpx.ConnectTimeout("connect timed out")
        raise CorrectionTriageError("correction triage reply missing reason")

    monkeypatch.setattr(llm, "post_chat_json_body", fail_all)
    resp = client.post(f"/corrections/notes/{note_id}/triage", headers=admin_headers)
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "openai/gpt-6-luna: HTTP 403 daily limit exceeded" in detail
    assert "z-ai/glm-5.3-flash: connect timed out" in detail
    assert (
        "meta-model-api/muse-spark-1.3-contributor: correction triage reply missing reason"
        in detail
    )
    assert tried == [
        "openai/gpt-6-luna",
        "z-ai/glm-5.3-flash",
        "meta-model-api/muse-spark-1.3-contributor",
    ]

    row = db.execute(
        "SELECT ai_summary, ai_suggested_action, ai_triaged_at, ai_triage_error "
        "FROM cmap.correction_note WHERE id = %s::uuid",
        (note_id,),
    ).fetchone()
    assert row is not None
    assert row[0] is None
    assert row[1] is None
    assert row[2] is None
    assert row[3] == detail


def test_triage_endpoint_does_not_retry_when_stages_resolve_to_same_target_db(
    client: Any,
    db: Any,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db.execute("DELETE FROM cmap.model_seat")
    db.commit()
    clear_seat_cache()

    for var in (
        "BRAIN_INTAKE_GATE_MODEL",
        "BRAIN_MESSAGE_RELATIONS_MODEL",
        "BRAIN_FLAT_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "anthropic/claude-sonnet-4")
    get_settings.cache_clear()

    client.put(
        f"/corrections/permissions/{EMPLOYEE_ID}",
        headers=admin_headers,
        json={"can_correct": True},
    )
    note_id = client.post(
        "/corrections/notes",
        headers=user_headers,
        json={
            "what_is_wrong": "Wrong signoff step",
            "correction_text": "Production signs off after PPS approval.",
        },
    ).json()["note"]["id"]

    tried: list[str] = []

    def fail_single_target(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        tried.append(str(payload["model"]))
        raise CorrectionTriageError("HTTP 429 too many requests")

    monkeypatch.setattr(llm, "post_chat_json_body", fail_single_target)
    resp = client.post(f"/corrections/notes/{note_id}/triage", headers=admin_headers)
    assert resp.status_code == 502
    assert tried == ["anthropic/claude-sonnet-4"]


def test_triage_unexpected_error_persists_in_db_and_propagates(
    client: Any,
    db: Any,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for stage, model in (
        ("intake_gate", "openai/gpt-6-luna"),
        ("flat", "z-ai/glm-5.3-flash"),
    ):
        db.execute(
            "INSERT INTO cmap.model_seat (stage, model) VALUES (%s, %s) "
            "ON CONFLICT (stage) DO UPDATE SET model = EXCLUDED.model",
            (stage, model),
        )
    db.commit()
    clear_seat_cache()

    client.put(
        f"/corrections/permissions/{EMPLOYEE_ID}",
        headers=admin_headers,
        json={"can_correct": True},
    )
    note_id = client.post(
        "/corrections/notes",
        headers=user_headers,
        json={
            "what_is_wrong": "Wrong gate",
            "correction_text": "QA verifies labels before carton sealing.",
        },
    ).json()["note"]["id"]

    tried: list[str] = []

    def raise_runtime_bug(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        tried.append(str(payload["model"]))
        raise RuntimeError("unexpected serializer failure")

    monkeypatch.setattr(llm, "post_chat_json_body", raise_runtime_bug)
    with pytest.raises(RuntimeError, match="unexpected serializer failure"):
        triage_correction_note(note_id)

    assert tried == ["openai/gpt-6-luna"]
    row = db.execute(
        "SELECT ai_triage_error FROM cmap.correction_note WHERE id = %s::uuid",
        (note_id,),
    ).fetchone()
    assert row is not None
    assert row[0] == "openai/gpt-6-luna: RuntimeError: unexpected serializer failure"


def test_triage_tries_a_stages_own_backup_after_its_main_model_failed_as_a_backup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2233: goes through the real sender; only the provider is faked."""
    from brain import provider_registry, route_guard

    note_id = str(uuid4())
    _install_fake_pool(monkeypatch, note_id)
    monkeypatch.setattr(
        seats_mod,
        "_db_seats",
        lambda: {
            "intake_gate": "openai/gpt-6-luna",
            "flat": "z-ai/glm-5.3-flash",
            "relations": "openai/gpt-6-luna",
        },
    )
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(
        seats_mod,
        "_shared_stage_fallbacks",
        {"intake_gate": "z-ai/glm-5.3-flash", "flat": "anthropic/claude-haiku-5-5"},
    )
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(route_guard, "trip_rejection_guard", lambda **_kw: {})
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    route_guard.clear_cache()
    reply = {"summary": "s", "suggested_action": "apply_ideal_policy", "reason": "r"}

    def post(_url: str, **kwargs: Any) -> httpx.Response:
        if "claude-haiku" not in kwargs["json"]["model"]:
            return httpx.Response(400, json={"error": {"code": "content_refused"}})
        content = json.dumps(reply)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = triage_correction_note(
        note_id, settings=Settings(openrouter_api_key="or-key")
    )
    assert result["suggested_action"] == "apply_ideal_policy"
