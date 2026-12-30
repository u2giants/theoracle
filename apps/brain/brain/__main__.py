"""Run the API and the worker loop in one process."""

from __future__ import annotations

import logging
import sys
import threading
from types import FrameType

import uvicorn

from brain import kept_log
from brain.config import get_settings
from brain.db import (
    INTAKE_BACKFILL_LANE,
    INTAKE_LANE,
    INTERVIEW_LANE,
    MAIN_LANE,
    end_job_reads,
)
from brain.entity_vector import run_backfill as run_entity_vector_backfill
from brain.main import app
from brain.migrate import after_start_up, migrate
from brain.passage_index import keep_signatures_cached, run_backfill
from brain.worker import (
    CLASSIFY_READER_KINDS,
    FRESH_READER_KINDS,
    LINKER_KINDS,
    READER_KINDS,
    WHOLE_MAP_KINDS,
    is_draining,
    relations_worker_kinds,
    run_worker,
    scheduled_worker_kinds,
    wait_for_boot_time,
)

HOST = "0.0.0.0"
PORT = 8000


def _reader_kinds(n: int) -> tuple[str, ...]:
    """Reader 0 reads new sources; odd readers read first, even ones classify first."""
    if n == 0:
        return FRESH_READER_KINDS
    return READER_KINDS if n % 2 else CLASSIFY_READER_KINDS


def _warm_searches() -> None:
    """Load what the first question reads; a failure never stops the start (#1920)."""
    try:
        keep_signatures_cached()
    except Exception as exc:
        logging.getLogger(__name__).warning("start-up warm-up failed: %s", exc)


class _Server(uvicorn.Server):
    """uvicorn, ending the jobs' statements the moment the stop signal arrives."""

    def __init__(self, config: uvicorn.Config, stop: threading.Event) -> None:
        super().__init__(config)
        self.stop = stop

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # Here, not after serving: uvicorn first waits for the open requests (#1920).
        self.stop.set()
        # Not a daemon: the process does not end before the cancel is sent.
        threading.Thread(target=end_job_reads, name="stop-reads").start()
        super().handle_exit(sig, frame)


def _serve(stop: threading.Event) -> None:
    # No log setup of its own, so a failed request reaches the kept log too (#2601).
    server = _Server(uvicorn.Config(app, host=HOST, port=PORT, log_config=None), stop)
    server.run()
    if not server.started:
        sys.exit(3)  # as ``uvicorn.run`` does


def main() -> None:
    """Apply the schema, start the worker thread, then serve HTTP.

    The schema files are idempotent and are applied before anything else, so
    code never runs against a database that lacks what it needs (on
    2026-11-11 a release went live ahead of its schema because this was a
    separate manual step). A failure stops the start-up: the previous
    container keeps serving.
    """
    logging.basicConfig(level=logging.INFO)
    kept_log.start(get_settings().brain_log_dir)
    migrate()
    logging.getLogger(__name__).info("cmap schema applied")
    # Whole-table work runs beside the API, never before it.
    threading.Thread(
        target=after_start_up, name="after-start-up", daemon=True
    ).start()
    # Also while background work is off, as at every release: the scheduled
    # warm-up is skipped then. Beside the API, on a thread that never waits.
    threading.Thread(target=_warm_searches, name="start-warm-up", daemon=True).start()
    stop = threading.Event()
    # Read before any worker can claim a job (#1226).
    booted_at = wait_for_boot_time(stop)
    # Two workers: the main lane, and the interview fast lane that processes
    # one employee answer at a time without waiting behind rebuilds (#604).
    # Continuous intake (#768) adds its delta and backfill lanes when enabled.
    settings = get_settings()
    lanes = [MAIN_LANE]
    if settings.brain_interview_lane_enabled:
        lanes.append(INTERVIEW_LANE)
    if settings.brain_intake_collect_enabled:
        lanes.append(INTAKE_LANE)
        lanes += [INTAKE_BACKFILL_LANE] * settings.brain_intake_backfill_workers
    workers = [
        threading.Thread(
            target=run_worker,
            args=(stop, lane, None, booted_at),
            name=f"brain-worker-{lane}-{n}",
            daemon=True,
        )
        for n, lane in enumerate(lanes)
    ]
    # Extra readers so per-source reading never waits behind one long
    # whole-map job on the main lane (#768).
    workers += [
        threading.Thread(
            target=run_worker,
            # Reader 0 only reads new sources, so slow classify_extract
            # backlogs never stop fresh mail from being read (#768). Even
            # readers drain classify_extract first so it never starves.
            args=(stop, MAIN_LANE, _reader_kinds(n)),
            name=f"brain-reader-{n}",
            daemon=True,
        )
        for n in range(settings.brain_main_readers)
    ]
    # Relations workers: each may wait hours on an OpenAI batch, so several run
    # side by side and none of them blocks reading or classifying (#768).
    workers += [
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, relations_worker_kinds(n, settings.brain_decisions_helpers)),
            name=f"brain-relations-{n}",
            daemon=True,
        )
        for n in range(settings.brain_relations_workers)
    ]
    # One linker, so entity linking never waits behind a long main-lane job.
    workers.append(
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, LINKER_KINDS),
            name="brain-linker",
            daemon=True,
        )
    )
    # One scheduled-jobs worker, so syncs and housekeeping never wait behind
    # the decisions backlog on the main worker (#768, 2026-12-13).
    workers.append(
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, scheduled_worker_kinds(settings.brain_main_readers)),
            name="brain-scheduled",
            daemon=True,
        )
    )
    # One rebuild worker for the whole-map jobs, so the main worker
    # drains decisions (#768, 2026-12-13).
    workers.append(
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, WHOLE_MAP_KINDS),
            name="brain-rebuild",
            daemon=True,
        )
    )
    # The one-time fill of the passage search tables (#1920).
    workers.append(
        threading.Thread(
            target=run_backfill,
            args=(stop, is_draining),
            name="brain-passage-index",
            daemon=True,
        )
    )
    # The one-time fill of the narrow entity vector copy (#1920).
    workers.append(
        threading.Thread(
            target=run_entity_vector_backfill,
            args=(stop, is_draining),
            name="brain-entity-vector",
            daemon=True,
        )
    )
    for worker in workers:
        worker.start()
    try:
        _serve(stop)
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)


if __name__ == "__main__":
    main()
