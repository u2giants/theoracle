"""Conversation, heavy-work and grader models are separate env settings."""

from __future__ import annotations

from typing import Any

import pytest

from brain import llm
from brain.answer import answer as answer_mod
from brain.config import Settings, chat_model, eval_model
from brain.eval import run as eval_mod


class _Resp:
    status_code = 200

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": "{}"}}]}


def _settings(**kw: Any) -> Settings:
    base = {
        "openrouter_api_key": "k",
        "straitly_api_key": "sk",
        "brain_frontier_model": "heavy/model",
    }
    base.update(kw)
    return Settings(**base)


def test_chat_and_eval_fall_back_to_frontier() -> None:
    s = _settings()
    assert chat_model(s) == "heavy/model"
    assert eval_model(s) == "heavy/model"


def test_answers_use_chat_model_and_grader_uses_eval_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_post(url: str, **kw: Any) -> _Resp:
        seen.append(kw["json"]["model"])
        return _Resp()

    monkeypatch.setattr(answer_mod.httpx, "post", fake_post)
    monkeypatch.setattr(eval_mod.httpx, "post", fake_post)
    s = _settings(brain_chat_model="chat/model", brain_eval_model="grade/model")
    answer_mod._post_chat([{"role": "user", "content": "x"}], s)
    eval_mod._post_chat([{"role": "user", "content": "x"}], s)
    assert seen == ["chat/model", "grade/model"]


def test_flat_model_extracts_while_decision_model_classifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain.config import flat_model
    from brain.extract import flat

    decisions_called: list[str] = []
    models: list[str] = []

    def fake_decision(
        state: str, questions: dict[str, Any], **_kw: Any
    ) -> dict[str, Any]:
        del state
        decisions_called.append(next(iter(questions)))
        return {
            "answers": {
                "passage_kind": {
                    "choice": "process",
                    "probabilities": {"process": 0.9},
                }
            }
        }

    def fake_chat(payload: dict[str, Any], **kw: Any) -> dict[str, Any]:
        models.append(payload["model"])
        assert payload.get("max_tokens") == 8000
        assert payload.get("response_format") == {"type": "json_object"}
        assert payload.get("reasoning") == {"effort": "low", "exclude": True}
        content = (
            '{"top_label": "rule", "scores": {}, "entities": '
            '[{"text": "Dana", "type": "Person", "confidence": 0.9}]}'
        )
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(flat, "post_decision", fake_decision)
    monkeypatch.setattr(llm, "post_chat_with_rescue", fake_chat)
    s = _settings(
        brain_flat_model="flat/model",
        brain_decision_model="liquid/d1.3-ultra",
    )
    assert flat_model(s) == "flat/model"
    outcome = flat._process_chunk(
        "c1", "Dana approves the order.", flat._CallCounters(s), None
    )
    assert decisions_called == ["passage_kind"]
    assert models == ["flat/model"]
    assert outcome.passage_kind == "process"
    assert [m.surface_name for m in outcome.mentions] == ["Dana"]


def test_decision_model_unset_falls_back_to_flat_frontier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain.config import flat_model
    from brain.extract import flat

    models: list[str] = []

    def fake_chat(payload: dict[str, Any], **kw: Any) -> dict[str, Any]:
        models.append(payload["model"])
        content = '{"top_label": "process", "scores": {}, "entities": []}'
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(llm, "post_chat_with_rescue", fake_chat)
    s = _settings()
    assert flat_model(s) == "heavy/model"
    outcome = flat._process_chunk(
        "c1", "Dana approves the order.", flat._CallCounters(s), None
    )
    assert models == ["heavy/model"]
    assert outcome.passage_kind == "process"
