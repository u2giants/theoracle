"""The orphan sweep never waits behind the main worker's first job (#768)."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from brain import worker


def test_sweep_runs_while_main_worker_is_busy(monkeypatch: Any) -> None:
    swept = threading.Event()
    stop = threading.Event()
    monkeypatch.setattr(worker, "ORPHAN_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(worker, "boot_time", lambda: "boot")
    monkeypatch.setattr(worker, "requeue_orphans", lambda _at: swept.set() or 0)
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(
        worker,
        "claim_next_job",
        lambda *_a, **_k: {"id": 1, "kind": "intake_collect", "attempts": 1},
    )
    # The first job runs until the test ends, as a long whole-map job would.
    monkeypatch.setattr(worker, "run_handler", lambda _job: stop.wait(5.0))
    monkeypatch.setattr(worker, "record_result", lambda *_a, **_k: None)
    thread = threading.Thread(target=worker.run_worker, args=(stop,), daemon=True)
    thread.start()
    try:
        assert swept.wait(2.0), "sweep ran while the main worker held a job"
    finally:
        stop.set()
        thread.join(timeout=5.0)


def test_rebuild_worker_waits_for_the_start_up_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swept, claimed, stop = threading.Event(), threading.Event(), threading.Event()
    monkeypatch.setattr(worker, "_orphans_swept", swept)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(worker, "jobs_should_wait", lambda: False)
    monkeypatch.setattr(worker, "claim_next_job", lambda *a, **k: claimed.set())
    thread = threading.Thread(
        target=worker.run_worker,
        args=(stop, worker.MAIN_LANE, worker.WHOLE_MAP_KINDS),
        daemon=True,
    )
    thread.start()
    try:
        assert not claimed.wait(0.2)
        swept.set()
        assert claimed.wait(5)
    finally:
        stop.set()
        thread.join(5)
