"""Provider policy fixtures and transport boundary tests."""

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import psycopg
import pytest
from psycopg.waiting import Wait

from brain import llm, provider_registry, seats, shared_ai_store
from brain.config import Settings
from brain.provider_reporter import ProviderReporter

_VECTORS = json.loads(
    (Path(__file__).parent / "fixtures/ai-provider-registry-test-vectors.json").read_text()
)
_CASES = _VECTORS["cases"]
_NOW = datetime.fromisoformat(_VECTORS["now"].replace("Z", "+00:00"))


@pytest.fixture(autouse=True)
def _reset_seat_cache():
    seats.clear_cache()
    yield
    seats.clear_cache()


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_shared_provider_contract(case):
    policy, tips = provider_registry.resolve_directive(
        case["model"], case["task_scopes"], case["caller_provider"],
        case["rules"], case["endpoint_tags"], now=_NOW,
    )
    policy = policy or {}
    assert {
        "ignore": policy.get("ignore", []),
        "order": policy.get("order", []),
        "allow_fallbacks": policy.get("allow_fallbacks"),
        "tips": tips,
        "sort": policy.get("sort"),
    } == case["expect"]


def test_vectors_are_version_two_with_a_fixed_clock():
    assert _VECTORS["version"] == 2
    assert len(_CASES) >= 23


def test_fresh_order_uses_stored_price_not_endpoint_order():
    checked = "2026-12-04T20:00:00Z"
    rules = [
        {"model_id": "z-ai/glm-5.3-flash", "provider_slug": "wafer/*", "status": "validated",
         "task_scope": "text", "price_prompt": "0.0000001", "price_completion": "0.0000001",
         "price_checked_at": checked},
        {"model_id": "z-ai/glm-5.3-flash", "provider_slug": "deepinfra/fp4", "status": "validated",
         "task_scope": "text", "price_prompt": 0.00000005, "price_completion": 0.00000005,
         "price_checked_at": checked},
        {"model_id": "z-ai/glm-5.3-flash", "provider_slug": "morph/fp8", "status": "validated",
         "task_scope": "text", "price_checked_at": checked},
    ]
    # Endpoint order (live price) disagrees with stored price; stored price wins,
    # wildcard-expanded tags share the row price and tie by slug, unpriced last.
    tags = ["wafer/us", "morph/fp8", "wafer/nvfp4", "deepinfra/fp4"]
    policy, _ = provider_registry.resolve_directive(
        "z-ai/glm-5.3-flash", ["text"], {"sort": "price"}, rules, tags, now=_NOW,
    )
    assert policy["order"] == ["deepinfra/fp4", "wafer/nvfp4", "wafer/us", "morph/fp8"]
    assert policy["allow_fallbacks"] is True


def test_stale_snapshot_eight_hour_boundary():
    def resolve(checked):
        rule = {"model_id": "m/x", "provider_slug": "wafer/us", "status": "validated",
                "task_scope": "*", "price_prompt": 1, "price_completion": 1,
                "price_checked_at": checked}
        return provider_registry.resolve_directive("m/x", ["text"], None, [rule], [], now=_NOW)[0]

    assert resolve("2026-12-04T13:00:00Z")["order"] == ["wafer/us"]
    assert resolve("2026-12-04T12:59:59Z") == {"sort": "price"}
    assert resolve("not-a-time") == {"sort": "price"}


def test_apply_to_payload_without_any_rules_is_passthrough(monkeypatch):
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: [])
    payload = {"model": "z-ai/test", "messages": []}
    assert provider_registry.apply_to_payload(payload, ("text",)) == payload


