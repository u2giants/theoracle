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
