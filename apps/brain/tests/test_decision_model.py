"""Unit tests for OpenRouter Decisions routing and ScaleDown removal (no live calls)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import httpx
import pytest

from brain import decisions as dec_mod
from brain import llm, provider_registry
from brain.answer import answer as answer_mod
from brain.config import Settings, get_settings
from brain.intake import gate as gate_mod
from brain.interview import inbound as inbound_mod
from brain.interview import profile as profile_mod
from brain.meetings import sweep as sweep_mod
from brain.read import dates as dates_mod


@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    """No database needed."""


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Nothing here truncates tables."""


@pytest.fixture(autouse=True)
def _empty_provider_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **kwargs: None)


def _make_response(status_code: int, payload: Any) -> httpx.Response:
    req = httpx.Request("POST", dec_mod.OPENROUTER_DECISIONS_URL)
    if isinstance(payload, str):
        return httpx.Response(status_code, text=payload, request=req)
    return httpx.Response(status_code, json=payload, request=req)


def test_decisions_helpers() -> None:
    unset = Settings(openrouter_api_key="or-key", brain_decision_model=None)
    assert dec_mod.decision_model(unset) is None
    assert dec_mod.decisions_available(unset) is False
    assert dec_mod.is_decision_model("liquid/d1.3-ultra", unset) is True
    assert dec_mod.is_decision_model("google/gemini-decision-2", unset) is True
    assert dec_mod.is_decision_model("openrouter/google/gemini-decision-2", unset) is True
    assert dec_mod.is_decision_model("nace/drex-max-v2.5", unset) is True
    assert dec_mod.is_decision_model("subq/subq-snap-1.3", unset) is True
    assert dec_mod.is_decision_model("openai/gpt-6-luna", unset) is False

    enabled = Settings(openrouter_api_key="or-key", brain_decision_model=" custom/d-model ")
    assert dec_mod.decision_model(enabled) == "custom/d-model"
    assert dec_mod.decisions_available(enabled) is True
    assert dec_mod.is_decision_model("custom/d-model", enabled) is True


def test_post_decision_gemini_uses_google_free_first_then_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import google_free

    monkeypatch.setattr(google_free, "_paused_until", 0.0)
    monkeypatch.setattr(google_free, "google_free_api_key", lambda _s: "free-key")
    room = {"ok": True}
    monkeypatch.setattr(google_free, "_take", lambda _l, _t: room["ok"])
    urls: list[str] = []

    def fake_post(url: str, *, json: dict[str, Any], **_kw: Any) -> httpx.Response:
        urls.append(url)
        if url == google_free.URL:
            assert json["model"] == "gemini-decision-2"
            return _make_response(200, {"answers": {"q": {"choice": "free_hit"}}})
        assert json["model"] == "google/gemini-decision-2"
        return _make_response(200, {"answers": {"q": {"choice": "paid_hit"}}})

    monkeypatch.setattr(dec_mod.httpx, "post", fake_post)
    monkeypatch.setattr(google_free.httpx, "post", fake_post)
    settings = Settings(openrouter_api_key="or-test")
    first = dec_mod.post_decision(
        "state", {"q": {"type": "choice", "instructions": "x", "criteria": {"a": "b"}}},
        settings=settings, model="openrouter/google/gemini-decision-2", label="ops_triage",
    )
    assert first["answers"]["q"]["choice"] == "free_hit"
    assert urls == [google_free.URL]

    room["ok"] = False
    second = dec_mod.post_decision(
        "state", {"q": {"type": "choice", "instructions": "x", "criteria": {"a": "b"}}},
        settings=settings, model="google/gemini-decision-2", label="ops_triage",
    )
    assert second["answers"]["q"]["choice"] == "paid_hit"
    assert urls == [google_free.URL, dec_mod.OPENROUTER_DECISIONS_URL]


def test_post_decision_happy_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dec_mod.time, "sleep", lambda _s: None)
    calls: list[dict[str, Any]] = []
    responses = iter(
        [
            _make_response(503, {"error": "temporary"}),
            _make_response(
                200,
                {
                    "answers": {"kind": {"choice": "answer", "confidence": 0.9}},
                    "usage": {"prompt_tokens": 12, "completion_tokens": 0, "total_tokens": 12},
                },
            ),
        ]
    )

    def fake_post(url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: float):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return next(responses)

    monkeypatch.setattr(dec_mod.httpx, "post", fake_post)
    settings = Settings(openrouter_api_key="or-test", brain_decision_model="liquid/d1.3-ultra")
    out = dec_mod.post_decision(
        "state text",
        {"kind": {"type": "choice", "instructions": "pick", "criteria": {"answer": "yes"}}},
        settings=settings,
        label="test probe",
    )
    assert out["answers"]["kind"]["choice"] == "answer"
    assert len(calls) == 2
    assert calls[0]["url"] == dec_mod.OPENROUTER_DECISIONS_URL
    assert calls[0]["json"]["model"] == "liquid/d1.3-ultra"


