"""Provider policy fixtures and transport boundary tests."""

import json
from pathlib import Path

import pytest

from brain import llm, provider_registry
from brain.config import Settings

_CASES = json.loads(
    (Path(__file__).parent / "fixtures/ai-provider-registry-test-vectors.json").read_text()
)["cases"]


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


def test_vision_json_request_uses_both_policy_scopes(monkeypatch):
    from brain.read import vision

    def post(payload, **options):
        assert options["task_scopes"] == ("vision_tagging", "structured_vision_tagging")
        return {}

    monkeypatch.setattr(vision, "stage_model", lambda *_: "anthropic/test")
    monkeypatch.setattr(vision, "post_chat_with_rescue", post)
    vision._post_chat([], Settings())


def test_uses_shared_settings_connection_for_rules_and_observations(monkeypatch):
    from brain import seats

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
    from brain import seats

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
    assert seats.shared_provider_rules(config) == []
    provider_registry._send_observation(
        "anthropic/test", "example/fp4", "text", "timeout", None, config,
    )
