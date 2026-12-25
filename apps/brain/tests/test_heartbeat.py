"""A second copy of the brain never takes a job the first one still runs (#520 H5)."""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from brain import heartbeat, worker
from brain.worker import boot_time, requeue_orphans


def test_live_sibling_jobs_not_requeued(db: Any, monkeypatch: Any) -> None:
    db.execute("DELETE FROM cmap.job")
    live, silent, gone = uuid4(), uuid4(), uuid4()
    db.execute(
        "INSERT INTO cmap.worker_process (id, seen_at) "
        "VALUES (%s, now()), (%s, now() - interval '3 minutes')",
        (live, silent),
    )
    owners = {"live": live, "silent": silent, "gone": gone, "own": heartbeat.PROCESS_ID}
    jobs = {
        db.execute(
            "INSERT INTO cmap.job (kind, payload, state, started_at, worker_id) "
            "VALUES ('relations', '{}', 'running', now() - interval '1 hour', %s) RETURNING id",
            (process,),
        ).fetchone()[0]: name
        for name, process in owners.items()
    }
    # Claimed by a process that has yet to write its first sign of life.
    new = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at, worker_id) "
        "VALUES ('relations', '{}', 'running', now() - interval '1 minute', %s) RETURNING id",
        (uuid4(),),
    ).fetchone()[0]
    jobs[new] = "just started"
    db.commit()

    # Just back from a database outage: the others had no chance to write yet.
    monkeypatch.setattr(heartbeat, "_steady_since", time.monotonic())
    assert requeue_orphans(boot_time()) == 0

    monkeypatch.setattr(
        heartbeat, "_steady_since", time.monotonic() - heartbeat.SILENT_SECONDS - 1
    )
    assert requeue_orphans(boot_time()) == 2
    still = db.execute("SELECT id FROM cmap.job WHERE state = 'running'").fetchall()
    assert {jobs[job] for (job,) in still} == {"live", "own", "just started"}

    # A process that dies later is found by a later sweep.
    db.execute(
        "UPDATE cmap.worker_process SET seen_at = now() - interval '3 minutes' WHERE id = %s",
        (live,),
    )
    db.commit()
    assert requeue_orphans(boot_time()) == 1


def test_a_claimed_job_names_its_process(db: Any, monkeypatch: Any) -> None:
    db.execute("DELETE FROM cmap.job")
    db.execute("INSERT INTO cmap.job (kind, payload) VALUES ('project', '{}')")
    db.commit()
    monkeypatch.setattr(heartbeat, "_steady_since", None)
    # Also before the first sign of life is written.
    assert worker.claim_next_job()
    assert db.execute("SELECT worker_id FROM cmap.job").fetchall() == [(heartbeat.PROCESS_ID,)]
    heartbeat.beat()
    assert db.execute(
        "SELECT seen_at > now() - interval '1 minute' FROM cmap.worker_process WHERE id = %s",
        (heartbeat.PROCESS_ID,),
    ).fetchone() == (True,)


def test_a_failed_beat_stops_judging_others(monkeypatch: Any) -> None:
    def no_database() -> Any:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(heartbeat, "_steady_since", 0.0)
    monkeypatch.setattr(heartbeat, "get_pool", no_database)
    heartbeat.beat()
    assert not heartbeat.can_judge_others()


def test_silence_is_noticed_before_the_first_sweep() -> None:
    assert heartbeat.BEAT_SECONDS * 3 < heartbeat.SILENT_SECONDS < worker.ORPHAN_GRACE_SECONDS
