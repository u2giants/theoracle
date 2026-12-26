"""#520: a sentence without a source number is checked against the cited one beside it."""

from types import SimpleNamespace
from typing import Any

import pytest

from brain.answer import answer as answer_mod

WHO = "Only the owner may start early."
DUTY = "Licensing reports each case."


def _answer(
    monkeypatch: pytest.MonkeyPatch,
    draft: str,
    supported: set[tuple[str, str]],
    *,
    copied: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """The checked answer and the checked sentences; ``supported`` holds (sentence start, quote)."""
    asked: list[str] = []

    def check(sentence: str, quotes: list[str], _settings: Any) -> tuple[str, int]:
        asked.append(sentence)
        good = any(sentence.startswith(s) and q in "".join(quotes) for s, q in supported)
        return ("supported" if good else "partly"), 1

    cites = [{"source_id": f"s{n}", "title": f"T{n}", "quote": f"quote {n}"} for n in (1, 2, 3)]
    cites.append({"source_id": "s4", "title": "T4", "quote": ""})
    monkeypatch.setattr(answer_mod, "_support_verdict", check)
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", lambda *_: (None, 0))
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    monkeypatch.setattr(
        answer_mod, "_copied", lambda text, *_: bool(copied) and text.startswith(copied)
    )
    result: dict[str, Any] = {"answer_md": draft, "citations": cites, "unknowns": []}
    out = answer_mod._verify_support(result, SimpleNamespace(), {})  # type: ignore[arg-type]
    return out, asked


def test_the_following_source_keeps_it_word_for_word(monkeypatch: pytest.MonkeyPatch) -> None:
    out, _ = _answer(
        monkeypatch,
        f"{WHO} (uncited) {DUTY} [2] [3]",
        {(WHO, "quote 2"), (DUTY, "quote 2")},
    )
    assert out["answer_md"] == f"{WHO} [1] [2] {DUTY} [1] [2]"
    assert [c["quote"] for c in out["citations"]] == ["quote 2", "quote 3"]
    assert out["answered"] and out["unknowns"] == []


def test_the_following_source_comes_before_the_one_ahead(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = f"{DUTY} [1] {WHO} (uncited) It is rare. [2]"
    both = {(DUTY, "quote 1"), ("It is rare.", "quote 2"), (WHO, "quote 1"), (WHO, "quote 2")}
    out, _ = _answer(monkeypatch, draft, both)
    assert f"{WHO} [2]" in out["answer_md"]
    out, _ = _answer(monkeypatch, draft, both - {(WHO, "quote 2")})
    assert f"{WHO} [1]" in out["answer_md"]


def test_one_the_source_does_not_support_goes_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    out, asked = _answer(monkeypatch, f"{WHO} (uncited) {DUTY} [1]", {(DUTY, "quote 1")})
    assert out["answer_md"] == f"{DUTY} [1]"
    assert out["unknowns"] == [f"Could not verify: {WHO}"]
    assert asked.count(f"{WHO} [1]") == 1  # checked once, never reworded


@pytest.mark.parametrize(
    "draft",
    [
        f"{WHO} (uncited)\n\n{DUTY} [1]",
        f"- {WHO} (uncited)\n- {DUTY} [1]",
        f"The data does not name the owner. (uncited) {DUTY} [1]",
        f"No approved rule in the DATA answers this. (uncited) {DUTY} [1]",
        f"{WHO} (uncited) It is so. (uncited) It is rare.",
    ],
)
def test_nothing_else_is_checked(monkeypatch: pytest.MonkeyPatch, draft: str) -> None:
    _out, asked = _answer(monkeypatch, draft, {(DUTY, "quote 1")})
    assert set(asked) <= {f"{DUTY} [1]", f"- {DUTY} [1]"}


def test_private_wording_is_not_let_in(monkeypatch: pytest.MonkeyPatch) -> None:
    out, asked = _answer(
        monkeypatch,
        f"{WHO} (uncited) {DUTY} [1]",
        {(WHO, "quote 1"), (DUTY, "quote 1")},
        copied=WHO,
    )
    assert WHO not in out["answer_md"]
    assert f"{WHO} [1]" not in asked


def test_one_that_points_at_a_removed_sentence_goes_too(monkeypatch: pytest.MonkeyPatch) -> None:
    out, _ = _answer(
        monkeypatch,
        f"The plan is late. [1] This is a proposal. (uncited) {DUTY} [2]",
        {("This is a proposal.", "quote 2"), (DUTY, "quote 2")},
    )
    assert out["answer_md"] == f"{DUTY} [1]"


def test_only_numbers_with_a_quote_are_taken_over(monkeypatch: pytest.MonkeyPatch) -> None:
    good = {(WHO, "quote 2"), (DUTY, "quote 2")}
    out, asked = _answer(monkeypatch, f"{WHO} (uncited) {DUTY} [0] [2] [4] [9]", good)
    assert f"{WHO} [2]" in asked
    assert out["answer_md"].startswith(f"{WHO} [1] {DUTY}")
    _out, asked = _answer(monkeypatch, f"{WHO} (uncited) {DUTY} [0] [4] [9]", good)
    assert asked == []


def test_the_number_of_extra_checks_is_fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    pairs = [f"Step {'x' * n} is late. (uncited) Part {'y' * n} waits. [1]" for n in range(1, 11)]
    _out, asked = _answer(monkeypatch, "\n\n".join(pairs), set())
    assert sum(text.startswith("Step") for text in asked) == answer_mod.SUPPORT_BESIDE_MAX
    _out, asked = _answer(
        monkeypatch, "\n\n".join(pairs + [f"Fact {'z' * n}. [1]" for n in range(1, 13)]), set()
    )
    assert sum(text.startswith("Step") for text in asked) == 2  # 22 of 24 places were taken
