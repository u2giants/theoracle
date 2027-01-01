"""Worker retry bounds (#768 Step 1.2): no retry hold may exceed 30 minutes."""

from __future__ import annotations

from typing import Any

import pytest

from brain import worker


def test_retry_backoff_never_exceeds_1800_seconds(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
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


@pytest.mark.parametrize("kind", ["project", "communities", "contradictions", "order_history_sync"])
def test_retired_jobs_have_no_worker_handler(kind: str) -> None:
    assert kind not in worker.HANDLERS
