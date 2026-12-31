"""#520: a rewrite that leaves out a condition, name, date or speaker is not accepted."""

from types import SimpleNamespace
from typing import Any

import pytest

from brain.answer import answer as answer_mod

LABEL = "[Source: RE: Ross and Burlington pricing] [POP RULE — SETTLED — Albert Hazan, 2026-12-17]\n"


@pytest.mark.parametrize(
    ("original", "lost", "kept"),
    [
        ("**Only sourcing** sees the price.", "Sourcing sees the price.",
         "Only sourcing can see the price."),
        ("Except for one customer: ship all samples.", "Ship all samples.",
         "Ship all samples, except for one customer."),
        ("Until approval: hold the samples.", "Hold the samples.",
         "Hold the samples until approval."),
        ("Ship samples, not those on hold.", "Ship samples.",
         "Ship samples, except those on hold."),
        ("**Only for Ross:** ship all samples.", "Ship all samples.",
         "Ship all samples for Ross only."),
        ("- **Before approval:** ship all samples.", "- Ship all samples.",
         "- Ship all samples ahead of approval."),
        ("Ship all samples, not those on hold.", "Ship all samples.",
         "Ship all samples except those on hold."),
        ("Ship every sample, rather than those on hold.", "Ship the samples.",
         "Ship the samples, excluding those on hold."),
        ("If goods go to the warehouse, add 7 days after arrival.", "Add 7 days after arrival.",
         "Add 7 days after arrival when goods go to the warehouse."),
        ("The form is required by Ross.", "The form is required across stores.",
         "The form is required across Ross stores."),
        ("If goods go to the warehouse, add 7 days.", "Add 7 days.",
         "Add 7 days when goods go to the warehouse."),
        ("Once the sheet is final, sales enters it.", "Sales enters it.",
         "Sales enters it after the sheet is final."),
        ("Samples ship unless they are on hold.", "Samples ship.",
         "Samples ship, except those on hold."),
        ("Everyone except designers sees the price.", "Everyone sees the price.",
         "Everyone other than designers sees the price."),
        ("Only sourcing sees the price.", "Sourcing sees the price.",
         "Nobody outside sourcing sees the price."),
        ("Sales may not change the date.", "Sales may change the date.",
         "Sales is barred from changing the date."),
        ("Work waits until the sample passes.", "Work waits.",
         "Work cannot begin before the sample passes."),
        ("Hold the samples until the buyer confirms.", "Hold the samples.",
         "The samples wait on the buyer."),
        ("Licensing reports it before work starts.", "Licensing reports it.",
         "Licensing reports it prior to the start of work."),
        ("We bill after the goods arrive.", "We bill the goods.",
         "We bill once the goods arrive."),
        ("The sample takes 5 to 7 days.", "The sample takes 5 days.",
         "Allow 5 to 7 days for the sample."),
        ("The rate changed on June 15, 2026.", "The rate changed.",
         "Since June 15, 2026 the rate is another."),
        ("The form is required by Target Stores.", "The form is required.",
         "Target requires the form."),
        ("Ross requires the form.", "Vendors need the form.", "The form is needed for Ross."),
        ("In a message, he wrote that the price is closed.", "The price is closed.",
         "His message calls the price closed."),
        ("Adam replied that buyers differ.", "Buyers differ.", "Buyers differ, Adam said."),
        ("The proposed rule lets sales decide.", "Sales decides.",
         "Under the rule, not yet approved, sales decides."),
    ],
)
def test_what_narrows_a_sentence_must_stay(original: str, lost: str, kept: str) -> None:
    quotes = [LABEL + "Add some days."]
    assert answer_mod._loses_a_limit(original + " [1]", lost + " [1]", quotes)
    assert not answer_mod._loses_a_limit(original + " [1]", kept + " [1]", quotes)


