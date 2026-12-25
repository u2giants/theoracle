"""#520: what counts as lost when a draft's sentences are checked, and what is logged."""

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from brain.answer import answer as answer_mod

QUOTE = "Finance bills the customer after the proof of delivery arrives."


def _check(
    monkeypatch: pytest.MonkeyPatch, draft: str, *, abstained: bool = False
) -> dict[str, Any]:
    """Check a draft; a sentence with "robot" is never supported."""

    def reply(messages: list[dict[str, str]], _settings: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        sentence = prompt.split("SENTENCE:\n")[1].split("\n\nEVIDENCE")[0]
        if "Return JSON only:\n{\"sentence\"" in prompt:
            content = json.dumps({"sentence": sentence})
        else:
            content = json.dumps({"support": "not" if "robot" in sentence else "supported"})
        return {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 1}}

    monkeypatch.setattr(answer_mod, "_post_flat", reply)
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    result: dict[str, Any] = {
        "answer_md": answer_mod._renumber(draft, {1: 1}),
        "citations": [{"quote": QUOTE}],
        "unknowns": [],
        "_abstained": abstained,
    }
    return answer_mod._verify_support(result, SimpleNamespace(), {})  # type: ignore[arg-type]


FACT = "Finance bills after delivery. [1]"


def test_headings_are_never_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = f"**Intended rule**\n\n**1.\n\n## Practice\n\nWhat the sources state:\n\n{FACT}"
    result = _check(monkeypatch, draft)
    assert result["answered"] is True
    assert result["answer_md"] == FACT
    assert result["unknowns"] == []


@pytest.mark.parametrize(
    "claim",
    ["**Invoices go out on Monday**", "**Invoices go out on Monday.**", "**Total: $300**", "**Payment is due**"],
)
def test_unsupported_bold_claim_is_listed(monkeypatch: pytest.MonkeyPatch, claim: str) -> None:
    result = _check(monkeypatch, f"**Intended rule**\n\n{claim}\n\n{FACT}")
    assert result["answer_md"] == FACT
    assert result["unknowns"] == [f"Could not verify: {claim}"]


def test_a_few_remarks_and_one_real_no_leave_the_answer_standing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before, one no and two remarks outnumbered the two checked sentences."""
    draft = (
        f"{FACT}\n\nThe invoice follows the delivery. [1]\n\nThe robot signs it. [1]\n\n"
        "The data does not show a date. The data does not name an owner."
    )
    result = _check(monkeypatch, draft)
    assert result["answered"] is True
    assert result["answer_md"] == f"{FACT}\n\nThe invoice follows the delivery. [1]"
    assert len(result["unknowns"]) == 3


@pytest.mark.parametrize(
    "rest",
    [
        "Orders ship on Monday. Samples ship on Tuesday.",  # claims without a source
        "The robot signs it. [1] The robot stamps it. [1]",  # real noes
    ],
)
def test_more_missing_than_kept_is_not_a_complete_answer(
    monkeypatch: pytest.MonkeyPatch, rest: str
) -> None:
    result = _check(monkeypatch, f"{FACT} {rest}")
    assert result["answered"] is False
    assert result["answer_md"] == answer_mod.PARTLY_VERIFIED + FACT
    assert len(result["unknowns"]) == 2


def test_the_writers_own_abstention_still_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _check(monkeypatch, FACT, abstained=True)["answered"] is False


def test_a_bold_claim_is_not_a_heading() -> None:
    tag = " " + answer_mod.UNCITED_TAG
    assert not answer_mod._is_heading("**Invoices go out on Monday.**" + tag)
    assert not answer_mod._is_heading("300" + tag)
    assert not answer_mod._is_heading("- Invoices go out on Monday" + tag)
    assert answer_mod._is_heading("- **Burlington**" + tag)
    assert answer_mod._is_heading("**Observed practice:**" + tag)


def test_numbered_headings_stay_whole_and_every_sentence_is_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A citation against the stop joined the sentences, and only the last was checked."""
    draft = (
        "**1. Sample timing and open decisions**\nFinance bills after delivery.[1]\n"
        "The robot signs it.[1]\nThe invoice follows.[1]\n"
        "**2. Incomplete inputs**\nThe proof arrives first.[1]\n\n"
        "## 3. Late papers\nThe proof can be late.[1]"
    )
    result = _check(monkeypatch, draft)
    assert result["answer_md"] == (
        "**1. Sample timing and open decisions**\nFinance bills after delivery. [1]\n"
        "The invoice follows. [1]\n"
        "**2. Incomplete inputs**\nThe proof arrives first. [1]\n\n"
        "## 3. Late papers\nThe proof can be late. [1]"
    )
    assert result["unknowns"] == ["Could not verify: The robot signs it."]
    assert result["supported_share"] == 1.0
    assert answer_mod._is_heading("**1. Incomplete inputs** " + answer_mod.UNCITED_TAG)


def test_the_log_calls_a_removed_calculation_left_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=answer_mod.logger.name)
    answer_mod._log_checks([(0, "x [calc:1a2b3c4d] [1]", [QUOTE])], {0: "not"}, set(), {}, {})
    assert caplog.records[-1].getMessage().endswith("outcome=left_out")


def test_the_log_holds_outcomes_and_no_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=answer_mod.logger.name)
    asked = answer_mod._flat_json_field
    first = iter([None])
    monkeypatch.setattr(
        answer_mod, "_flat_json_field", lambda *args: next(first, asked(*args))
    )
    _check(monkeypatch, FACT)
    _check(monkeypatch, "The robot signs it. [1]")
    lines = [r.getMessage() for r in caplog.records if "sentence check" in r.getMessage()]
    size = len(QUOTE)
    assert lines == [
        f"sentence check: verdict=supported private_wording=False quote_chars={size} "
        "rechecked=False empty_replies=1 outcome=kept",
        "sentence checks: kept=1 lost=0 uncited=0 calculations_failed=0 writer_abstained=False",
        f"sentence check: verdict=not private_wording=False quote_chars={size} "
        "rechecked=True empty_replies=0 outcome=left_out",
        "sentence checks: kept=0 lost=1 uncited=0 calculations_failed=0 writer_abstained=False",
    ]
