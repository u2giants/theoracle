"""Provider policy fixtures and transport boundary tests."""

import json
from pathlib import Path

import pytest

from brain import llm, provider_registry, seats
from brain.config import Settings

_CASES = json.loads(
    (Path(__file__).parent / "fixtures/ai-provider-registry-test-vectors.json").read_text()
)["cases"]


@pytest.fixture(autouse=True)
def _reset_seat_cache():
    seats.clear_cache()
    yield
    seats.clear_cache()


@pytest.mark.parametrize("supabase_url", [None, "http://localhost:54321"])
def test_no_shared_backend_allows_requests_without_loading_rules(monkeypatch, supabase_url):
    config = Settings(
        shared_ai_database_url=None,
        supabase_url=supabase_url,
        supabase_service_role_key="test",
    )

    def unexpected_read(*args):
        pytest.fail("No shared backend is configured")

    monkeypatch.setattr(seats, "read_runtime_config", unexpected_read)
    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", unexpected_read)
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    payload = {"model": "anthropic/test"}
    assert provider_registry.apply_to_payload(payload, ["text"]) is payload


@pytest.mark.parametrize("failure_point", ["get_settings", "endpoint_tags", "resolve_directive"])
def test_registry_errors_use_the_chat_error_without_sending_requests(monkeypatch, failure_point):
    def fail(*args):
        raise ValueError("unexpected registry error")

    def unexpected_post(*args, **kwargs):
        pytest.fail("A request was sent without applying provider rules")

    monkeypatch.setattr(provider_registry, "get_settings", lambda: Settings())
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _: [{}])
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _: [])
    monkeypatch.setattr(provider_registry, failure_point, fail)
    monkeypatch.setattr(llm.httpx, "post", unexpected_post)
    with pytest.raises(RuntimeError, match="provider rules could not be applied"):
        llm.post_chat_with_rescue(
            {"model": "anthropic/test", "messages": []},
            settings=Settings(openrouter_api_key="test"),
            timeout=1, error_cls=RuntimeError, label="test",
        )


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_shared_provider_contract(case):
    policy, tips = provider_registry.resolve_directive(
        case["model"], case["task_scopes"], case["caller_provider"],
        case["rules"], case["endpoint_tags"],
    )
    policy = policy or {}
    assert {
        "ignore": policy.get("ignore", []),
        "order": policy.get("order", []),
        "allow_fallbacks": policy.get("allow_fallbacks"),
        "tips": tips,
    } == case["expect"]


def test_family_block_survives_endpoint_lookup_failure():
    rule = {
        "model_id": "anthropic/test",
        "provider_slug": "example/*",
        "status": "block",
        "task_scope": "text",
    }
    policy, _ = provider_registry.resolve_directive("anthropic/test", ["text"], None, [rule], [])
    assert policy == {"ignore": ["example"]}


def test_chat_applies_registry_only_on_openrouter(monkeypatch, caplog):
    caplog.set_level("INFO", logger="brain.llm")
    applied = []
    sent = []

    def apply(payload, scopes):
        applied.append(scopes)
        return {**payload, "provider": {"ignore": ["example/fp4"]}}

    def post(url, **kwargs):
        sent.append((url, kwargs["json"]))
        return llm.httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm, "apply_to_payload", apply)
    monkeypatch.setattr(llm, "report_observation", lambda **kwargs: None)
    monkeypatch.setattr(llm.httpx, "post", post)
    settings = Settings(openrouter_api_key="test", brain_openai_api_key="test")
    for model in ("anthropic/test", "openai-api/test"):
        llm.post_chat_with_rescue(
            {"model": model, "messages": []}, settings=settings, timeout=1,
            error_cls=ValueError, label="test",
        )
    assert applied == [("text",)]
    assert sent[0][1]["provider"] == {"ignore": ["example/fp4"]}
    assert sent[1][0].startswith(llm.OPENAI_BASE_URL)
    assert "provider" not in sent[1][1]
    assert sum('"provider.ignore": ["example/fp4"]' in rec.message for rec in caplog.records) == 1


@pytest.mark.parametrize(
    ("model", "routing_key", "expected"),
    [
        ("anthropic/test", "test", None),
        ("openai/test", "test", None),
        ("openai/test", None, llm.OPENAI_BASE_URL),
        ("openai-api/test", "test", llm.OPENAI_BASE_URL),
        ("meta-model-api/test", "test", llm.META_BASE_URL),
        ("z-ai/test", "test", llm.STRAITLY_BASE_URL),
    ],
)
def test_chat_cold_start_only_defers_openrouter(monkeypatch, model, routing_key, expected):
    sent = []

    def post(url, **kwargs):
        sent.append(url)
        return llm.httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: None)
    monkeypatch.setattr(llm.httpx, "post", post)
    settings = Settings(
        openrouter_api_key=routing_key, brain_openai_api_key="test",
        brain_meta_api_key="test", brain_straitly_api_key="test",
    )
    payload = {"model": model, "messages": []}
    options = {"settings": settings, "timeout": 1, "error_cls": ValueError, "label": "test"}
    if expected is None:
        with pytest.raises(ValueError, match="temporarily unavailable"):
            llm.post_chat_with_rescue(payload, **options)
        assert sent == []
    else:
        llm.post_chat_with_rescue(payload, **options)
        assert sent == [f"{expected}/chat/completions"]