def test_unrelated_words_in_the_quote_do_not_supply_a_condition_or_name() -> None:
    quotes = [LABEL + "Add 7 days after arrival across stores."]
    assert answer_mod._loses_a_limit("If goods go to the warehouse, add 7 days.", "Add 7 days.", quotes)
    assert answer_mod._loses_a_limit("Ross requires the form.", "The form is required.", quotes)


@pytest.mark.parametrize(
    ("original", "rewritten", "quote"),
    [
        # The quote has it, so the check has judged the rewrite with it in view.
        ("If it is Disney, we give 5 days.", "For Disney, 5 days are given.",
         "If its Disney we give them 5 days."),
        # A closing contrast without "all" only stresses what was said.
        ("Billing is per line, not the whole order at once.", "Each line is billed.", "per line"),
        ("The table is a reference, not a measurement.", "The table is for reference.", "reference"),
        # A label before a colon is no part of the claim.
        ("- **Standard windows (Licensing coordinator):** Allow 5 days. [1]", "- Allow 5 days. [1]",
         "5 days"),
        ("Ship all samples, not those on hold.", "Ship samples, not those on hold.", "ship"),
        ("Ship all samples, not those on hold.", "Ship samples.", "not those on hold"),
        # Shorter names, a sentence's first word and short codes are no loss.
        ("The rule was set by Albert Hazan.", "Albert set the rule.", "set"),
        ("- Vendors enter the data on the PO.", "- The vendor enters the data.", "enter the data"),
        ("**Quoting:** Adam quotes it.", "**Quoting:** Adam gives the quote.", "Adam quotes"),
    ],
)
def test_harmless_changes_pass(original: str, rewritten: str, quote: str) -> None:
    assert not answer_mod._loses_a_limit(original, rewritten, [quote])


@pytest.mark.parametrize(
    ("rewritten", "answer"),
    [
        ("Add 7 days beyond the port. [1]", None),
        ("When goods go to the warehouse, 7 days are added. [1]",
         "When goods go to the warehouse, 7 days are added. [1]"),
    ],
)
def test_a_wider_rewrite_goes_without_a_second_check(
    monkeypatch: pytest.MonkeyPatch, rewritten: str, answer: str | None
) -> None:
    asked: list[str] = []

    def check(sentence: str, *_: Any) -> tuple[str, int]:
        asked.append(sentence)
        return ("supported" if sentence == rewritten else "partly"), 1

    monkeypatch.setattr(answer_mod, "_support_verdict", check)
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", lambda *_: (rewritten, 1))
    monkeypatch.setattr(answer_mod, "_read_texts", lambda *_: ((), ()))
    monkeypatch.setattr(answer_mod, "_check_calculations", lambda *_: (set(), set()))
    monkeypatch.setattr(answer_mod, "_copied", lambda *_: False)
    result: dict[str, Any] = {
        "answer_md": "If the goods go to the warehouse, add 7 days. [1]",
        "citations": [{"source_id": "s", "title": "T", "quote": "+7 days on top of the port"}],
        "unknowns": [],
    }
    out = answer_mod._verify_support(result, SimpleNamespace(), {})  # type: ignore[arg-type]
    assert (rewritten in asked) == (answer is not None)
    if answer:
        assert out["answer_md"] == answer
    else:
        assert "7 days beyond" not in out["answer_md"]
        assert any("If the goods go" in topic for topic in out["unknowns"])


def test_a_supported_sentence_put_in_other_words_is_left_to_the_check() -> None:
    quotes = [LABEL + "Add some days."]
    sentence = "Hold the samples until the buyer confirms. [1]"
    assert answer_mod._loses_a_limit(sentence, "Keep the samples. [1]", quotes)
    assert not answer_mod._loses_a_limit(sentence, "Keep the samples. [1]", quotes, True)
    # A proposal never turns into a rule.
    proposal = "The proposed rule lets sales decide. [1]"
    assert answer_mod._loses_a_limit(proposal, "Sales decides. [1]", quotes, True)