@pytest.mark.parametrize(
    ("model", "provider", "expected"),
    [
        ("z-ai/Test:free", None, {"zdr": True}),
        ("openrouter/z-ai/test", None, {"zdr": True}),
        ("openrouter/auto", None, None),
        ("z-ai/test", {"data_collection": "deny"}, {"data_collection": "deny", "zdr": True}),
        ("voyageai/only-keeps", None, None),
        ("z-ai/test", {"only": ["a"], "allow_fallbacks": False}, {"only": ["a"], "allow_fallbacks": False}),
    ],
)
def test_text_goes_to_hosts_that_keep_nothing_when_the_model_has_one(monkeypatch, model, provider, expected):
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: [])
    monkeypatch.setattr(provider_registry, "_ZDR_CACHE", (time.monotonic(), frozenset({"z-ai/test"})))
    payload = {"model": model} | ({"provider": provider} if provider else {})
    assert provider_registry.apply_to_payload(payload, ("text",)).get("provider") == expected


_DEEPSEEK_1214 = "deepseek/deepseek-v4.1-flash-1214"
_EIGHT_BIT = {"quantizations": ["fp8"], "zdr": True}


@pytest.mark.parametrize("model", [_DEEPSEEK_1214, f"openrouter/{_DEEPSEEK_1214}", f"{_DEEPSEEK_1214}:batch"])
@pytest.mark.parametrize("ruled", [False, True])
def test_deepseek_1214_goes_to_8_bit_hosts_that_keep_nothing(monkeypatch, model, ruled):
    rule = {"model_id": _DEEPSEEK_1214, "provider_slug": "bad", "status": "block", "task_scope": "*"}
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [rule] if ruled else [])
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _model: [])
    sent = provider_registry.apply_to_payload({"model": model}, ("text",))
    assert sent["provider"] == _EIGHT_BIT | ({"ignore": ["bad"], "sort": "price"} if ruled else {})
    assert provider_registry.apply_to_payload(sent, ("text",)) == sent


def test_deepseek_1214_keeps_other_host_settings_and_a_callers_own_choice(monkeypatch):
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    for asked, expected in (
        ({"require_parameters": True}, {"require_parameters": True} | _EIGHT_BIT),
        ({"quantizations": ["fp4"]}, {"quantizations": ["fp4"], "zdr": True}),
    ):
        payload = {"model": _DEEPSEEK_1214, "provider": asked}
        assert provider_registry.apply_to_payload(payload, ("text",))["provider"] == expected
        assert payload["provider"] is asked


@pytest.mark.parametrize(
    "model",
    ["deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash-1017", "z-ai/glm-5.3-flash", "google/gemini-decision-2"],
)
def test_other_models_are_not_held_to_8_bit_hosts(monkeypatch, model):
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    payload = {"model": model, "messages": []}
    assert provider_registry.apply_to_payload(payload, ("text",)) == payload


def test_backup_model_on_openrouter_is_not_held_to_8_bit_hosts(monkeypatch):
    """The whole path: DeepSeek has no host, a different model answers on OpenRouter."""
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    sent = []

    def post(url, *, json, **_kwargs):
        sent.append((url, json))
        request = provider_registry.httpx.Request("POST", url)
        if json["model"] == _DEEPSEEK_1214:
            return provider_registry.httpx.Response(404, json={"error": {"code": 404}}, request=request)
        body = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
        return provider_registry.httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.post_chat_with_rescue(
        {"model": f"openrouter/{_DEEPSEEK_1214}", "messages": [{"role": "user", "content": "x"}]},
        settings=Settings(openrouter_api_key="test"), timeout=1, error_cls=RuntimeError,
        label="test", stage="reports", fallback_model="openrouter/z-ai/glm-5.3-flash",
    )
    assert {url for url, _ in sent} == {"https://openrouter.ai/api/v1/chat/completions"}
    assert sent[0][1]["provider"] == _EIGHT_BIT
    assert sent[-1][1]["model"] == "z-ai/glm-5.3-flash"
    assert "provider" not in sent[-1][1]


