"""The orphan sweep never waits behind the main worker's first job (#768)."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from brain import __main__ as entrypoint
from brain import worker


def test_sweep_runs_while_main_worker_is_busy(monkeypatch: Any) -> None:
    swept = threading.Event()
    stop = threading.Event()
    monkeypatch.setattr(worker, "ORPHAN_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(worker, "boot_time", lambda: "boot")
    busy = threading.Event()
    monkeypatch.setattr(
        worker, "requeue_orphans", lambda _at: busy.wait(2.0) and swept.set()
    )
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(
        worker,
        "claim_next_job",
        lambda *_a, **_k: {"id": 1, "kind": "intake_collect", "attempts": 1},
    )
    # The first job runs until the test ends, as a long whole-map job would.
    monkeypatch.setattr(worker, "run_handler", lambda _job: busy.set() or stop.wait(5.0))
    monkeypatch.setattr(worker, "record_result", lambda *_a, **_k: None)
    thread = threading.Thread(target=worker.run_worker, args=(stop,), daemon=True)
    thread.start()
    try:
        assert swept.wait(2.0), "sweep ran while the main worker held a job"
    finally:
        stop.set()
        thread.join(timeout=5.0)


def test_failed_sweep_is_retried_with_the_same_cutoff(monkeypatch: Any) -> None:
    """#1226: a database hiccup must not leave dead jobs running until a restart."""
    stop, swept, cutoffs = threading.Event(), threading.Event(), []

    def _requeue(cutoff: Any) -> int:
        assert not swept.is_set(), "rebuilds wait until the sweep succeeds"
        cutoffs.append(cutoff)
        if len(cutoffs) == 1:
            raise RuntimeError("database unavailable")
        stop.set()
        return 1

    monkeypatch.setattr(worker, "ORPHAN_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(worker, "_orphans_swept", swept)
    monkeypatch.setattr(worker, "requeue_orphans", _requeue)
    worker._sweep_orphans_after_grace(stop, "boot")
    assert cutoffs == ["boot", "boot"]
    assert swept.is_set()


def test_cutoff_is_read_before_any_worker_starts(monkeypatch: Any) -> None:
    """#1226: a cutoff read later could requeue a job this process is running."""
    events: list[Any] = []

    class _Thread:
        def __init__(self, *, target: Any, args: Any = (), **_k: Any) -> None:
            self.target, self.args = target, args

        def start(self) -> None:
            if self.target is entrypoint.run_worker:
                events.append(self.args[1:])

        def join(self, timeout: float | None = None) -> None: ...

    monkeypatch.setattr(entrypoint, "migrate", lambda: None)
    monkeypatch.setattr(
        entrypoint, "wait_for_boot_time", lambda _s: events.append("read") or "boot"
    )
    monkeypatch.setattr(entrypoint.uvicorn, "run", lambda *_a, **_k: None)
    monkeypatch.setattr(entrypoint.threading, "Thread", _Thread)
    entrypoint.main()
    assert events[:2] == ["read", (worker.MAIN_LANE, None, "boot")]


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
