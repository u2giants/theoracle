"""#520: what the support check leaves stays a readable list."""

from __future__ import annotations

import pytest

from brain.answer import answer, tidy

# The shape of the answer that began in the middle of a sentence.
LATE = (
    "1. **Samples.** Schedule risk accumulates; [1] special products need longer. [1]\n"
    "2. Second item. [2]"
)


def _without(text: str, *dropped: str, quotes: dict[int, list[str]] | None = None) -> str:
    slices = answer._support_slices(text)
    shown = {i: s for i, (s, _) in enumerate(slices) if not any(d in s for d in dropped)}
    return tidy.assemble(slices, shown, quotes or {}, answer._is_heading)


def test_the_second_half_keeps_the_list_number_and_starts_with_a_capital() -> None:
    assert _without(LATE, "Schedule risk") == (
        "1. Special products need longer. [1]\n2. Second item. [2]"
    )


def test_a_first_half_left_alone_ends_with_a_stop() -> None:
    assert _without(LATE, "special") == (
        "1. **Samples.** Schedule risk accumulates. [1]\n2. Second item. [2]"
    )


def test_a_list_that_lost_items_is_numbered_again() -> None:
    draft = "1. A one. [1]\n2. B two. [1]\n3. C three. [1]\n4. D four. [1]"
    assert _without(draft, "A one", "C three") == "1. B two. [1]\n2. D four. [1]"


def test_numbers_the_source_gives_are_kept() -> None:
    draft = "1. A one. [1]\n2. B two. [1]\n3. C three. [1]"
    quotes = {i: ["1. A one\n2. B two\n3. C three"] for i in range(9)}
    assert _without(draft, "A one", quotes=quotes) == "2. B two. [1]\n3. C three. [1]"


def test_a_heading_with_nothing_left_under_it_goes() -> None:
    draft = "**1. Delays:**\n\nBody lost. [1]\n\n**2. Costs:**\n\nBody kept. [2]"
    assert _without(draft, "Body lost") == "**1. Costs:**\n\nBody kept. [2]"


def test_a_bullet_keeps_its_mark() -> None:
    draft = "- first. [1]\n- second point. then more. [1]"
    assert _without(draft, "second point") == "- first. [1]\n- Then more. [1]"


@pytest.mark.parametrize("short", ["e.g.", "i.e.", "vs.", "approx."])
def test_no_sentence_ends_at_an_abbreviation(short: str) -> None:
    draft = f"Some take longer, {short} special products. [1]"
    assert [s for s, _ in answer._support_slices(draft)] == [draft]


@pytest.mark.parametrize(
    "original,rewritten,guard",
    [
        ("Ship only after approval. [1]", "Ship it. [1]", "condition"),
        ("Allow 12 days. [1]", "Allow time. [1]", "number"),
        ("The rule is proposed. [1]", "The rule holds. [1]", "proposed"),
        ("Allow time. [1]", "Allow time. [1]", None),
    ],
)
def test_a_refused_rewrite_names_its_guard(
    original: str, rewritten: str, guard: str | None
) -> None:
    assert answer._lost_limit(original, rewritten, ["Allow time."]) == guard


@pytest.mark.parametrize(
    "under",
    ["\n   - sub stays. [1]", "\n\nBody stays. [1]\n"],
)
def test_a_number_that_cannot_show_is_not_counted(under: str) -> None:
    draft = f"1. A. [1]\n2. Rework: (uncited){under}\n3. C. [1]"
    assert _without(draft, "Rework").splitlines()[-1] == "2. C. [1]"


def test_a_first_half_dropped_after_another_sentence_leaves_a_capital() -> None:
    draft = "The PO arrives later. [5] Late changes are risky; [5] such changes are reported. [6]"
    assert _without(draft, "Late changes") == (
        "The PO arrives later. [5] Such changes are reported. [6]"
    )


