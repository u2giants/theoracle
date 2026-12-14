"""Worker retry bounds (#768 Step 1.2): no retry hold may exceed 30 minutes."""

from __future__ import annotations

from typing import Any

import pytest

from brain import worker


def test_retry_backoff_never_exceeds_1800_seconds(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert worker.retry_delay_seconds(1) == 300
    assert worker.retry_delay_seconds(2) == 1200
    assert all(worker.retry_delay_seconds(n) <= 1800 for n in range(1, 30))
    # Even if MAX_ATTEMPTS is raised later, the SQL clamp holds the line.
    monkeypatch.setattr(worker, "MAX_ATTEMPTS", 10)
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, started_at) "
        "VALUES ('evaluate', '{}'::jsonb, 'running', 6, now()) RETURNING id"
    ).fetchone()[0]
    db.commit()
    assert worker.finish_job(job_id, "boom") == "queued"
    wait = db.execute(
        "SELECT extract(epoch FROM run_after - now()) FROM cmap.job WHERE id = %s",
        (job_id,),
    ).fetchone()[0]
    db.commit()
    assert 0 < wait <= 1800


def test_record_result_recovers_a_failed_write(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def finish(job_id: str, error: str | None) -> str:
        calls.append((job_id, error))
        if len(calls) == 1:
            raise RuntimeError("connection reset")
        return "done"

    monkeypatch.setattr(worker, "finish_job", finish)
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    assert worker.record_result("job", None) == "done"
    assert calls == [("job", None), ("job", None)]
