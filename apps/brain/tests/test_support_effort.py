"""The answer's sentence check and rewrite ask for low thinking effort (#1920)."""

from __future__ import annotations

from typing import Any

import pytest

from brain import llm
from brain.answer import answer
from brain.config import Settings

LOW = {"effort": "low", "exclude": True}


def _sent(monkeypatch: pytest.MonkeyPatch, ask: Any, reply: str) -> list[Any]:
    """The ``reasoning`` each model request of ``ask`` carried."""
    sent: list[Any] = []

    def chat(*_args: Any, **options: Any) -> dict[str, Any]:
        sent.append(options["reasoning"])
        return {"choices": [{"message": {"content": reply}}]}

    monkeypatch.setattr(answer, "stage_chat", chat)
    monkeypatch.setattr(answer, "stage_model", lambda *_: "any-model")
    ask()
    return sent


@pytest.mark.parametrize("effort,expected", [("low", LOW), ("", None)])
def test_the_check_and_the_rewrite_send_the_configured_effort(
    monkeypatch: pytest.MonkeyPatch, effort: str, expected: Any
) -> None:
    settings = Settings(brain_support_reasoning_effort=effort)
    check = lambda: answer._support_verdict("A.", ["A."], settings)  # noqa: E731
    rewrite = lambda: answer._rewrite_sentence("A.", ["A."], settings)  # noqa: E731

    assert _sent(monkeypatch, check, '{"support": "supported"}') == [expected]
    assert _sent(monkeypatch, rewrite, '{"sentence": "A."}') == [expected]


def test_other_flat_questions_are_left_as_they_were(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ask = lambda: answer._flat_ask("pick", Settings(), "numbers")  # noqa: E731
    assert _sent(monkeypatch, ask, '{"numbers": "1"}') == [None]


@pytest.mark.parametrize(
    "base_url,model",
    [
        (llm.META_BASE_URL, "meta-direct/muse-ember-1.1"),
        (llm.GLM_BASE_URL, "z-ai/glm-5.3-flash"),
    ],
)
def test_direct_routes_receive_the_effort_in_their_own_field(
    base_url: str, model: str
) -> None:
    body = llm.gate_payload_for_provider(
        {"model": model, "messages": [], "max_tokens": 800, "reasoning": LOW}, base_url
    )
    assert body["reasoning_effort"] == "low"
    assert "reasoning" not in body