@pytest.mark.parametrize(
    "opening,gap,left",
    [
        ("**1. ", " ", "1. Body one. [1]"),
        ("**1. ", "\n\n", "1. Body one. [1]"),
        ("## 1. ", " ", "1. Body one. [1]"),
        # A "##" line is a heading: across a blank line its number goes with it.
        ("## 1. ", "\n\n", "Body one. [1]"),
    ],
)
def test_a_body_sentence_takes_the_number_without_the_heading_marks(
    opening: str, gap: str, left: str
) -> None:
    assert _without(f"{opening}First thing late. [1]{gap}Body one. [1]", "First thing") == left


def test_a_sentence_that_closes_the_bold_keeps_it_open() -> None:
    draft = "**1. Delays run long. Samples slip.** [1]"
    assert _without(draft, "Delays run") == "**1. Samples slip.** [1]"


@pytest.mark.parametrize("says", ["item 3", "steps 1 and 3", "#3"])
def test_a_list_referred_to_by_number_keeps_its_numbers(says: str) -> None:
    draft = f"1. A. [1]\n2. B. [1]\n3. C. [1]\n4. D, which causes {says}. [1]"
    assert _without(draft, "B.").splitlines()[1] == "3. C. [1]"


@pytest.mark.parametrize(
    "marked,plain",
    [
        ("4. Rework is late", "Rework is late"),
        ("- Shipping time", "Shipping time"),
        ("**4. Title**", "**Title**"),
        ("4. **Rework:** late", "**Rework:** late"),
        ("**Total: $300**", "**Total: $300**"),
        ("1.5 days are needed", "1.5 days are needed"),
    ],
)
def test_the_left_out_line_carries_no_list_mark(marked: str, plain: str) -> None:
    assert tidy.unmarked(marked) == plain


@pytest.mark.parametrize(
    ("draft", "lost", "left"),
    [
        ("**1. Delays run long. Samples slip.** [1]", "Samples slip", "**1. Delays run long.**"),
        ("**Delays run long. Samples slip.** [1]", "Delays run", "**Samples slip.** [1]"),
        ("**Delays run long. Samples slip.** [1]", "Samples slip", "**Delays run long.**"),
        ("- **Late; samples slip.** [1]", "samples slip", "- **Late.**"),
        ("**1. Late. Slips. Costs.** [1]", "Late", "1. **Slips. Costs.** [1]"),
        ("**1. Late. Slips. Costs.** [1]", "Costs", "**1. Late. Slips.**"),
    ],
)
def test_bold_that_lost_one_end_is_not_left_as_stars(draft: str, lost: str, left: str) -> None:
    assert _without(draft, lost).rstrip() == left


def _reworded(text: str, rewrites: dict[str, str], *dropped: str) -> str:
    """As ``_without``, with the sentences holding a key of ``rewrites`` rewritten."""
    slices = answer._support_slices(text)
    shown = {i: s for i, (s, _) in enumerate(slices) if not any(d in s for d in dropped)}
    for i, sentence in list(shown.items()):
        for part, rewritten in rewrites.items():
            if part in sentence:
                shown[i] = answer._fit_rewrite(sentence, rewritten)
    return tidy.assemble(slices, shown, {}, answer._is_heading)


BOLD_LIST = "**1. Delays.** [1]\n**2. Costs rose.** [2]\n**3. Samples slip.** [3]"


@pytest.mark.parametrize(
    ("rewrite", "third"),
    [
        ("Samples often slip. [3]", "2. Samples often slip. [3]"),
        ("**Samples often slip.** [3]", "**2. Samples often slip.** [3]"),
        ("3. Samples often slip. [3]", "2. Samples often slip. [3]"),
        ("**3. Samples often slip.** [3]", "**2. Samples often slip.** [3]"),
    ],
)
def test_a_rewritten_item_is_renumbered_without_losing_words(rewrite: str, third: str) -> None:
    out = _reworded(BOLD_LIST, {"Samples slip": rewrite}, "Delays")
    assert out == f"**1. Costs rose.** [2]\n{third}"


