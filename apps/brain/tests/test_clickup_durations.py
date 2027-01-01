"""The employee answer uses measured ClickUp intervals and their own coverage."""

from contextvars import copy_context
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from brain.answer import calc
from brain.clickup_durations import clickup_duration_items

QUESTION = (
    "How long do open licensing tasks usually sit between concept submitted "
    "and concept approved, and how complete is that history?"
)


def _task(db, task, steps, *, status="custom", complete=True, hidden=False):
    from brain.intake.clickup_projection import _evidence_chunk

    source, chunk = _evidence_chunk(db, task, ["Synthetic status transition evidence"])
    db.execute(
        "UPDATE cmap.clickup_process_capture SET complete = %s, context = %s WHERE task_id = %s",
        (complete, Jsonb({"status": {"type": status}}), task),
    )
    if hidden:
        db.execute(
            "UPDATE cmap.source SET visibility_scope = 'quarantined' WHERE id = %s",
            (source,),
        )
    db.execute(
        "INSERT INTO cmap.process_object VALUES ('test', 'task', %s) ON CONFLICT DO NOTHING",
        (task,),
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index, (name, hour, uncertain) in enumerate(steps):
        event = db.execute(
            "INSERT INTO cmap.process_event (activity, occurred_at, origin, scope_key, source_id, "
            "chunk_id, external_event_key, attributes, quote) "
            "VALUES (%s, %s, 'clickup', 'test', %s, %s, %s, %s, 'Synthetic event') RETURNING id",
            (
                f"Licensing approval: concp {name}",
                start + timedelta(hours=hour),
                source,
                chunk,
                f"{task}:{index}",
                Jsonb(
                    {
                        "source_kind": "activity",
                        "timestamp_semantics": "exact",
                        "ordering_uncertain": uncertain,
                        "tied_timestamp": False,
                    }
                ),
            ),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.process_event_object (event_id, object_type, scope_key, object_key) "
            "VALUES (%s, 'task', 'test', %s)",
            (event, task),
        )
    return source


@pytest.fixture
def duration_sources(db):
    first = _task(
        db, "one", [("subm", 1, False), ("subm", 2, False), ("apprv", 6, False)]
    )
    second = _task(db, "two", [("subm", 1, False), ("apprv", 9, False)], complete=False)
    db.execute(
        "INSERT INTO cmap.clickup_task_event (event_key, task_id, kind, field, at, raw) "
        "VALUES ('recovery:two', 'two', 'history', 'status', now(), %s)",
        (Jsonb({"recovery": {"boundary_complete": False}}),),
    )
    db.execute("UPDATE cmap.clickup_process_capture SET complete = true WHERE task_id = 'two'")
    _task(db, "three", [("subm", 1, False), ("apprv", 6, True)], complete=None)
    _task(db, "four", [("subm", 1, False), ("apprv", 45, False)], status="closed")
    _task(db, "five", [("subm", 1, False), ("apprv", 55, False)], hidden=True)
    db.commit()
    return {first, second}


@pytest.mark.parametrize("mode", ["local", "global"])
def test_non_admin_answer_cites_clickup_durations(
    monkeypatch, user_headers, duration_sources, mode
):
    from brain.answer import answer as answer_mod
    from brain.api.deps import current_user

    monkeypatch.setattr(
        answer_mod,
        "embed_texts",
        lambda _, settings, _usage: [[1.0] * settings.brain_embed_dims],
    )
    monkeypatch.setattr(answer_mod, "_route_functions", lambda *_args: [])

    def respond(prompt, *_args):
        assert "Median concept submission-to-approval time: 6.0 hours" in prompt
        assert "Missing interval rate: 33.3% of 3 open licensing tasks" in prompt
        assert "Incomplete history rate: 33.3% of 3 open licensing tasks" in prompt
        assert "Incomplete history rate: 0.0% of 2 open licensing tasks with a usable interval" in prompt
        assert "establish no task creation boundary" in prompt
        finding = next(
            line for line in prompt.splitlines() if "]: Median concept" in line
        )
        return {
            "answer_md": finding.split("]: ", 1)[1],
            "citations": [],
            "unknowns": [],
        }

    monkeypatch.setattr(answer_mod, "_ask", respond)
    employee = current_user(user_headers["x-brain-token"], user_headers["x-user-id"])
    result = answer_mod.answer_question(QUESTION, mode, employee_id=employee.employee_id)
    assert "6.0 hours" in result["answer_md"]
    assert calc.CALC_TAG in result["answer_md"]
    assert result["citations"] == []


@pytest.mark.parametrize(
    "question",
    [
        "Who approves concepts?",
        "How long from concept submission to approval for closed ClickUp tasks?",
        "Compare the duration from concept submission to approval for open and closed tasks.",
    ],
)
def test_unsupported_question_skips_query(monkeypatch, question):
    def unexpected():
        pytest.fail("An unsupported question should not query ClickUp timings")

    monkeypatch.setattr("brain.clickup_durations.get_pool", unexpected)
    assert clickup_duration_items(question) == ([], [])


@pytest.mark.parametrize("statistic", ["90th percentile", "p90"])
def test_percentile_question_uses_the_calculation(monkeypatch, statistic):
    class Asked(Exception):
        pass

    def asked():
        raise Asked

    monkeypatch.setattr("brain.clickup_durations.get_pool", asked)
    with pytest.raises(Asked):
        clickup_duration_items(
            f"What is the {statistic} from concept submission to approval?"
        )


def test_duration_pairs_keep_the_open_filter_separate_from_visibility(duration_sources):
    open_findings, _ = clickup_duration_items(QUESTION)
    all_findings, _ = clickup_duration_items(QUESTION.replace("open licensing", "licensing"))

    assert "6.0 hours across 2 open licensing tasks" in open_findings[0]
    assert "8.0 hours across 3 licensing tasks" in all_findings[0]


def test_duration_uses_submission_outside_event_cutoff(db, monkeypatch):
    _task(db, "long", [("subm", 1, False), ("apprv", 31, False)])
    _task(db, "short", [("subm", 2, False), ("apprv", 3, False)])
    db.commit()
    monkeypatch.setattr("brain.clickup_durations._EVENT_LIMIT", 3)

    findings, _ = clickup_duration_items(QUESTION)

    assert "15.5 hours across 2 open licensing tasks" in findings[0]
    # C1: the delay report also carries a verified 90th percentile and missingness.
    assert any("90th percentile concept submission-to-approval time: 27.1 hours across 2 open licensing tasks" in f for f in findings)
    assert any("Missing interval rate: 0.0% of 2 open licensing tasks" in f for f in findings)


def test_average_duration_uses_arithmetic_mean(db):
    for hours in (1, 2, 30):
        _task(db, f"interval-{hours}", [("subm", 0, False), ("apprv", hours, False)])
    db.commit()

    findings, _ = clickup_duration_items("What is the average time from concept submission to approval?")

    assert "Arithmetic mean concept submission-to-approval time: 11.0 hours" in findings[0]


def test_duration_calculations_require_current_inputs(monkeypatch):
    from brain import clickup_durations

    rows = [(f"task-{i}", 6.0, f"source-{i}", False, i) for i in range(5)]
    monkeypatch.setattr(clickup_durations, "_duration_rows", lambda _open: list(rows))
    calc.reset()
    findings, evidence = copy_context().run(clickup_duration_items, QUESTION)
    assert evidence == [None] * len(findings)
    claim = findings[0].split("]: ", 1)[1]
    (calculation_id,) = calc.CALC_MARKER.findall(claim)
    calculation = calc.registered()[calculation_id]
    assert calc.check_computed_claim(claim, calculation, lambda ids: ids) is None
    assert calc.check_computed_claim(
        claim, calculation, lambda ids: ids - {"source-4"}
    ) is not None

    rows[-1] = ("task-4", 6.0, "source-4", False, 100)
    assert calc.check_computed_claim(claim, calculation, lambda ids: ids) is not None
    rows.pop()
    assert calc.check_computed_claim(claim, calculation, lambda ids: ids) is not None


def test_duration_rechecks_corrected_and_withdrawn_events(db):
    source = _task(db, "revised", [("subm", 1, False), ("apprv", 7, False)])
    db.commit()
    calc.reset()
    findings, _ = clickup_duration_items(QUESTION)
    claim = findings[0].split("]: ", 1)[1]
    (calculation_id,) = calc.CALC_MARKER.findall(claim)
    calculation = calc.registered()[calculation_id]
    visible = calc.visible_source_ids()
    assert calc.check_computed_claim(claim, calculation, visible) is None

    # The duration has stayed the same, but both timestamps were corrected.
    db.execute(
        "UPDATE cmap.process_event SET occurred_at = occurred_at + interval '1 hour' "
        "WHERE source_id = %s",
        (source,),
    )
    db.commit()
    assert visible({source}) == {source}
    assert calc.check_computed_claim(claim, calculation, visible) is not None

    findings, _ = clickup_duration_items(QUESTION)
    claim = findings[0].split("]: ", 1)[1]
    (calculation_id,) = calc.CALC_MARKER.findall(claim)
    calculation = calc.registered()[calculation_id]
    assert calc.check_computed_claim(claim, calculation, visible) is None
    db.execute(
        "UPDATE cmap.process_event SET retracted_at = now() WHERE external_event_key = 'revised:0'"
    )
    db.commit()
    assert visible({source}) == {source}
    assert calc.check_computed_claim(claim, calculation, visible) is not None
