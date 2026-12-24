"""Run the API and the worker loop in one process."""

from __future__ import annotations

import logging
import threading

import uvicorn

from brain.config import get_settings
from brain.db import INTAKE_BACKFILL_LANE, INTAKE_LANE, INTERVIEW_LANE, MAIN_LANE
from brain.main import app
from brain.migrate import build_concurrent_indexes, migrate
from brain.passage_index import run_backfill
from brain.worker import (
    CLASSIFY_READER_KINDS,
    FRESH_READER_KINDS,
    LINKER_KINDS,
    READER_KINDS,
    RELATIONS_KINDS,
    WHOLE_MAP_KINDS,
    is_draining,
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


def main() -> None:
    """Apply the schema, start the worker thread, then serve HTTP.

    The schema files are idempotent and are applied before anything else, so
    code never runs against a database that lacks what it needs (on
    2026-11-11 a release went live ahead of its schema because this was a
    separate manual step). A failure stops the start-up: the previous
    container keeps serving.
    """
    logging.basicConfig(level=logging.INFO)
    migrate()
    logging.getLogger(__name__).info("cmap schema applied")
    # Optional CONCURRENTLY index builds run beside the API, never before it.
    threading.Thread(
        target=build_concurrent_indexes, name="concurrent-indexes", daemon=True
    ).start()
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
            args=(stop, MAIN_LANE, RELATIONS_KINDS),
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
    for worker in workers:
        worker.start()
    try:
        uvicorn.run(app, host=HOST, port=PORT)
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)


if __name__ == "__main__":
    main()
