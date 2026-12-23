"""A question in flight comes before background reading (#1920).

It gets its own database connections, and workers claim no new job until it
ends. The state lives in this process, so it cannot outlive it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from brain.db import question_connections

# Jobs never wait longer than this, however many questions overlap.
MAX_HOLD_S = 180.0

_lock = threading.Lock()
_active = 0
_since = 0.0


@contextmanager
def answering() -> Iterator[None]:
    """Mark one person's question as in flight."""
    global _active, _since
    with _lock:
        if not _active:
            _since = time.monotonic()
        _active += 1
    try:
        with question_connections():
            yield
    finally:
        with _lock:
            _active -= 1


def jobs_should_wait() -> bool:
    with _lock:
        return _active > 0 and time.monotonic() - _since < MAX_HOLD_S
