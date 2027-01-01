"""A restart must not leave the job it killed stuck in 'running' forever."""

from __future__ import annotations

import threading
from typing import Any

from psycopg.types.json import Json
from psycopg_pool import PoolTimeout

from brain import worker
from brain.worker import boot_time, requeue_orphans


def test_jobs_running_before_boot_are_requeued(db: Any) -> None:
    db.execute("DELETE FROM cmap.job")
    old = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at) "
        "VALUES ('communities', '{}', 'running', now() - interval '1 hour') RETURNING id"
    ).fetchone()[0]
    db.commit()
    booted = boot_time()
    mine = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at) "
        "VALUES ('relations', '{}', 'running', now() + interval '1 second') RETURNING id"
    ).fetchone()[0]
    db.commit()

    assert requeue_orphans(booted) == 1
    states = dict(db.execute("SELECT id, state FROM cmap.job").fetchall())
    assert states[old] == "queued"
    assert states[mine] == "running"


def test_read_killed_by_restarts_too_often_fails(db: Any, monkeypatch: Any) -> None:
    """#768: a file that crashes the brain is not requeued forever."""
    db.execute("DELETE FROM cmap.job")
    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state) "
        "VALUES ('pdf', 'Huge', 'cmap/orphan/huge', 'sha-orphan-huge', 30, 'reading') "
        "RETURNING id::text"
    ).fetchone()[0]
    poison = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at, attempts) "
        "VALUES ('read_source', jsonb_build_object('source_id', %s::text, 'restarts', 2), "
        "'running', now() - interval '1 hour', 3) RETURNING id",
        (sid,),
    ).fetchone()[0]
    # Two ordinary failures, then its first restart (#1215).
    first = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at, attempts) "
        "VALUES ('read_source', '{}', 'running', now() - interval '1 hour', 3) RETURNING id"
    ).fetchone()[0]
    db.commit()

    ended: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        worker.conversation_mod,
        "source_chain_ended",
        lambda source_id, *, failed: ended.append((source_id, failed)),
    )
    assert requeue_orphans(boot_time()) == 1
    assert ended == [(sid, True)], "a waiting interview hears about the failed read"
    assert db.execute(
        "SELECT payload, attempts FROM cmap.job WHERE id = %s", (first,)
    ).fetchone() == ({"restarts": 1}, 2), "a restart uses up no ordinary try"
    states = dict(db.execute("SELECT id, state FROM cmap.job").fetchall())
    assert states[poison] == "failed"
    assert states[first] == "queued"
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id::text = %s", (sid,)
    ).fetchone()[0] == "failed"


def test_failed_job_retried_with_backoff(db: Any) -> None:
    """Repair A2: a job that raises is retried twice, later each time, before
    it is marked failed; its error text is kept throughout."""
    from brain.worker import claim_next_job, finish_job

    db.execute("DELETE FROM cmap.job")
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('relations', '{}') RETURNING id"
    ).fetchone()[0]
    db.commit()

    def _row() -> tuple[str, int, float, str | None]:
        db.commit()
        row = db.execute(
            "SELECT state, attempts, extract(epoch FROM run_after - now()), error "
            "FROM cmap.job WHERE id = %s",
            (job_id,),
        ).fetchone()
        return str(row[0]), int(row[1]), float(row[2]), row[3]

    waits = []
    for attempt in (1, 2):
        job = claim_next_job()
        assert job is not None and job["id"] == job_id and job["attempts"] == attempt
        assert finish_job(job_id, f"boom {attempt}") == "queued"
        state, attempts, wait, error = _row()
        assert (state, attempts, error) == ("queued", attempt, f"boom {attempt}")
        waits.append(wait)
        assert claim_next_job() is None, "not claimable until its wait is over"
        db.execute("UPDATE cmap.job SET run_after = now() WHERE id = %s", (job_id,))
        db.commit()
    assert 290 < waits[0] <= 300
    assert 1190 < waits[1] <= 1200

    job = claim_next_job()
    assert job is not None and job["attempts"] == 3
    assert finish_job(job_id, "boom 3") == "failed"
    state, attempts, _wait, error = _row()
    assert (state, attempts, error) == ("failed", 3, "boom 3")
    assert claim_next_job() is None


def test_successful_retry_clears_the_error(db: Any) -> None:
    from brain.worker import claim_next_job, finish_job

    db.execute("DELETE FROM cmap.job")
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('read_source', '{}') RETURNING id"
    ).fetchone()[0]
    db.commit()
    claim_next_job()
    finish_job(job_id, "transient")
    db.execute("UPDATE cmap.job SET run_after = now() WHERE id = %s", (job_id,))
    db.commit()
    claim_next_job()
    assert finish_job(job_id, None) == "done"
    db.commit()
    assert db.execute(
        "SELECT state, error FROM cmap.job WHERE id = %s", (job_id,)
    ).fetchone() == ("done", None)


def test_result_write_is_retried(db: Any, monkeypatch: Any) -> None:
    """Repair A7: a failed result write is tried again, not dropped."""
    db.execute("DELETE FROM cmap.job")
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts) "
        "VALUES ('project', '{}', 'running', 1) RETURNING id"
    ).fetchone()[0]
    db.commit()
    real = worker.finish_job
    calls = {"n": 0}

    def _flaky(job: Any, error: str | None) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("connection reset")
        return real(job, error)

    monkeypatch.setattr(worker, "finish_job", _flaky)
    monkeypatch.setattr(worker.time, "sleep", lambda seconds: None)
    worker.record_result(job_id, None)
    db.commit()
    assert calls["n"] == 2
    assert (
        db.execute("SELECT state FROM cmap.job WHERE id = %s", (job_id,)).fetchone()[0]
        == "done"
    )


