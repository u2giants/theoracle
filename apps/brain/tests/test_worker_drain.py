"""Durable Brain worker drain switch tests (#734)."""

from __future__ import annotations

import threading
import time
from typing import Any
from unittest.mock import patch

import pytest

from brain import worker
from brain.db import INTERVIEW_LANE, MAIN_LANE
from tests.conftest import ADMIN_AUTH_USER_ID, TEST_TOKEN


def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timed out waiting for worker condition")


def test_drain_blocks_claim_on_every_lane(db: Any) -> None:
    """When drain is on, ``respect_drain=True`` blocks every lane; turning it off resumes both."""
    main_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('evaluate', '{}', %s) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    interview_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('interview_reply', '{}', %s) RETURNING id::text",
        (INTERVIEW_LANE,),
    ).fetchone()[0]
    db.commit()

    try:
        state = worker.set_draining(True, reason="release test", updated_by="tester")
        assert state["draining"] is True
        assert state["reason"] == "release test"
        assert state["queued"] == 2
        assert state["running"] == 0

        assert worker.claim_next_job(MAIN_LANE, respect_drain=True) is None
        assert worker.claim_next_job(INTERVIEW_LANE, respect_drain=True) is None

        resumed = worker.set_draining(False)
        assert resumed["draining"] is False
        assert resumed["reason"] is None

        claimed_main = worker.claim_next_job(MAIN_LANE, respect_drain=True)
        claimed_interview = worker.claim_next_job(INTERVIEW_LANE, respect_drain=True)
        assert claimed_main is not None and str(claimed_main["id"]) == main_id
        assert (
            claimed_interview is not None
            and str(claimed_interview["id"]) == interview_id
        )
    finally:
        worker.set_draining(False)


def test_claim_next_job_default_bypasses_drain(db: Any) -> None:
    """Direct/in-process callers of ``claim_next_job()`` ignore global drain state."""
    main_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('evaluate', '{}', %s) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    interview_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('interview_reply', '{}', %s) RETURNING id::text",
        (INTERVIEW_LANE,),
    ).fetchone()[0]
    db.commit()

    try:
        worker.set_draining(True, reason="release drain", updated_by="ops")
        assert worker.claim_next_job(MAIN_LANE, respect_drain=True) is None
        assert worker.claim_next_job(INTERVIEW_LANE, respect_drain=True) is None

        claimed_main = worker.claim_next_job(MAIN_LANE)
        claimed_interview = worker.claim_next_job(INTERVIEW_LANE)
        assert claimed_main is not None and str(claimed_main["id"]) == main_id
        assert (
            claimed_interview is not None
            and str(claimed_interview["id"]) == interview_id
        )
    finally:
        worker.set_draining(False)


