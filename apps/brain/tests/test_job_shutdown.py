"""Shutdown races that do not need a live database."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import Context

import pytest

from brain import db, worker


def test_shutdown_during_checkout_returns_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "_stopping", threading.Event())
    returned = False

    @contextmanager
    def checkout(*args: object) -> Iterator[object]:
        nonlocal returned
        db.end_job_reads()
        try:
            yield object()
        finally:
            returned = True

    monkeypatch.setattr(db.ConnectionPool, "connection", checkout)
    pool = db._SharedPool(open=False)
    with db.job_run() as cut:
        with pytest.raises(db.Stopping), pool.connection():
            pytest.fail("handed a connection to a stopping job")
        assert cut()
    assert returned and not db._job_conns and not getattr(db._held, "depth", 0)


def test_an_unrelated_stop_does_not_discard_a_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "_stopping", threading.Event())
    pool = db._SharedPool(open=False)

    def unrelated_work() -> None:
        with pytest.raises(db.Stopping), pool.connection():
            pytest.fail("started work during shutdown")

    with db.job_run() as cut:
        db.end_job_reads()
        Context().run(unrelated_work)
        assert not cut()


def test_shutdown_during_result_write_retries_on_page_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "_stopping", threading.Event())
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    pools: list[str] = []

    def finish(job_id: object, error: str | None) -> str:
        pools.append(db._USED_BY.get())
        if len(pools) == 1:
            db.end_job_reads()
            raise db.Stopping()
        return "done"

    monkeypatch.setattr(worker, "finish_job", finish)
    assert worker.record_result(1, None) == "done"
    assert pools == ["jobs", "pages"]
