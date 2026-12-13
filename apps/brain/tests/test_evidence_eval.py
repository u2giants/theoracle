"""A2 sampling contract and acceptance floors (plan_oracle_evidence_refactor.md §10).

Synthetic results and inventories only; no database, model or private label.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from brain.eval import metrics
from brain.eval.gate import (
    check_auditor,
    check_manifest,
    check_reference_freeze,
    decide,
    manifest_digest,
)
from brain.eval.run import (
    EvalError,
    acceptance_report,
    bind_references,
    deterministic_draw,
    evaluate_question,
    run_eval,
    seed_commitment,
    select_questions,
)

DRAW_PY = Path(__file__).resolve().parents[3] / "evals" / "oracle-acceptance" / "draw.py"
SEED = "registered-test-seed"


def _inventory() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for n in range(40):
        groups = ["Production"] if n % 2 else ["Sourcing"]
        if n % 5 == 0:
            groups.append("exception")
        rows.append({"family_id": f"f{n:02d}", "groups": groups, "links": [f"o{n}"]})
    # A difficult family that shares an order with another: only one may enter.
    rows.append({"family_id": "hard", "groups": ["exception", "Logistics"], "links": ["o3"]})
    rows.append({"family_id": "gone", "groups": ["Sourcing"], "excluded": "withdrawn"})
    return rows


SPEC = {
    "size": 12,
    "quotas": [["Logistics", 1], ["exception", 4], ["Sourcing", 4]],
}


def _sealed(rows: list[dict[str, Any]], seed: str = SEED) -> tuple[dict, str, dict]:
    raw = "\n".join(json.dumps(r) for r in rows).encode()
    drawn = deterministic_draw(rows, SPEC, seed)
    manifest = {
        **drawn,
        "partition": "unseen",
        "spec": SPEC,
        "inventory_sha256": hashlib.sha256(raw).hexdigest(),
    }
    return manifest, manifest_digest(manifest), {"seed": seed, "inventory_bytes": raw}


def test_reproduce_stratified_draw() -> None:
    rows = _inventory()
    manifest, sealed, replay = _sealed(rows)
    # The brain's replay matches the auditor's registered draw.py exactly.
    spec = importlib.util.spec_from_file_location("auditor_draw", DRAW_PY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.draw(rows, SPEC, SEED) == deterministic_draw(rows, SPEC, SEED)
    assert module.VERSION == manifest["algorithm"]
    # Difficult family honoured by its quota; family crossover impossible.
    assert "hard" in manifest["selected"] and "f03" not in manifest["selected"]
    assert ["gone", "withdrawn"] in manifest["excluded"]
    ok = check_manifest(manifest, sealed, manifest["selected"], replay)
    assert ok["status"] == "pass"
    # Missing replay inputs never pass.
    assert check_manifest(manifest, sealed, manifest["selected"])["status"] == "incomplete"
    # Missing manifest or seal.
    assert check_manifest(None, sealed)["status"] == "fail"
    assert check_manifest(manifest, None)["status"] == "fail"
    # Convenience selection: swap one hard case for a reserve.
    easy = [x if x != "hard" else manifest["reserves"][0] for x in manifest["selected"]]
    assert check_manifest(manifest, sealed, easy, replay)["status"] == "fail"
    # Changed exclusions after sealing.
    changed = {**manifest, "excluded": []}
    assert check_manifest(changed, sealed, manifest["selected"], replay)["status"] == "fail"
    resealed = manifest_digest(changed)
    bad = check_manifest(changed, resealed, manifest["selected"], replay)
    assert bad["status"] == "fail" and "excluded" in bad["reason"]
    # Seed change: rerolling never matches the commitment.
    rerolled = check_manifest(
        manifest, sealed, manifest["selected"], {**replay, "seed": "other"}
    )
    assert rerolled["status"] == "fail" and "seed" in rerolled["reason"]
    # Omitted exception group: inventory edited after sealing.
    trimmed = [r for r in rows if "exception" not in r["groups"]]
    raw = "\n".join(json.dumps(r) for r in trimmed).encode()
    edited = check_manifest(
        manifest, sealed, manifest["selected"], {**replay, "inventory_bytes": raw}
    )
    assert edited["status"] == "fail"
    assert seed_commitment(SEED) == manifest["seed_commitment"]


def test_selected_question_never_replaced() -> None:
    questions = [{"id": "a", "question": "Approved?"}, {"id": "b"}]
    manifest = {
        "selected": ["family-b", "family-a"],
        "tags": {
            "family-a": {
                "question_id": "a",
                "exception": True,
                "question": "Overwritten?",
            },
            "family-b": {"question_id": "b"},
        },
    }
    picked = select_questions(questions, manifest)
    assert [q["id"] for q in picked] == ["b", "a"]
    assert picked[1]["exception"] and picked[1]["question"] == "Approved?"
    assert picked[1]["family_id"] == "family-a"
    with pytest.raises(EvalError):
        select_questions(questions, {**manifest, "selected": ["family-a", "zz"]})
    with pytest.raises(EvalError):
        select_questions(questions, {**manifest, "selected": ["family-a", "family-a"]})


def _q(n: int, ok: bool, *, groups: list[str], exception: bool = False, **kw: Any):
    return {
        "question_id": f"q{n}",
        "family_id": f"fam{n}",
        "groups": groups,
        "exception": exception,
        "error": None,
        "missing": [] if ok else [0],
        "contradicted": [],
        "supported_share": 1.0,
        **kw,
    }


def test_group_floor_overrides_average() -> None:
    # 190/200 overall, but Logistics 0/10 and Mandarin 0/10.
    results = [_q(n, True, groups=["Design"]) for n in range(190)]
    results += [_q(200 + n, False, groups=["Logistics", "Mandarin"]) for n in range(10)]
    groups = metrics.group_results(results, ["Design", "Logistics", "Mandarin"])
    assert groups["Logistics"]["status"] == "fail"
    assert groups["Mandarin"]["status"] == "fail"
    assert groups["Design"]["status"] == "pass"
    # 9/9 is insufficient evidence, 8/10 below target, 9/10 passes.
    nine = [_q(n, True, groups=["Sales"]) for n in range(9)]
    assert metrics.group_results(nine, ["Sales"])["Sales"]["status"] == "incomplete"
    eight = [_q(n, n < 8, groups=["Sales"]) for n in range(10)]
    assert metrics.group_results(eight, ["Sales"])["Sales"]["status"] == "fail"
    nine10 = [_q(n, n < 9, groups=["Sales"]) for n in range(10)]
    assert metrics.group_results(nine10, ["Sales"])["Sales"]["status"] == "pass"
    # An unregistered-in-results group stays reported, never dropped.
    assert metrics.group_results([], ["QC"])["QC"] == {
        "status": "incomplete",
        "correct": 0,
        "total": 0,
    }


def test_exception_floor_independent() -> None:
    g = ["Production"]
    # Nine routine successes and one failed exception: too few exceptions.
    one = [_q(n, True, groups=g) for n in range(9)] + [
        _q(9, False, groups=g, exception=True)
    ]
    assert metrics.exception_results(one, g)["Production"]["status"] == "incomplete"
    # Seven routine successes, two of three exceptions right: 9/10 overall fails.
    two = [_q(n, True, groups=g) for n in range(7)]
    two += [_q(7 + n, n < 2, groups=g, exception=True) for n in range(3)]
    assert metrics.group_results(two, g)["Production"]["status"] == "pass"
    assert metrics.exception_results(two, g)["Production"]["status"] == "fail"
    # 3/3 at that size passes; N = 11 requires four.
    three = [_q(n, True, groups=g) for n in range(7)]
    three += [_q(7 + n, True, groups=g, exception=True) for n in range(3)]
    assert metrics.exception_results(three, g)["Production"]["status"] == "pass"
    eleven = three + [_q(99, True, groups=g)]
    out = metrics.exception_results(eleven, g)["Production"]
    assert out["required"] == 4 and out["status"] == "incomplete"


def test_priority_and_raw_mail_fail_the_question() -> None:
    base = {"groups": ["Design"], "decision": True, "known_driver": True}
    wrong_action = _q(1, True, driver_correct=True, first_action_correct=False, **base)
    assert not metrics.question_correct(wrong_action)
    right = _q(2, True, driver_correct=True, first_action_correct=True, **base)
    assert metrics.question_correct(right)
    assert not metrics.question_correct(_q(3, True, uncertainty_justified=True, **base))
    assert metrics.question_correct(
        _q(3, True, uncertainty_justified=True, groups=["Design"], decision=True)
    )
    assert metrics.question_correct(
        _q(4, False, groups=[], abstention=True, declined=True)
        | {"supported_share": 0.0}
    )
    assert not metrics.question_correct(
        {**wrong_action, "abstention": True, "declined": True}
    )
    assert not metrics.question_correct(
        {**right, "abstention": True, "declined": True, "contradicted": [0]}
    )
    assert not metrics.question_correct({**right, "raw_mail_cited": True})
    assert metrics.shows_raw_mail([{"origin": "email"}])
    assert not metrics.shows_raw_mail([{"kind": "report"}])
    pr = metrics.priority_results([wrong_action] + [right] * 0)
    assert pr["status"] == "fail"
    assert metrics.priority_results([])["status"] == "incomplete"


def test_advice_reference_freeze() -> None:
    good = {
        "question_id": "d1",
        "decision": True,
        "leading_driver": "late licensor approval",
        "first_action": "chase licensor approval",
        "alternatives": [{"rank": 1}, {"rank": 2}],
    }
    assert check_reference_freeze([good])["status"] == "pass"
    no_action = {**good, "first_action": None}
    assert check_reference_freeze([no_action])["status"] == "fail"
    tied = {**good, "alternatives": [{"rank": 1}, {"rank": 1}]}
    assert check_reference_freeze([tied])["status"] == "fail"
    assert check_reference_freeze([{**tied, "tie_rule": "fewest units"}])["status"] == "pass"
    unsure = {"question_id": "d2", "decision": True, "insufficient_evidence": {}}
    assert check_reference_freeze([unsure])["status"] == "fail"
    frozen = hashlib.sha256(
        json.dumps([good], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert check_reference_freeze([good], frozen)["status"] == "pass"
    relabelled = {**good, "first_action": "change supplier"}
    assert check_reference_freeze([relabelled], frozen)["status"] == "fail"


def test_reference_fallback_and_coverage() -> None:
    assert check_auditor("oracle-auditor", ["oracle-b4", "lead"])["status"] == "pass"
    assert check_auditor("oracle-b4", ["oracle-b4", "lead"])["status"] == "fail"
    assert check_auditor(None, ["lead"])["status"] == "incomplete"


def _history(n: int, cohort: str, proven: bool, **kw: Any) -> dict[str, Any]:
    return {
        "product_id": f"{cohort}{n}",
        "cohort": cohort,
        "reference_receipt": "proven" if proven else "unknown",
        "full_quantity": proven,
        "reconstructed_correctly": True,
        **kw,
    }


def _cohort(name: str, size: int, positives: int) -> list[dict[str, Any]]:
    rows = [_history(n, name, n < positives) for n in range(size - 1)]
    rows.append(_history(99, name, False, missing_receipt_control=True))
    return rows


def test_positive_delivery_quota() -> None:
    ok = metrics.delivery_quota(_cohort("pilot", 10, 8) + _cohort("fresh", 40, 32))
    assert ok["status"] == "pass" and ok["combined"] == 40
    # 7/10 pilot fails even with 40 overall.
    short = metrics.delivery_quota(_cohort("pilot", 10, 7) + _cohort("fresh", 40, 33))
    assert short["status"] == "fail"
    # 31/40 fresh fails.
    assert (
        metrics.delivery_quota(_cohort("pilot", 10, 9) + _cohort("fresh", 40, 31))[
            "status"
        ]
        == "fail"
    )
    # All unknowns earn nothing.
    unknown = metrics.delivery_quota(_cohort("pilot", 10, 0) + _cohort("fresh", 40, 0))
    assert unknown["status"] == "fail" and unknown["combined"] == 0
    # Duplicate product.
    dup = _cohort("pilot", 10, 8) + _cohort("fresh", 40, 32)
    dup[-2]["product_id"] = dup[0]["product_id"]
    assert metrics.delivery_quota(dup)["status"] == "fail"
    # Missing negative control.
    no_ctrl = _cohort("pilot", 10, 8) + _cohort("fresh", 40, 32)
    no_ctrl[9]["reconstructed_correctly"] = False
    assert metrics.delivery_quota(no_ctrl)["status"] == "fail"
    # A false completion fails the run.
    fc = _cohort("pilot", 10, 8) + _cohort("fresh", 40, 32)
    fc[5]["false_completion"] = True
    assert metrics.delivery_quota(fc)["status"] == "fail"


def test_acceptance_is_a_separate_decision() -> None:
    results = [_q(n, True, groups=["Design"]) for n in range(160)]
    manifest = {"partition": "unseen", "registered_groups": ["Design", "Logistics"]}
    report = acceptance_report(results, manifest, {"status": "pass", "reason": ""})
    # Logistics has no cases; priority has no denominator; delivery unknown.
    assert report["status"] == "incomplete"
    assert report["groups"]["Logistics"]["status"] == "incomplete"
    run = {
        "id": "r1",
        "mean_score": 0.9,
        "results": [{"error": None}],
        "models": {"acceptance": report},
    }
    verdict = decide(run, None)
    assert not verdict.passed and verdict.acceptance["status"] == "incomplete"
    assert decide({"mean_score": 0.3}, run).passed
    failing = acceptance_report(
        results, manifest, {"status": "fail", "reason": "changed"}
    )
    assert failing["status"] == "fail"


def test_replay_rejects_unmet_quotas_and_missing_rankable_exception() -> None:
    rows = [row for row in _inventory() if row["family_id"] != "hard"]
    manifest, sealed, replay = _sealed(rows)
    assert check_manifest(manifest, sealed, replay=replay)["status"] == "fail"
    manifest, _, replay = _sealed(_inventory())
    manifest["registered_groups"] = ["Logistics"]
    assert (
        "rankable exception"
        in check_manifest(manifest, manifest_digest(manifest), replay=replay)["reason"]
    )


def test_selection_without_replay_never_answers(monkeypatch) -> None:
    from brain.eval import run as runner

    manifest, sealed, _ = _sealed(_inventory())
    monkeypatch.setattr(runner, "load_questions", lambda: [{"id": "a"}])
    monkeypatch.setattr(runner, "load_selection", lambda: (manifest, sealed, None))
    with pytest.raises(EvalError, match="not yet replayed"):
        run_eval(object())


def test_frozen_references_and_actual_answer_grades(monkeypatch) -> None:
    from brain.eval import run as runner

    item = {
        "id": "d1",
        "decision": True,
        "partition": "unseen",
        "question": "What should we fix first?",
        "expected_points": ["approval late"],
        "expected_source_titles": [],
        "abstention": False,
    }
    ref = {
        "question_id": "d1",
        "decision": True,
        "leading_driver": "late approval",
        "first_action": "call approver",
    }
    history = {
        **_history(1, "fresh", True),
        "question_id": "d1",
        "expected_reconstruction": "Full receipt of ten units on line 42.",
    }
    manifest = {
        "auditor": "auditor",
        "implementers": ["builder"],
        "references": [ref],
        "histories": [history],
        "references_sha256": manifest_digest(
            {"references": [ref], "histories": [history]}
        ),
    }
    with pytest.raises(EvalError, match="independent auditor"):
        bind_references([item.copy()], [item], {**manifest, "auditor": "builder"})
    with pytest.raises(EvalError, match="frozen references"):
        bind_references(
            [item.copy()],
            [item],
            {**manifest, "references": [{**ref, "first_action": "ship"}]},
        )
    bind_references([item], [item], manifest)

    response = {
        "answer_md": "Actual answer [1].",
        "citations": [],
        "mode_used": "local",
    }
    monkeypatch.setattr(runner, "answer_question", lambda *a, **kw: response)
    monkeypatch.setattr(runner, "supported_sentence_share", lambda *a: 1.0)

    def post_grade(messages, settings):
        prompt = messages[0]["content"]
        assert response["answer_md"] in prompt
        if "For ranked judgments" in prompt:
            assert "call approver" in prompt and "ten units" in prompt
            grade = {"covered": [0, 1], "contradicted": [3], "missing": [2]}
        else:
            grade = {"covered": [0], "contradicted": [], "missing": []}
        return {"choices": [{"message": {"content": json.dumps(grade)}}]}

    monkeypatch.setattr(runner, "_post_chat", post_grade)
    result = evaluate_question(item, object(), {})
    assert result["driver_correct"] and result["first_action_correct"]
    assert not result["delivery_correct"] and result["delivery_false_completion"]
    report = acceptance_report([result], manifest, {"status": "pass"})
    assert report["delivery"]["combined"] == 0
    assert report["delivery"]["false_completion"] is True


def test_mail_detected_from_answer_citation_source(monkeypatch) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from brain.eval import run as runner

    class Connection:
        def execute(self, sql, args):
            assert "SELECT origin, kind FROM cmap.source" in sql
            assert str(args[0][0]) == "00000000-0000-4000-8000-00000000abcd"
            return SimpleNamespace(fetchall=lambda: [("email", "transcript")])

    pool = SimpleNamespace(connection=lambda: nullcontext(Connection()))
    monkeypatch.setattr(runner, "get_pool", lambda: pool)
    assert runner.cites_raw_mail(
        [{"source_id": "00000000-0000-4000-8000-00000000abcd"}]
    )


def test_combined_floor_and_supplements_cannot_rescue_core() -> None:
    pilot = [_q(n, n < 34, groups=[], partition="pilot") for n in range(40)]
    unseen = [
        _q(n, n >= 48, groups=["Design"] if n < 50 else [], partition="unseen")
        for n in range(40, 200)
    ]
    supplements = [
        _q(n, True, groups=["Design"], partition="supplement") for n in range(200, 270)
    ]
    report = acceptance_report(
        pilot + unseen + supplements,
        {"registered_groups": ["Design"]},
        {"status": "pass"},
    )
    assert report["pilot_total"]["status"] == report["unseen_total"]["status"] == "pass"
    assert report["total"]["correct"] == 186 and report["total"]["status"] == "fail"
    assert report["groups"]["Design"]["status"] == "pass"
    assert report["core_groups"]["Design"]["status"] == "fail"


def test_pilot_passes_with_diagnostic_groups() -> None:
    case_results = [_q(n, n < 34, groups=[], partition="pilot") for n in range(40)]
    histories = _cohort("pilot", 10, 8)
    for row in histories:
        row["question_id"] = row["product_id"]
        case_results.append(
            _q(
                row["product_id"],
                True,
                groups=[],
                partition="history",
                delivery_correct=True,
            )
        )
        case_results[-1]["question_id"] = row["question_id"]
    report = acceptance_report(
        case_results,
        {"partition": "pilot", "registered_groups": ["Design"], "histories": histories},
        {"status": "pass"},
    )
    assert report["groups"]["Design"]["status"] == "incomplete"
    assert report["priority"]["status"] == "incomplete"
    assert report["status"] == "pass"


def test_selection_cannot_be_marked_as_ordinary_baseline(monkeypatch) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from fastapi import HTTPException

    from brain.api import eval as eval_api
    from brain.eval import gate

    run_id = "00000000-0000-4000-8000-00000000abcd"

    class Connection:
        def execute(self, sql, params=()):
            if sql.startswith("UPDATE"):
                assert "NOT COALESCE(models ? 'acceptance', false)" in sql
                row = None
            elif "WHERE accepted" in sql:
                assert "NOT COALESCE(models ? 'acceptance', false)" in sql
                row = None
            else:
                row = (run_id, None, 0.8, [], {"acceptance": {"status": "pass"}})
            return SimpleNamespace(fetchone=lambda: row)

        def commit(self):
            pass

    pool = SimpleNamespace(connection=lambda: nullcontext(Connection()))
    monkeypatch.setattr(gate, "get_pool", lambda: pool)
    monkeypatch.setattr(eval_api, "get_pool", lambda: pool)
    assert gate.run_gate().passed
    with pytest.raises(HTTPException) as exc:
        eval_api.accept_run(run_id, None)
    assert exc.value.status_code == 404
