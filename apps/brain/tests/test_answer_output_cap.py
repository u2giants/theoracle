"""#768: an answer cut off at the output cap is asked again, not salvaged."""

from __future__ import annotations

import json
from typing import Any

import pytest

from brain.answer import answer as answer_mod
from brain.config import Settings


def _reply(content: str, finish: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


FULL = json.dumps(
    {
        "answer_md": "A [1]. B [2].",
        "citations": [{"chunk_id": "c1"}, {"chunk_id": "c2"}],
    }
)
CUT = '{"answer_md": "A [1]. B [2].", "citations": [{"chunk_id": "c1"}, {"chunk'


def _fake(monkeypatch: pytest.MonkeyPatch, replies: list[dict[str, Any]]) -> list[int]:
    calls: list[int] = []

    def post(messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        calls.append(1)
        return replies[len(calls) - 1]

    monkeypatch.setattr(answer_mod, "_post_chat", post)
    return calls


def test_cut_off_answer_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake(monkeypatch, [_reply(CUT, "length"), _reply(FULL, "stop")])
    result = answer_mod._ask("q", Settings(), {})
    assert len(calls) == 2
    assert len(result["citations"]) == 2
    assert not result.get("truncated")


def test_every_attempt_cut_off_returns_best_salvage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = [_reply(CUT, "length")] * answer_mod.ASK_ATTEMPTS
    calls = _fake(monkeypatch, replies)
    result = answer_mod._ask("q", Settings(), {})
    assert len(calls) == answer_mod.ASK_ATTEMPTS
    assert result["truncated"] is True
    assert result["answer_md"] == "A [1]. B [2]."
    assert len(result["citations"]) == 1


def test_complete_json_cut_at_cap_still_counts_as_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _fake(monkeypatch, [_reply(FULL, "max_tokens"), _reply(FULL, "stop")])
    answer_mod._ask("q", Settings(), {})
    assert len(calls) == 2