def test_a_rewritten_item_keeps_its_number_when_nothing_went() -> None:
    out = _reworded(BOLD_LIST, {"Costs rose": "Costs went up. [2]"})
    assert out == BOLD_LIST.replace("**2. Costs rose.** [2]", "2. Costs went up. [2]")


@pytest.mark.parametrize(
    ("draft", "part", "rewrite", "left"),
    [
        (
            "- **Late. Samples slip.** [1]",
            "Late",
            "- Running late.",
            "- **Running late. Samples slip.** [1]",
        ),
        (
            "- **Late. Samples slip.** [1]",
            "Samples slip",
            "Samples often slip. [1]",
            "- **Late. Samples often slip. [1]**",
        ),
    ],
)
def test_bold_a_rewrite_dropped_goes_back_inside_the_bullet(
    draft: str, part: str, rewrite: str, left: str
) -> None:
    assert _reworded(draft, {part: rewrite}) == left


TABLE = (
    "| Stage | What happens |\n|---|---|\n"
    "| 9. Ship | The goods leave the port. [1] |\n"
    "| 10. Mass production | The factory runs the order. [2] |\n"
    "| 1. Idea | A concept is drawn. [3] |"
)


def test_a_number_at_the_start_of_a_table_cell_ends_no_sentence() -> None:
    slices = answer._support_slices(TABLE)
    assert "".join(s + sep for s, sep in slices) == TABLE
    assert [s for s, _ in slices if "[2]" in s] == [
        "| 10. Mass production | The factory runs the order. [2]"
    ]


def test_a_table_row_left_out_takes_no_row_break_with_it() -> None:
    slices = answer._support_slices(TABLE)
    shown = {i: s for i, (s, _) in enumerate(slices) if "[2]" not in s}
    out = tidy.assemble(slices, shown, {}, answer._is_heading)
    assert out.split("\n") == [
        "| Stage | What happens |",
        "|---|---|",
        "| 9. Ship | The goods leave the port. [1] |",
        "| 1. Idea | A concept is drawn. [3] |",
    ]
    last = {i: s for i, (s, _) in enumerate(slices) if "[3]" not in s}
    assert tidy.assemble(slices, last, {}, answer._is_heading).rstrip().endswith(
        "| 10. Mass production | The factory runs the order. [2] |"
    )


@pytest.mark.parametrize("divider", ["|---|---|", "|---|---| ", "| --- | --- |", "| :-- | --: |", "|---|---"])
def test_a_table_header_is_never_cut_from_its_first_row(divider: str) -> None:
    text = f"| Stage | What happens |\n{divider}\n| Ship | The goods leave the port. [1] |"
    first = answer._support_slices(text)[0][0]
    assert first.startswith("| Stage") and "The goods leave" in first


def test_a_heading_goes_when_every_bullet_under_it_went() -> None:
    draft = "**1. Delays:**\n- Body lost. [1]\n- More lost. [1]\n\n**2. Costs:**\n- Body kept. [2]"
    assert _without(draft, "lost") == "**1. Costs:**\n- Body kept. [2]"


def test_bold_that_wraps_a_line_is_not_left_as_stars() -> None:
    draft = "**Delays run long.\nSamples slip.** [1]"
    assert _without(draft, "Samples slip").rstrip() == "**Delays run long.**"


def test_table_labels_follow_the_first_surviving_row() -> None:
    lines = TABLE.splitlines()
    assert _without(TABLE, "[1]") == "\n".join(lines[:2] + lines[3:])
    assert _without(TABLE, "[1]", "[2]") == "\n".join(lines[:2] + lines[4:])
    assert _without(TABLE, "[1]", "[2]", "[3]") == ""


@pytest.mark.parametrize("cell", ["-12", "-"])
def test_dash_led_table_rows_keep_their_own_evidence(cell: str) -> None:
    row = f"| {cell} | The balance changed [4] |"
    draft = TABLE + "\n" + row
    assert answer._support_slices(draft)[-1][0] == row
    assert _without(draft, "[3]") == TABLE.rsplit("\n", 1)[0] + "\n" + row