def test_drain_stops_scheduler_lets_running_job_finish_and_resumes(
    db: Any, monkeypatch: Any
) -> None:
    """Drain lets an in-flight job finish, pauses scheduling/claiming across
    restarts and lanes, and resumes queued work when turned off."""
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(worker, "SCHEDULE_CHECK_SECONDS", 0.05)

    scheduler_calls = 0

    def _spy(*_args: Any, **_kwargs: Any) -> None:
        nonlocal scheduler_calls
        scheduler_calls += 1

    for attr in (
        "maybe_queue_interview_tick",
        "maybe_queue_directory_sync",
        "maybe_queue_party_sync",
        "maybe_queue_structured_backfill",
        "maybe_queue_intake",
        "maybe_queue_meeting_sweep",
        "maybe_queue_ensure_chain",
        "close_stale_threads",
    ):
        monkeypatch.setattr(worker, attr, _spy)
    monkeypatch.setattr(worker.conversation_mod, "sweep_conversations", _spy)

    started_evt = threading.Event()
    release_evt = threading.Event()
    finished: list[str] = []

    def _blocking_handler(job: dict[str, Any]) -> None:
        tag = str((job.get("payload") or {}).get("tag") or "")
        if tag == "first":
            started_evt.set()
            assert release_evt.wait(timeout=5.0)
        finished.append(tag)

    monkeypatch.setitem(worker.HANDLERS, "evaluate", _blocking_handler)
    monkeypatch.setitem(worker.HANDLERS, "interview_reply", _blocking_handler)

    job1 = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('evaluate', '{\"tag\":\"first\"}', %s) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    stop = threading.Event()
    main_thread = threading.Thread(
        target=worker.run_worker, args=(stop, MAIN_LANE), daemon=True
    )
    main_thread.start()

    interview_thread: threading.Thread | None = None
    try:
        assert started_evt.wait(timeout=5.0)

        # Turn drain on while job1 is running; queue new jobs on both lanes.
        worker.set_draining(True, reason="planned deploy", updated_by="ops")
        scheduler_calls = 0

        job2 = db.execute(
            "INSERT INTO cmap.job (kind, payload, lane) "
            "VALUES ('evaluate', '{\"tag\":\"second\"}', %s) RETURNING id::text",
            (MAIN_LANE,),
        ).fetchone()[0]
        job3 = db.execute(
            "INSERT INTO cmap.job (kind, payload, lane) "
            "VALUES ('interview_reply', '{\"tag\":\"third\"}', %s) RETURNING id::text",
            (INTERVIEW_LANE,),
        ).fetchone()[0]
        db.commit()

        # Release the in-flight job; it must finish cleanly to 'done'.
        release_evt.set()

        def _job_state(jid: str) -> str:
            db.commit()
            return str(
                db.execute(
                    "SELECT state FROM cmap.job WHERE id = %s", (jid,)
                ).fetchone()[0]
            )

        _wait_until(lambda: _job_state(job1) == "done")

        # Start an interview-lane worker (simulating restart/second lane) while still drained.
        interview_thread = threading.Thread(
            target=worker.run_worker, args=(stop, INTERVIEW_LANE), daemon=True
        )
        interview_thread.start()

        # Wait past multiple poll/schedule intervals: schedulers stay silent and queued jobs wait.
        time.sleep(0.25)
        assert scheduler_calls == 0
        assert _job_state(job2) == "queued"
        assert _job_state(job3) == "queued"
        assert finished == ["first"]

        # Undrain: queued jobs across both lanes and main-lane schedulers resume.
        worker.set_draining(False)
        _wait_until(lambda: _job_state(job2) == "done" and _job_state(job3) == "done")
        _wait_until(lambda: scheduler_calls > 0)
        assert sorted(finished) == ["first", "second", "third"]
    finally:
        stop.set()
        main_thread.join(timeout=5.0)
        if interview_thread is not None:
            interview_thread.join(timeout=5.0)
        worker.set_draining(False)


