"""The shared AI-call helper always sends the job name with the request (#2101)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from brain import llm, provider_registry, route_guard, seats, stage_chat
from brain.config import Settings
from brain.eval import run as eval_run

MESSAGES = [{"role": "user", "content": "synthetic question"}]
PRIMARY = "gpt-6-luna"
# Not the built-in runner-up of PRIMARY, so only the configured backup can reach it.
STAGE_BACKUP = "z-ai/glm-5.3"


class CallerError(RuntimeError):
    pass


def _settings() -> Settings:
    return Settings(
        openrouter_api_key="router-key",
        straitly_api_key="straitly-key",
        brain_meta_api_key="meta-key",
    )


def _send(stage: str = "process", **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {"error_cls": CallerError, "label": "test call", "timeout": 5.0}
    return stage_chat.stage_chat(stage, MESSAGES, _settings(), **{**options, **kwargs})


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Record what reaches the shared senders instead of calling a provider."""
    calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def recorder(name: str) -> Any:
        def record(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            calls.append((name, payload, kwargs))
            return {"choices": [{"message": {"content": "{}"}}]}

        return record

    monkeypatch.setattr(seats, "stage_model", lambda _s, _stage: PRIMARY)
    monkeypatch.setattr(llm, "post_chat_with_rescue", recorder("plain"))
    monkeypatch.setattr(llm, "post_chat_json_body", recorder("json"))
    return calls


@pytest.fixture
def refused_primary(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The main model refuses; ``process`` and ``grade`` have a configured backup."""
    models: list[str] = []

    def post(_url: str, **kwargs: Any) -> httpx.Response:
        model = kwargs["json"]["model"]
        models.append(model)
        if model.endswith(PRIMARY):
            return httpx.Response(400, json={"error": {"code": "content_refused"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", lambda *_a, **_kw: False)
    monkeypatch.setattr(seats, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(
        seats, "_shared_stage_fallbacks", {"process": STAGE_BACKUP, "grade": STAGE_BACKUP}
    )
    monkeypatch.setattr(llm.httpx, "post", post)
    route_guard.clear_cache()
    llm._route_disabled_until.clear()
    return models


def test_missing_model_raises_callers_error(
    monkeypatch: pytest.MonkeyPatch, sent: list[Any]
) -> None:
    monkeypatch.setattr(seats, "stage_model", lambda _s, _stage: None)
    with pytest.raises(CallerError, match="stage process"):
        _send()
    with pytest.raises(CallerError, match="caller's own words"):
        _send(missing_model="caller's own words")
    assert sent == []


def test_unknown_stage_is_refused(sent: list[Any]) -> None:
    with pytest.raises(ValueError, match="unknown model stage 'proces'"):
        _send("proces", model=PRIMARY)
    assert sent == []


def test_request_matches_previous_shape(
    sent: list[tuple[str, dict[str, Any], dict[str, Any]]],
) -> None:
    def check(_payload: dict[str, Any]) -> None:
        return None

    _send(max_tokens=900, response_format={"type": "json_object"})
    _send(
        "vision",
        model="other-model",
        temperature=None,
        reasoning={"effort": "low"},
        extra={"provider": {"data_collection": "deny"}},
        task_scopes=("vision_tagging",),
        before_send=check,
        _allow_model_fallback=False,
    )
    _send(parse=json.loads)

    sender, payload, options = sent[0]
    assert sender == "plain"
    assert payload == {
        "model": PRIMARY,
        "messages": MESSAGES,
        "temperature": 0,
        "max_tokens": 900,
        "response_format": {"type": "json_object"},
    }
    assert (options["stage"], options["label"], options["timeout"]) == ("process", "test call", 5.0)
    assert options["error_cls"] is CallerError
    assert options["_allow_model_fallback"] is True

    # Options that are not given must not appear in the request.
    sender, payload, options = sent[1]
    assert sender == "plain"
    assert payload == {
        "model": "other-model",
        "messages": MESSAGES,
        "reasoning": {"effort": "low"},
        "provider": {"data_collection": "deny"},
    }
    assert options["stage"] == "vision"
    assert options["task_scopes"] == ("vision_tagging",)
    assert options["before_send"] is check
    assert options["_allow_model_fallback"] is False

    sender, _payload, options = sent[2]
    assert sender == "json"
    assert options["parse"] is json.loads
    assert options["stage"] == "process"


def test_refused_primary_uses_the_stage_backup(refused_primary: list[str]) -> None:
    body = _send(model=PRIMARY)
    assert body["model"] == STAGE_BACKUP
    assert len(refused_primary) == 2
    assert refused_primary[0].endswith(PRIMARY)
    assert refused_primary[1].endswith("glm-5.3")


def test_grading_has_no_stage_backup(
    monkeypatch: pytest.MonkeyPatch, refused_primary: list[str]
) -> None:
    monkeypatch.setattr(eval_run, "stage_model", lambda _s, _stage: PRIMARY)
    try:
        eval_run._post_chat(MESSAGES, _settings())
    except eval_run.EvalError:
        pass
    assert refused_primary
    assert not any(model.endswith("glm-5.3") for model in refused_primary)
