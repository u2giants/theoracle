"""The orphan sweep never waits behind the main worker's first job (#768)."""

from __future__ import annotations

import threading
from typing import Any
from unittest.mock import Mock, call

from brain import __main__ as entrypoint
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


def test_sweep_retries_with_original_cutoff(monkeypatch: Any) -> None:
    stop = Mock(spec=threading.Event)
    stop.wait.return_value = False
    stop.is_set.side_effect = [False, False, False, True]
    requeue = Mock(side_effect=[RuntimeError("database unavailable"), 1])
    monkeypatch.setattr(worker, "requeue_orphans", requeue)
    cutoff = object()

    worker._sweep_orphans_after_grace(stop, cutoff)

    assert requeue.call_args_list == [call(cutoff), call(cutoff)]
    assert stop.wait.call_args_list == [
        call(worker.ORPHAN_GRACE_SECONDS),
        call(worker.POLL_SECONDS),
    ]


def test_startup_captures_cutoff_before_any_worker_starts(monkeypatch: Any) -> None:
    startup = Mock()
    cutoff = object()
    startup.capture.return_value = cutoff
    monkeypatch.setattr(entrypoint, "wait_for_boot_time", startup.capture)
    monkeypatch.setattr(entrypoint, "migrate", Mock())
    monkeypatch.setattr(entrypoint.uvicorn, "run", Mock())
    monkeypatch.setattr(
        entrypoint,
        "get_settings",
        Mock(
            return_value=Mock(
                brain_interview_lane_enabled=True,
                brain_intake_collect_enabled=False,
                brain_main_readers=1,
                brain_relations_workers=1,
            )
        ),
    )
    monkeypatch.setattr(entrypoint.threading, "Thread", startup.thread)

    entrypoint.main()

    main_thread = startup.thread.call_args_list[0]
    assert main_thread.kwargs["kwargs"] == {"booted_at": cutoff}
    assert startup.mock_calls[0] == call.capture(main_thread.kwargs["args"][0])
    assert startup.thread.return_value.start.call_count == 5
