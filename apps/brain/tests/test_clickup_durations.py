"""The employee answer uses measured ClickUp intervals and their own coverage."""

from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from brain.answer import answer as answer_mod
from brain.clickup_durations import clickup_duration_items
from brain.intake.clickup_projection import _evidence_chunk

QUESTION = (
    "How long do open licensing tasks usually sit between concept submitted "
    "and concept approved, and how complete is that history?"
)


def _task(db, task, steps, *, status="custom", complete=True, hidden=False):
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
    second = _task(db, "two", [("subm", 1, False), ("apprv", 9, False)])
    db.execute(
        "INSERT INTO cmap.clickup_task_event (event_key, task_id, kind, field, at, raw) "
        "VALUES ('recovery:two', 'two', 'history', 'status', now(), %s)",
        (Jsonb({"recovery": {"boundary_complete": False}}),),
    )
    _task(db, "three", [("subm", 1, False), ("apprv", 6, True)], complete=None)
    _task(db, "four", [("subm", 1, False), ("apprv", 45, False)], status="closed")
    _task(db, "five", [("subm", 1, False), ("apprv", 55, False)], hidden=True)
    db.commit()
    return {first, second}


@pytest.mark.parametrize("mode", ["local", "global"])
def test_non_admin_answer_cites_clickup_durations(
    monkeypatch, client, user_headers, duration_sources, mode
):
    monkeypatch.setattr(
        answer_mod,
        "embed_texts",
        lambda _, settings, _usage: [[1.0] * settings.brain_embed_dims],
    )
    monkeypatch.setattr(answer_mod, "_route_functions", lambda *_args: [])

    def respond(prompt, *_args):
        assert "2 of 3 had a usable submission-to-approval interval" in prompt
        assert "Median observed elapsed time: 6.0 hours" in prompt
        assert "2 of 3 histories (66.7%)" in prompt
        assert "1 of 2 measured tasks (50.0%)" in prompt
        assert "establish no task creation boundary" in prompt
        source = next(iter(duration_sources))
        assert source in prompt
        finding = next(
            line for line in prompt.splitlines() if line.startswith("ClickUp timing:")
        )
        return {
            "answer_md": "Median observed elapsed time was 6.0 hours [1].",
            "citations": [
                {"source_id": source, "finding": finding.split(" (sources: ")[0]}
            ],
            "unknowns": [],
        }

    monkeypatch.setattr(answer_mod, "_ask", respond)
    monkeypatch.setattr(answer_mod, "_verify_support", lambda result, *_args: result)
    response = client.post(
        "/answer", headers=user_headers, json={"question": QUESTION, "mode": mode}
    )
    assert response.status_code == 200
    result = response.json()
    assert "[1]" in result["answer_md"]
    assert result["citations"][0]["source_id"] in duration_sources
    assert "Median observed elapsed time: 6.0 hours" in result["citations"][0]["quote"]


def test_unrelated_question_skips_query(monkeypatch):
    def unexpected():
        pytest.fail("An unrelated question should not query ClickUp timings")

    monkeypatch.setattr("brain.clickup_durations.get_pool", unexpected)
    assert clickup_duration_items("Who approves concepts?") == ([], [])


def test_duration_pairs_keep_the_open_filter_separate_from_visibility(duration_sources):
    open_findings, _ = clickup_duration_items(QUESTION)
    all_findings, _ = clickup_duration_items(QUESTION.replace("open licensing", "licensing"))

    assert "2 of 3 had a usable submission-to-approval interval" in open_findings[0]
    assert "Median observed elapsed time: 6.0 hours" in open_findings[0]
    assert "3 of 4 had a usable submission-to-approval interval" in all_findings[0]
    assert "Median observed elapsed time: 8.0 hours" in all_findings[0]