def test_no_retention_list_keeps_the_last_good_copy_when_a_read_fails(monkeypatch):
    reads = []

    def get(url, **_kwargs):
        reads.append(url)
        if len(reads) > 1:
            raise provider_registry.httpx.ConnectError("down")
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": [{"model_id": "a/b"}]})

    monkeypatch.setattr(provider_registry.httpx, "get", get)
    monkeypatch.setattr(provider_registry, "_ZDR_CACHE", None)
    assert provider_registry.zero_retention_models() == {"a/b"}
    stale = time.monotonic() - provider_registry._ZDR_CACHE_SECONDS - 1
    monkeypatch.setattr(provider_registry, "_ZDR_CACHE", (stale, frozenset({"a/b"})))
    assert provider_registry.zero_retention_models() == {"a/b"}
    assert provider_registry.zero_retention_models() == {"a/b"}
    assert len(reads) == 2  # the failed read is not repeated on every call


def test_blocked_host_applies_to_a_model_named_with_our_alias():
    rule = {"model_id": "z-ai/test", "provider_slug": "bad", "status": "block", "task_scope": "*"}
    provider, _tips = provider_registry.resolve_directive("openrouter/z-ai/test", ("text",), None, [rule], [])
    assert provider["ignore"] == ["bad"]


def test_endpoint_tags_sort_by_price(monkeypatch):
    provider_registry._ENDPOINT_CACHE.clear()
    body = {"data": {"endpoints": [
        {"tag": "deepinfra/fp4", "pricing": {"prompt": "0.00000015", "completion": "0.0000005"}},
        {"tag": "variable/x", "pricing": {"prompt": "-1", "completion": "0"}},
        {"tag": "unknown/x", "pricing": {"prompt": "0", "completion": "nan"}},
        {"tag": "odd/x", "pricing": {}},
        {"tag": "wafer/us", "pricing": {"prompt": "0.000000042", "completion": "0.000000184"}},
    ]}}
    monkeypatch.setattr(
        provider_registry.httpx, "get",
        lambda *a, **k: provider_registry.httpx.Response(200, json=body, request=provider_registry.httpx.Request("GET", "https://x")),
    )
    assert provider_registry.endpoint_tags("z-ai/test-sort") == [
        "wafer/us", "deepinfra/fp4", "variable/x", "unknown/x", "odd/x",
    ]


def test_family_block_survives_endpoint_lookup_failure():
    rule = {
        "model_id": "anthropic/test",
        "provider_slug": "example/*",
        "status": "block",
        "task_scope": "text",
    }
    policy, _ = provider_registry.resolve_directive("anthropic/test", ["text"], None, [rule], [])
    assert policy == {"ignore": ["example"], "sort": "price"}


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
            {"model": model, "messages": []}, stage=None, settings=settings, timeout=1,
            error_cls=ValueError, label="test",
        )
    assert applied == [("text",)]
    assert sent[0][1]["provider"] == {"ignore": ["example/fp4"]}
    assert sent[1][0].startswith(llm.OPENAI_BASE_URL)
    assert "provider" not in sent[1][1]
    assert sum('"provider.ignore": ["example/fp4"]' in rec.message for rec in caplog.records) == 1
    assert sum('"provider.sort": null' in rec.message for rec in caplog.records) == 1