def test_embeddings_cold_start_returns_the_native_error_without_network(monkeypatch):
    from brain import embed

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: None)
    monkeypatch.setattr(embed, "stage_model", lambda *_: "openai/text-embedding-3-large")
    monkeypatch.setattr(embed.httpx, "post", lambda *args, **kwargs: pytest.fail("network call was sent"))
    with pytest.raises(embed.EmbedError, match="temporarily unavailable"):
        embed._post_embeddings(["test"], Settings(openrouter_api_key="test"))


def test_vision_json_request_uses_both_policy_scopes(monkeypatch):
    from brain.read import vision

    def post(payload, **options):
        assert options["task_scopes"] == ("vision_tagging", "structured_vision_tagging")
        return {}

    monkeypatch.setattr(vision, "stage_model", lambda *_: "anthropic/test")
    monkeypatch.setattr(vision, "post_chat_with_rescue", post)
    vision._post_chat([], Settings())


def test_uses_shared_settings_connection_for_rules_and_observations(monkeypatch):
    rule = {"model_id": "anthropic/test", "provider_slug": "example/fp4"}
    observation = []

    def unexpected_http(*args):
        pytest.fail("Shared routing must not use Oracle's document storage credentials")

    def read_shared(database_url):
        assert database_url == "shared-db-test"
        return {"provider_rules": [rule]}

    monkeypatch.setattr(seats, "read_runtime_config", read_shared)
    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", unexpected_http)
    monkeypatch.setattr(provider_registry, "urlopen", unexpected_http)
    monkeypatch.setattr(
        provider_registry, "append_provider_observation",
        lambda *args: observation.append(args),
    )
    config = Settings(
        shared_ai_database_url="shared-db-test",
        supabase_url="https://oracle-storage.test",
        supabase_service_role_key="oracle-storage-test",
    )
    assert seats.shared_provider_rules(config) == [rule]
    provider_registry._send_observation(
        "anthropic/test", "example/fp4", "text", "timeout", None, config,
    )
    assert observation == [
        ("shared-db-test", "anthropic/test", "example/fp4", "text", "timeout", None),
    ]


def test_shared_settings_failure_does_not_retry_document_database(monkeypatch):
    def unavailable(*args):
        raise ConnectionError("shared project unavailable")

    def unexpected_http(*args):
        pytest.fail("A routing failure must not retry against the document project")

    monkeypatch.setattr(seats, "read_runtime_config", unavailable)
    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", unexpected_http)
    monkeypatch.setattr(provider_registry, "append_provider_observation", unavailable)
    monkeypatch.setattr(provider_registry, "urlopen", unexpected_http)
    config = Settings(
        shared_ai_database_url="shared-db-test",
        supabase_url="https://oracle-storage.test",
        supabase_service_role_key="oracle-storage-test",
    )
    assert seats.shared_provider_rules(config) is None
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    with pytest.raises(provider_registry.ProviderRegistryUnavailable, match="temporarily unavailable"):
        provider_registry.apply_to_payload({"model": "anthropic/test"}, ["text"])
    provider_registry._send_observation(
        "anthropic/test", "example/fp4", "text", "timeout", None, config,
    )


def test_shared_rules_keep_last_good_on_partial_refresh_and_accept_an_empty_snapshot(monkeypatch):
    rule = {
        "model_id": "anthropic/test", "provider_slug": "example/fp4",
        "task_scope": "text", "status": "block",
    }
    assignment = {"feature_key": "answer", "primary_model": "anthropic/test"}
    responses = iter([{"assignments": [assignment], "provider_rules": [rule]}, {}, {"provider_rules": []}])
    monkeypatch.setattr(seats, "read_runtime_config", lambda _url: next(responses))
    config = Settings(shared_ai_database_url="shared-db-test")
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _model: [])
    payload = {"model": "anthropic/test"}
    assert provider_registry.apply_to_payload(payload, ["text"])["provider"]["ignore"] == ["example/fp4"]
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert provider_registry.apply_to_payload(payload, ["text"])["provider"]["ignore"] == ["example/fp4"]
    assert seats._shared_ai_seats(config) == {"answer": "anthropic/test"}
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert provider_registry.apply_to_payload(payload, ["text"]) == payload
    assert seats._shared_next_attempt_at - seats._shared_cache_at == seats._SHARED_ERROR_RETRY_SECONDS