def test_waiting_for_a_connection_never_uses_up_a_try(db: Any) -> None:
    """#1922: a restart's rush for connections failed good jobs for ever."""
    db.execute("DELETE FROM cmap.job")
    checkpoint = {"ordinal": 40, "frontier_calls": 7}
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, attempts) "
        "VALUES ('classify_extract', %s, 2) RETURNING id",
        (Json({"flat_checkpoint": checkpoint}),),
    ).fetchone()[0]
    db.commit()
    error = "couldn't get a connection after 30.00 sec"

    def once() -> tuple[Any, ...]:
        db.execute("UPDATE cmap.job SET run_after = now()")
        db.commit()
        assert worker.claim_next_job()["attempts"] == 3
        worker.record_result(job_id, error, pool_wait=True)
        row = db.execute(
            "SELECT state, attempts, payload->'flat_checkpoint', "
            "extract(epoch FROM run_after - now()) FROM cmap.job"
        ).fetchone()
        db.commit()
        return row

    for _ in range(4):
        state, attempts, kept, wait = once()
        assert (state, attempts, kept) == ("queued", 2, checkpoint)
        assert 50 <= wait <= 60
    db.execute(
        "UPDATE cmap.job SET payload = jsonb_set(payload, '{pool_wait_since}', "
        "to_jsonb(extract(epoch FROM now()) - 1801))"
    )
    db.commit()
    assert once()[:2] == ("failed", 3), "after 30 minutes it counts like any failure"


def test_worker_loop_recognises_a_connection_wait(monkeypatch: Any) -> None:
    stop = threading.Event()
    job = {"id": "j", "kind": "relations", "payload": {}, "started_at": None}
    seen: dict[str, Any] = {}

    def no_connection(_job: Any) -> None:
        raise PoolTimeout("couldn't get a connection after 30.00 sec")

    def record(*_args: Any, **kwargs: Any) -> str:
        seen.update(kwargs)
        stop.set()
        return "queued"

    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(worker, "jobs_should_wait", lambda: False)
    monkeypatch.setattr(worker, "claim_next_job", lambda *_a, **_k: job)
    monkeypatch.setattr(worker, "run_handler", no_connection)
    monkeypatch.setattr(worker, "record_result", record)
    worker.run_worker(stop, kinds=("relations",))
    assert seen["pool_wait"] is True


def _queue_job(db: Any) -> Any:
    db.execute("DELETE FROM cmap.job")
    job_id = db.execute("INSERT INTO cmap.job (kind, payload) VALUES ('relations', '{}') RETURNING id").fetchone()[0]
    db.commit()
    return job_id


def _fail_once(db: Any, job_id: Any, error: str, **kwargs: Any) -> tuple[Any, ...]:
    db.execute("UPDATE cmap.job SET run_after = now()")
    db.commit()
    assert worker.claim_next_job() is not None
    worker.record_result(job_id, error, **kwargs)
    row = db.execute(
        "SELECT state, attempts, extract(epoch FROM run_after - now()) FROM cmap.job"
    ).fetchone()
    db.commit()
    return row


def test_billing_refusal_never_uses_up_a_try(db: Any) -> None:
    job_id = _queue_job(db)
    for _ in range(4):
        state, attempts, wait = _fail_once(db, job_id, "HTTP 402", billing_wait=True)
        assert (state, attempts) == ("queued", 0)
        assert 1400 <= wait <= 1500
    assert [_fail_once(db, job_id, "HTTP 500")[0] for _ in range(3)] == ["queued", "queued", "failed"]


def test_recovered_account_lets_its_waiting_jobs_go_on(db: Any) -> None:
    from brain import route_guard

    job_id = _queue_job(db)
    _fail_once(db, job_id, "HTTP 402", billing_wait=True)
    db.execute(
        "INSERT INTO cmap.model_route_guard (stage, provider, primary_model, fallback_model, reason, "
        "error_message, created_at) VALUES ('billing_refusal', 'meta', '*', 'none', 'billing_refusal', "
        "'HTTP 402', now() - interval '1 hour')"
    )
    db.commit()
    try:
        route_guard.clear_cache()
        route_guard._load_cache()
        route_guard.billing_recovered("meta")
        assert db.execute("SELECT active FROM cmap.model_route_guard WHERE provider = 'meta'").fetchone() == (False,)
        job = worker.claim_next_job()
        assert job is not None and "billing_wait" not in job["payload"]
    finally:
        db.execute("DELETE FROM cmap.model_route_guard")
        db.commit()
        route_guard.clear_cache()


def test_worker_loop_recognises_a_billing_refusal(monkeypatch: Any) -> None:
    stop = threading.Event()
    seen: dict[str, Any] = {}

    def refused(_job: Any) -> None:
        cause = RuntimeError("provider meta returned HTTP 402: billing_not_configured")
        raise RuntimeError("every call failed for this source") from cause

    def record(*_args: Any, **kwargs: Any) -> str:
        seen.update(kwargs)
        stop.set()
        return "queued"

    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(worker, "jobs_should_wait", lambda: False)
    monkeypatch.setattr(worker, "claim_next_job", lambda *_a, **_k: {
        "id": "j", "kind": "relations", "payload": {}, "started_at": None})
    monkeypatch.setattr(worker, "run_handler", refused)
    monkeypatch.setattr(worker, "record_result", record)
    worker.run_worker(stop, kinds=("relations",))
    assert seen["billing_wait"] is True