def test_post_decision_errors_raise_custom_cls(monkeypatch: pytest.MonkeyPatch) -> None:
    class CustomErr(RuntimeError):
        pass

    monkeypatch.setattr(dec_mod.time, "sleep", lambda _s: None)
    settings = Settings(openrouter_api_key="or-test", brain_decision_model="liquid/d1.3-ultra")

    monkeypatch.setattr(
        dec_mod.httpx,
        "post",
        lambda *_a, **_kw: _make_response(400, {"error": "bad question"}),
    )
    with pytest.raises(CustomErr, match="HTTP 400"):
        dec_mod.post_decision("s", {}, settings=settings, error_cls=CustomErr, label="err400")

    monkeypatch.setattr(
        dec_mod.httpx,
        "post",
        lambda *_a, **_kw: _make_response(200, "not-json"),
    )
    with pytest.raises(CustomErr, match="not JSON"):
        dec_mod.post_decision("s", {}, settings=settings, error_cls=CustomErr, label="badjson")

    monkeypatch.setattr(
        dec_mod.httpx,
        "post",
        lambda *_a, **_kw: _make_response(200, {"ok": True}),
    )
    with pytest.raises(CustomErr, match="missing 'answers'"):
        dec_mod.post_decision("s", {}, settings=settings, error_cls=CustomErr, label="noans")


def test_gate_decision_one_maps_choice_and_noul_guardrails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(openrouter_api_key="or-test", brain_decision_model="liquid/d1.3-ultra")
    captured: list[dict[str, Any]] = []

    def fake_post(state: str, questions: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        captured.append({"state": state, "questions": questions})
        return {
            "answers": {
                "category": {"choice": "drop_irrelevant_internal", "confidence": 0.91},
                "has_process_rule_or_role": {"noul": 0.72},
                "has_operational_problem_or_decision": {"noul": 0.10},
                "is_automated_or_bulk_template": {"noul": 0.05},
                "employee_substantively_engaged": {"noul": 0.80},
            }
        }

    monkeypatch.setattr(gate_mod, "post_decision", fake_post)
    header = {"origin": "email", "sender_mix": "internal", "title": "QA check", "employee_replied": True}
    cid, parsed = gate_mod._gate_decision_one(
        "c-1",
        header,
        ["Design must get QA sign-off before release."],
        "liquid/d1.3-ultra",
        settings,
    )
    assert cid == "c-1"
    assert set(captured[0]["questions"]) == {
        "category",
        "has_process_rule_or_role",
        "has_operational_problem_or_decision",
        "is_automated_or_bulk_template",
        "employee_substantively_engaged",
    }
    assert parsed["has_process_rule_or_role"] is True
    # Guardrail promotes drop_irrelevant_internal to kept/transactional_routine when rule flag is True.
    assert gate_mod.decide_thread_verdict(parsed, header) == ("kept", "transactional_routine")


def test_interview_routing_uses_decisions_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    get_settings.cache_clear()
    try:
        seen_labels: list[str] = []

        def fake_post(state: str, questions: dict[str, Any], *, label: str = "", **_kw: Any) -> dict[str, Any]:
            seen_labels.append(label)
            qname = next(iter(questions))
            if label == "reply check":
                return {"answers": {qname: {"choice": "answer"}}}
            if label == "interview intent check":
                return {"answers": {qname: {"choice": "stop"}}}
            if label == "profile check":
                return {"answers": {qname: {"choice": "true"}}}
            raise AssertionError(f"unexpected label {label} for {state}")

        monkeypatch.setattr(inbound_mod, "post_decision", fake_post)
        monkeypatch.setattr(profile_mod, "post_decision", fake_post)

        assert inbound_mod.classify_reply("Who approves art?", "Jessica approves.") == "answer"
        assert inbound_mod._judge_intent("Please pause questions this week") == "stop"
        assert profile_mod.is_profile_answer("I am the Senior Designer in Sample Room") is True
        assert seen_labels == ["reply check", "interview intent check", "profile check"]

        def boom(*_a: Any, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("decisions outage")

        monkeypatch.setattr(inbound_mod, "post_decision", boom)
        monkeypatch.setattr(profile_mod, "post_decision", boom)
        assert inbound_mod.classify_reply("Who approves art?", "Jessica") == "other"
        assert inbound_mod._judge_intent("stop asking") == "other"
        assert profile_mod.is_profile_answer("I am a buyer") is False
    finally:
        get_settings.cache_clear()


def test_dates_prescreen_skips_and_falls_through(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        openrouter_api_key="or-test",
        brain_decision_model="liquid/d1.3-ultra",
        brain_flat_model="test/flat",
    )
    chat_calls = 0

    def fake_chat(_messages: list[dict[str, Any]], _settings: Settings) -> dict[str, Any]:
        nonlocal chat_calls
        chat_calls += 1
        return {
            "choices": [{"message": {"content": json.dumps({"date": "2026-04-12"})}}],
            "usage": {"total_tokens": 15},
        }

    monkeypatch.setattr(dates_mod, "_post_chat", fake_chat)

    # Low noul score (< 0.35) skips flat-seat chat call.
    monkeypatch.setattr(
        dates_mod,
        "post_decision",
        lambda *_a, **_kw: {"answers": {"has_printed_date": {"noul": 0.12}}},
    )
    usage_skip: dict[str, int] = {}
    assert dates_mod.document_text_date("No date here", "End", settings, usage_skip) is None
    assert chat_calls == 0
    assert usage_skip == {"date_prescreen_calls": 1}

    # High noul score (>= 0.35) calls flat-seat extractor.
    monkeypatch.setattr(
        dates_mod,
        "post_decision",
        lambda *_a, **_kw: {"answers": {"has_printed_date": {"noul": 0.88}}},
    )
    usage_hit: dict[str, int] = {}
    assert dates_mod.document_text_date("Revised: 2026-04-12", "End", settings, usage_hit) == date(2026, 4, 12)
    assert chat_calls == 1
    assert usage_hit == {"date_prescreen_calls": 1, "date_calls": 1, "date_tokens": 15}

    # Prescreen exception safely falls through to flat-seat extractor.
    def fail_prescreen(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise dates_mod.DateError("prescreen down")

    monkeypatch.setattr(dates_mod, "post_decision", fail_prescreen)
    assert dates_mod.document_text_date("Revised: 2026-04-12", "End", settings) == date(2026, 4, 12)
    assert chat_calls == 2


def test_answer_compress_passages_passthrough_and_meeting_summary_flat_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(openrouter_api_key="or-test", brain_flat_model="z-ai/glm-5.3-flash")
    usage: dict[str, int] = {}
    joined = answer_mod._compress_passages(["First passage.", "Second passage."], "Question?", settings, usage)
    assert joined == "First passage.\n\nSecond passage."
    assert usage == {}

    seen_payloads: list[dict[str, Any]] = []

    def fake_rescue(payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        seen_payloads.append(payload)
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"summary": "Licensing and QA aligned on sample sign-off rules for Q3."}
                        )
                    }
                }
            ]
        }

    monkeypatch.setattr(llm, "post_chat_with_rescue", fake_rescue)
    summary = sweep_mod.summarize("Jessica: QA signs off on pre-production samples.", settings)
    assert summary == "Licensing and QA aligned on sample sign-off rules for Q3."
    assert seen_payloads[0]["model"] == "z-ai/glm-5.3-flash"


