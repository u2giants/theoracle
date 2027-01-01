"""Empty-content rescue for reasoning models that burn the token budget."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier, Event
from typing import Any
from unittest.mock import Mock

import pytest

from brain import llm
from brain.config import Settings
from brain.extract import flat


class _Resp:
    def __init__(self, body: dict[str, Any], status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code
        self.text = str(body)

    def json(self) -> dict[str, Any]:
        return self._body


class _Boom(Exception):
    pass


def _body(content: Any) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"total_tokens": 5},
    }


def _settings() -> Settings:
    return Settings(
        openrouter_api_key="k",
        straitly_api_key="sk",
        brain_meta_api_key="mk",
    )


def test_message_content_normalises_shapes() -> None:
    assert llm.message_content(_body("hi")) == "hi"
    assert llm.message_content(_body([{"text": "a"}, {"text": "b"}])) == "ab"
    assert llm.message_content(_body(None)) == ""
    assert llm.message_content(_body(7)) == ""
    assert llm.message_content({"choices": []}) == ""


def test_resolve_provider_routes_meta_models() -> None:
    s = _settings()
    base, key = llm.resolve_provider("meta-model-api/muse-spark-1.3", s)
    assert base == llm.META_BASE_URL
    assert key == "mk"


def test_resolve_provider_routes_openrouter_for_anthropic_and_none() -> None:
    s = _settings()
    for model in (
        "anthropic/claude-sonnet-5-5",
        "claude-sonnet-5-5",
        None,
    ):
        base, key = llm.resolve_provider(model, s)
        assert base == llm.OPENROUTER_BASE_URL
        assert key == "k"


def test_resolve_provider_routes_other_models_to_straitly() -> None:
    s = _settings()
    for model in (
        "deepseek/deepseek-v4-1-flash",
        "qwen/qwen3.8-flash",
        "google/gemini-3.8-flash",
        "meta-llama/muse-spark-1.3-contributor",
    ):
        base, key = llm.resolve_provider(model, s)
        assert base == llm.STRAITLY_BASE_URL
        assert key == "sk"
        assert llm.strip_provider_prefix(model, base) == model

    s_override = Settings(straitly_api_key="sk", brain_straitly_api_key="bsk")
    base, key = llm.resolve_provider("qwen/qwen3.8-flash", s_override)
    assert base == llm.STRAITLY_BASE_URL
    assert key == "bsk"


def test_strip_provider_prefix() -> None:
    assert (
        llm.strip_provider_prefix("meta-model-api/muse-spark-1.3") == "muse-spark-1.3"
    )
    assert llm.strip_provider_prefix("z-ai/glm-5.3") == "z-ai/glm-5.3"


# --- #801: direct Anthropic, GLM subscription first, OpenRouter fallback ---


def _direct_settings() -> Settings:
    return Settings(
        openrouter_api_key="k",
        straitly_api_key="sk",
        openai_api_key="ok",
        anthropic_api_key="ak",
        glm_api_key="gk",
        brain_glm_subscription_enabled=True,
    )


def test_resolve_provider_routes_by_provider_with_direct_keys() -> None:
    s = _direct_settings()
    assert llm.resolve_provider("anthropic/claude-opus-5.5", s) == (llm.ANTHROPIC_BASE_URL, "ak")
    assert llm.resolve_provider("claude-sonnet-5-5", s) == (llm.ANTHROPIC_BASE_URL, "ak")
    assert llm.resolve_provider("openai/gpt-5.2", s) == (llm.OPENAI_BASE_URL, "ok")
    assert llm.resolve_provider("z-ai/glm-5.3-flash", s) == (llm.GLM_BASE_URL, "gk")
    assert llm.resolve_provider("qwen/qwen3.8-flash", s) == (llm.STRAITLY_BASE_URL, "sk")


def test_brain_keys_override_shared_provider_keys() -> None:
    settings = Settings(
        anthropic_api_key="shared-a", brain_anthropic_api_key="brain-a",
        glm_api_key="shared-g", brain_glm_api_key="brain-g",
    )
    assert llm.resolve_provider("anthropic/test", settings) == (llm.ANTHROPIC_BASE_URL, "brain-a")
    assert llm.resolve_provider("z-ai/test", settings) == (llm.GLM_BASE_URL, "brain-g")


@pytest.mark.parametrize(("glm_key", "router_key", "expected"), [
    (None, "router", (llm.OPENROUTER_BASE_URL, "router")),
    ("subscription", None, (llm.GLM_BASE_URL, "subscription")),
])
def test_glm_single_provider_chain(glm_key, router_key, expected) -> None:
    settings = Settings(glm_api_key=glm_key, brain_glm_api_key=None, openrouter_api_key=router_key)
    assert llm.provider_chain("z-ai/test", settings) == [expected]


def test_strip_prefix_for_direct_anthropic_and_glm() -> None:
    assert llm.strip_provider_prefix("anthropic/claude-opus-5.5", llm.ANTHROPIC_BASE_URL) == "claude-opus-5-5"
    assert llm.strip_provider_prefix("claude-sonnet-5-5", llm.ANTHROPIC_BASE_URL) == "claude-sonnet-5-5"
    assert llm.strip_provider_prefix("z-ai/glm-5.3-flash", llm.GLM_BASE_URL) == "glm-5.3-flash"
    assert llm.strip_provider_prefix("z-ai/glm-5.3-flash", llm.OPENROUTER_BASE_URL) == "z-ai/glm-5.3-flash"


def test_provider_chain_only_glm_has_openrouter_fallback() -> None:
    s = _direct_settings()
    assert llm.provider_chain("z-ai/glm-5.3-flash", s) == [
        (llm.GLM_BASE_URL, "gk"),
        (llm.OPENROUTER_BASE_URL, "k"),
    ]
    assert llm.provider_chain("anthropic/claude-opus-5.5", s) == [
        (llm.ANTHROPIC_BASE_URL, "ak"), (llm.STRAITLY_BASE_URL, "sk")]
    assert llm.provider_chain("openai/gpt-5.2", s) == [
        (llm.OPENAI_BASE_URL, "ok"), (llm.STRAITLY_BASE_URL, "sk")]


def test_anthropic_direct_call_sends_bare_dashed_model_and_no_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        calls.append((url, kw["json"]))
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {"model": "anthropic/claude-opus-5.5", "messages": [], "reasoning": {"effort": "low"}},
        stage=None,
        settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
    )
    url, body = calls[0]
    assert url == f"{llm.ANTHROPIC_BASE_URL}/chat/completions"
    assert body["model"] == "claude-opus-5-5"
    assert "reasoning" not in body


def test_glm_falls_back_to_cheapest_openrouter_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        calls.append((url, kw["json"]))
        if url.startswith(llm.GLM_BASE_URL):
            return _Resp({"error": "quota"}, status_code=429)
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm, "apply_to_payload", lambda body, scopes: body)
    out = llm.post_chat_with_rescue(
        {"model": "z-ai/glm-5.3-flash", "messages": []},
        stage=None,
        settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
    )
    assert llm.message_content(out) == "ok"
    assert [u for u, _ in calls] == [
        f"{llm.GLM_BASE_URL}/chat/completions",
        f"{llm.OPENROUTER_BASE_URL}/chat/completions",
    ]
    assert calls[0][1]["model"] == "glm-5.3-flash"
    assert calls[1][1]["model"] == "z-ai/glm-5.3-flash"
    assert calls[1][1]["provider"]["sort"] == "price"


def test_glm_success_never_touches_openrouter(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        urls.append(url)
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {"model": "z-ai/glm-5.3-flash", "messages": []},
        stage=None,
        settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
    )
    assert urls == [f"{llm.GLM_BASE_URL}/chat/completions"]


def test_glm_flash_preserves_extraction_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(flat, "stage_model", lambda *_: "z-ai/glm-5.3-flash")
    sent: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> _Resp:
        assert url == f"{llm.GLM_BASE_URL}/chat/completions"
        sent.append(kwargs["json"])
        return _Resp(_body("" if len(sent) == 1 else "{}"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    flat._post_chat([{"role": "user", "content": "synthetic"}], _direct_settings())
    assert [body["max_tokens"] for body in sent] == [8000, 16000]
    for body in sent:
        assert body["reasoning_effort"] == "low"
        assert body["response_format"] == {"type": "json_object"}
        assert "reasoning" not in body


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(("model", "effort", "supported"), [
    ("GLM-5.3-flash", "low", True),
    ("glm-5.3", "high", True),
    ("glm-5.4", "max", True),
    ("glm-5.2", "medium", True),
    ("glm-5.3-flash", "medium", False),
    ("glm-5.3-air", "low", False),
    ("glm-5.5", "low", False),
    ("glm-5.3-flash:free", "low", False),
])
def test_glm_effort_contract(
    model: str, effort: str, supported: bool, native: bool, caplog: pytest.LogCaptureFixture,
) -> None:
    params = {"reasoning_effort": effort} if native else {"reasoning": {"effort": effort}}
    body = llm.gate_payload_for_provider({"model": model, **params}, llm.GLM_BASE_URL)
    assert "reasoning" not in body
    if supported:
        assert body["reasoning_effort"] == effort
    else:
        assert "reasoning_effort" not in body
        assert f"dropping unsupported reasoning_effort for Z.ai model {model}" in caplog.text


@pytest.mark.parametrize("retry_after", [None, "1", "60"])
def test_glm_rate_limit_retries_direct_only_after_short_backoff(
    monkeypatch: pytest.MonkeyPatch, retry_after: str | None,
) -> None:
    urls: list[str] = []
    delays: list[float] = []
    headers = {"Retry-After": retry_after} if retry_after is not None else {}

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        urls.append(url)
        if len(urls) == 1:
            return llm.httpx.Response(429, json={"error": {"code": "1302"}}, headers=headers)
        return llm.httpx.Response(200, json=_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm.time, "sleep", delays.append)
    monkeypatch.setattr(llm, "apply_to_payload", lambda body, scopes: body)
    result = llm.post_chat_with_rescue(
        {"model": "z-ai/glm-5.3-flash", "messages": []},
        stage=None,
        settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
    )
    assert llm.message_content(result) == "ok"
    direct = f"{llm.GLM_BASE_URL}/chat/completions"
    fallback = f"{llm.OPENROUTER_BASE_URL}/chat/completions"
    assert urls == [direct, fallback if retry_after == "60" else direct]
    assert delays == {None: [2.0], "1": [1.0], "60": []}[retry_after]


def test_glm_subscription_allows_six_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    # The seventh barrier participant is the test thread.
    in_flight = Barrier(7, timeout=5)
    finish = Event()

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        assert url == "in-flight", "The seventh request reached the provider"
        in_flight.wait()
        assert finish.wait(timeout=10)
        return llm.httpx.Response(200)

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with ThreadPoolExecutor(max_workers=6) as executor:
        calls = [
            executor.submit(llm._post_glm_subscription, "in-flight", headers={}, body={}, timeout=5)
            for _ in range(6)
        ]
        try:
            in_flight.wait()
            with pytest.raises(llm.httpx.PoolTimeout):
                llm._post_glm_subscription("seventh", headers={}, body={}, timeout=0.01)
        finally:
            finish.set()
        assert [call.result().status_code for call in calls] == [200] * 6


def test_glm_subscription_wait_respects_caller_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm, "_GLM_SLOT_WAIT_SECONDS", 45.0)
    slots = Mock()
    slots.acquire.return_value = False
    monkeypatch.setattr(llm, "_GLM_SUBSCRIPTION_SLOTS", slots)

    with pytest.raises(llm.httpx.PoolTimeout):
        llm._post_glm_subscription("unused", headers={}, body={}, timeout=8.0)

    slots.acquire.assert_called_once_with(timeout=8.0)


def test_glm_without_subscription_key_uses_cheapest_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, **kwargs: Any) -> _Resp:
        calls.append((url, kwargs["json"]))
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm, "apply_to_payload", lambda body, scopes: body)
    llm.post_chat_with_rescue(
        {"model": "z-ai/glm-5.3-flash", "messages": []},
        stage=None,
        settings=Settings(openrouter_api_key="k"), timeout=5, error_cls=_Boom, label="t",
    )
    assert len(calls) == 1
    url, body = calls[0]
    assert url == f"{llm.OPENROUTER_BASE_URL}/chat/completions"
    assert body["provider"]["sort"] == "price"


def test_non_glm_failure_does_not_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        urls.append(url)
        return _Resp({"error": "x"}, status_code=500)

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with pytest.raises(_Boom):
        llm.post_chat_with_rescue(
            {"model": "anthropic/claude-opus-5.5", "messages": []},
            stage=None,
            settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
        )
    assert urls == [f"{llm.ANTHROPIC_BASE_URL}/chat/completions"]


def test_first_attempt_untouched_when_content_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append({"url": url, "json": kw["json"]})
        return _Resp(_body('{"ok": true}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = llm.post_chat_with_rescue(
        {"model": "m", "messages": [], "max_tokens": 4000},
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert llm.message_content(out) == '{"ok": true}'
    assert len(seen) == 1
    assert "reasoning" not in seen[0]["json"]


def test_meta_model_routes_to_meta_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append({"url": url, "json": kw["json"]})
        return _Resp(_body('{"ok": true}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {"model": "meta-model-api/muse-spark-1.3", "messages": [], "max_tokens": 4000},
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert seen[0]["url"] == f"{llm.META_BASE_URL}/chat/completions"
    assert seen[0]["json"]["model"] == "muse-spark-1.3"


def test_empty_content_rescued_with_bigger_budget_and_hidden_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recorded failure shape: ``content: null`` after thinking ate the cap."""
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append(kw["json"])
        if len(seen) == 1:
            return _Resp(_body(None))
        return _Resp(_body('{"answer_md": "ok", "citations": []}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = llm.post_chat_with_rescue(
        {"model": "m", "messages": [], "max_tokens": 4000},
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert llm.message_content(out) == '{"answer_md": "ok", "citations": []}'
    assert len(seen) == 2
    assert seen[0]["max_tokens"] == 4000
    assert seen[1]["max_tokens"] == 8000
    assert seen[1]["reasoning"] == {"effort": "low", "exclude": True}


def test_rescue_budget_never_drops_below_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append(kw["json"])
        return _Resp(_body("")) if len(seen) == 1 else _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {"model": "m", "messages": [], "max_tokens": 800},
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert seen[1]["max_tokens"] == 4000


def test_second_empty_content_raises_with_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_post(url: str, **kw: Any) -> _Resp:
        return _Resp(_body(None))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with pytest.raises(_Boom, match="unit response has no message content"):
        llm.post_chat_with_rescue(
            {"model": "m", "messages": [], "max_tokens": 4000},
            stage=None,
            settings=_settings(),
            timeout=5.0,
            error_cls=_Boom,
            label="unit",
        )


def test_no_api_key_raises_for_meta_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Settings(openrouter_api_key="k")  # no meta key
    with pytest.raises(_Boom, match="no API key"):
        llm.post_chat_with_rescue(
            {
                "model": "meta-model-api/muse-spark-1.3",
                "messages": [],
                "max_tokens": 4000,
            },
            stage=None,
            settings=s,
            timeout=5.0,
            error_cls=_Boom,
            label="unit",
        )


def test_rescue_for_meta_model_sends_no_reasoning_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Meta's direct API rejects ``reasoning`` with a 400; the rescue retry for
    a Meta model only raises the budget (production 2026-11-11)."""
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append(kw["json"])
        if "reasoning" in kw["json"]:
            return _Resp({"error": {"message": "unknown parameter `reasoning`"}}, 400)
        return _Resp(_body(None if len(seen) == 1 else "ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = llm.post_chat_with_rescue(
        {"model": "meta-model-api/some-model", "messages": [], "max_tokens": 4000},
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert llm.message_content(out) == "ok"
    assert seen[1]["max_tokens"] == 8000 and "reasoning" not in seen[1]


def test_provider_gate_configures_muse_ember_without_affecting_spark() -> None:
    """Muse Ember gets low reasoning_effort and >=16k tokens; Spark stays untouched."""
    ember_payload = {
        "model": "muse-ember-1.1",
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0,
        "max_tokens": 300,
    }
    gated_ember = llm.gate_payload_for_provider(ember_payload, llm.META_BASE_URL)
    assert gated_ember["reasoning_effort"] == "low"
    assert gated_ember["max_tokens"] == 16000
    assert gated_ember["temperature"] == 0
    assert "reasoning" not in gated_ember

    # Explicit reasoning.effort translates, and higher max_tokens is preserved.
    ember_explicit = llm.gate_payload_for_provider(
        {
            "model": "muse-ember-1.1",
            "messages": [],
            "max_tokens": 20000,
            "reasoning": {"effort": "high"},
        },
        llm.META_BASE_URL,
    )
    assert ember_explicit["reasoning_effort"] == "high"
    assert ember_explicit["max_tokens"] == 20000
    assert "reasoning" not in ember_explicit

    # Muse Spark does not receive reasoning_effort or a 16k token floor.
    spark_payload = {
        "model": "muse-spark-1.3-contributor",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 300,
    }
    gated_spark = llm.gate_payload_for_provider(spark_payload, llm.META_BASE_URL)
    assert "reasoning_effort" not in gated_spark
    assert gated_spark["max_tokens"] == 300


def test_pop_admin_direct_prefixes_route_and_strip() -> None:
    """POP Admin *-direct/ model IDs route to direct providers and strip cleanly."""
    from brain import llm_batch

    s = Settings(
        openrouter_api_key="k",
        straitly_api_key="sk",
        brain_meta_api_key="mk",
        brain_openai_api_key="ok",
        brain_anthropic_api_key="ak",
    )

    assert llm.resolve_provider("meta-direct/muse-ember-1.1", s) == (llm.META_BASE_URL, "mk")
    assert llm.strip_provider_prefix("meta-direct/muse-ember-1.1", llm.META_BASE_URL) == "muse-ember-1.1"
    ember_gated = llm.gate_payload_for_provider(
        {"model": "meta-direct/muse-ember-1.1", "messages": [], "max_tokens": 300},
        llm.META_BASE_URL,
    )
    assert ember_gated["reasoning_effort"] == "low"
    assert ember_gated["max_tokens"] == 16000

    assert llm.resolve_provider("meta-direct/muse-spark-1.3-contributor", s) == (llm.META_BASE_URL, "mk")
    assert (
        llm.strip_provider_prefix("meta-direct/muse-spark-1.3-contributor", llm.META_BASE_URL)
        == "muse-spark-1.3-contributor"
    )
    spark_gated = llm.gate_payload_for_provider(
        {"model": "meta-direct/muse-spark-1.3-contributor", "messages": [], "max_tokens": 300},
        llm.META_BASE_URL,
    )
    assert "reasoning_effort" not in spark_gated
    assert spark_gated["max_tokens"] == 300

    assert llm.resolve_provider("openai-direct/gpt-5.2", s) == (llm.OPENAI_BASE_URL, "ok")
    assert llm.strip_provider_prefix("openai-direct/gpt-5.2", llm.OPENAI_BASE_URL) == "gpt-5.2"
    assert llm_batch.is_openai_batch_model("openai-direct/gpt-5.2") is True
    assert llm_batch.openai_model_name("openai-direct/gpt-5.2") == "gpt-5.2"

    assert llm.resolve_provider("anthropic-direct/claude-opus-5-5", s) == (llm.ANTHROPIC_BASE_URL, "ak")
    assert (
        llm.strip_provider_prefix("anthropic-direct/claude-opus-5-5", llm.ANTHROPIC_BASE_URL)
        == "claude-opus-5-5"
    )


# ------------------------------------------------- per-provider gating (#590)


def test_provider_gate_strips_openrouter_only_params_for_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider that rejects a parameter never receives it.

    OpenRouter-only body keys (``reasoning``, ``provider`` routing) are
    dropped from every Meta payload before the call, whatever caller added
    them — the production ``unknown parameter: reasoning`` trap.
    """
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append({"url": url, "json": kw["json"]})
        return _Resp(_body('{"ok": true}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {
            "model": "meta-model-api/muse-spark-1.3",
            "messages": [],
            "max_tokens": 100,
            "response_format": {"type": "json_object"},
            "reasoning": {"effort": "low"},
            "provider": {"sort": "price"},
        },
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert seen[0]["url"] == f"{llm.META_BASE_URL}/chat/completions"
    sent = seen[0]["json"]
    assert "reasoning" not in sent
    assert "provider" not in sent
    assert sent["model"] == "muse-spark-1.3"
    assert sent["max_tokens"] == 100
    assert sent["response_format"] == {"type": "json_object"}


def test_provider_gate_keeps_openrouter_params_on_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenRouter understands its own extensions; they are sent untouched."""
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append({"url": url, "json": kw["json"]})
        return _Resp(_body('{"ok": true}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm, "apply_to_payload", lambda body, scopes: body)
    llm.post_chat_with_rescue(
        {
            "model": "anthropic/claude-some-model",
            "messages": [],
            "max_tokens": 100,
            "reasoning": {"effort": "low"},
        },
        stage=None,
        settings=Settings(
            openrouter_api_key="k", anthropic_api_key=None, brain_anthropic_api_key=None,
        ),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert seen[0]["url"] == f"{llm.OPENROUTER_BASE_URL}/chat/completions"
    assert seen[0]["json"]["reasoning"] == {"effort": "low"}
    assert "provider" not in seen[0]["json"]


def test_api_error_names_provider_and_http_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An API error surfaces the provider and the HTTP status (#592 diagnosis)."""

    def fake_post(url: str, **kw: Any) -> _Resp:
        return _Resp({"error": {"message": "unknown parameter: reasoning"}}, 400)

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with pytest.raises(_Boom, match=r"provider meta returned HTTP 400"):
        llm.post_chat_with_rescue(
            {
                "model": "meta-model-api/muse-spark-1.3",
                "messages": [],
                "max_tokens": 10,
            },
            stage=None,
            settings=_settings(),
            timeout=5.0,
            error_cls=_Boom,
            label="unit",
        )


def test_non_json_http_body_names_provider_and_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 200 with a non-JSON body names the provider too, not just 'not JSON'."""

    class _Text:
        status_code = 200
        text = "<html>gateway error page</html>"

        def json(self) -> dict[str, Any]:
            raise ValueError("not json")

    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: _Text())
    with pytest.raises(_Boom, match=r"provider straitly returned HTTP 200"):
        llm.post_chat_with_rescue(
            {"model": "m", "messages": [], "max_tokens": 10},
            stage=None,
            settings=_settings(),
            timeout=5.0,
            error_cls=_Boom,
            label="unit",
        )


def test_no_content_error_names_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: _Resp(_body(None)))
    with pytest.raises(_Boom, match="provider straitly"):
        llm.post_chat_with_rescue(
            {"model": "m", "messages": [], "max_tokens": 10},
            stage=None,
            settings=_settings(),
            timeout=5.0,
            error_cls=_Boom,
            label="unit",
        )


# ---------------------------------------------- bounded JSON repair (#592)


def test_parse_json_reply_tolerates_fences_and_framing_prose() -> None:
    assert llm.parse_json_reply('{"a": 1}') == {"a": 1}
    assert llm.parse_json_reply('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json_reply('Sure! Here it is: {"a": 1} — done.') == {"a": 1}
    with pytest.raises(ValueError):
        llm.parse_json_reply("no json anywhere at all")


class _StageError(RuntimeError):
    pass


def _parse_or_raise(content: str) -> dict[str, Any]:
    """A stage-shaped parse: JSON object or the stage error class."""
    try:
        value = json.loads(content)
    except ValueError as exc:
        raise _StageError("stage response is not JSON") from exc
    if not isinstance(value, dict):
        raise _StageError("stage response is not a JSON object")
    return value


def test_stage_json_repair_retries_once_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-JSON stage reply triggers one repair re-ask and then parses."""
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append(kw["json"])
        if len(seen) == 1:
            return _Resp(_body("Here is the flow you asked for — hope it helps!"))
        return _Resp(_body('{"steps": [], "title": "ok"}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = llm.post_chat_json_body(
        {
            "model": "m",
            "messages": [{"role": "user", "content": "extract the flow"}],
            "max_tokens": 2000,
        },
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_StageError,
        label="unit stage",
        parse=_parse_or_raise,
    )
    assert json.loads(llm.message_content(out)) == {"steps": [], "title": "ok"}
    assert len(seen) == 2, "exactly one repair re-ask"
    repair_messages = seen[1]["messages"]
    assert repair_messages[0] == {"role": "user", "content": "extract the flow"}
    assert repair_messages[-2]["role"] == "assistant"
    assert repair_messages[-2]["content"].startswith("Here is the flow")
    assert repair_messages[-1]["role"] == "user"
    assert "ONLY the JSON object" in repair_messages[-1]["content"]
    assert seen[1]["max_tokens"] == 4000, "a truncated object gets room to finish"


def test_stage_json_repair_fires_on_prose_wrapped_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prose the stage parser cannot slice itself still repairs via re-ask."""
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append(kw["json"])
        if len(seen) == 1:
            return _Resp(_body("I will do this in three parts, first ..."))
        return _Resp(_body('{"classification": "same"}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = llm.post_chat_json_body(
        {
            "model": "m",
            "messages": [{"role": "user", "content": "classify"}],
            "max_tokens": 500,
        },
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_StageError,
        label="unit stage",
        parse=_parse_or_raise,
    )
    assert json.loads(llm.message_content(out)) == {"classification": "same"}
    assert len(seen) == 2


def test_stage_json_repair_persistent_failure_is_bounded_and_names_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A persistently non-JSON reply fails the job with a provider-bearing error."""
    calls: list[int] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        calls.append(1)
        return _Resp(_body("I would rather explain in prose."))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with pytest.raises(
        _StageError,
        match=r"response is not JSON after one repair retry \(provider straitly, model 'm'\)",
    ) as excinfo:
        llm.post_chat_json_body(
            {
                "model": "m",
                "messages": [{"role": "user", "content": "extract"}],
                "max_tokens": 2000,
            },
            stage=None,
            settings=_settings(),
            timeout=5.0,
            error_cls=_StageError,
            label="unit stage",
            parse=_parse_or_raise,
        )
    assert "prose" in str(excinfo.value), "the error carries a content excerpt"
    assert len(calls) == 2, "bounded: first call plus one repair re-ask, no more"


def test_openai_direct_provider_resolution_and_parameter_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """openai-api/* models route to OpenAI directly and translate OpenRouter params."""
    s = Settings(openrouter_api_key="or-k", openai_api_key="oa-k")
    base, key = llm.resolve_provider("openai-api/gpt-5.2", s)
    assert base == llm.OPENAI_BASE_URL
    assert key == "oa-k"
    assert llm.strip_provider_prefix("openai-api/gpt-5.2") == "gpt-5.2"

    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append({"url": url, "json": kw["json"]})
        if len(seen) == 2:
            return _Resp(_body(None))
        return _Resp(_body('{"ok": true}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {
            "model": "openai-api/gpt-5.2",
            "messages": [{"role": "user", "content": "Return JSON."}],
            "temperature": 0,
            "top_p": 0.9,
            "max_tokens": 2000,
            "provider": {"only": ["openai"]},
            "reasoning": {"effort": " low ", "exclude": True},
            "response_format": {"type": "json_object"},
        },
        stage=None,
        settings=s,
        timeout=5.0,
        error_cls=_Boom,
        label="openai direct",
    )
    assert seen[0]["url"] == f"{llm.OPENAI_BASE_URL}/chat/completions"
    assert seen[0]["json"]["model"] == "gpt-5.2"
    assert seen[0]["json"]["max_completion_tokens"] == 2000
    assert seen[0]["json"]["reasoning_effort"] == "low"
    assert seen[0]["json"]["response_format"] == {"type": "json_object"}
    assert "max_tokens" not in seen[0]["json"]
    assert "temperature" not in seen[0]["json"]
    assert "top_p" not in seen[0]["json"]
    assert "provider" not in seen[0]["json"]
    assert "reasoning" not in seen[0]["json"]

    # Non-reasoning OpenAI models preserve temperature while still using max_completion_tokens.
    llm.post_chat_with_rescue(
        {
            "model": "openai-api/gpt-4.1",
            "messages": [{"role": "user", "content": "Return JSON."}],
            "temperature": 0,
            "max_tokens": 500,
        },
        stage=None,
        settings=s,
        timeout=5.0,
        error_cls=_Boom,
        label="openai direct gpt-4.1",
    )
    assert seen[1]["json"]["model"] == "gpt-4.1"
    assert seen[1]["json"]["temperature"] == 0
    assert seen[1]["json"]["max_completion_tokens"] == 500
    assert "max_tokens" not in seen[1]["json"]
    assert seen[2]["json"]["max_completion_tokens"] == 4000
    assert seen[2]["json"]["temperature"] == 0
    assert "reasoning_effort" not in seen[2]["json"]


@pytest.mark.parametrize(
    ("model", "sampling_kept"),
    [
        ("openai/gpt-6-luna", False),
        ("openai-api/gpt-5.1", False),
        ("o3-mini", False),
        ("o4", False),
        ("o4x", True),
        ("gpt-4.1", True),
    ],
)
def test_openai_sampling_gate_checks_model_family(model: str, sampling_kept: bool) -> None:
    payload = {"model": model, "temperature": 0.2, "top_p": 0.9}
    body = llm.gate_payload_for_provider(payload, llm.OPENAI_BASE_URL)
    assert body == (payload if sampling_kept else {"model": model})


@pytest.mark.parametrize("reasoning", ["low", {"effort": " low "}])
def test_openai_gate_keeps_native_params_without_mutating_payload(reasoning: Any) -> None:
    payload = {
        "model": "gpt-6-luna",
        "temperature": 1,
        "top_p": 1,
        "max_tokens": 1000,
        "max_completion_tokens": 1500,
        "reasoning": reasoning,
    }
    original = deepcopy(payload)
    body = llm.gate_payload_for_provider(payload, llm.OPENAI_BASE_URL)

    assert payload == original
    expected = {
        "model": "gpt-6-luna",
        "temperature": 1,
        "top_p": 1,
        "max_completion_tokens": 1500,
    }
    if isinstance(reasoning, dict):
        expected["reasoning_effort"] = "low"
    assert body == expected


@pytest.mark.parametrize("status", [400, 429])
def test_openai_request_errors_do_not_switch_accounts(monkeypatch, status: int) -> None:
    urls: list[str] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        urls.append(url)
        return _Resp({"error": "request rejected"}, status_code=status)

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with pytest.raises(_Boom, match=f"provider openai returned HTTP {status}"):
        llm.post_chat_with_rescue(
            {"model": "openai/gpt-5.2", "messages": []},
            stage=None,
            settings=_direct_settings(),
            timeout=5,
            error_cls=_Boom,
            label="openai direct",
        )
    assert urls == [f"{llm.OPENAI_BASE_URL}/chat/completions"]


def test_openai_slash_dual_routing_and_direct_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """openai/* uses OpenAI direct whenever keyed, else falls back to OpenRouter."""
    # When openai_api_key is set (even alongside openrouter_api_key), openai/* goes
    # directly to OpenAI with prefix stripped and OpenRouter params translated.
    s_both = Settings(openrouter_api_key="or-k", openai_api_key="oa-k")
    base, key = llm.resolve_provider("openai/gpt-5.2", s_both)
    assert base == llm.OPENAI_BASE_URL
    assert key == "oa-k"
    assert (
        llm.strip_provider_prefix("openai/gpt-5.2", llm.OPENAI_BASE_URL)
        == "gpt-5.2"
    )

    # Without a direct OpenAI key, openai/* falls back to OpenRouter with prefix kept.
    s_or_only = Settings(openrouter_api_key="or-k", openai_api_key=None)
    base, key = llm.resolve_provider("openai/gpt-5.2", s_or_only)
    assert base == llm.OPENROUTER_BASE_URL
    assert key == "or-k"
    assert (
        llm.strip_provider_prefix("openai/gpt-5.2", llm.OPENROUTER_BASE_URL)
        == "openai/gpt-5.2"
    )

    seen: list[dict[str, Any]] = []
    attempt = 0

    def fake_post(url: str, **kw: Any) -> _Resp:
        nonlocal attempt
        attempt += 1
        seen.append({"url": url, "json": kw["json"]})
        if attempt == 1:
            return _Resp({"choices": [{"message": {"content": None}}]})
        return _Resp(_body('{"ok": true}'))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {
            "model": "openai/gpt-5.2",
            "messages": [{"role": "user", "content": "Return JSON."}],
            "temperature": 0,
            "max_tokens": 1000,
            "provider": {"only": ["openai"]},
            "reasoning": {"effort": "low"},
        },
        stage=None,
        settings=s_both,
        timeout=5.0,
        error_cls=_Boom,
        label="openai direct",
    )
    assert len(seen) == 2
    assert seen[0]["url"] == f"{llm.OPENAI_BASE_URL}/chat/completions"
    assert seen[0]["json"]["model"] == "gpt-5.2"
    assert seen[0]["json"]["max_completion_tokens"] == 1000
    assert seen[0]["json"]["reasoning_effort"] == "low"
    assert "temperature" not in seen[0]["json"]
    assert "provider" not in seen[0]["json"]
    assert "reasoning" not in seen[0]["json"]
    # Rescue retry doubles max_completion_tokens to >= 4000 and keeps reasoning_effort.
    assert seen[1]["url"] == f"{llm.OPENAI_BASE_URL}/chat/completions"
    assert seen[1]["json"]["max_completion_tokens"] == 4000
    assert seen[1]["json"]["reasoning_effort"] == "low"
    assert "max_tokens" not in seen[1]["json"]


def test_straitly_missing_key_fails_loud_and_posts_to_straitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s_no_straitly = Settings(openrouter_api_key="or-k")
    with pytest.raises(_Boom, match=r"provider straitly model 'qwen/qwen3\.8-flash'"):
        llm.post_chat_with_rescue(
            {"model": "qwen/qwen3.8-flash", "messages": [], "max_tokens": 100},
            stage=None,
            settings=s_no_straitly,
            timeout=5.0,
            error_cls=_Boom,
            label="unit",
        )

    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append({"url": url, "headers": kw["headers"], "json": kw["json"]})
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    llm.post_chat_with_rescue(
        {
            "model": "qwen/qwen3.8-flash",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 256,
            "reasoning": {"effort": "low", "exclude": True},
        },
        stage=None,
        settings=_settings(),
        timeout=5.0,
        error_cls=_Boom,
        label="unit",
    )
    assert seen[0]["url"] == f"{llm.STRAITLY_BASE_URL}/chat/completions"
    assert seen[0]["headers"]["Authorization"] == "Bearer sk"
    assert seen[0]["json"]["model"] == "qwen/qwen3.8-flash"
    assert seen[0]["json"]["reasoning"] == {"effort": "low", "exclude": True}


def test_has_provider_key_checks_resolved_provider() -> None:
    s = Settings(
        openrouter_api_key="or-k",
        straitly_api_key="sk",
        openai_api_key="oa-k",
        brain_meta_api_key="mk",
    )
    assert llm.has_provider_key("qwen/qwen3.8-flash", s)
    assert llm.has_provider_key("anthropic/claude-sonnet-5-5", s)
    assert llm.has_provider_key("openai/gpt-6-luna", s)
    assert llm.has_provider_key("openai-api/gpt-6-luna", s)
    assert llm.has_provider_key("meta-model-api/muse-spark-1.3", s)
    assert not llm.has_provider_key(None, s)
    assert not llm.has_provider_key("", s)
    assert not llm.has_provider_key("qwen/qwen3.8-flash", Settings(openrouter_api_key="or-k"))
    assert llm.has_provider_key("anthropic/claude-sonnet-5-5", Settings(straitly_api_key="sk"))


def test_bare_luna_prefers_openai() -> None:
    assert llm.resolve_provider("gpt-6-luna", _direct_settings()) == (llm.OPENAI_BASE_URL, "ok")


@pytest.mark.parametrize(("model", "wire_model"), [
    ("openai/gpt-6-luna", "gpt-6-luna"),
    ("anthropic/claude-haiku-5.5", "claude-haiku-5-5"),
    ("claude-haiku-5.5", "claude-haiku-5-5"),
    ("anthropic-direct/claude-haiku-5.5", "claude-haiku-5-5"),
])
def test_straitly_model_ids(model: str, wire_model: str) -> None:
    assert llm.strip_provider_prefix(model, llm.STRAITLY_BASE_URL) == wire_model
    if not model.startswith("anthropic-direct/"):
        assert llm.resolve_provider(model, Settings(straitly_api_key="sk")) == (
            llm.STRAITLY_BASE_URL, "sk"
        )


@pytest.mark.parametrize("message", [
    '{"error": {"code": "billing_hard_limit_reached"}}',
    "Billing hard limit has been reached",
])
def test_openai_billing_hard_limit_counts_as_credit_exhausted(message: str) -> None:
    assert llm._is_credit_exhausted(message)


def test_native_anthropic_effort_survives_straitly_fallback(monkeypatch) -> None:
    urls: list[str] = []

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        urls.append(url)
        body = kwargs["json"]
        assert body["model"] == "claude-opus-5-5"
        assert "_anthropic_effort" not in body
        if url == llm.anthropic_batch.MESSAGES_URL:
            assert body["output_config"] == {"effort": "medium"}
            return llm.httpx.Response(400, json={"error": {"message": "credit balance is too low"}})
        assert body["reasoning"] == {"effort": "medium", "exclude": True}
        return llm.httpx.Response(200, json=_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = llm.post_chat_with_rescue(
        {
            "model": "anthropic-direct/claude-opus-5.5",
            "messages": [{"role": "user", "content": "Read the flowchart."}],
            "max_tokens": 16384,
            "_anthropic_effort": "medium",
        },
        stage=None,
        settings=_direct_settings(),
        timeout=5,
        error_cls=_Boom,
        label="vision",
    )
    assert llm.message_content(out) == "ok"
    assert urls == [llm.anthropic_batch.MESSAGES_URL, f"{llm.STRAITLY_BASE_URL}/chat/completions"]


@pytest.mark.parametrize("fmt", [
    None, "text", {"type": "json_object"},
    {"type": "json_schema", "json_schema": {"schema": {}, "strict": False}},
])
def test_anthropic_omits_unsupported_formats(fmt: Any) -> None:
    payload = {"model": "m", "messages": [], "response_format": fmt}
    assert "response_format" not in llm.gate_payload_for_provider(payload, llm.ANTHROPIC_BASE_URL)


def test_anthropic_sends_strict_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    schema = {"type": "json_schema", "json_schema": {
        "name": "result", "strict": True,
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }}
    post = Mock(return_value=_Resp(_body("{}")))
    monkeypatch.setattr(llm.httpx, "post", post)
    llm.post_chat_with_rescue(
        {"model": "anthropic/claude-opus-5.5", "response_format": schema,
         "messages": [{"role": "user", "content": "Return an empty object."}]},
        stage=None,
        settings=_direct_settings(), timeout=5, error_cls=_Boom, label="test",
    )
    assert post.call_args.kwargs["json"]["response_format"] == schema


@pytest.mark.parametrize("content", ['Here is the result: {"entities":[]}', '```json\n{"entities":[]}\n```'])
def test_anthropic_flat_extract_parses_wrapped_json(monkeypatch: pytest.MonkeyPatch, content: str) -> None:
    monkeypatch.setattr(flat, "stage_model", lambda *_: "anthropic/claude-opus-5.5")
    post = Mock(return_value=_Resp(_body(content)))
    monkeypatch.setattr(llm.httpx, "post", post)
    assert flat._frontier_flat("test", flat._CallCounters(_direct_settings())) == {"entities": []}
    assert "response_format" not in post.call_args.kwargs["json"]


def test_anthropic_drops_temperature_and_top_p() -> None:
    out = llm.gate_payload_for_provider(
        {"model": "m", "messages": [], "temperature": 0.2, "top_p": 0.9, "seed": 1},
        llm.ANTHROPIC_BASE_URL,
    )
    assert "temperature" not in out and "top_p" not in out and out["seed"] == 1
    meta = llm.gate_payload_for_provider(
        {"model": "m", "messages": [], "temperature": 0.2}, llm.META_BASE_URL
    )
    assert meta["temperature"] == 0.2


def test_background_openai_calls_use_flex_and_live_calls_do_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        calls.append(kw["json"])
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    payload = {"model": "openai/gpt-5.2", "messages": []}
    kw = dict(settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t", stage=None)
    llm.post_chat_with_rescue(payload, **kw)
    with llm.background_pricing():
        llm.post_chat_with_rescue(payload, **kw)
        llm.post_chat_with_rescue({"model": "anthropic/claude-opus-5.5", "messages": []}, **kw)
    assert "service_tier" not in calls[0]
    assert calls[1]["service_tier"] == "flex"
    assert "service_tier" not in calls[2]


def test_flex_capacity_error_retries_at_standard_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        calls.append(kw["json"])
        if kw["json"].get("service_tier") == "flex":
            return _Resp({"error": "capacity"}, status_code=429)
        return _Resp(_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    with llm.background_pricing():
        out = llm.post_chat_with_rescue(
            {"model": "openai/gpt-5.2", "messages": []},
            stage=None,
            settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
        )
    assert llm.message_content(out) == "ok"
    assert [c.get("service_tier") for c in calls] == ["flex", None]


def test_worker_marks_background_jobs_but_not_live_replies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import worker

    seen: dict[str, bool] = {}
    monkeypatch.setitem(worker.HANDLERS, "process_mining", lambda job: seen.__setitem__("bg", llm.is_background()))
    monkeypatch.setitem(worker.HANDLERS, "interview_reply", lambda job: seen.__setitem__("live", llm.is_background()))
    worker.run_handler({"kind": "process_mining"})
    worker.run_handler({"kind": "interview_reply"})
    assert seen == {"bg": True, "live": False}


def test_background_anthropic_calls_use_message_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import anthropic_batch

    seen: list[dict[str, Any]] = []

    def fake_run_one(body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        seen.append(body)
        return _body("batched")

    sync_calls: list[str] = []
    monkeypatch.setattr(anthropic_batch, "run_one", fake_run_one)
    monkeypatch.setattr(
        llm.httpx, "post", lambda url, **kw: (sync_calls.append(url), _Resp(_body("sync")))[1]
    )
    payload = {"model": "anthropic/claude-opus-5.5", "messages": [{"role": "user", "content": "hi"}]}
    kw = dict(settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t", stage=None)
    assert llm.message_content(llm.post_chat_with_rescue(payload, **kw)) == "sync"
    with llm.background_pricing():
        assert llm.message_content(llm.post_chat_with_rescue(payload, **kw)) == "batched"
    assert len(seen) == 1 and len(sync_calls) == 1


def test_anthropic_batch_failure_falls_back_to_normal_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import anthropic_batch

    def boom(body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        raise anthropic_batch.AnthropicBatchError("down")

    monkeypatch.setattr(anthropic_batch, "run_one", boom)
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: _Resp(_body("sync")))
    with llm.background_pricing():
        out = llm.post_chat_with_rescue(
            {"model": "anthropic/claude-opus-5.5", "messages": [{"role": "user", "content": "x"}]},
            stage=None,
            settings=_direct_settings(), timeout=5, error_cls=_Boom, label="t",
        )
    assert llm.message_content(out) == "sync"


def test_subq_flat_call_routes_direct_with_effort_and_long_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(flat, "stage_model", lambda *_: "subq/subq-savant-1.4")
    sent: list[tuple[str, dict[str, Any], float]] = []

    def fake_post(url: str, **kwargs: Any) -> _Resp:
        sent.append((url, kwargs["json"], kwargs["timeout"]))
        return _Resp(_body("{}"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    flat._post_chat(
        [{"role": "user", "content": "synthetic"}],
        Settings(openrouter_api_key="k", subq_api_key="sq"),
    )
    url, body, timeout = sent[0]
    assert url == f"{llm.SUBQ_BASE_URL}/chat/completions"
    assert body["model"] == "subq-savant-1.4"
    assert body["reasoning_effort"] == "low"
    assert "reasoning" not in body
    assert "temperature" not in body and "top_p" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert timeout >= 600


def test_subq_rate_limit_backs_off_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    delays: list[float] = []

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        calls.append(url)
        if len(calls) < 3:
            return llm.httpx.Response(429, json={"error": {"message": "limit"}})
        return llm.httpx.Response(200, json=_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm.time, "sleep", delays.append)
    result = llm.post_chat_with_rescue(
        {"model": "subq/subq-savant-1.4", "messages": []},
        stage=None,
        settings=Settings(subq_api_key="sq"), timeout=5, error_cls=_Boom, label="t",
    )
    assert llm.message_content(result) == "ok"
    assert len(calls) == 3 and len(delays) == 2


def test_subq_without_key_fails_loud() -> None:
    with pytest.raises(_Boom):
        llm.post_chat_with_rescue(
            {"model": "subq/subq-savant-1.4", "messages": []},
            stage=None,
            settings=Settings(), timeout=5, error_cls=_Boom, label="t",
        )


def test_glm_subscription_off_goes_straight_to_cheapest_openrouter() -> None:
    """Owner ruling 2026-12-08 (#768): with the subscription off, GLM fact-pulling
    skips the 6-slot subscription and goes to OpenRouter only."""
    s = Settings(
        glm_api_key="gk",
        brain_glm_api_key=None,
        openrouter_api_key="k",
        brain_glm_subscription_enabled=False,
    )
    assert llm.provider_chain("z-ai/glm-5.3-flash", s) == [(llm.OPENROUTER_BASE_URL, "k")]


def test_main_readers_allow_sixteen() -> None:
    """Owner ruling 2026-12-08 (#768): readers may go above 8 while the DB is idle."""
    assert Settings(brain_main_readers=16).brain_main_readers == 16
    with pytest.raises(ValueError):
        Settings(brain_main_readers=17)


def test_openai_rate_limit_retries_with_retry_after_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    delays: list[float] = []

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        del url
        calls.append(kwargs["json"])
        if len(calls) < 3:
            return llm.httpx.Response(
                429,
                json={"error": {"type": "rate_limit_exceeded", "message": "RPM"}},
                headers={"Retry-After": "1.5"},
            )
        return llm.httpx.Response(200, json=_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm.time, "sleep", delays.append)
    with llm.background_pricing():
        out = llm.post_chat_with_rescue(
            {"model": "openai/gpt-5.2", "messages": []},
            stage=None,
            settings=_direct_settings(),
            timeout=5,
            error_cls=_Boom,
            label="t",
        )
    assert llm.message_content(out) == "ok"
    assert len(calls) == 3
    assert delays == [1.5, 1.5]
    assert all(c.get("service_tier") == "flex" for c in calls)


def test_openai_insufficient_quota_fails_fast_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    delays: list[float] = []

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        del url
        calls.append(kwargs["json"])
        return llm.httpx.Response(
            429,
            json={
                "error": {
                    "message": "You have no credits remaining.",
                    "type": "insufficient_quota",
                }
            },
        )

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm.time, "sleep", delays.append)
    with llm.background_pricing():
        with pytest.raises(_Boom, match="HTTP 429"):
            llm.post_chat_with_rescue(
                {"model": "openai/gpt-5.2", "messages": []},
                stage=None,
                settings=_direct_settings(),
                timeout=5,
                error_cls=_Boom,
                label="t",
            )
    assert len(calls) == 2  # direct once, then Straitly once (credit fallback)
    assert delays == []


def test_openai_credit_balance_exhausted_falls_back_to_straitly_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urls: list[str] = []
    delays: list[float] = []

    def fake_post(url: str, **kwargs: Any) -> llm.httpx.Response:
        del kwargs
        urls.append(url)
        if url.startswith(llm.OPENAI_BASE_URL):
            return llm.httpx.Response(
                429,
                json={
                    "error": {
                        "code": "credit_balance_exhausted",
                        "message": "You have no credits remaining.",
                    }
                },
            )
        return llm.httpx.Response(200, json=_body("ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(llm.time, "sleep", delays.append)
    out = llm.post_chat_with_rescue(
        {"model": "openai/gpt-6-luna", "messages": []},
        stage=None,
        settings=_direct_settings(),
        timeout=5,
        error_cls=_Boom,
        label="t",
    )
    assert llm.message_content(out) == "ok"
    assert urls == [
        f"{llm.OPENAI_BASE_URL}/chat/completions",
        f"{llm.STRAITLY_BASE_URL}/chat/completions",
    ]
    assert delays == []


def test_has_credit_fallback() -> None:
    assert llm.has_credit_fallback("openai/gpt-6-luna", _direct_settings())
    assert not llm.has_credit_fallback(
        "openai/gpt-6-luna", Settings(openai_api_key="ok")
    )


@pytest.mark.parametrize(
    ("model", "direct", "attempts"),
    [
        ("openai/gpt-5.2", llm.OPENAI_BASE_URL, 5),
        ("anthropic/claude-opus-5.5", llm.ANTHROPIC_BASE_URL, 4),
        ("subq/subq-savant-1.4", llm.SUBQ_BASE_URL, 5),
        ("z-ai/glm-5.3-flash", llm.GLM_BASE_URL, 1),
    ],
)
def test_rate_limit_uses_one_retry_budget_then_runner_up(
    monkeypatch: pytest.MonkeyPatch, model: str, direct: str, attempts: int,
) -> None:
    settings = Settings(
        openai_api_key="ok", anthropic_api_key="ak", straitly_api_key="sk",
        glm_api_key="gk", subq_api_key="sq", brain_meta_api_key="mk",
    )
    calls: list[str] = []

    def post(url: str, **kwargs: Any) -> llm.httpx.Response:
        calls.append(url)
        if url.startswith(llm.META_BASE_URL):
            return llm.httpx.Response(200, json=_body("ok"))
        code = "1302" if direct == llm.GLM_BASE_URL else "rate_limit_exceeded"
        return llm.httpx.Response(429, json={"error": {"code": code}}, headers={"Retry-After": "60"})

    monkeypatch.setattr(llm, "_route_disabled_until", {})
    monkeypatch.setattr(llm, "_credit_out_until", {})
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    for _ in range(2):
        result = llm.post_chat_with_rescue(
            {"model": model, "messages": []}, stage=None, settings=settings, timeout=5,
            error_cls=_Boom, label="t", fallback_model="meta-direct/muse-ember-1.1",
        )
        assert llm.message_content(result) == "ok"
    assert calls == [f"{direct}/chat/completions"] * attempts + [
        f"{llm.META_BASE_URL}/chat/completions"
    ] * 2


def test_background_flex_calls_wait_long_enough_and_spare_waiting_employees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#891: flex needs a long timeout, and an interview answer never uses it."""
    from brain import llm
    from brain.db import INTERVIEW_LANE, current_lane

    sent: list[tuple[Any, float]] = []

    def post(_url: str, *, json: dict[str, Any], timeout: float, **_kw: Any) -> Any:
        sent.append((json.get("service_tier"), timeout))
        return llm.httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)

    def call() -> None:
        with llm.background_pricing():
            llm._post_chat_to(
                {"model": "gpt-6-luna", "messages": []}, base_url=llm.OPENAI_BASE_URL, api_key="k",
                timeout=8.0, error_cls=RuntimeError, label="t", settings=llm.Settings(),
                task_scopes=None,
            )

    call()
    token = current_lane.set(INTERVIEW_LANE)
    try:
        call()
    finally:
        current_lane.reset(token)
    assert sent == [("flex", 240.0), (None, 8.0)]
