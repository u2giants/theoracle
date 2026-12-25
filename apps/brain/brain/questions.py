"""A question in flight comes before background reading (#1920).

It gets its own database connections, and workers claim no new job until it
ends. The state lives in this process, so it cannot outlive it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

# Jobs never wait longer than this, however many questions overlap.
MAX_HOLD_S = 180.0
# A gap this short does not restart the limit: workers look every two seconds
# and would miss it, so back-to-back questions could hold them for good.
REST_S = 10.0
PAUSE_STEP_S = 0.5

_lock = threading.Lock()
_active = 0
_since = 0.0
_ended = float("-inf")


def pause_job_thread(max_s: float | None = None) -> float:
    """Hold a job thread while a question is answered (bounded, as above).

    Job threads are the ones named ``brain-*`` (``brain/__main__.py``). Every
    other thread, including all that a question starts, passes at once. The
    interview lane talks to a person, so it passes too. ``max_s`` shortens the
    wait further; the seconds waited are returned.
    """
    name = threading.current_thread().name
    if not name.startswith("brain-") or name.startswith("brain-worker-interview"):
        return 0.0
    started = time.monotonic()
    while jobs_should_wait():
        if max_s is not None and time.monotonic() - started >= max_s:
            break
        time.sleep(PAUSE_STEP_S)
    return time.monotonic() - started


@contextmanager
def answering() -> Iterator[None]:
    """Mark one person's question as in flight."""
    from brain.db import question_connections  # noqa: PLC0415 - db imports this module

    global _active, _since, _ended
    with _lock:
        if not _active and time.monotonic() - _ended > REST_S:
            _since = time.monotonic()
        _active += 1
    try:
        with question_connections():
            yield
    finally:
        with _lock:
            _active -= 1
            _ended = time.monotonic()


def jobs_should_wait() -> bool:
    with _lock:
        return _active > 0 and time.monotonic() - _since < MAX_HOLD_S
