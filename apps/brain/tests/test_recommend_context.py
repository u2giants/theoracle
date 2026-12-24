"""Offline regression check for recommendation evidence."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from brain.recommend import recommend


def test_context_uses_finding_evidence_without_unverified_report_text(monkeypatch):
    monkeypatch.setattr(recommend, "_fit", lambda lines, _: ("\n".join(lines), False))
    candidate = {
        "finding": {"kind": "bottleneck", "text": "Approvals are delayed."},
        "source_ids": ["source-a", "source-b"],
        "title": "Restricted report title",
        "report_md": "Background drawn from a retracted source.",
    }
    quotes = [{"source_id": "source-a", "quote": "We waited for approval."}]
    titles = {"source-a": "Meeting", "source-b": "Process notes"}

    context = recommend._context(candidate, quotes, titles, Mock())

    assert "Approvals are delayed." in context
    assert "We waited for approval." in context
    assert "source-b: Process notes" in context
    assert candidate["title"] not in context
    assert candidate["report_md"] not in context


def _answer(problem: str, **experiment):
    return {
        "problem": problem,
        "explanations": [{"hypothesis": "Approvals wait 3-5 business days."}],
        "options": [
            {
                "option": "Try a backup approver for 4 weeks",
                "risk": "Costs 12 hours.",
                "support": ["s"],
            },
            {"option": "Batch submissions", "support": ["s"]},
        ],
        "experiment": {"change": "Run it for 4 weeks", **experiment},
    }


def test_invented_counts_are_removed_from_claims_but_not_from_plans():
    """#2015: with no numbers in the evidence, a stated count is invented."""
    rec = recommend._normalise(
        _answer("Sampling takes 21 days and 40 units are late."), {"s"}, False
    )
    assert rec["problem"] == (
        "Sampling takes an unmeasured amount and an unmeasured amount are late."
    )
    assert "3" not in rec["explanations"][0]["hypothesis"]
    assert "5" not in rec["explanations"][0]["hypothesis"]
    assert "12" not in rec["options"][0]["risk"]
    assert "4 weeks" in rec["options"][0]["option"]
    assert "4 weeks" in rec["experiment"]["change"]
    measured = recommend._normalise(_answer("Sampling takes 21 days."), {"s"}, True)
    assert measured["problem"] == "Sampling takes 21 days."


@pytest.mark.parametrize(
    "given, kept",
    [(28, 28), (365, 365), (-5, 30), (99999, 30), (float("inf"), 30), ("soon", 30)],
)
def test_review_period_stays_in_range(given, kept):
    experiment = recommend._experiment({"review_after_days": given}, True)
    assert experiment["review_after_days"] == kept


def test_one_embedding_failure_does_not_abort_the_run(monkeypatch):
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = []
    pool = SimpleNamespace(connection=lambda: nullcontext(conn))
    findings = [
        {"community_id": n, "source_ids": ["s"], "finding": {"text": n}}
        for n in ("first", "second")
    ]
    frontier = Mock(usage={})
    frontier.ask.side_effect = [_answer("First problem"), _answer("Second problem")]
    stored = []

    def embed(texts, _cfg):
        if texts == ["First problem"]:
            raise RuntimeError("embedding provider down")
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(recommend, "get_pool", lambda _cfg: pool)
    monkeypatch.setattr(recommend, "_Frontier", lambda *_: frontier)
    monkeypatch.setattr(recommend, "_candidates", lambda _conn: findings)
    monkeypatch.setattr(recommend, "_titles", lambda *_: {"s": "Source"})
    monkeypatch.setattr(recommend, "_quotes", lambda *_: [])
    monkeypatch.setattr(recommend, "_context", lambda *_: "context")
    monkeypatch.setattr(recommend, "framing_block", lambda _text: "")
    monkeypatch.setattr(recommend, "embed_texts", embed)
    monkeypatch.setattr(
        recommend, "_store", lambda _conn, _id, rec: stored.append(rec["problem"])
    )

    stats = recommend.run_recommend(SimpleNamespace())

    assert stats["failed"] == 1 and stats["recommendations"] == 1
    assert stored == ["Second problem"]


@pytest.mark.parametrize(
    "claim, kept",
    [
        ("There is a 21-day delay.", "There is an unmeasured delay."),
        ("The 21-day delay grew.", "The unmeasured delay grew."),
        ("A 5-business-day wait.", "an unmeasured wait."),
        ("12 late orders.", "an unmeasured amount."),
        ("12 of 40 late customer orders.", "an unmeasured amount."),
        ("It takes 3 to 5 days.", "It takes an unmeasured amount."),
        ("It takes 3-5 business days.", "It takes an unmeasured amount."),
        ("A 3–5-day delay.", "an unmeasured delay."),
        ("The 3-5-day delay.", "The unmeasured delay."),
        ("1,200 late orders.", "an unmeasured amount."),
        ("2000 units were late.", "an unmeasured amount were late."),
        ("2000 late orders.", "an unmeasured amount."),
        ("12 of 2000 customer orders.", "an unmeasured amount."),
        # Labels and dates are not measurements.
        ("Section 4.2 and PO 4512 for orders.", None),
        ("Since March 2026 the orders wait.", None),
        ("In 2026, customer orders declined.", None),
        ("In 2026 customer orders declined.", None),
        ("In 2026, orders declined.", None),
        ("Since March 2026 orders declined.", None),
    ],
)
def test_counts_are_found_in_common_phrasings(claim, kept):
    """#2050: hyphens and describing words must not hide an invented count."""
    assert recommend._scrub_claim(claim) == (kept or claim)
    # The same phrasing in the evidence is a real number, so nothing is removed.
    assert recommend._has_numbers([claim]) is (kept is not None)
