"""Owner ruling 2026-12-11: every Luna and Haiku call goes through Straitly."""

from unittest.mock import patch

import pytest

from brain import llm, llm_batch
from brain.config import Settings


@pytest.mark.parametrize(
    "model",
    ["openai/gpt-6-luna", "openai-direct/gpt-6-luna", "gpt-6-luna",
     "anthropic/claude-haiku-5.5", "anthropic-direct/claude-haiku-5-5", "claude-haiku-5.5"],
)
def test_luna_and_haiku_default_to_straitly(model: str) -> None:
    settings = Settings(openai_api_key="o", anthropic_api_key="a", straitly_api_key="s")
    with patch("brain.seats.shared_model_routes", return_value={}):
        assert llm.resolve_provider(model, settings) == (llm.STRAITLY_BASE_URL, "s")
        with patch("brain.config.get_settings", return_value=settings):
            assert not llm_batch.is_openai_batch_model(model)


def test_admin_choice_still_wins() -> None:
    settings = Settings(openai_api_key="o", straitly_api_key="s")
    with patch("brain.seats.shared_model_routes", return_value={"gpt-6-luna": "openai-direct"}):
        assert llm.resolve_provider("openai/gpt-6-luna", settings)[0] == llm.OPENAI_BASE_URL


def test_other_models_unchanged() -> None:
    settings = Settings(openai_api_key="o", straitly_api_key="s")
    with patch("brain.seats.shared_model_routes", return_value={}):
        assert llm.resolve_provider("openai/gpt-6-sol", settings)[0] == llm.OPENAI_BASE_URL
