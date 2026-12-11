"""POP Admin Model Endpoints override provider routing (popcre/shared-db#7623)."""
import httpx
import pytest

from brain import llm, seats
from brain.config import Settings
from brain.llm import (
    ANTHROPIC_BASE_URL,
    OPENAI_BASE_URL,
    STRAITLY_BASE_URL,
    bare_model_id,
    resolve_provider,
    strip_provider_prefix,
)
from brain.llm_batch import is_openai_batch_model


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        brain_openai_api_key="openai-test",
        brain_straitly_api_key="straitly-test",
        brain_anthropic_api_key="anthropic-test",
    )


@pytest.fixture
def routes(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    table: dict[str, str] = {}
    monkeypatch.setattr(seats, "shared_model_routes", lambda _settings: dict(table))
    monkeypatch.setattr("brain.config.get_settings", _settings)
    return table


def test_bare_model_id() -> None:
    assert bare_model_id("openai/gpt-6-luna") == "gpt-6-luna"
    assert bare_model_id("openai-direct/gpt-6-luna") == "gpt-6-luna"
    assert bare_model_id("straitly-direct/gpt-6-luna") == "gpt-6-luna"


@pytest.mark.parametrize("model", ["openai/gpt-6-luna", "openai-direct/gpt-6-luna", "gpt-6-luna"])
def test_portal_straitly_route_wins(routes: dict[str, str], model: str) -> None:
    routes["gpt-6-luna"] = "straitly-direct"
    base, key = resolve_provider(model, _settings())
    assert (base, key) == (STRAITLY_BASE_URL, "straitly-test")
    assert strip_provider_prefix(model, base) == "gpt-6-luna"
    assert not is_openai_batch_model(model)


@pytest.mark.parametrize("prefix", ["", "openai/", "openai-api/", "openai-direct/", "openrouter/openai/"])
def test_luna_defaults_to_straitly(routes: dict[str, str], prefix: str) -> None:
    model = f"{prefix}gpt-6-luna"
    assert resolve_provider(model, _settings()) == (STRAITLY_BASE_URL, "straitly-test")
    assert strip_provider_prefix(model, STRAITLY_BASE_URL) == "gpt-6-luna"
    assert not is_openai_batch_model(model)


def test_portal_choice_overrides_luna_default(routes: dict[str, str]) -> None:
    routes["gpt-6-luna"] = "openai-direct"
    assert resolve_provider("openai/gpt-6-luna", _settings())[0] == OPENAI_BASE_URL
    assert is_openai_batch_model("openai/gpt-6-luna")


def test_no_portal_route_keeps_other_models_on_prefix_routing(routes: dict[str, str]) -> None:
    assert resolve_provider("openai/gpt-6", _settings())[0] == OPENAI_BASE_URL
    assert is_openai_batch_model("openai/gpt-6")


def test_portal_route_can_send_a_model_elsewhere(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    routes["claude-opus-5-5"] = "anthropic-direct"

    def post(url: str, *, headers: dict, json: dict, timeout: float) -> httpx.Response:
        assert url == f"{ANTHROPIC_BASE_URL}/chat/completions"
        assert headers["Authorization"] == "Bearer anthropic-test"
        assert json["model"] == "claude-opus-5-5"
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm, "log_openrouter_call", lambda **_: None)
    llm.post_chat_with_rescue(
        {"model": "openrouter/claude-opus-5-5", "messages": []},
        settings=_settings(),
        timeout=1.0,
        error_cls=RuntimeError,
        label="portal route test",
    )
    routes["gpt-6"] = "openai-direct"
    assert is_openai_batch_model("openai/gpt-6")


@pytest.mark.parametrize("prefix", ["meta-direct/", "meta-model-api/"])
def test_portal_route_overrides_meta_prefix(routes: dict[str, str], prefix: str) -> None:
    routes["muse-ember-1.1"] = "straitly-direct"
    model = f"{prefix}muse-ember-1.1"
    assert resolve_provider(model, _settings()) == (STRAITLY_BASE_URL, "straitly-test")
    assert strip_provider_prefix(model, STRAITLY_BASE_URL) == "muse-ember-1.1"


@pytest.mark.parametrize(
    ("publisher", "model_id"),
    [("deepseek", "deepseek-v4.1-flash"), ("qwen", "qwen3.8-flash"), ("meta-llama", "muse-spark-1.3")],
)
def test_portal_route_matches_publisher_namespaces(
    routes: dict[str, str], publisher: str, model_id: str
) -> None:
    routes[model_id] = "openrouter"
    model = f"{publisher}/{model_id}"
    assert resolve_provider(model, _settings())[0] == llm.OPENROUTER_BASE_URL
    assert strip_provider_prefix(model, llm.OPENROUTER_BASE_URL) == model


def test_portal_google_direct_route_raises(routes: dict[str, str]) -> None:
    routes["gemini-3.8-flash"] = "google-direct"
    with pytest.raises(ValueError, match="Unsupported POP Admin endpoint 'google-direct'"):
        resolve_provider("google/gemini-3.8-flash", _settings())


@pytest.mark.parametrize(
    "model", ["claude-haiku-5.5", "anthropic/claude-haiku-5.5", "anthropic-direct/claude-haiku-5-5"]
)
def test_haiku_defaults_to_straitly(routes: dict[str, str], model: str) -> None:
    assert resolve_provider(model, _settings())[0] == STRAITLY_BASE_URL
