"""Q168: when the flat model cannot be reached, a decision model checks the sentence."""

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from brain.answer import answer as answer_mod
from brain.answer import check_backup

SETTINGS: Any = SimpleNamespace()
SENTENCE, QUOTES = "Bills go out after delivery. [1]", ["We bill after proof of delivery."]


def _reply(choice: str, sure: float) -> httpx.Response:
    answer = {"choice": choice, "probabilities": {"supported": sure, "partly": 0.0, "not": 1 - sure}}
    return httpx.Response(200, json={"answers": {"support": answer}, "usage": {"input_tokens": 9}})


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every request to the backup; it answers with the first item of ``replies``."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(check_backup, "nace_api_key", lambda _s: "k")
    monkeypatch.setattr(check_backup, "log_openrouter_call", lambda **_k: None)

    def post(_url: str, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs["json"])
        return _reply("supported", 0.9)

    monkeypatch.setattr(check_backup.httpx, "post", post)
    return calls


def _flat(monkeypatch: pytest.MonkeyPatch, *replies: str | None) -> list[bool]:
    """The flat model's replies in turn (None: the call fails); returns the backup flag of each call."""
    left, flags = list(replies), []

    def post_flat(_messages: Any, _settings: Any) -> dict[str, Any]:
        flags.append(answer_mod._ALLOW_MODEL_FALLBACK.get())
        said = left.pop(0)
        if said is None:
            raise answer_mod.AnswerError("no route")
        content = f'{{"support": "{said}"}}'
        return {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 5}}

    monkeypatch.setattr(answer_mod, "_post_flat", post_flat)
    return flags


def test_the_flat_model_answers_first(monkeypatch: pytest.MonkeyPatch, sent: list[Any]) -> None:
    _flat(monkeypatch, "not")
    assert answer_mod._support_verdict(SENTENCE, QUOTES, SETTINGS) == ("not", 5)
    assert sent == []


def test_the_decision_model_answers_when_the_flat_model_fails(
    monkeypatch: pytest.MonkeyPatch, sent: list[Any]
) -> None:
    flags = _flat(monkeypatch, None)
    assert answer_mod._support_verdict(SENTENCE, QUOTES, SETTINGS) == ("supported", 9)
    assert flags == [False]  # one try, without the chat backup
    assert sent[0]["state"] == f"SENTENCE:\n{SENTENCE}\n\nEVIDENCE:\n{QUOTES[0]}"
    assert sent[0]["model"] == "drex-max-v2.5"
    assert answer_mod._ALLOW_MODEL_FALLBACK.get()


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(429, text="slow down"),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"answers": {"support": {"choice": "maybe"}}}),
        httpx.Response(200, json={"answers": {"support": {"choice": "supported"}}}),
        httpx.ConnectError("down"),
    ],
)
def test_the_usual_backup_answers_when_both_fail(
    monkeypatch: pytest.MonkeyPatch, sent: list[Any], bad: httpx.Response | Exception
) -> None:
    def post(*_a: Any, **_k: Any) -> httpx.Response:
        if isinstance(bad, Exception):
            raise bad
        return bad

    monkeypatch.setattr(check_backup.httpx, "post", post)
    flags = _flat(monkeypatch, None, "partly")
    assert answer_mod._support_verdict(SENTENCE, QUOTES, SETTINGS)[0] == "partly"
    assert flags == [False, True]


@pytest.mark.parametrize(("sure", "verdict"), [(0.7, "supported"), (0.69, "partly")])
def test_an_unsure_yes_does_not_let_the_sentence_through(
    monkeypatch: pytest.MonkeyPatch, sent: list[Any], sure: float, verdict: str
) -> None:
    monkeypatch.setattr(check_backup.httpx, "post", lambda *_a, **_k: _reply("supported", sure))
    assert check_backup.ask(SENTENCE, QUOTES, SETTINGS, time_left=9)[0] == verdict


def test_an_evaluation_never_asks_the_backup(
    monkeypatch: pytest.MonkeyPatch, sent: list[Any]
) -> None:
    _flat(monkeypatch, *[None] * answer_mod.SUPPORT_ATTEMPTS)
    token = answer_mod._ALLOW_MODEL_FALLBACK.set(False)
    try:
        assert answer_mod._support_verdict(SENTENCE, QUOTES, SETTINGS) == (None, 0)
    finally:
        answer_mod._ALLOW_MODEL_FALLBACK.reset(token)
    assert sent == []


def test_nothing_changes_without_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    flags = _flat(monkeypatch, None, "supported")
    assert answer_mod._support_verdict(SENTENCE, QUOTES, SETTINGS) == ("supported", 5)
    assert flags == [True, True]


def test_no_call_after_the_answer_time_is_up(sent: list[Any]) -> None:
    assert check_backup.ask(SENTENCE, QUOTES, SETTINGS, time_left=0) == (None, 0)
    assert sent == []
