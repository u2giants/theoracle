"""#520: a sentence that goes on after its source is checked whole, with all its sources."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from brain.answer import answer as answer_mod

NUMBERS = {1: 1, 2: 2, 3: 3}


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        ('A paper says "bill on shipping;" [1], which differs from ours. [2]',
         ['A paper says "bill on shipping", which differs from ours. [1] [2]']),
        ('A paper says "bill on shipping." [1] and the buyer agrees. [2]',
         ['A paper says "bill on shipping" and the buyer agrees. [1] [2]']),
        ('A paper says "bill on shipping." [1] which differs from ours. [2]',
         ['A paper says "bill on shipping" which differs from ours. [1] [2]']),
        ("The paper bills on shipping. [1] (as of June) and ours does not. [2]",
         ["The paper bills on shipping (as of June) and ours does not. [1] [2]"]),
        ("Goods ship.[1]and payment follows. [2]", ["Goods ship and payment follows. [1] [2]"]),
        # An ordinary line break inside a paragraph ends no sentence.
        ("Goods ship. [1]\nwhich starts the payment. [2]",
         ["Goods ship\nwhich starts the payment. [1] [2]"]),
        # A semicolon ends a statement, as everywhere else in an answer.
        ('A paper says "bill on shipping." [1]; ours differs. [2]',
         ['A paper says "bill on shipping"; [1]', "ours differs. [2]"]),
    ],
)
def test_a_sentence_goes_on_after_its_source(draft: str, expected: list[str]) -> None:
    answer = answer_mod._renumber(draft, NUMBERS)
    assert [text for text, _ in answer_mod._support_slices(answer)] == expected


@pytest.mark.parametrize(
    "draft",
    [
        "Goods ship first. [1] The invoice follows. [2]",
        "Goods ship first. [1] eBay is billed later. [2]",
        "Goods ship first. [1] (The invoice follows.) [2]",
        "- Goods ship first. [1]\n- and the invoice follows. [2]",
        "Goods ship first. [1]\n\nand the invoice follows. [2]",
    ],
)
def test_two_sentences_stay_two(draft: str) -> None:
    answer = answer_mod._renumber(draft, NUMBERS)
    assert answer == draft
    assert len(answer_mod._support_slices(answer)) == 2


def _verify(monkeypatch: pytest.MonkeyPatch, answer_md: str) -> tuple[str, list[str]]:
    prompts: list[str] = []

    def reply(messages: list[dict[str, str]], _settings: Any) -> dict[str, Any]:
        prompts.append(messages[0]["content"])
        return {
            "choices": [{"message": {"content": json.dumps({"support": "supported"})}}],
            "usage": {"total_tokens": 1},
        }

    monkeypatch.setattr(answer_mod, "_post_flat", reply)
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    result: dict[str, Any] = {
        "answer_md": answer_md,
        "citations": [{"quote": "Vendor bills on shipping."}, {"quote": "We bill after delivery."}],
        "unknowns": [],
    }
    out = answer_mod._verify_support(result, SimpleNamespace(), {})  # type: ignore[arg-type]
    return out["answer_md"], prompts


def test_both_halves_are_checked_together(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = 'A vendor bills "on shipping;" [1], which differs from our rule. [2]'
    _answer, prompts = _verify(monkeypatch, answer_mod._renumber(draft, NUMBERS))
    assert len(prompts) == 1
    assert "Vendor bills on shipping." in prompts[0]
    assert "We bill after delivery." in prompts[0]


def test_joined_sentences_are_parted_by_a_space(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        answer_mod,
        "_support_slices",
        lambda _text: [("Vendors bill on shipping [1]", ""), ("We bill after delivery. [2]", "")],
    )
    answer, _prompts = _verify(monkeypatch, "Vendors bill on shipping [1]We bill after delivery. [2]")
    assert answer == "Vendors bill on shipping [1] We bill after delivery. [2]"
