"""A stopping app ends its own statements, and a new one warms up (#1920)."""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
import uvicorn

from brain import __main__ as entrypoint
from brain import db as db_mod
from brain import worker
from brain.db import get_pool, question_connections

SLEEP = "SELECT pg_sleep(20)"


@pytest.fixture(autouse=True)
def _running_again(db: Any) -> Iterator[None]:
    yield
    db_mod._stopping.clear()
    db_mod._unmarked_cut.clear()


def _running(db: Any) -> int:
    n = db.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' AND query = %s", (SLEEP,)
    ).fetchone()[0]
    db.rollback()
    return n


def _until(db: Any, running: int) -> None:
    deadline = time.monotonic() + 10
    while _running(db) != running:
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_stopping_ends_the_jobs_statements_and_nothing_else(db: Any) -> None:
    ended: list[type] = []

    def job() -> None:
        try:
            with get_pool().connection() as conn:
                conn.execute(SLEEP)
        except psycopg.Error as exc:
            ended.append(type(exc))

    other = psycopg.connect(db_mod.get_settings().database_url, autocommit=True)
    others = threading.Thread(
        target=lambda: other.execute("SELECT pg_sleep(4) /* not ours */"), daemon=True
    )
    mine = threading.Thread(target=job, name="brain-worker-test", daemon=True)
    others.start()
    mine.start()
    _until(db, 1)

    db_mod.end_job_reads()
    mine.join(timeout=10)
    others.join(timeout=10)
    other.close()

    assert ended == [psycopg.errors.QueryCanceled]
    _until(db, 0)  # ended on the server, not only given up by the client
    with pytest.raises(db_mod.Stopping), get_pool().connection():
        pass
    with question_connections(), get_pool().connection() as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)


ROW = "SELECT state, attempts, error FROM cmap.job WHERE id = %s"


def _one_job(
    db: Any, monkeypatch: pytest.MonkeyPatch, handler: Any
) -> tuple[Any, threading.Event, threading.Thread]:
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('relations', '{}') RETURNING id"
    ).fetchone()[0]
    db.commit()
    stop = threading.Event()
    monkeypatch.setattr(worker, "run_handler", handler)
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    thread = threading.Thread(
        target=worker.run_worker,
        args=(stop, db_mod.MAIN_LANE, ("relations",)),
        name="brain-worker-test",
        daemon=True,
    )
    thread.start()
    return job_id, stop, thread


@pytest.mark.parametrize("swallows", [False, True])
def test_a_cut_job_is_left_for_the_next_start_without_a_failure(
    db: Any, monkeypatch: pytest.MonkeyPatch, swallows: bool
) -> None:
    def handler(_job: dict[str, Any]) -> None:
        try:
            with get_pool().connection() as conn:
                conn.execute(SLEEP)
        except psycopg.Error:
            if not swallows:  # otherwise it returns as if done
                raise

    job_id, stop, thread = _one_job(db, monkeypatch, handler)
    _until(db, 1)

    stop.set()
    db_mod.end_job_reads()
    thread.join(timeout=15)
    assert not thread.is_alive()

    assert db.execute(ROW, (job_id,)).fetchone() == ("running", 1, None)
    db.rollback()
    db_mod._stopping.clear()  # the next process, which did not claim it
    db.execute("UPDATE cmap.job SET worker_id = NULL WHERE id = %s", (job_id,))
    db.commit()
    assert worker.requeue_orphans("2999-01-01") == 1
    assert db.execute(ROW, (job_id,)).fetchone() == ("queued", 1, None)


def test_a_job_that_finishes_while_stopping_is_recorded(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, finish = threading.Event(), threading.Event()

    def handler(_job: dict[str, Any]) -> None:
        started.set()
        assert finish.wait(10)  # an AI reply, say: no statement to cut

    job_id, stop, thread = _one_job(db, monkeypatch, handler)
    assert started.wait(10)

    stop.set()
    db_mod.end_job_reads(wait_s=0)
    finish.set()
    thread.join(timeout=15)
    assert not thread.is_alive()

    assert db.execute(ROW, (job_id,)).fetchone() == ("done", 1, None)


def test_the_stop_signal_ends_reads_before_the_server_has_finished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = threading.Event()
    monkeypatch.setattr(entrypoint, "end_job_reads", called.set)
    stop = threading.Event()
    server = entrypoint._Server(uvicorn.Config(entrypoint.app), stop)

    server.handle_exit(signal.SIGTERM, None)

    assert called.wait(5) and stop.is_set() and server.should_exit


def test_a_failed_warm_up_does_not_stop_the_start(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(entrypoint, "keep_signatures_cached", broken)
    with caplog.at_level(logging.WARNING):
        entrypoint._warm_searches()
    assert "start-up warm-up failed" in caplog.text
