"""#520: when a rewrite loses a limit, a passage retry still needs support from the quote."""

from types import SimpleNamespace
from typing import Any

import pytest

from brain.answer import answer as answer_mod

CHUNK = "33333333-3333-4333-8333-333333333333"
QUOTE = "about 35 days"
PASSAGE = "Port to port. China to NJ: about 35 days. To the warehouse: 7 days more."
ROUTE = "Chinese ports to NJ: about 35 days"
ROUTE_PASSAGE = PASSAGE.replace("China to NJ", "Chinese ports to NJ")
DRAFT = "The trip from China to NJ takes about 35 days. [1]"
SHORT = "The trip takes about 35 days. [1]"


def _run(
    monkeypatch: pytest.MonkeyPatch,
    draft: str,
    *,
    first: str,
    second: str = "",
    right: tuple[str, ...] = (),
    quote: str = QUOTE,
    copied: bool = False,
    passage: str = PASSAGE,
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    """The checked answer and every call made: its kind, sentence and evidence."""
    calls: list[tuple[str, str, str]] = []
    if quote == ROUTE:
        passage = ROUTE_PASSAGE

    def check(sentence: str, quotes: list[str], _settings: Any) -> tuple[str, int]:
        calls.append(("check", sentence, quotes[0]))
        # Simulate a missed first check, then require the route in the evidence.
        evidence = passage in quotes[0] or ROUTE in quotes[0]
        supported = len(calls) > 1 and sentence in right and evidence
        return ("supported" if supported else "not"), 1

    def rewrite(sentence: str, quotes: list[str], _settings: Any) -> tuple[str, int]:
        calls.append(("rewrite", sentence, quotes[0]))
        return (second if passage in quotes[0] else first), 1

    monkeypatch.setattr(answer_mod, "_support_verdict", check)
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", rewrite)
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_copied", lambda text, *_: copied and text == draft)
    monkeypatch.setattr(answer_mod, "_passage_texts", lambda _cites: {CHUNK: passage})
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    cite = {"source_id": CHUNK, "chunk_id": CHUNK, "title": "", "quote": quote, "locator": None}
    result: dict[str, Any] = {"answer_md": draft, "citations": [cite], "unknowns": []}
    settings: Any = SimpleNamespace()
    return answer_mod._verify_support(result, settings, {}), calls


@pytest.mark.parametrize("retry", [DRAFT, "From China to NJ, count on about 35 days. [1]"])
def test_passage_alone_cannot_restore_a_claim(monkeypatch: pytest.MonkeyPatch, retry: str) -> None:
    out, calls = _run(monkeypatch, DRAFT, first=SHORT, second=retry, right=(retry,))
    assert ("check", retry, PASSAGE) in calls
    assert calls[-1] == ("check", retry, QUOTE)
    assert out["answer_md"] == answer_mod.NOT_VERIFIED
    assert not out["citations"]


def test_a_right_sentence_under_a_short_quote_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    out, calls = _run(monkeypatch, DRAFT, first=SHORT, right=(DRAFT,), quote=ROUTE)
    assert out["answer_md"] == DRAFT
    assert out["answered"]
    assert calls[-2:] == [("check", DRAFT, ROUTE_PASSAGE), ("check", DRAFT, ROUTE)]
    assert [kind for kind, *_ in calls] == ["check", "rewrite", "check", "check"]


def test_else_it_is_reworded_from_the_passage(monkeypatch: pytest.MonkeyPatch) -> None:
    again = "From China to NJ, count on about 35 days. [1]"
    out, _calls = _run(monkeypatch, DRAFT, first=SHORT, second=again, right=(again,), quote=ROUTE)
    assert out["answer_md"] == again


@pytest.mark.parametrize("second", ["Add 7 days. [1]", "Add 7 days if goods go to the warehouse. [1]"])
def test_a_condition_is_never_dropped(monkeypatch: pytest.MonkeyPatch, second: str) -> None:
    """The second rewrite loses its condition too, or the passage does not hold it."""
    draft = "If goods go to the warehouse, add 7 days. [1]"
    passage = "Transit is about 35 days, and 7 days more."
    out, _calls = _run(
        monkeypatch, draft, first="Add 7 days. [1]", second=second, right=("Add 7 days. [1]",),
        passage=passage,
    )
    assert out["answer_md"] == answer_mod.NOT_VERIFIED


def test_a_copied_sentence_is_only_reworded(monkeypatch: pytest.MonkeyPatch) -> None:
    again = "From China to NJ, count on about 35 days. [1]"
    out, calls = _run(
        monkeypatch, DRAFT, first=SHORT, second=again, right=(DRAFT, again), quote=ROUTE, copied=True
    )
    assert out["answer_md"] == again
    assert not any(kind == "check" and text == DRAFT for kind, text, _ in calls[1:])


def test_no_second_look_without_a_lost_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _out, calls = _run(monkeypatch, DRAFT, first="China to NJ is about 35 days. [1]")
    assert all(PASSAGE not in shown for _kind, _sentence, shown in calls)


@pytest.mark.parametrize(("first", "kept"), [("partly", False), ("not", False), ("supported", True)])
def test_a_sentence_beside_its_source_gets_the_look_too(
    monkeypatch: pytest.MonkeyPatch, first: str, kept: bool
) -> None:
    """The writer forgot its number, and the quote holds only part of it."""
    beside = "The trip from China to NJ takes about 35 days port to port. [1]"
    draft = beside.replace("[1]", "(uncited)") + " The figure is about 35 days. [1]"

    def check(sentence: str, quotes: list[str], _settings: Any) -> tuple[str, int]:
        if sentence != beside or PASSAGE in quotes[0]:
            return "supported", 1
        return first, 1

    monkeypatch.setattr(answer_mod, "_support_verdict", check)
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_passage_texts", lambda _cites: {CHUNK: PASSAGE})
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    cite = {"source_id": CHUNK, "chunk_id": CHUNK, "title": "", "quote": QUOTE, "locator": None}
    result: dict[str, Any] = {"answer_md": draft, "citations": [cite], "unknowns": []}
    settings: Any = SimpleNamespace()
    out = answer_mod._verify_support(result, settings, {})
    assert (beside in out["answer_md"]) is kept
