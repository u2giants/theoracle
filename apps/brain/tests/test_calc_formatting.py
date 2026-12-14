"""#768 C1: markdown emphasis and citations do not fail a verified calculation."""

from __future__ import annotations

from brain.answer import calc


def _calc() -> calc.Calculation:
    inputs = [calc.Input(f"r{i}", float(v), (f"s{i}",)) for i, v in enumerate([10, 20, 30])]
    return calc.Calculation("median", "hours", "licensing tasks with a usable interval", inputs)


def test_bold_and_citations_pass() -> None:
    c = _calc()
    m = f"[calc:{c.id}]"
    claim = f"**Median:** **20.0 hours** across 3 licensing tasks with a usable interval {m} [1]."
    assert calc.check_computed_claim(claim, c, lambda ids: ids) is None


def test_reworded_claim_still_fails() -> None:
    c = _calc()
    m = f"[calc:{c.id}]"
    claim = f"Median: 20.0 hours across 3 recent licensing tasks with a usable interval {m}."
    assert calc.check_computed_claim(claim, c, lambda ids: ids) == "calculation wording does not match"
