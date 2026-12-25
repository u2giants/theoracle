"""The ``openrouter-call`` structured log line (#1493)."""

from __future__ import annotations

import json
import logging
import time

import httpx
import pytest

from brain import embed as embed_mod
from brain import llm, provider_registry
from brain.config import Settings


@pytest.fixture(autouse=True)
def _empty_provider_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow DB-free runs (--noconftest) without live shared registry calls."""
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **kwargs: None)


def _lines(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage().split(" ", 1)[1])
        for r in caplog.records
        if r.getMessage().startswith("openrouter-call ")
    ]


def _settings() -> Settings:
    return Settings(openrouter_api_key="k", straitly_api_key="sk")


def test_chat_success_logs_host(monkeypatch, caplog) -> None:
    body = {"provider": "DeepInfra", "choices": [{"message": {"content": "hi"}}]}
    monkeypatch.setattr(
        llm.httpx, "post", lambda *a, **k: httpx.Response(200, json=body)
    )
    caplog.set_level(logging.INFO, logger="brain.llm")
    llm.post_chat_with_rescue(
        {"model": "m"},
        stage=None,
        settings=_settings(),
        timeout=5,
        error_cls=RuntimeError,
        label="answer",
    )
    (line,) = _lines(caplog)
    assert line["host"] == "DeepInfra" and line["ok"] is True
    assert line["caller"] == "answer" and line["http_status"] == 200
    assert line["error_class"] is None and line["model"] == "m"
    assert isinstance(line["latency_ms"], int)


@pytest.mark.parametrize(
    ("status", "expected"), [(429, "http_429"), (503, "http_5xx"), (400, "other")]
)
def test_chat_http_errors(monkeypatch, caplog, status, expected) -> None:
    monkeypatch.setattr(
        llm.httpx, "post", lambda *a, **k: httpx.Response(status, text="no")
    )
    caplog.set_level(logging.INFO, logger="brain.llm")
    monkeypatch.setattr(llm, "RATE_LIMIT_RETRIES", 0)  # one call per log line
    with pytest.raises(RuntimeError):
        llm.post_chat_with_rescue(
            {"model": "m"},
            stage=None,
            settings=_settings(),
            timeout=5,
            error_cls=RuntimeError,
            label="x",
        )
    (line,) = _lines(caplog)
    assert line["error_class"] == expected and line["host"] == "straitly"


def test_chat_timeout_and_empty(monkeypatch, caplog) -> None:
    def boom(*a, **k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(llm.httpx, "post", boom)
    caplog.set_level(logging.INFO, logger="brain.llm")
    with pytest.raises(httpx.ReadTimeout):
        llm.post_chat_with_rescue(
            {"model": "m"},
            stage=None,
            settings=_settings(),
            timeout=5,
            error_cls=RuntimeError,
            label="x",
        )
    assert _lines(caplog)[-1]["error_class"] == "timeout"
    caplog.clear()
    empty = {"choices": [{"message": {"content": ""}}]}
    monkeypatch.setattr(
        llm.httpx, "post", lambda *a, **k: httpx.Response(200, json=empty)
    )
    with pytest.raises(RuntimeError):
        llm.post_chat_with_rescue(
            {"model": "m"},
            stage=None,
            settings=_settings(),
            timeout=5,
            error_cls=RuntimeError,
            label="x",
        )
    assert [ln["error_class"] for ln in _lines(caplog)] == ["empty", "empty"]


def test_embed_logs(monkeypatch, caplog) -> None:
    body = {"provider": "OpenAI", "data": [{"index": 0, "embedding": [0.1]}]}
    monkeypatch.setattr(
        embed_mod.httpx, "post", lambda *a, **k: httpx.Response(200, json=body)
    )
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    caplog.set_level(logging.INFO, logger="brain.llm")
    embed_mod._post_embeddings_once(["a"], _settings())
    (line,) = _lines(caplog)
    assert line["caller"] == "embed" and line["host"] == "OpenAI" and line["ok"]


@pytest.mark.parametrize("payload", [[], 123, "scalar"])
def test_chat_non_object_json_retries_and_logs_empty(
    monkeypatch, caplog, payload
) -> None:
    monkeypatch.setattr(
        llm.httpx, "post", lambda *a, **k: httpx.Response(200, json=payload)
    )
    caplog.set_level(logging.INFO, logger="brain.llm")
    with pytest.raises(RuntimeError):
        llm.post_chat_with_rescue(
            {"model": "anthropic/claude-test"},
            stage=None,
            settings=_settings(),
            timeout=5,
            error_cls=RuntimeError,
            label="answer",
        )
    lines = _lines(caplog)
    assert len(lines) == 2
    assert all(
        ln["ok"] is False
        and ln["error_class"] == "empty"
        and ln["http_status"] == 200
        and ln["host"] == "openrouter"
        for ln in lines
    )


def test_chat_invalid_json_logs_host(monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        llm.httpx, "post", lambda *a, **k: httpx.Response(200, text="not-json")
    )
    caplog.set_level(logging.INFO, logger="brain.llm")
    with pytest.raises(RuntimeError):
        llm.post_chat_with_rescue(
            {"model": "anthropic/claude-test"},
            stage=None,
            settings=_settings(),
            timeout=5,
            error_cls=RuntimeError,
            label="answer",
        )
    (line,) = _lines(caplog)
    assert line["ok"] is False
    assert line["error_class"] == "invalid_json"
    assert line["http_status"] == 200
    assert line["host"] == "openrouter"


@pytest.mark.parametrize("payload", [[], 123, "scalar", {"data": []}])
def test_embed_non_object_json_raises_embed_error_and_logs_not_ok(
    monkeypatch, caplog, payload
) -> None:
    monkeypatch.setattr(
        embed_mod.httpx, "post", lambda *a, **k: httpx.Response(200, json=payload)
    )
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    caplog.set_level(logging.INFO, logger="brain.llm")
    with pytest.raises(embed_mod.EmbedError):
        embed_mod._post_embeddings_once(["a"], _settings())
    (line,) = _lines(caplog)
    assert line["caller"] == "embed"
    assert line["ok"] is False
    assert line["error_class"] == "empty"
    assert line["http_status"] == 200
    assert line["host"] == "openrouter"


def test_embed_bare_list_is_retried_by_post_embeddings(monkeypatch, caplog) -> None:
    responses = iter(
        [
            httpx.Response(200, json=[]),
            httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]}
            ),
        ]
    )
    monkeypatch.setattr(embed_mod.httpx, "post", lambda *a, **k: next(responses))
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    caplog.set_level(logging.INFO, logger="brain.llm")
    vectors, _ = embed_mod._post_embeddings(["a"], _settings())
    assert vectors == [[0.1, 0.2]]
    lines = _lines(caplog)
    assert [(ln["ok"], ln["error_class"], ln["host"]) for ln in lines] == [
        (False, "empty", "openrouter"),
        (True, None, "openrouter"),
    ]


@pytest.mark.parametrize(
    ("texts", "payload"),
    [
        (["a"], {"data": [{"index": 0}]}),
        (["a"], {"data": ["not-an-object"]}),
        (["a"], {"data": [{"index": 0, "embedding": ["nan-str"]}]}),
        (["a", "b"], {"data": [{"index": 0, "embedding": [0.1]}]}),
    ],
)
def test_embed_malformed_nonempty_body_logs_not_ok(
    monkeypatch, caplog, texts, payload
) -> None:
    monkeypatch.setattr(
        embed_mod.httpx, "post", lambda *a, **k: httpx.Response(200, json=payload)
    )
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    caplog.set_level(logging.INFO, logger="brain.llm")
    with pytest.raises(embed_mod.EmbedError):
        embed_mod._post_embeddings_once(texts, _settings())
    (line,) = _lines(caplog)
    assert line["ok"] is False
    assert line["error_class"] == "other"
    assert line["http_status"] == 200
    assert line["host"] == "openrouter"


def test_host_resolution_header_and_url_fallbacks(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger="brain.llm")

    # 1. X-OpenRouter-Provider header wins over base_url when body lacks provider.
    monkeypatch.setattr(
        llm.httpx,
        "post",
        lambda *a, **k: httpx.Response(
            200,
            headers={"X-OpenRouter-Provider": "Together"},
            json={"choices": [{"message": {"content": "ok"}}]},
        ),
    )
    llm.post_chat_with_rescue(
        {"model": "anthropic/claude-test"},
        stage=None,
        settings=_settings(),
        timeout=5,
        error_cls=RuntimeError,
        label="answer",
    )

    # 2. HTTP error with header still preserves upstream provider in host.
    monkeypatch.setattr(
        llm.httpx,
        "post",
        lambda *a, **k: httpx.Response(
            502,
            headers={"x-openrouter-provider": "Fireworks"},
            text="bad gateway",
        ),
    )
    with pytest.raises(RuntimeError):
        llm.post_chat_with_rescue(
            {"model": "anthropic/claude-test"},
            stage=None,
            settings=_settings(),
            timeout=5,
            error_cls=RuntimeError,
            label="answer",
        )

    # 3. Direct custom URL / request_url / response.url fallbacks and unknown.
    llm.log_openrouter_call(
        model="m",
        caller="custom",
        started=time.monotonic(),
        response=httpx.Response(
            200,
            request=httpx.Request("POST", "https://proxy.example.test/v1/chat"),
        ),
    )
    llm.log_openrouter_call(
        model="m",
        caller="req-url",
        started=time.monotonic(),
        request_url="https://api.openai.com/v1/chat/completions",
    )
    llm.log_openrouter_call(
        model="m",
        caller="no-dest",
        started=time.monotonic(),
    )

    hosts = [ln["host"] for ln in _lines(caplog)]
    assert hosts == ["Together", "Fireworks", "proxy.example.test", "openai", "unknown"]


def test_log_openrouter_call_tolerates_none_and_missing_status(caplog) -> None:
    caplog.set_level(logging.INFO, logger="brain.llm")

    class _NoStatus:
        pass

    llm.log_openrouter_call(
        model="m",
        caller="none-resp",
        started=time.monotonic(),
        response=None,
        error_class="timeout",
        base_url=llm.OPENROUTER_BASE_URL,
    )
    llm.log_openrouter_call(
        model="m",
        caller="no-status",
        started=time.monotonic(),
        response=_NoStatus(),  # type: ignore[arg-type]
        base_url=llm.STRAITLY_BASE_URL,
    )
    lines = _lines(caplog)
    assert [(ln["caller"], ln["http_status"], ln["host"]) for ln in lines] == [
        ("none-resp", None, "openrouter"),
        ("no-status", None, "straitly"),
    ]


_FRESH_RULES = [
    {
        "model_id": "m/embed", "provider_slug": "blocked/x", "status": "block",
        "task_scope": "embedding",  # embeddings read their own scope (#768)
    },
]


def test_embed_logs_the_routing_it_sent(monkeypatch, caplog) -> None:
    """popcre/shared-db#7499: the embed log carries the provider object that was sent."""
    sent: list[dict] = []
    body = {"provider": "OpenAI", "data": [{"index": 0, "embedding": [0.1]}]}

    def post(*a, **k):
        sent.append(k["json"])
        return httpx.Response(200, json=body)

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: _FRESH_RULES)
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _m: [])
    monkeypatch.setattr(embed_mod.httpx, "post", post)
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    caplog.set_level(logging.INFO, logger="brain.llm")
    embed_mod._post_embeddings_once(["a"], _settings())
    assert sent[0]["provider"] == {"ignore": ["blocked/x"], "sort": "price"}
    (line,) = _lines(caplog)
    assert line["provider.ignore"] == ["blocked/x"]
    assert line["provider.sort"] == "price"
    assert line["provider.order"] == []


def test_embed_failure_log_carries_routing(monkeypatch, caplog) -> None:
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: _FRESH_RULES)
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _m: [])
    monkeypatch.setattr(
        embed_mod.httpx, "post", lambda *a, **k: httpx.Response(503, text="busy")
    )
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    caplog.set_level(logging.INFO, logger="brain.llm")
    with pytest.raises(embed_mod.EmbedError):
        embed_mod._post_embeddings_once(["a"], _settings())
    (line,) = _lines(caplog)
    assert line["provider.sort"] == "price" and line["provider.ignore"] == ["blocked/x"]
