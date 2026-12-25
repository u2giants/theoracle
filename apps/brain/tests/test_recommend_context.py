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
        "experiment": {"change": "Run it for 4 weeks", "support": ["s"], **experiment},
    }


def test_invented_counts_are_removed_from_claims_but_not_from_plans():
    """#2015: with no numbers in the evidence, a stated count is invented."""
    rec = recommend._normalise(
        _answer("Sampling takes 21 days and 40 units are late."), {"s"}, []
    )
    assert rec["problem"] == (
        "Sampling takes an unmeasured amount and an unmeasured amount are late."
    )
    assert "3" not in rec["explanations"][0]["hypothesis"]
    assert "5" not in rec["explanations"][0]["hypothesis"]
    assert "12" not in rec["options"][0]["risk"]
    assert "4 weeks" in rec["options"][0]["option"]
    assert "4 weeks" in rec["experiment"]["change"]
    measured = recommend._normalise(
        _answer("Sampling takes 21 days, not 40 days."), {"s"}, ["We wait 21 days"]
    )
    assert measured["problem"] == "Sampling takes 21 days, not an unmeasured amount."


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
    conn.execute.return_value.fetchone.return_value = (None,)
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
    monkeypatch.setattr(recommend, "_already_decided", lambda *_: False)
    monkeypatch.setattr(recommend, "_quotes", lambda *_: [])
    monkeypatch.setattr(recommend, "_context", lambda *_: "context")
    monkeypatch.setattr(recommend, "framing_block", lambda _text: "")
    monkeypatch.setattr(recommend, "embed_texts", embed)
    monkeypatch.setattr(
        recommend, "_store", lambda _conn, _id, rec, _sources: stored.append(rec["problem"])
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
        ("By 2026 customer orders declined.", "By an unmeasured amount declined."),
        ("Errors occurred in 2000 orders.", "Errors occurred in an unmeasured amount."),
        ("It fell 10-20%.", "It fell an unmeasured amount."),
        ("It cost $1,200.", "It cost an unmeasured amount"),
        # Labels are not measurements.
        ("Section 4.2 and PO 4512 for orders.", None),
        ("In 2026, orders declined.", None),
    ],
)
def test_a_claimed_figure_must_be_in_the_evidence(claim, kept):
    """#2050, #2111: compare the figures; the wording around them proves nothing."""
    assert recommend._scrub_claim(claim, ["Orders are late."]) == (kept or claim)
    assert recommend._scrub_claim(claim, ["We heard this.", claim]) == claim


@pytest.mark.parametrize(
    "claim, evidence, kept",
    [
        ("It takes 3 to 5 days.", "Between 3 and 5 days", True),
        ("It takes 2 weeks.", "It took two weeks", True),
        ("1200 late orders.", "1,200 orders", True),
        ("In 2026 customer orders declined.", "Meeting 2026-03-04", True),
        # Another real figure in the evidence does not excuse an invented one.
        ("12 of 40 late orders.", "40 late orders", False),
        ("It takes 21 days.", "It took 12 days", False),
        ("40% are late.", "PO 40, 12% late", False),
        ("It cost $40.", "40 orders", False),
        ("It cost $5 million.", "It cost $5k", False),
        ("It cost $5 thousand.", "It cost $5k", True),
    ],
)
def test_figures_are_compared_as_numbers(claim, evidence, kept):
    assert (recommend._scrub_claim(claim, [evidence]) == claim) is kept


@pytest.mark.parametrize(
    "text, measured",
    [
        ("12 of 2000 customer orders", True),
        ("$40", True),
        ("below 2,000 units", True),
        ("By 2026 customer orders declined", False),
        ("Section 4.2 and PO 4512 for orders", False),
    ],
)
def test_a_lone_year_is_not_a_measurement(text, measured):
    assert recommend._has_numbers([text]) is measured


@pytest.mark.parametrize("support", [None, [], ["unrelated"]])
def test_experiment_cannot_borrow_option_citations(support):
    answer = _answer("Approvals wait.", support=support)
    card = recommend._normalise(answer, {"s"}, [])
    assert card is not None, "a card is not lost over its experiment's sources"
    assert card["experiment"]["support"] == []
    assert card["experiment"]["change"] == "Run it for 4 weeks"
    assert card["options"][0]["support"] == ["s"]


def test_repeat_on_merged_card_reaches_survivor():
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [("survivor",), (None,)]
    assert not recommend._link(conn, "merged", None, ["new"], "metric")
    assert conn.execute.call_args.args[1] == (["new"], "metric", "survivor")


def test_follow_up_uses_saved_sources_and_abstains_without_history():
    from datetime import UTC, datetime

    from brain.recommend.follow_up import _evidence

    conn = Mock()
    day = datetime.now(UTC)
    assert _evidence(conn, "point", day, 30, None)[0] == "unknown"
    conn.execute.assert_not_called()
    conn.execute.return_value.fetchone.return_value = (2, 2)
    saved = ["before1", "before2", "after1", "after2"]
    assert _evidence(conn, "point", day, 30, saved)[0] == "same"
    assert conn.execute.call_args.args[1]["sources"] == saved