def test_worker_drain_api_auth_and_toggle(
    db: Any, client: Any, admin_headers: dict[str, str], user_headers: dict[str, str]
) -> None:
    """/worker/drain enforces admin_or_service for direct token and proxied user calls."""
    service_headers = {"x-brain-token": TEST_TOKEN}
    wrong_token = {"x-brain-token": "wrong"}
    wrong_admin = {"x-brain-token": "wrong", "x-user-id": ADMIN_AUTH_USER_ID}
    bad_user_id = {"x-brain-token": TEST_TOKEN, "x-user-id": "not-a-uuid"}
    unknown_user_id = {
        "x-brain-token": TEST_TOKEN,
        "x-user-id": "00000000-0000-4000-8000-00000000dead",
    }

    assert client.get("/worker/drain").status_code == 401
    assert client.put("/worker/drain", json={"draining": True}).status_code == 401
    assert client.get("/worker/drain", headers=wrong_token).status_code == 401
    assert (
        client.put(
            "/worker/drain", json={"draining": True}, headers=wrong_token
        ).status_code
        == 401
    )
    assert (
        client.put(
            "/worker/drain", json={"draining": True}, headers=wrong_admin
        ).status_code
        == 401
    )
    assert client.get("/worker/drain", headers=bad_user_id).status_code == 401
    assert (
        client.put(
            "/worker/drain", json={"draining": True}, headers=bad_user_id
        ).status_code
        == 401
    )
    assert client.get("/worker/drain", headers=unknown_user_id).status_code == 403
    assert (
        client.put(
            "/worker/drain", json={"draining": True}, headers=unknown_user_id
        ).status_code
        == 403
    )
    assert client.get("/worker/drain", headers=user_headers).status_code == 403
    assert (
        client.put(
            "/worker/drain", json={"draining": True}, headers=user_headers
        ).status_code
        == 403
    )

    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, state) "
        "VALUES ('evaluate', '{}', %s, 'queued'), ('communities', '{}', %s, 'running')",
        (MAIN_LANE, MAIN_LANE),
    )
    db.commit()

    initial = client.get("/worker/drain", headers=service_headers)
    assert initial.status_code == 200
    body = initial.json()
    assert body["draining"] is False
    assert body["queued"] == 1
    assert body["running"] == 1
    assert body["active_total"] == 2
    assert body["lanes"][MAIN_LANE] == {"queued": 1, "running": 1}

    admin_read = client.get("/worker/drain", headers=admin_headers)
    assert admin_read.status_code == 200
    assert admin_read.json()["draining"] is False

    try:
        on_resp = client.put(
            "/worker/drain",
            json={"draining": True, "reason": "deploying sha"},
            headers=admin_headers,
        )
        assert on_resp.status_code == 200
        assert on_resp.json()["draining"] is True
        assert on_resp.json()["reason"] == "deploying sha"
        assert on_resp.json()["updated_by"] == ADMIN_AUTH_USER_ID
        assert worker.is_draining() is True

        service_on = client.put(
            "/worker/drain",
            json={"draining": True, "reason": "service override"},
            headers=service_headers,
        )
        assert service_on.status_code == 200
        assert service_on.json()["draining"] is True
        assert service_on.json()["reason"] == "service override"
        assert service_on.json()["updated_by"] == "service"

        off_resp = client.put(
            "/worker/drain",
            json={"draining": False},
            headers=service_headers,
        )
        assert off_resp.status_code == 200
        assert off_resp.json()["draining"] is False
        assert off_resp.json()["reason"] is None
        assert off_resp.json()["updated_by"] == "service"
        assert worker.is_draining() is False
    finally:
        worker.set_draining(False)


def test_priority_kinds_claimed_before_older_backlog(db: Any) -> None:
    """#768: DesignFlow journey sync and process mining jump an older bulk backlog."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('read_source', '{}', %s, now() - interval '7 days')",
        (MAIN_LANE,),
    )
    mining_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('process_mining', '{}', %s, now()) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    sync_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('designflow_journey_sync', '{}', %s, now() - interval '1 minute') "
        "RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    first = worker.claim_next_job(MAIN_LANE)
    second = worker.claim_next_job(MAIN_LANE, prefer_priority=False)
    third = worker.claim_next_job(MAIN_LANE)
    assert first is not None and str(first["id"]) == sync_id
    assert second is not None and second["kind"] == "read_source"
    assert third is not None and str(third["id"]) == mining_id


def test_resolve_claimed_before_older_backlog(db: Any) -> None:
    """#768: entity linking jumps an older per-source backlog."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('decisions', '{}', %s, now() - interval '4 days')",
        (MAIN_LANE,),
    )
    resolve_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('resolve', '{}', %s, now()) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    first = worker.claim_next_job(MAIN_LANE)
    assert first is not None and str(first["id"]) == resolve_id


@pytest.mark.parametrize("workers", [0, 4])
def test_main_leaves_relations_to_dedicated_workers(workers: int) -> None:
    stop = threading.Event()

    with (
        patch.object(worker, "get_settings") as settings,
        patch.object(worker, "is_draining", return_value=False),
        patch.object(worker.threading, "Thread"),
        patch.object(worker, "claim_next_job", return_value=None) as claims,
        patch.object(stop, "wait", side_effect=lambda _: stop.set()),
    ):
        settings.return_value.brain_relations_workers = workers
        settings.return_value.brain_main_readers = 0
        settings.return_value.brain_old_work_daily_limit_usd = None
        worker.run_worker(stop, MAIN_LANE)

    assert claims.call_count == 2
    for call in claims.call_args_list:
        assert ("relations" in call.kwargs["exclude_kinds"]) == (workers > 0)