@pytest.mark.parametrize(
    ("model", "direct_key", "openai_key", "expected"),
    [
        ("anthropic/test", None, "test", None),
        ("anthropic/test", "test", "test", llm.ANTHROPIC_BASE_URL),
        ("z-ai/test", "test", "test", llm.GLM_BASE_URL),
        ("openai/test", "test", "test", llm.OPENAI_BASE_URL),
        ("openai/test", "test", None, None),
        ("openai-api/test", "test", "test", llm.OPENAI_BASE_URL),
        ("meta-model-api/test", "test", "test", llm.META_BASE_URL),
        ("qwen/test", "test", "test", llm.STRAITLY_BASE_URL),
    ],
)
def test_chat_cold_start_only_defers_openrouter(monkeypatch, model, direct_key, openai_key, expected):
    sent = []

    def post(url, **kwargs):
        sent.append(url)
        return llm.httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: None)
    monkeypatch.setattr(llm.httpx, "post", post)
    settings = Settings(
        openrouter_api_key="test", brain_openai_api_key=openai_key,
        anthropic_api_key=None, brain_anthropic_api_key=direct_key, brain_glm_api_key=direct_key,
        brain_meta_api_key="test", brain_straitly_api_key="test",
    )
    payload = {"model": model, "messages": []}
    options = {
        "settings": settings, "timeout": 1, "error_cls": ValueError, "label": "test", "stage": None,
    }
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
    monkeypatch.setattr(llm, "post_chat_with_rescue", post)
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
        provider_registry, "_observation_store",
        SimpleNamespace(append=lambda *args: observation.append(args)),
    )
    config = Settings(
        shared_ai_database_url="shared-db-test",
        supabase_url="https://oracle-storage.test",
        supabase_service_role_key="oracle-storage-test",
    )
    assert seats.shared_provider_rules(config) == [rule]
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    row = ("anthropic/test", "example/fp4", "text", "timeout", None)
    assert provider_registry._send_observations([row]) == 1
    assert observation == [("shared-db-test", [row])]


def test_shared_settings_failure_does_not_retry_document_database(monkeypatch, caplog):
    from brain import seats

    def unavailable(*args):
        raise ConnectionError("shared project unavailable")

    def unexpected_http(*args):
        pytest.fail("A routing failure must not retry against the document project")

    monkeypatch.setattr(seats, "read_runtime_config", unavailable)
    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", unexpected_http)
    monkeypatch.setattr(
        provider_registry, "_observation_store", SimpleNamespace(append=unavailable)
    )
    monkeypatch.setattr(provider_registry, "urlopen", unexpected_http)
    config = Settings(
        shared_ai_database_url="shared-db-test",
        supabase_url="https://oracle-storage.test",
        supabase_service_role_key="oracle-storage-test",
    )
    assert seats.shared_provider_rules(config) is None
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", seats.shared_provider_rules)
    with pytest.raises(provider_registry.ProviderRegistryUnavailable, match="temporarily unavailable"):
        provider_registry.apply_to_payload({"model": "anthropic/test"}, ["text"])
    retried = threading.Event()
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            retried.set()
            threading.Event().wait()  # park this daemon worker

    reporter = ProviderReporter(provider_registry._send_observations, sleep=sleep)
    reporter.submit(("anthropic/test", "example/fp4", "text", "timeout", None))
    assert retried.wait(5)
    warnings = [rec for rec in caplog.records if rec.name == "brain.provider_reporter"]
    assert [rec.levelname for rec in warnings] == ["WARNING"]
    assert "observation failed: ConnectionError" in warnings[0].message


