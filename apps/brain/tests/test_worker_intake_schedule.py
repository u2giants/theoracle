"""The delta-collection lane queues its own 30-minute run (#768).

On the main worker the schedule only ran between jobs, so long whole-map jobs
stretched the cadence and failed the 24-hour clean-collection check.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from brain import worker
from brain.db import INTAKE_LANE, MAIN_LANE


def _run_lane(monkeypatch: Any, lane: str) -> int:
    calls: list[int] = []
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(worker, "SCHEDULE_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(worker, "ORPHAN_GRACE_SECONDS", 3600.0)
    monkeypatch.setattr(worker, "boot_time", lambda: None)
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(worker, "claim_next_job", lambda *_a, **_k: None)
    monkeypatch.setattr(worker, "maybe_queue_intake_collect", lambda: calls.append(1))
    for name in dir(worker):
        if name.startswith("maybe_queue_") and name != "maybe_queue_intake_collect":
            monkeypatch.setattr(worker, name, lambda *_a, **_k: None)
    monkeypatch.setattr(worker, "close_stale_threads", lambda *_a, **_k: None)
    monkeypatch.setattr(
        worker.conversation_mod, "sweep_conversations", lambda *_a, **_k: None
    )
    stop = threading.Event()
    thread = threading.Thread(target=worker.run_worker, args=(stop, lane), daemon=True)
    thread.start()
    time.sleep(0.2)
    stop.set()
    thread.join(timeout=5.0)
    return len(calls)


def test_intake_lane_schedules_delta_collection(monkeypatch: Any) -> None:
    assert _run_lane(monkeypatch, INTAKE_LANE) > 0


def test_main_lane_no_longer_schedules_delta_collection(monkeypatch: Any) -> None:
    assert _run_lane(monkeypatch, MAIN_LANE) == 0