def test_claim_next_job_kinds_filter(db: Any) -> None:
    """Reader workers claim only their own kinds and leave whole-map jobs."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) VALUES "
        "('function_assign', '{}', %s), ('read_source', '{}', %s)",
        (MAIN_LANE, MAIN_LANE),
    )
    db.commit()
    claimed = worker.claim_next_job(MAIN_LANE, kinds=worker.READER_KINDS)
    assert claimed is not None and claimed["kind"] == "read_source"
    assert worker.claim_next_job(MAIN_LANE, kinds=worker.READER_KINDS) is None
    other = worker.claim_next_job(MAIN_LANE)
    assert other is not None and other["kind"] == "function_assign"


def test_readers_take_relations_and_fresh_intake(db: Any) -> None:
    """Per-source relations and new-message intake never wait on whole-map jobs."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) VALUES "
        "('function_assign', '{}', %s), ('relations', '{}', %s), ('intake_ingest', '{}', %s)",
        (MAIN_LANE, MAIN_LANE, MAIN_LANE),
    )
    db.commit()
    fresh = worker.claim_next_job(MAIN_LANE, kinds=worker.FRESH_READER_KINDS)
    assert fresh is not None and fresh["kind"] == "intake_ingest"
    assert worker.claim_next_job(MAIN_LANE, kinds=worker.READER_KINDS) is None
    other = worker.claim_next_job(MAIN_LANE, kinds=worker.RELATIONS_KINDS)
    assert other is not None and other["kind"] == "relations"


def test_decisions_helpers_take_relations_first_and_never_a_held_job(db: Any) -> None:
    """#520: a job held for later (private papers) is not taken by a helper either."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at, run_after) VALUES "
        "('decisions', '{\"n\": \"held\"}', %s, now() - interval '3 days', now() + interval '1 day'), "
        "('decisions', '{\"n\": \"free\"}', %s, now() - interval '2 days', now()), "
        "('relations', '{}', %s, now(), now()), ('read_source', '{}', %s, now(), now())",
        (MAIN_LANE,) * 4,
    )
    db.commit()
    kinds = worker.DECISIONS_HELPER_KINDS
    first = worker.claim_next_job(MAIN_LANE, kinds=kinds)
    second = worker.claim_next_job(MAIN_LANE, kinds=kinds)
    assert first is not None and first["kind"] == "relations"
    assert second is not None and second["payload"] == {"n": "free"}
    assert worker.claim_next_job(MAIN_LANE, kinds=kinds) is None
    # The same sign of life as every other running job (#2516).
    marks = db.execute(
        "SELECT DISTINCT worker_id FROM cmap.job WHERE state = 'running'"
    ).fetchall()
    assert marks == [(worker.heartbeat.PROCESS_ID,)]


def test_intake_ingest_claimed_before_older_read_backlog(db: Any) -> None:
    """#768: new mail becomes sources ahead of an older read_source backlog."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('read_source', '{}', %s, now() - interval '1 day')",
        (MAIN_LANE,),
    )
    ingest_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('intake_ingest', '{}', %s, now()) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    first = worker.claim_next_job(MAIN_LANE, kinds=worker.FRESH_READER_KINDS)
    assert first is not None and str(first["id"]) == ingest_id


@pytest.mark.parametrize("prefer", [True, False])
@pytest.mark.parametrize(
    ("last_general", "scoped_waiting", "general_next"),
    [
        ("running", True, False),
        ("5 minutes", True, False),
        ("31 minutes", True, True),
        (None, True, True),
        ("5 minutes", False, True),
    ],
)
def test_general_intake_and_single_conversations_take_turns(
    db: Any,
    last_general: str | None,
    scoped_waiting: bool,
    general_next: bool,
    prefer: bool,
) -> None:
    """#2030: neither a general run nor the single-conversation jobs may starve."""
    if last_general == "running":
        db.execute(
            "INSERT INTO cmap.job (kind, payload, lane, state, started_at) VALUES "
            "('intake_ingest', '{}', %s, 'running', now() - interval '3 hours')",
            (MAIN_LANE,),
        )
    elif last_general:
        db.execute(
            "INSERT INTO cmap.job (kind, payload, lane, state, finished_at) VALUES "
            "('intake_ingest', '{}', %s, 'done', now() - %s::interval)",
            (MAIN_LANE, last_general),
        )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) VALUES "
        "('intake_ingest', '{}', %s, now() - interval '1 day')",
        (MAIN_LANE,),
    )
    if scoped_waiting:
        db.execute(
            "INSERT INTO cmap.job (kind, payload, lane) VALUES ('intake_ingest', "
            "'{\"origin\": \"email\", \"thread_prefix\": \"t1\"}', %s)",
            (MAIN_LANE,),
        )
    db.commit()
    job = worker.claim_next_job(
        MAIN_LANE, kinds=worker.FRESH_READER_KINDS, prefer_priority=prefer
    )
    assert job is not None and ("thread_prefix" not in job["payload"]) is general_next