def test_shared_database_wait_closes_stalled_socket():
    read_fd, write_fd = os.pipe()
    pgconn = SimpleNamespace(socket=read_fd, status=psycopg.pq.ConnStatus.OK, finish=Mock())
    conn = shared_ai_store._SharedConnection(pgconn)
    conn.deadline = shared_ai_store.monotonic() + 0.05

    def stalled():
        while True:
            yield Wait.R

    try:
        with pytest.raises(psycopg.OperationalError, match="timeout|deadline"):
            conn.wait(stalled(), timeout=1.0)
        pgconn.finish.assert_called_once()
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_malformed_sql_snapshot_preserves_last_good_routing(monkeypatch):
    assignment = {"feature_key": "answer", "primary_model": "anthropic/test"}
    rule = {
        "model_id": "anthropic/test", "provider_slug": "example/fp4",
        "task_scope": "text", "status": "block",
    }
    conn = MagicMock()
    connect = Mock(return_value=conn)
    monkeypatch.setattr(shared_ai_store._SharedConnection, "connect", connect)
    conn.execute.return_value.fetchone.side_effect = [
        ({"assignments": [assignment], "provider_rules": [rule]},),
        ([],),  # core.get_ai_model_routes (popcre/shared-db#7623)
        ([],),  # core.get_oracle_ai_provider_keys (popcre/shared-db#7645)
        ({"assignments": [{}], "provider_rules": []},),  # malformed: rejected
        ({"assignments": [], "provider_rules": []},),
        ([],),
        ([],),
    ]
    settings = Settings(shared_ai_database_url="shared-db-test")
    assert seats.shared_provider_rules(settings) == [rule]
    assert conn.read_only is True
    conn.execute.assert_any_call("SET LOCAL statement_timeout = '5s'")
    assert connect.call_args.kwargs["sslmode"] == "verify-full"
    assert Path(connect.call_args.kwargs["sslrootcert"]).is_file()

    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert seats.shared_provider_rules(settings) == [rule]
    assert seats._shared_ai_seats(settings) == {"answer": "anthropic/test"}

    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert seats.shared_provider_rules(settings) == []
    assert seats._shared_ai_seats(settings) == {}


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
    monkeypatch.setattr(provider_registry, "shared_provider_rules", seats.shared_provider_rules)
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _model: [])
    payload = {"model": "anthropic/test"}
    assert provider_registry.apply_to_payload(payload, ["text"])["provider"]["ignore"] == ["example/fp4"]
    assert seats._shared_next_attempt_at - seats._shared_cache_at == pytest.approx(seats._SHARED_CACHE_SECONDS)
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert provider_registry.apply_to_payload(payload, ["text"])["provider"]["ignore"] == ["example/fp4"]
    assert seats._shared_next_attempt_at - seats._shared_cache_at == pytest.approx(seats._SHARED_ERROR_RETRY_SECONDS)
    assert seats._shared_ai_seats(config) == {"answer": "anthropic/test"}
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    assert provider_registry.apply_to_payload(payload, ["text"]) == payload
    assert seats._shared_next_attempt_at - seats._shared_cache_at == pytest.approx(seats._SHARED_ERROR_RETRY_SECONDS)


@pytest.mark.parametrize(
    "config",
    [
        Settings(),
        Settings(supabase_url="http://localhost:54321", supabase_service_role_key="local-key"),
    ],
)
def test_unconfigured_shared_backend_fails_open_with_empty_rules(monkeypatch, config):
    def unexpected(*_args):
        pytest.fail("Unconfigured local/dev instance must not query shared backend")

    monkeypatch.setattr(seats, "read_runtime_config", unexpected)
    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", unexpected)
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", seats.shared_provider_rules)

    assert seats.shared_provider_rules(config) == []
    payload = {"model": "anthropic/test", "messages": []}
    assert provider_registry.apply_to_payload(payload, ["text"]) == payload


def test_configured_supabase_cold_start_failure_raises_unavailable(monkeypatch):
    def unavailable(*_args):
        raise ConnectionError("supabase unreachable")

    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", unavailable)
    config = Settings(
        supabase_url="https://shared.supabase.test",
        supabase_service_role_key="shared-key",
    )
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", seats.shared_provider_rules)

    assert seats.shared_provider_rules(config) is None
    with pytest.raises(provider_registry.ProviderRegistryUnavailable, match="temporarily unavailable"):
        provider_registry.apply_to_payload({"model": "anthropic/test"}, ["text"])


@pytest.mark.parametrize(
    "failing_attr",
    ["get_settings", "endpoint_tags", "resolve_directive", "_apply_tips"],
)
def test_apply_to_payload_fails_open_on_unexpected_directive_error(monkeypatch, caplog, failing_attr):
    caplog.set_level("WARNING", logger="brain.provider_registry")
    rule = {
        "model_id": "anthropic/test", "provider_slug": "example/fp4",
        "task_scope": "text", "status": "block",
    }
    monkeypatch.setattr(provider_registry, "get_settings", Settings)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: [rule])
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _model: [])

    def boom(*_args, **_kwargs):
        raise RuntimeError("unexpected registry bug")

    monkeypatch.setattr(provider_registry, failing_attr, boom)
    payload = {"model": "anthropic/test", "messages": []}
    assert provider_registry.apply_to_payload(payload, ["text"]) == payload
    assert any("continuing without directives" in rec.message for rec in caplog.records)


