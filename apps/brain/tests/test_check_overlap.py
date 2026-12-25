"""#1920: each sentence goes check, rewrite, re-check on its own, with the same outcomes."""

from __future__ import annotations

import itertools
import threading
import time

import pytest

from brain.answer import answer as answer_mod
from brain.config import get_settings

FIRSTS = ("supported", "partly", "not", None)
REWRITES = ("reworded", "drops marker", "drops code", None)
AGAIN = ("supported", "partly", "not", None)


def _cases() -> list[tuple[str, str | None, str | None, str | None, bool]]:
    letters = itertools.product("abcdefgh", repeat=3)
    return [
        ("q" + "".join(next(letters)), first, rewrite, again, copied)
        for first, rewrite, again, copied in itertools.product(
            FIRSTS, REWRITES, AGAIN, (False, True)
        )
    ]


def _fakes(monkeypatch: pytest.MonkeyPatch, cases: list) -> None:
    checks: dict[str, str | None] = {}
    rewrites: dict[str, str | None] = {}
    for number, (name, first, rewrite, again, copied) in enumerate(cases):
        code = f"code {100 + number}"
        original = f"Desk {name} logs {'secret ' if copied else ''}{code} [1]."
        text = {
            "reworded": f"Desk {name} notes {code} [1].",
            "drops marker": f"Desk {name} notes {code}.",
            "drops code": f"Desk {name} notes it [1].",
            None: None,
        }[rewrite]
        checks[original] = first
        rewrites[original] = text
        if text is not None:
            checks[text] = again
    monkeypatch.setattr(answer_mod, "_support_verdict", lambda s, *_: (checks[s], 3))
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", lambda s, *_: (rewrites[s], 5))
    monkeypatch.setattr(answer_mod, "_copied", lambda s, *_: "secret" in s)


def _verify(sentences: list[str]) -> tuple[dict, dict[str, int]]:
    usage: dict[str, int] = {}
    result = answer_mod._verify_support(
        {
            "answer_md": "\n\n".join(sentences),
            "citations": [{"quote": "the desk logs codes"}],
            "unknowns": [],
        },
        get_settings(),
        usage,
    )
    return result, usage


def test_every_reply_combination_ends_as_it_did_in_waves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases = _cases()
    _fakes(monkeypatch, cases)
    originals = [
        f"Desk {name} logs {'secret ' if copied else ''}code {100 + number} [1]."
        for number, (name, _first, _rewrite, _again, copied) in enumerate(cases)
    ]
    for start in range(0, len(originals), 12):
        draft = originals[start : start + 12]
        by_sentence = _verify(draft)
        with monkeypatch.context() as waves:
            waves.setattr(answer_mod, "SUPPORT_PARALLEL_MAX", 0)
            assert _verify(draft) == by_sentence, draft


def test_a_rewrite_does_not_wait_for_the_other_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rewriting = threading.Event()
    waited: list[bool] = []

    def check(sentence: str, *_: object) -> tuple[str, int]:
        if "slow" in sentence:
            waited.append(rewriting.wait(timeout=5))
        return ("supported" if "slow" in sentence or "notes" in sentence else "not"), 0

    def rewrite(sentence: str, *_: object) -> tuple[str, int]:
        rewriting.set()
        return sentence.replace("logs", "notes"), 0

    monkeypatch.setattr(answer_mod, "_support_verdict", check)
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", rewrite)
    result, _usage = _verify(["The slow desk logs codes [1].", "The desk logs codes [1]."])
    assert waited == [True]
    assert result["answer_md"] == (
        "The slow desk logs codes [1].\n\nThe desk notes codes [1]."
    )


def test_deadline_during_a_rewrite_keeps_finished_checks_and_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def rewrite(*_: object) -> tuple[None, int]:
        time.sleep(0.6)
        return None, 0

    monkeypatch.setattr(
        answer_mod,
        "_support_verdict",
        lambda s, *_: ("not" if "robots" in s else "supported", 0),
    )
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", rewrite)
    stops: list[str] = []
    stop_token = answer_mod._BUDGET_STOPS.set(stops)
    deadline_token = answer_mod._DEADLINE.set(time.monotonic() + 0.3)
    try:
        result, _usage = _verify(["The desk logs codes [1].", "The robots log codes [1]."])
    finally:
        answer_mod._DEADLINE.reset(deadline_token)
        answer_mod._BUDGET_STOPS.reset(stop_token)
    assert result["answer_md"] == "The desk logs codes [1]."
    assert "answer_budget_verify" in stops
