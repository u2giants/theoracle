"""#768 Step 5.5: the gate's additive recall thresholds and the run spend cap.

Synthetic run dicts only; the spend-cap test fakes the per-question answer.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.config import get_settings
from brain.eval import run as eval_mod
from brain.eval.gate import decide
from brain.eval.run import EvalError, run_eval


def _run(mean: float, recall: float | None, survival: float | None, **extra: Any):
    return {
        "id": "00000000-0000-4000-8000-00000000e001",
        "mean_score": mean,
        "results": [
            {
                "question": "q",
                "score": mean,
                "error": None,
                "retrieval_recall": recall,
                "budget_survival_recall": survival,
            }
        ],
        **extra,
    }


def test_gate_fails_on_recall_drop_and_keeps_mean_rule() -> None:
    baseline = _run(0.8, 0.9, 0.8)
    # Mean held, retrieval recall fell by 0.2 -> fail.
    fell = decide(_run(0.8, 0.7, 0.8), baseline)
    assert not fell.passed
    assert "retrieval_recall" in fell.reason
    # Budget survival recall fell by more than 0.10 -> fail.
    survived = decide(_run(0.8, 0.9, 0.65), baseline)
    assert not survived.passed and "budget_survival_recall" in survived.reason
    # A fall of exactly 0.10 or less passes.
    assert decide(_run(0.8, 0.8, 0.7), baseline).passed
    # The existing mean rule is unchanged: a 0.06 drop still fails.
    mean_drop = decide(_run(0.74, 0.9, 0.8), baseline)
    assert not mean_drop.passed and "mean dropped" in mean_drop.reason
    # Any question error still fails.
    errored = _run(0.9, 0.9, 0.8)
    errored["results"].append({"question": "x", "error": "boom"})
    assert not decide(errored, baseline).passed


def test_first_run_without_recall_baseline_passes() -> None:
    # No accepted run at all.
    first = decide(_run(0.5, 0.4, 0.3), None)
    assert first.passed
    assert first.recall == {"retrieval_recall": 0.4, "budget_survival_recall": 0.3}
    # An accepted run from before recall existed: recall rule passes.
    old = _run(0.5, None, None)
    assert decide(_run(0.5, 0.1, 0.1), old).passed


def test_gate_reports_department_scores() -> None:
    latest = _run(0.8, 0.9, 0.8, models={"department_scores": {"Dept A": 0.8}})
    assert decide(latest, None).department_scores == {"Dept A": 0.8}


def test_run_stops_at_spend_cap(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    monkeypatch.setenv("BRAIN_EVAL_MAX_USD_PER_RUN", "0.05")
    get_settings.cache_clear()
    for index in range(5):
        db.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, "
            "expected_source_titles, author, approved_at, approved_by) "
            "VALUES (%s, %s, '{}', 'test', now(), "
            "'00000000-0000-4000-8000-0000000000b1')",
            (f"Synthetic {index}?", ["a", "b", "c"]),
        )
    db.commit()
    answered: list[str] = []

    def fake_evaluate(item: dict[str, Any], settings: Any, usage: dict[str, int], **kw: Any):
        del settings, kw
        answered.append(item["question"])
        usage["frontier_tokens"] = usage.get("frontier_tokens", 0) + 1000
        return {"question": item["question"], "score": 1.0, "score_legacy": 1.0, "error": None}

    monkeypatch.setattr(eval_mod, "evaluate_question", fake_evaluate)
    monkeypatch.setattr(eval_mod, "relation_mix", lambda conn: {})
    with pytest.raises(EvalError, match="spend cap"):
        run_eval()
    assert 0 < len(answered) < 5
    row = db.execute("SELECT accepted, models FROM cmap.eval_run").fetchone()
    assert row[0] is False
    assert "spend cap" in row[1]["stopped_reason"]
    # The gate refuses a stopped run even if its scores look fine.
    decision = decide(
        {"id": "x", "mean_score": 1.0, "results": [], "models": row[1]}, None
    )
    assert not decision.passed
    get_settings.cache_clear()