def test_chat_proceeds_when_apply_to_payload_hits_unexpected_directive_bug(monkeypatch):
    sent = []

    def post(url, **kwargs):
        sent.append((url, kwargs["json"]))
        return llm.httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    rule = {
        "model_id": "anthropic/test", "provider_slug": "example/fp4",
        "task_scope": "text", "status": "block",
    }
    monkeypatch.setattr(provider_registry, "get_settings", Settings)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _settings: [rule])
    monkeypatch.setattr(provider_registry, "resolve_directive", lambda *_args: (_ for _ in ()).throw(KeyError("bad")))
    monkeypatch.setattr(llm, "report_observation", lambda **kwargs: None)
    monkeypatch.setattr(llm.httpx, "post", post)

    settings = Settings(openrouter_api_key="test")
    llm.post_chat_with_rescue(
        {"model": "anthropic/test", "messages": []},
        stage=None,
        settings=settings,
        timeout=1,
        error_cls=ValueError,
        label="test",
    )
    assert len(sent) == 1
    assert "provider" not in sent[0][1]


def test_validated_status_is_tried_first_like_prefer():
    rules = [
        {"model_id": "z-ai/glm-5.3-flash", "provider_slug": "deepinfra/fp4", "status": "prefer",
         "task_scope": "text", "price_prompt": 2, "price_completion": 2, "price_checked_at": "2026-12-04T20:00:00Z"},
        {"model_id": "z-ai/glm-5.3-flash", "provider_slug": "wafer/us", "status": "validated",
         "task_scope": "text", "price_prompt": 1, "price_completion": 1, "price_checked_at": "2026-12-04T20:00:00Z"},
    ]
    tags = ["deepinfra/fp4", "wafer/us"]
    policy, _ = provider_registry.resolve_directive("z-ai/glm-5.3-flash", ["text"], None, rules, tags, now=_NOW)
    assert policy["order"] == ["wafer/us", "deepinfra/fp4"]
    assert policy["allow_fallbacks"] is True


def test_provider_tag_for_name_maps_display_names(monkeypatch):
    provider_registry._ENDPOINT_CACHE.clear()
    provider_registry._PROVIDER_NAME_CACHE.clear()
    body = {"data": {"endpoints": [
        {"tag": "relace/fp4", "provider_name": "Relace", "pricing": {}},
        {"tag": "pareto-inference/nvfp4", "provider_name": "Pareto Inference", "pricing": {}},
        {"tag": "wafer/us", "provider_name": "Wafer", "pricing": {}},
        {"tag": "wafer/nvfp4", "provider_name": "Wafer", "pricing": {}},
        {"tag": "reka", "provider_name": "Reka", "pricing": {}},
    ]}}
    monkeypatch.setattr(
        provider_registry.httpx, "get",
        lambda *a, **k: provider_registry.httpx.Response(200, json=body, request=provider_registry.httpx.Request("GET", "https://x")),
    )
    tag = provider_registry.provider_tag_for_name
    assert tag("z-ai/test-names", "Relace") == "relace/fp4"
    assert tag("z-ai/test-names", "Pareto Inference") == "pareto-inference/nvfp4"
    assert tag("z-ai/test-names", "Wafer") == "wafer/*"
    assert tag("z-ai/test-names", "Reka") == "reka"
    assert tag("z-ai/test-names", "relace") == "relace/fp4"
    assert tag("z-ai/test-names", "unlisted-host") == "unlisted-host"
    assert tag("z-ai/test-names", "deepinfra/fp4") == "deepinfra/fp4"
    assert tag("z-ai/test-names", "Nobody") is None
    assert tag("z-ai/test-names", None) is None


