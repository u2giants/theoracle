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


def test_a_gap_is_said_plainly_and_not_called_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _check(monkeypatch, f"The DATA does not compare the two.\n\n{FACT}")
    assert result["answered"] is True
    assert result["answer_md"] == answer_mod.NOT_FULLY_ANSWERED + FACT
    assert result["supported_share"] == 1.0
    assert result["unknowns"] == ["Not answered: The data does not compare the two."]


def test_a_later_gap_leaves_the_answer_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _check(monkeypatch, f"{FACT}\n\nThe data does not show a date.")
    assert result["answer_md"] == FACT


def test_a_sentence_goes_with_the_one_it_points_at(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = f"{FACT} The robot signs it. [1] That describes a habit. [1]\n\nIt follows delivery. [1]"
    result = _check(monkeypatch, draft)
    assert result["answer_md"] == f"{FACT}\n\nIt follows delivery. [1]"


def test_a_failed_follow_up_is_still_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = f"{FACT}\n\nThe robot signs it. [1] It is a robot. [1]"
    result = _check(monkeypatch, draft)
    assert result["answered"] is False
    assert len(result["unknowns"]) == 2


BILLS = "Coldlion bills customers only after proof of delivery arrives."


@pytest.mark.parametrize(
    ("first", "second", "quote", "dropped"),
    [
        (
            "Coldlion charges clients solely once delivery confirmation is received. [1]",
            "Coldlion invoices clients solely once delivery confirmation is received. [1]",
            BILLS,
            {1},
        ),
        # The same words the other way round are another fact.
        (
            "The buyer pays the factory for each sample. [1]",
            "The factory pays the buyer for each sample. [1]",
            BILLS,
            set(),
        ),
        (
            "The factory is paid by the buyer for each sample. [1]",
            "The factory has paid the buyer for each sample. [1]",
            BILLS,
            set(),
        ),
        # Two facts of one quote, told alike: neither goes.
        (
            "The buyer approves sample photos first. [1]",
            "The licensor approves sample photos first. [1]",
            "The buyer and the licensor approve sample photos first.",
            set(),
        ),
        (
            "Disney allows five days for approval. [1]",
            "Marvel allows five days for approval. [1]",
            "Five days for approval, for any of them.",
            set(),
        ),
        (
            "The factory ships samples to the buyer. [1]",
            "The factory never ships samples to the buyer. [1]",
            BILLS,
            set(),
        ),
        (
            "Approval takes 5 days for the licensor. [1]",
            "Approval takes 7 days for the licensor. [1]",
            BILLS,
            set(),
        ),
        # Two sources saying the same are both shown.
        ("Coldlion bills after delivery. [1]", "Coldlion bills after delivery. [2]", BILLS, set()),
        (
            "1. **Billing.** Coldlion bills after delivery. [1]",
            "2. **Rule.** Coldlion bills after delivery. [1]",
            BILLS,
            set(),
        ),
    ],
)
def test_only_a_true_repeat_is_dropped(
    first: str, second: str, quote: str, dropped: set[int]
) -> None:
    texts = {0: first, 1: second}
    quotes = {0: [quote], 1: [quote]}
    assert answer_mod._repeats(texts, quotes, {1}) == dropped
    assert answer_mod._repeats(texts, quotes, set()) == set()


def test_a_rewrite_about_its_evidence_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        answer_mod,
        "_support_verdict",
        lambda sentence, *_: ("not" if "robot" in sentence else "supported", 1),
    )
    for rewrite, used in (
        ("The cited question seeks confirmation of the terms. [1]", False),
        ("The terms need confirmation. [1]", True),
    ):
        monkeypatch.setattr(answer_mod, "_rewrite_sentence", lambda *_, r=rewrite: (r, 1))
        _verdicts, adopted, *_rest = answer_mod._check_and_rewrite(
            [(0, "The robot sets the terms. [1]", [QUOTE])], set(), set(), (), (),
            SimpleNamespace(),  # type: ignore[arg-type]
        )
        assert bool(adopted) is used


