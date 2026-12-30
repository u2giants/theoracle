"""Stored report lines and their questions and findings (Q126, #1921)."""

import pytest

from brain.intake import report_check

BAD = "Chris was let go."
FINE = "The factory ships framed canvas."


def test_removed_question_matches_trimmed_storage() -> None:
    assert report_check.asked_in(f"-  {BAD}  ") == BAD


@pytest.mark.parametrize("text", [f"{BAD}\n{FINE}", f"{FINE}\n{BAD}\nMore.", f"{FINE}\n{BAD}"])
def test_cut_line_removes_its_multiline_finding(text: str) -> None:
    other = f"{FINE}\nOther work."
    findings = [{"text": text}, {"text": other}]
    md = f"## Findings\n- **[fact]** {text} _(yes)_\n- **[fact]** {other} _(yes)_"
    gone = [line for line in md.splitlines() if BAD in line]
    cleaned, kept = report_check.without(md, findings, gone)
    assert BAD not in cleaned and FINE in cleaned
    assert kept == [findings[1]]
