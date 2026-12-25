"""#768 C1: markdown emphasis and citations do not fail a verified calculation."""

from __future__ import annotations

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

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


def test_multiplication_is_not_formatting() -> None:
    c = calc.Calculation("median", "hours", "tasks", [calc.Input("r1", 210, ("s1",))])
    claim = f"Median: 2*10 hours across 1 tasks [calc:{c.id}]."
    assert calc.check_computed_claim(claim, c, lambda ids: ids) == "calculation wording does not match"


def test_grouped_citations_survive_answer_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain.answer import answer

    c = _calc()
    monkeypatch.setattr(calc, "visible_source_ids", lambda _employee: lambda ids: ids)
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [(f"s{i}", f"Title {i}") for i in range(3)]
    monkeypatch.setattr(answer, "get_pool", lambda: Mock(connection=lambda: nullcontext(conn)))
    monkeypatch.setattr(
        answer, "add_designflow_citations", lambda _, md, cites, *args, **kwargs: (md, cites)
    )
    monkeypatch.setattr(
        answer, "_run_checks", lambda planned, _: (dict.fromkeys((row[0] for row in planned), "supported"), 0)
    )

    quote = "This source records the licensing task approval interval in hours."
    chunks = [
        {"id": key, "source_id": key, "title": key, "locator": None, "text": quote}
        for key in ("s1", "s2")
    ]

    def global_answer(*_args):
        marker = calc.register(c)
        md, citations = answer._finalize_global(
            f"Median: 20.0 hours across 3 {c.population} {marker}. [2, 3]",
            [{"chunk_id": key, "quote": quote} for key in ("missing", "s1", "s2")],
            [],
            chunks,
        )
        return {"answer_md": md, "citations": citations, "unknowns": []}

    monkeypatch.setattr(answer, "_global_answer", global_answer)
    result = answer.answer_question("What was the median interval?", mode="global")
    assert result["answer_md"] == f"Median: 20.0 hours across 3 {c.population} (calculated). [1] [2]"
    assert [cite["source_id"] for cite in result["citations"]] == ["s1", "s2"]


def test_rejected_calculation_logs_only_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from brain.answer import answer

    calc.reset()
    monkeypatch.setattr(calc, "visible_source_ids", lambda _employee: lambda ids: ids)
    sentence = "Private employee recorded 987 hours [calc:deadbeef]."
    _, failed = answer._check_calculations([(sentence, "")], {})
    assert failed == {0}
    assert [record.getMessage() for record in caplog.records] == [
        "calculation check failed: unknown calculation"
    ]


def test_calc_sentence_with_dropped_citation_is_not_tagged_uncited() -> None:
    """Live 2026-12-14: the model wrote '...[calc:id]. [1]' and [1] was dropped."""
    from brain.answer import answer as A

    c = _calc()
    sentence = f"Median: 20.0 hours across 3 licensing tasks with a usable interval [calc:{c.id}]. [1]"
    out = A._renumber(sentence, {})
    assert A.UNCITED_TAG not in out
    assert calc.check_computed_claim(out, c, lambda ids: ids) is None