def test_a_finding_copied_without_its_tail_still_counts() -> None:
    whole = "2. Design and artwork is done by QC staff and the buyer. PLM records cover it: source x"
    head = whole.split(" PLM")[0]
    assert answer_mod._shown_finding(head, [whole, "other"]) == whole
    assert answer_mod._shown_finding(whole, [whole]) == whole
    assert answer_mod._shown_finding("QC staff", [whole]) == ""
    assert answer_mod._shown_finding("2. Design and artwork is done by the factory alone", [whole]) == ""
    assert answer_mod._shown_finding(head, [whole, whole + " y"]) == ""
    assert answer_mod._shown_finding("  ", ["  "]) == ""


@pytest.mark.parametrize("head", ["- **1. Idea → Design:**", "**Step 1. Idea:**", "* **2) Idea:**"])
def test_a_numbered_heading_in_a_bullet_stays_whole(
    monkeypatch: pytest.MonkeyPatch, head: str
) -> None:
    draft = f"{head} {FACT}\n{head} The invoice follows the delivery. [1]"
    result = _check(monkeypatch, draft)
    assert result["answer_md"] == draft
    assert result["unknowns"] == []


def test_a_stray_stop_takes_no_sentence_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _check(monkeypatch, f"{FACT}. It sends invoices. [1]")
    assert result["answer_md"] == f"{FACT} It sends invoices. [1]"
    # After a sentence that was left out, the one pointing at it still goes.
    result = _check(monkeypatch, f"{FACT}\n\nThe robot signs it. [1]. It sends invoices. [1]")
    assert result["answer_md"] == FACT


@pytest.mark.parametrize("draft", [f"{FACT}.", f"{FACT}.\n\nThe robot signs it. [1]"])
def test_no_stop_is_left_alone(monkeypatch: pytest.MonkeyPatch, draft: str) -> None:
    assert _check(monkeypatch, draft)["answer_md"] == FACT


@pytest.mark.parametrize(
    ("original", "rewritten", "fitted"),
    [
        ("- Billing is per line. [1]", "Lines are billed apart. [1]", "- Lines are billed apart. [1]"),
        ("3. Billing. [1]", "3. Lines are billed. [1]", "3. Lines are billed. [1]"),
        ("3. Billing. [1]", "1. Lines are billed. [1]", "3. Lines are billed. [1]"),
        ("Billing. [1]", "Lines are billed. [1]", "Lines are billed. [1]"),
        ("Orders ship; [1]", "It bills when an order ships; [1].", "It bills when an order ships. [1]"),
        ("**Rule:** Billing. [1]", "Rule:** Lines are billed. [1]", "Rule: Lines are billed. [1]"),
    ],
)
def test_a_rewrite_keeps_its_place(original: str, rewritten: str, fitted: str) -> None:
    assert answer_mod._fit_rewrite(original, rewritten) == fitted


def test_the_two_fixed_lines_stand_and_claim_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = f"{FACT} Root cause: not found in the records.\n\n- {FACT} **Ross**: not found in the records."
    result = _check(monkeypatch, draft)
    assert result["answer_md"] == draft
    assert result["supported_share"] == 1.0
    assert result["unknowns"] == []


def test_a_fixed_line_goes_with_its_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _check(
        monkeypatch, f"{FACT}\n\nThe robot jams. [1] Root cause: not found in the records."
    )
    assert result["answer_md"] == FACT


@pytest.mark.parametrize(
    "line",
    [
        "Ross fined us $500: not found in the records, but true.",
        "The robot jams. Root cause: not found in the records",
        "2026: not found in the records.",
    ],
)
def test_no_claim_passes_as_a_fixed_line(line: str) -> None:
    assert not answer_mod._NOT_FOUND.fullmatch(line)


def test_a_rewrite_sees_the_question_and_the_text_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def ask(prompt: str, _settings: Any, field: str) -> tuple[str, int]:
        if field == "sentence":
            seen.append(prompt)
        return ("not" if field == "support" and "robot" in prompt.split("EVIDENCE")[0] else "supported"), 1

    monkeypatch.setattr(answer_mod, "_flat_ask", ask)
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    token = answer_mod._QUESTION.set("When do we invoice?")
    try:
        answer_mod._verify_support(
            {"answer_md": f"{FACT} The robot signs it. [1]", "citations": [{"quote": QUOTE}]},
            SimpleNamespace(),  # type: ignore[arg-type]
            {},
        )
    finally:
        answer_mod._QUESTION.reset(token)
    assert len(seen) == 1
    assert f"QUESTION:\nWhen do we invoice?\n\nTEXT BEFORE:\n{FACT}\n\nSENTENCE:\nThe robot" in seen[0]
