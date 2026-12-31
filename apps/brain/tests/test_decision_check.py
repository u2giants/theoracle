"""The free check on a decision's decider and subject (#768). Synthetic text only."""

from __future__ import annotations

import pytest

from brain.extract import decision_check as check
from brain.extract import decisions as dec

NOTICE = (
    "Pat Sender: Please read this again:\n"
    "* Use a white background.\n"
    "* From now on every sample is signed by the quality team.\n"
)
NOTICES = check.standing(
    [("From now on every sample is signed by the quality team.", f"Sender {n}", 5) for n in range(6)]
)
BLUE = "We take the blue one from now on."
CORNERS = "Send them without corners from now on."
MAIL = (
    "Sam: see below\nFrom: Alpha1, Pat (Widgets) <pat@example.com>\n"
    "Sent: Monday\nYou can go ahead with plan B."
)


@pytest.mark.parametrize(
    ("decider", "passage", "quote", "kept"),
    [
        ("Pat Alpha", f"Pat Alpha: {BLUE}", BLUE, True),
        ("Alpha, Pat", f"Pat Alpha: {BLUE}", BLUE, True),
        ("Kim Gamma", f"Pat Alpha: {BLUE}", BLUE, False),
        # A dated note inside somebody else's mail belongs to its writer.
        ("Pat", f"Sam Beta: 9.16.2026 Pat; {CORNERS}", CORNERS, True),
        ("Sam Beta", f"Sam Beta: 9.16.2026 Pat; {CORNERS}", CORNERS, False),
        ("Pat Alpha", MAIL, "You can go ahead with plan B.", True),
        ("Pat Sender", NOTICE, "From now on every sample is signed by the quality team.", False),
        ("Sam", "Sam: Hello\nKim: We approve blue.", "We approve blue.", False),
        ("Kim", "Sam: Hello\nKim: We approve blue.", "We approve blue.", True),
        ("Sam", "Sam: Hello\nKim Gamma: Hi\nWe approve blue.", "We approve blue.", False),
        ("Sam", "Sam: Per Kim, we approve blue.", "Per Kim, we approve blue.", False),
        ("Sam", "Sam: Per Kim, we approve blue.", "we approve blue.", False),
        ("Kim", "Sam: Per Kim, we approve blue.", "we approve blue.", True),
        ("Sam", f"Sam: Kim said {BLUE}", BLUE, False),
        ("Kim", f"Sam: Kim said {BLUE}", BLUE, True),
        ("Sam", f"Sam: Per Kim, red is out. {BLUE}", BLUE, True),
        ("Sam", f"Sam: As Kim mentioned, {BLUE}", BLUE, False),
        ("Kim", f"Sam Beta: Per Kim, {BLUE}", f"Per Kim, {BLUE}", True),
        ("Kim", f"Sam Beta: As Kim mentioned, {BLUE}", BLUE, True),
        ("Kim", f"Sam: On Monday Kim Gamma <kim@example.com> wrote:\n{BLUE}", BLUE, True),
        ("kim", f"Sam Beta: hello\n10.14.26 kim: {BLUE}", BLUE, True),
        ("Sam Beta", f"Sam Beta: hi\nKim Gamma: yes\nKim Gamma: {BLUE}", BLUE, False),
        ("pat alpha", f"pat alpha: hello\n{BLUE}", BLUE, True),
        ("Pat Alpha", f"Sam Beta: hi\nPat Alpha: Hi Sam\n{BLUE}", BLUE, True),
        ("Pat Alpha", f"Pat Alpha: Terms\nPayment Term: {BLUE}", BLUE, True),
        ("Pat Alpha", "Pat Alpha: The planter was not approved.", "The planter was not approved.", False),
        ("Pat Alpha", "Pat Alpha: We don\u2019t take\nthe red one.", "We don't take the red one.", True),
        ("Pat Alpha", "Pat Alpha: New rules.\n* We will not requote old items.", "We will not requote old items.", True),
        ("Pat Alpha", f"Pat Alpha: Hello,\nTesting: {BLUE}", BLUE, True),
        ("Pat", "Sam: 1.2.2026 Pat - for items not approved, I have issued an approval.", "for items not approved, I have issued an approval.", True),
        ("Pat Alpha", f"Sam Beta: 发件人: Pat Alpha <pat@example.com>\nHi Sam\n{BLUE}", BLUE, True),
        ("王小明", "王小明：以后都用蓝色的样品", "以后都用蓝色的样品", True),
    ],
)
def test_a_decider_must_be_the_one_who_speaks(
    decider: str, passage: str, quote: str, kept: bool
) -> None:
    assert check.decider_borne_out(decider, passage, quote, NOTICES) is kept


def test_only_words_sent_under_many_names_are_a_standing_notice() -> None:
    signed = "Every sample is signed by the quality team"
    many = [(signed, f"Sender {n}", 5) for n in range(6)]
    assert check.standing(many) == {check.wording(signed)}
    # One mail quoted in ninety replies, and short everyday words, are no notice.
    assert check.standing([(signed, "Pat", 90), (signed, "Pat Alpha", 90)]) == frozenset()
    assert check.standing([("Yes, go ahead", f"S {n}", 90) for n in range(9)]) == frozenset()


def test_an_item_number_before_a_colon_is_not_a_speaker() -> None:
    text = "Pat Alpha: new prices\nABC12DEF: we take 4.68 from now on"
    assert check.speaker_of(text, "we take 4.68 from now on") == "Pat Alpha"


@pytest.mark.parametrize(
    ("subject", "kept"),
    [("Widget Lamp", True), ("Garden Chair", False), ("option 3 or 4", False), ("样品", True)],
)
def test_a_subject_must_stand_in_the_passage(subject: str, kept: bool) -> None:
    text = "The Widget Lamp 样品 takes option 3 or 4."
    assert check.subject_borne_out(subject, text) is kept


def _reply(**over: object) -> dict[str, object]:
    return {
        "kind": "decision",
        "title": "Pat wants signed samples",
        "summary": "Pat decided that samples are signed.",
        "quote": "From now on every sample is signed by the quality team.",
        "confidence": 0.9,
        "decider": "Pat Sender",
        "decider_role": "Manager",
        "subject": "sample",
        **over,
    }


def test_an_unproven_name_leaves_the_record_and_its_summary() -> None:
    [kept] = dec.validate("c1", NOTICE, [_reply()], NOTICES).kept
    assert (kept.decider, kept.decider_role, kept.subject) == ("", "", "sample")
    assert "Pat" not in kept.title + kept.summary
    assert kept.summary == kept.quote
    assert kept.emptied["decider"] == "Pat Sender"
    assert kept.emptied["summary"] == "Pat decided that samples are signed."


def test_a_proven_name_changes_nothing() -> None:
    text = "Pat Sender: From now on every sample is signed by the quality team."
    [kept] = dec.validate("c1", text, [_reply()]).kept
    assert kept.decider == "Pat Sender"
    assert kept.summary == "Pat decided that samples are signed."
    assert kept.emptied == {}


def test_a_short_real_approval_is_kept() -> None:
    quote = "approved as submitted"
    [kept] = dec.validate("c1", f"Pat Sender: {quote}", [_reply(quote=quote)]).kept
    assert kept.decider == "Pat Sender"