def test_empty_answer_observation_carries_serving_host(monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "report_observation", lambda **kwargs: seen.append(kwargs))
    llm.log_openrouter_call(
        model="z-ai/test", caller="t", started=0.0,
        data={"provider": "Relace", "choices": [{"message": {"content": ""}}]},
        error_class="empty", base_url=llm.OPENROUTER_BASE_URL,
    )
    assert seen and seen[0]["provider"] == "Relace"


def test_provider_lookup_never_runs_on_the_calling_thread(monkeypatch):
    """#1212: a cache miss reads OpenRouter, so only the observation worker may do it."""
    done = threading.Event()
    seen = []

    def lookup(_model, _name):
        seen.append(threading.current_thread() is threading.main_thread())
        return "relace/fp4"

    def append(_url, rows):
        seen.extend((slug, scope) for _model, slug, scope, *_rest in rows)
        if rows[-1][2] == "b":
            done.set()

    config = Settings(shared_ai_database_url="shared-db-test")
    monkeypatch.setattr(provider_registry, "get_settings", lambda: config)
    monkeypatch.setattr(provider_registry, "provider_tag_for_name", lookup)
    monkeypatch.setattr(provider_registry, "_observation_store", SimpleNamespace(append=append))
    provider_registry.report_observation("z-ai/test", "Relace", ("a", "b"), "other", "empty")
    assert done.wait(5)
    assert provider_registry.flush_observations()
    assert True not in seen
    assert [item for item in seen if item is not False] == [("relace/fp4", "a"), ("relace/fp4", "b")]


def test_unknown_provider_falls_back_to_header_then_error_metadata(monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "report_observation", lambda **kwargs: seen.append(kwargs["provider"]))
    body = {"error": {"metadata": {"provider_slug": "unknown", "provider_name": "Wafer"}}}
    for header in ("Relace", "unknown"):
        llm.log_openrouter_call(
            model="z-ai/test", caller="t", started=0.0, data={"provider": "unknown"},
            response=llm.httpx.Response(502, headers={"x-openrouter-provider": header}, json=body),
            error_class="http_5xx", base_url=llm.OPENROUTER_BASE_URL,
        )
    assert seen == ["Relace", "Wafer"]


@pytest.mark.parametrize("loaded", [False, True], ids=["first load", "hourly refresh"])
def test_many_workers_share_one_settings_read(monkeypatch, loaded):
    """popcre/shared-db#8153: 13 workers read at once after a restart; the login allows 5."""
    rule = {"model_id": "anthropic/test", "provider_slug": "example/fp4"}
    payload = {"assignments": [], "provider_rules": [rule]}
    reads, reading, release = [], threading.Event(), threading.Event()

    def read(_url):
        reads.append(1)
        if len(reads) > loaded:
            reading.set()
            release.wait(10)
        return payload

    monkeypatch.setattr(seats, "read_runtime_config", read)
    settings = Settings(shared_ai_database_url="shared-db-test")
    if loaded:
        assert seats.shared_provider_rules(settings) == [rule]
        monkeypatch.setattr(seats, "_shared_next_attempt_at", 0)
    results = []
    workers = [
        threading.Thread(target=lambda: results.append(seats.shared_provider_rules(settings)))
        for _ in range(20)
    ]
    for worker in workers:
        worker.start()
    assert reading.wait(5)
    if loaded:
        # Everyone but the reader finishes on the last copy, without waiting.
        deadline = time.monotonic() + 5
        while len(results) < 19 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(results) == 19
    release.set()
    for worker in workers:
        worker.join(5)
    assert results == [[rule]] * 20
    assert len(reads) == 1 + loaded


def test_failed_first_settings_read_is_not_repeated_by_every_worker(monkeypatch):
    reads = []

    def unavailable(_url):
        reads.append(1)
        time.sleep(0.05)
        raise ConnectionError("shared project unavailable")

    monkeypatch.setattr(seats, "read_runtime_config", unavailable)
    settings = Settings(shared_ai_database_url="shared-db-test")
    workers = [
        threading.Thread(target=seats.shared_provider_rules, args=(settings,)) for _ in range(20)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(5)
    assert len(reads) == 1