def test_post_decision_applies_shared_provider_rules(monkeypatch, caplog) -> None:
    """popcre/shared-db#7499: Decisions calls follow the shared provider rule."""
    import logging

    rules = [
        {"model_id": "liquid/d1.3-ultra", "provider_slug": "blocked/x", "status": "block",
         "task_scope": "*"},
        {"model_id": "liquid/d1.3-ultra", "provider_slug": "liquid", "status": "validated",
         "task_scope": "text", "price_prompt": 1e-8, "price_completion": 0,
         "price_checked_at": "2999-01-01T00:00:00Z"},
    ]
    seen_scopes: list[Any] = []
    real_apply = provider_registry.apply_to_payload

    def apply(payload, scopes):
        seen_scopes.append(tuple(scopes))
        return real_apply(payload, scopes)

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: rules)
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _m: [])
    monkeypatch.setattr(dec_mod, "apply_to_payload", apply)
    sent: list[dict[str, Any]] = []

    def post(url, **kwargs):
        sent.append(kwargs["json"])
        return _make_response(200, {"provider": "Liquid", "answers": {"q": {"answer": "a"}}})

    monkeypatch.setattr(dec_mod.httpx, "post", post)
    caplog.set_level(logging.INFO, logger="brain.llm")
    settings = Settings(openrouter_api_key="or-key", brain_decision_model="liquid/d1.3-ultra")
    dec_mod.post_decision("state", {"q": {}}, settings=settings, label="flat classify")
    # A far-future snapshot is not "older than eight hours", so validated order applies.
    assert seen_scopes == [("text",)]
    assert sent[0]["provider"]["ignore"] == ["blocked/x"]
    assert sent[0]["provider"]["order"] == ["liquid"]
    assert sent[0]["provider"]["allow_fallbacks"] is True
    logged = [r.getMessage() for r in caplog.records if r.getMessage().startswith("openrouter-call ")]
    assert len(logged) == 1
    assert '"host": "Liquid"' in logged[0]
    assert '"provider.order": ["liquid"]' in logged[0]
    assert '"provider.ignore": ["blocked/x"]' in logged[0]


def test_post_decision_cold_start_raises_caller_error(monkeypatch) -> None:
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: None)
    monkeypatch.setattr(
        dec_mod.httpx, "post", lambda *a, **k: pytest.fail("network call was sent")
    )
    settings = Settings(openrouter_api_key="or-key", brain_decision_model="liquid/d1.3-ultra")
    with pytest.raises(ValueError, match="temporarily unavailable"):
        dec_mod.post_decision("state", {}, settings=settings, error_cls=ValueError)