@pytest.mark.parametrize("prefer", [True, False])
def test_due_general_intake_goes_before_older_single_conversations(
    db: Any, prefer: bool
) -> None:
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) VALUES "
        "('intake_ingest', '{\"thread_prefix\": \"t1\"}', %s, now() - interval '1 day'), "
        "('intake_ingest', '{}', %s, now())",
        (MAIN_LANE, MAIN_LANE),
    )
    db.commit()
    job = worker.claim_next_job(
        MAIN_LANE, kinds=worker.FRESH_READER_KINDS, prefer_priority=prefer
    )
    assert job is not None and job["payload"] == {}


def test_reader_claims_read_source_before_older_classify_extract(db: Any) -> None:
    """#768: general readers drain fresh read_source jobs ahead of older classify_extract backlogs."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('classify_extract', '{}', %s, now() - interval '1 day')",
        (MAIN_LANE,),
    )
    read_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('read_source', '{}', %s, now()) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    first = worker.claim_next_job(MAIN_LANE, kinds=worker.READER_KINDS)
    assert first is not None and str(first["id"]) == read_id


def test_excluded_kind_is_not_claimed(db: Any) -> None:
    """#768: the main worker leaves resolve to the linker."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('resolve', '{}', %s, now() - interval '1 day')",
        (MAIN_LANE,),
    )
    sync_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('directory_sync', '{}', %s) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    job = worker.claim_next_job(MAIN_LANE, exclude_kinds=worker.LINKER_KINDS)
    assert job is not None and str(job["id"]) == sync_id


def test_classify_reader_claims_classify_extract_before_newer_read_source(db: Any) -> None:
    """#768: classify-first readers keep classify_extract moving under a read backlog."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('read_source', '{}', %s, now() - interval '1 day')",
        (MAIN_LANE,),
    )
    classify_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('classify_extract', '{}', %s, now()) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    first = worker.claim_next_job(MAIN_LANE, kinds=worker.CLASSIFY_READER_KINDS)
    assert first is not None and str(first["id"]) == classify_id


def test_ensure_chain_claimed_before_older_backlog(db: Any) -> None:
    """#768: the healer is not stuck behind days of decisions jobs."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, created_at) "
        "VALUES ('decisions', '{}', %s, now() - interval '4 days')",
        (MAIN_LANE,),
    )
    chain_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) "
        "VALUES ('ensure_chain', '{}', %s) RETURNING id::text",
        (MAIN_LANE,),
    ).fetchone()[0]
    db.commit()

    first = worker.claim_next_job(MAIN_LANE)
    assert first is not None and str(first["id"]) == chain_id


def test_drain_owner_refuses_a_different_release(db: Any) -> None:
    try:
        worker.set_draining(True, reason="release A", updated_by="service", owner="A")
        with pytest.raises(worker.DrainOwnerConflict):
            worker.set_draining(False, updated_by="service", owner="B")
        with pytest.raises(worker.DrainOwnerConflict):
            worker.set_draining(False, updated_by="service")
        assert worker.get_drain_state()["draining"] is True
        assert worker.get_drain_state()["owner"] == "A"
        # Same owner can re-assert and release; force overrides a stuck drain.
        worker.set_draining(True, reason="release A again", owner="A")
        worker.set_draining(False, owner="A")
        assert worker.get_drain_state()["owner"] is None
        worker.set_draining(True, owner="A")
        worker.set_draining(False, owner="B", force=True)
        assert worker.get_drain_state()["draining"] is False
    finally:
        worker.set_draining(False, force=True)
