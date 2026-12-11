"""POP Admin Model Endpoints override provider routing (popcre/shared-db#7623)."""
import pytest

from brain import seats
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


def test_no_portal_route_keeps_prefix_routing(routes: dict[str, str]) -> None:
    assert resolve_provider("openai/gpt-6-luna", _settings())[0] == OPENAI_BASE_URL
    assert is_openai_batch_model("openai/gpt-6-luna")


def test_portal_route_can_send_a_model_elsewhere(routes: dict[str, str]) -> None:
    routes["claude-haiku-5-5"] = "anthropic-direct"
    assert resolve_provider("openrouter/claude-haiku-5-5", _settings())[0] == ANTHROPIC_BASE_URL
    routes["gpt-6"] = "openai-direct"
    assert is_openai_batch_model("openai/gpt-6")
