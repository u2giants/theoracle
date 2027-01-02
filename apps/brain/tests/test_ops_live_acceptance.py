"""Exercise the five acceptance suites and the golden/latency failure gates."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from test_ops_isolation import ops_dsn as ops_dsn

from ops.eval import live_acceptance
from ops.eval.live_acceptance import Answer, GoldenCase, Question, run_acceptance


@pytest.fixture
def pack() -> tuple[list[GoldenCase], dict[Question, Answer]]:
    employee = uuid4()
    scenarios = [
        ("not_known", "Is the unlinked Sample late?", "en-US", "not known"),
        ("slack_multi_hop", "Which Sales order misses the Delivery Order (D.O.) window?",
         "en-US", "Only SO-2 misses the window"),
        ("stuck_sample", "Which stage delayed the Sample?", "en-US", "Factory Sample is late"),
        ("stuck_approval", "Which PPS approval is still open?", "en-US", "PPS approval is open"),
        ("mandarin_lexical", "哪一个样品延期了？", "zh-CN", "第二个样品延期"),
        ("mandarin_semantic", "生产前的批准还在等谁？", "zh-CN", "工厂在等待批准"),
    ]
    cases = []
    answers = {}
    for index in range(50):
        category, question, locale, expected = scenarios[index % len(scenarios)]
        unknown = category == "not_known"
        item = Question(f"{question} ({index})", locale, employee)
        citations = () if unknown else (f"synthetic-record-{index}",)
        # Late samples asks which step took too long. The unlinked Sample
        # excludes an attribution even when there is a plausible factory match.
        cases.append(GoldenCase(
            item, category, (expected,), ("unverified factory", "[DISPUTED]"),
            citations, legacy_correct=index < 40, not_known=unknown,
        ))
        answers[item] = Answer(expected, citations, unknown, 0)
    return cases, answers


def _scenarios(answers: dict[Question, Answer], stale_at: str = "") -> live_acceptance.ScenarioFn:
    @contextmanager
    def scenario(name: str) -> Iterator[Callable[[str], GoldenCase]]:
        question = Question(name, "en-US", uuid4())
        original = Answer("Six days", ("source",), False, 0)

        def advance(step: str) -> GoldenCase:
            expected = original
            forbidden: tuple[str, ...] = ()
            if step in ("known_after_edit", "corrected"):
                expected = Answer("Two days", ("updated",), False, 0)
                forbidden = ("Six days",)
            elif step in ("rights_changed_in_flight", "last_copy_removed"):
                expected = Answer("Not known", (), True, 0)
                forbidden = ("Six days",)
            answers[question] = original if step == stale_at else expected
            if step == stale_at == "replay":
                answers[question] = replace(original, citation_ids=("source", "source"))
            return GoldenCase(question, name, (expected.text,), forbidden, expected.citation_ids,
                              legacy_correct=False, not_known=expected.not_known)

        yield advance

    return scenario


@pytest.mark.parametrize(("name", "step"), [
    ("duplicate_message_replay", "replay"),
    ("bitemporal_historical_edit", "known_after_edit"),
    ("human_correction", "corrected"),
    ("last_copy_and_rights_change", "rights_changed_in_flight"),
    ("last_copy_and_rights_change", "last_copy_removed"),
])
def test_live_scenario_rejects_stale_answers(name: str, step: str) -> None:
    answers: dict[Question, Answer] = {}
    assert not live_acceptance._live_scenario(name, _scenarios(answers, step), answers.__getitem__)


@pytest.mark.parametrize("name", live_acceptance._STEPS)
def test_live_scenario_calls_candidate_at_each_step(name: str) -> None:
    answers: dict[Question, Answer] = {}
    calls = []

    def answer(question: Question) -> Answer:
        calls.append(question)
        return answers[question]

    assert live_acceptance._live_scenario(name, _scenarios(answers), answer)
    assert len(calls) == len(live_acceptance._STEPS[name])


def test_all_five_suites(
    ops_dsn: str, pack: tuple[list[GoldenCase], dict[Question, Answer]],
) -> None:
    cases, answers = pack
    results = run_acceptance(ops_dsn, cases, answers.__getitem__, _scenarios(answers))
    assert len(results) == 5
    assert all(result.passed for result in results), results
    assert results[0].metrics["correct"] == 50
    assert results[0].metrics["unauthorized_disclosures"] == 0


@pytest.mark.parametrize("failure", ["latency", "margin", "citation", "privacy", "baseline", "coverage"])
def test_golden_gate_rejects_failures(
    pack: tuple[list[GoldenCase], dict[Question, Answer]],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    cases, answers = pack
    if failure == "latency":
        observations = iter(value for i in range(50) for value in (i * 10, i * 10 + 8.1))
        monkeypatch.setattr(live_acceptance, "monotonic", lambda: next(observations))
    elif failure == "margin":
        question = cases[0].question
        answers[question] = replace(answers[question], text="unverified factory", not_known=False)
    elif failure == "citation":
        question = cases[1].question
        answers[question] = replace(answers[question], citation_ids=("unrelated",))
    elif failure == "privacy":
        question = cases[1].question
        answers[question] = replace(answers[question], unauthorized_disclosures=1)
    elif failure == "baseline":
        cases = [replace(case, legacy_correct=True) for case in cases]
    else:
        cases = [replace(case, category="other") if case.category == "mandarin_semantic" else case
                 for case in cases]
    assert not live_acceptance._golden(cases, answers.__getitem__).passed
