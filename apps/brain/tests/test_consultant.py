"""#520: the daily consultant pass runs every step and never hides a failure."""

from __future__ import annotations

from typing import Any

import pytest

from brain import consultant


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
