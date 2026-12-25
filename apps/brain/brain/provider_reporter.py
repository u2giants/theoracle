"""One background worker that saves provider outcomes over one connection.

The shared database login allows five connections. One thread and connection
per outcome broke that limit, and the pooler then retried the refused
connections for minutes (popcre/shared-db#8153). Callers only add to a bounded
queue; the worker sends batches, and whatever cannot be kept is counted.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import psycopg

logger = logging.getLogger(__name__)

QUEUE_SIZE = 1000
BATCH_SIZE = 50
MAX_RETRY_SECONDS = 60.0
FLUSH_SECONDS = 5.0
_LOG_INTERVAL_SECONDS = 60.0
# The connection failed, not the report: keep the batch and try again.
_RETRYABLE = (OSError, psycopg.OperationalError, psycopg.InterfaceError, psycopg.InternalError)


class ProviderReporter:
    """``send`` saves a batch and returns how many reports it saved."""

    def __init__(
        self,
        send: Callable[[list[Any]], int],
        *,
        queue_size: int = QUEUE_SIZE,
        batch_size: int = BATCH_SIZE,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._send = send
        self._queue_size = queue_size
        self._batch_size = batch_size
        self._sleep = sleep
        self._changed = threading.Condition()
        self._queue: deque[Any] = deque()
        self._in_flight = 0
        self._sent = self._failed = self._dropped = 0
        self._thread: threading.Thread | None = None
        self._next_log = float("-inf")

    def submit(self, item: Any) -> None:
        """Queue one report and return at once; a full queue drops its oldest."""
        with self._changed:
            if len(self._queue) >= self._queue_size:
                self._queue.popleft()
                self._dropped += 1
            self._queue.append(item)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="oracle-provider-observation", daemon=True,
                )
                self._thread.start()
            self._changed.notify_all()

    def stats(self) -> dict[str, int]:
        with self._changed:
            return {
                "queued": len(self._queue) + self._in_flight,
                "sent": self._sent,
                "failed": self._failed,
                "dropped": self._dropped,
            }

    def flush(self, timeout: float = FLUSH_SECONDS) -> bool:
        """Wait at most ``timeout`` seconds for the queue to empty."""
        with self._changed:
            done = self._changed.wait_for(
                lambda: not self._queue and not self._in_flight, timeout,
            )
        if not done:
            logger.warning("Provider reports not saved before the time limit: %s", self.stats())
        return done

    def _run(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._queue)
                batch = [
                    self._queue.popleft()
                    for _ in range(min(self._batch_size, len(self._queue)))
                ]
                self._in_flight = len(batch)
            self._deliver(batch)

    def _deliver(self, batch: list[Any]) -> None:
        delay = 1.0
        while True:
            try:
                self._settle(len(batch), self._send(batch))
                return
            except _RETRYABLE as exc:
                self._log(exc)
                self._sleep(delay)
                delay = min(delay * 2, MAX_RETRY_SECONDS)
            except Exception as exc:  # noqa: BLE001 - one bad report must not stop the worker
                if len(batch) == 1:
                    self._settle(1, 0, exc)
                    return
                # Find the bad report without losing the good ones beside it.
                for item in batch:
                    self._deliver([item])
                return

    def _settle(self, count: int, sent: int, exc: Exception | None = None) -> None:
        with self._changed:
            self._in_flight -= count
            self._sent += sent
            self._failed += count - sent
            self._changed.notify_all()
        self._log(exc)

    def _log(self, exc: Exception | None = None) -> None:
        """Totals at most once a minute; a warning when something went wrong."""
        now = time.monotonic()
        if now < self._next_log:
            return
        self._next_log = now + _LOG_INTERVAL_SECONDS
        if exc is None:
            logger.info("Provider reports: %s", self.stats())
        else:
            logger.warning(
                "Shared OpenRouter provider observation failed: %s; %s",
                type(exc).__name__, self.stats(),
            )
