"""Every Luna model runs through Straitly (owner ruling 2026-12-11)."""
import pytest

from brain.config import Settings
from brain.llm import (
    OPENAI_BASE_URL,
    STRAITLY_BASE_URL,
    is_luna_model,
    resolve_provider,
    strip_provider_prefix,
)
from brain.llm_batch import is_openai_batch_model
from brain.read.attachment_batch import MODEL as ATTACHMENT_BATCH_MODEL


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        brain_openai_api_key="openai-test",
        brain_straitly_api_key="straitly-test",
    )


@pytest.mark.parametrize(
    "model",
    ["openai/gpt-6-luna", "openai-direct/gpt-6-luna", "openai-api/gpt-6-luna", "gpt-6-luna",
     "openai/gpt-5.6-luna-pro"],
)
def test_luna_routes_to_straitly_with_bare_id(model: str) -> None:
    base, key = resolve_provider(model, _settings())
    assert (base, key) == (STRAITLY_BASE_URL, "straitly-test")
    assert strip_provider_prefix(model, base).startswith("gpt-")
    assert not is_openai_batch_model(model)


def test_other_openai_models_stay_direct() -> None:
    assert not is_luna_model("openai/gpt-6")
    assert resolve_provider("openai/gpt-6", _settings())[0] == OPENAI_BASE_URL
    assert is_openai_batch_model("openai/gpt-6")


def test_attachment_vision_no_longer_uses_openai_batch() -> None:
    assert not is_openai_batch_model(ATTACHMENT_BATCH_MODEL)
