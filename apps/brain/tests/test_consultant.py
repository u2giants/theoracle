"""#520: the daily consultant pass runs every step and never hides a failure."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest

from brain import consultant
from brain.config import Settings


def test_frozen_refresh_runs_only_active_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        consultant, "get_settings", lambda: Settings(brain_legacy_graphrag_frozen=True),
    )
    steps = {name: Mock() for name, _ in consultant.STEPS}
    steps["custom"] = Mock()
    monkeypatch.setattr(consultant, "STEPS", tuple(steps.items()))

    consultant.handle_consultant_refresh({})

    assert {name for name, step in steps.items() if step.called} == {
        "late_samples", "follow_up", "unanswered", "custom",
    }


def test_failed_step_does_not_stop_the_others_and_fails_the_job(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise ValueError("no model")

    monkeypatch.setattr(consultant, "STEPS", (("first", broken), ("second", lambda: {"n": 3})))
    assert consultant.maybe_queue_consultant_refresh() is True
    assert consultant.maybe_queue_consultant_refresh() is False
    job_id = db.execute("SELECT id FROM cmap.job WHERE kind = 'consultant_refresh'").fetchone()[0]
    with pytest.raises(RuntimeError, match="first"):
        consultant.handle_consultant_refresh({"id": job_id})
    db.rollback()
    stats = db.execute("SELECT payload->'stats' FROM cmap.job WHERE id = %s", (job_id,)).fetchone()[0]
    assert stats == {"first": {"error": "no model"}, "second": {"n": 3}}
    db.execute("UPDATE cmap.job SET state = 'done', created_at = now() - interval '25 hours'")
    db.commit()
    assert consultant.maybe_queue_consultant_refresh() is True


def test_retry_runs_only_the_steps_that_failed(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def broken() -> None:
        ran.append("broken")
        raise ValueError("no model")

    monkeypatch.setattr(consultant, "STEPS", (
        ("paid", lambda: ran.append("paid")), ("broken", broken),
        ("last", lambda: ran.append("last")),
    ))
    consultant.maybe_queue_consultant_refresh()
    for _ in range(2):
        db.rollback()
        job_id, payload = db.execute("SELECT id, payload FROM cmap.job").fetchone()
        with pytest.raises(RuntimeError, match="broken"):
            consultant.handle_consultant_refresh({"id": job_id, "payload": payload})
    assert ran == ["paid", "broken", "last", "broken"]


def test_worker_schedules_and_handles_the_daily_pass(db: Any) -> None:
    from brain import worker

    assert worker.HANDLERS["consultant_refresh"] is consultant.handle_consultant_refresh
    assert "consultant_refresh" in worker.scheduled_worker_kinds(4)
    worker._run_main_schedules()
    db.rollback()
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'consultant_refresh' AND state = 'queued'"
    ).fetchone() == (1,)


@pytest.mark.parametrize(
    ("read", "waiting", "others_run", "queued"),
    [(5, 3, False, 1), (5, 0, True, 0), (0, 3, True, 0)],
)
def test_unread_processes_come_first_and_the_next_run_follows_soon(
    db: Any, monkeypatch: pytest.MonkeyPatch, read: int, waiting: int, others_run: bool, queued: int
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(consultant, "STEPS", (
        ("flows", lambda: {"read": read, "waiting": waiting}), ("gaps", lambda: ran.append("gaps")),
    ))
    consultant.handle_consultant_refresh({})
    assert bool(ran) is others_run
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'consultant_refresh' "
        "AND run_after BETWEEN now() + interval '4 minutes' AND now() + interval '6 minutes'"
    ).fetchone() == (queued,)


def test_a_long_reading_run_continues_even_with_nothing_counted_as_waiting(db: Any) -> None:
    done = {"read": 5, "waiting": 0}
    assert consultant._reading_continues(done, consultant.RUN_SECONDS / 2 - 1) is False
    assert consultant._reading_continues(done, consultant.RUN_SECONDS / 2 + 1) is True
