"""Which brain process runs a job, and whether that process still lives (#520 H5).

Every process that runs jobs writes its id to ``cmap.worker_process`` twice a
minute, and a job keeps the id of the process that claimed it. A job goes back
on the queue only once its process has been silent, so a second copy of the
brain never takes a job the first one is still running.
"""

from __future__ import annotations

import logging
import threading
import time
from uuid import UUID, uuid4

from brain.db import get_pool, page_connections

logger = logging.getLogger(__name__)

PROCESS_ID: UUID = uuid4()
BEAT_SECONDS = 30.0
# Four missed beats. Shorter than the worker's wait after a start, so the first
# sweep already finds the jobs of the process this one replaced.
SILENT_SECONDS = 120.0

_steady_since: float | None = None


def claimant() -> UUID | None:
    """The id to write on a job claimed now; None while no beat has arrived."""
    return PROCESS_ID if _steady_since is not None else None


def can_judge_others() -> bool:
    """Whether silence of another process means anything.

    After a database outage every process looks silent until it has written
    again, so only one that has been writing without a gap may judge.
    """
    return _steady_since is not None and time.monotonic() - _steady_since >= SILENT_SECONDS


def beat() -> None:
    """Write one sign of life. The jobs' own connections may all be busy or paused."""
    global _steady_since
    try:
        with page_connections(), get_pool().connection(timeout=10) as conn:
            conn.execute(
                "INSERT INTO cmap.worker_process (id) VALUES (%s) "
                "ON CONFLICT (id) DO UPDATE SET seen_at = now()",
                (PROCESS_ID,),
            )
            conn.commit()
    except Exception as exc:
        _steady_since = None
        logger.warning("sign of life not written: %s", exc)
        return
    if _steady_since is None:
        _steady_since = time.monotonic()


def run(stop: threading.Event) -> None:
    """Beat until ``stop`` is set."""
    global _steady_since
    while not stop.is_set():
        beat()
        stop.wait(BEAT_SECONDS)
    _steady_since = None
