"""A question in flight comes before background reading (#1920)."""

from __future__ import annotations

import re
import threading
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout

from brain import questions, worker
from brain.config import get_settings
from brain.db import get_pool, page_connections


def test_jobs_wait_only_while_a_question_is_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not questions.jobs_should_wait()
    with pytest.raises(RuntimeError), questions.answering():
        assert questions.jobs_should_wait()
        monkeypatch.setattr(questions, "MAX_HOLD_S", 0.0)
        assert not questions.jobs_should_wait()
        monkeypatch.undo()
        raise RuntimeError("the question failed")
    assert not questions.jobs_should_wait()


def test_a_worker_claims_nothing_while_a_question_is_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = threading.Event()
    claims: list[str] = []
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    monkeypatch.setattr(
        worker, "claim_next_job", lambda *a, **k: claims.append("claimed")
    )
    monkeypatch.setattr(stop, "wait", lambda _seconds: stop.set() or True)
    with questions.answering():
        worker.run_worker(stop, kinds=("read_source",))
    assert claims == []
    stop.clear()
    worker.run_worker(stop, kinds=("read_source",))
    assert claims == ["claimed"]


def test_back_to_back_questions_share_one_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(questions.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(questions, "_ended", float("-inf"))
    monkeypatch.setattr(questions, "_since", 0.0)
    with questions.answering():
        clock[0] += questions.MAX_HOLD_S - 1
    clock[0] += 1.5
    with questions.answering():
        assert not questions.jobs_should_wait()
    clock[0] += questions.REST_S + 1
    with questions.answering():
        assert questions.jobs_should_wait()


def test_a_question_has_its_own_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    import brain.db as db_mod

    made: list[int] = []

    class Pool:
        def __init__(self, *, max_size: int, **_: object) -> None:
            made.append(max_size)

    class Cfg:
        database_url = "postgresql://unused"
        brain_db_pool_size = 13
        brain_db_question_pool_size = 10
        brain_db_page_pool_size = 6

    monkeypatch.setattr(db_mod, "ConnectionPool", Pool)
    monkeypatch.setattr(db_mod, "_SharedPool", Pool)
    monkeypatch.setattr(db_mod, "_pool", None)
    monkeypatch.setattr(db_mod, "_question_pool", None)
    monkeypatch.setattr(db_mod, "_page_pool", None)
    shared = get_pool(Cfg())  # type: ignore[arg-type]
    with questions.answering():
        mine = get_pool(Cfg())  # type: ignore[arg-type]
    with db_mod.page_connections():
        page = get_pool(Cfg())  # type: ignore[arg-type]
        with questions.answering():
            assert get_pool(Cfg()) is mine  # type: ignore[arg-type]
        assert get_pool(Cfg()) is page  # type: ignore[arg-type]
    assert len({id(shared), id(mine), id(page)}) == 3
    assert get_pool(Cfg()) is shared  # type: ignore[arg-type]
    assert made == [13, 10, 6]


def test_a_page_answers_while_jobs_hold_every_shared_connection(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    del db
    with ExitStack() as held:
        for _ in range(get_settings().brain_db_pool_size):
            held.enter_context(get_pool().connection(timeout=10))
        with pytest.raises(PoolTimeout), get_pool().connection(timeout=0.1):
            pass
        response = client.get("/map/company", headers=user_headers)
    assert response.status_code == 200


def test_privacy_checks_pass_while_slow_pages_hold_every_page_connection(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    """Questions go through the same checks, so a full page pool must not stop them."""
    del db
    from brain.api.deps import current_user
    from brain.main import app

    path = "/test-only-no-database"
    app.add_api_route(path, lambda: {}, dependencies=[Depends(current_user)])
    try:
        with ExitStack() as held:
            with page_connections():
                for _ in range(get_settings().brain_db_page_pool_size):
                    held.enter_context(get_pool().connection(timeout=10))
            response = client.get(path, headers=user_headers)
    finally:
        app.router.routes.pop()
    assert response.status_code == 200


def test_a_running_job_pauses_at_its_next_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job thread waits for the question; a holder and other threads do not."""
    monkeypatch.setattr(questions, "_ended", float("-inf"))
    got = threading.Event()
    holding = threading.Event()
    go = threading.Event()
    nested = threading.Event()

    def job() -> None:
        with get_pool().connection():
            got.set()

    def holder() -> None:
        with get_pool().connection():
            holding.set()
            go.wait(5)
            with get_pool().connection():
                nested.set()

    first = threading.Thread(target=holder, name="brain-worker-main-7", daemon=True)
    first.start()
    assert holding.wait(5)
    with questions.answering():
        go.set()
        assert nested.wait(5)
        waiting = threading.Thread(target=job, name="brain-relations-7", daemon=True)
        waiting.start()
        assert not got.wait(1)
        with get_pool().connection():
            pass
    assert got.wait(5)
    first.join(5)
    waiting.join(5)


def test_the_interview_worker_never_pauses() -> None:
    got = threading.Event()

    def talk() -> None:
        questions.pause_job_thread()
        got.set()

    with questions.answering():
        threading.Thread(target=talk, name="brain-worker-interview-0", daemon=True).start()
        assert got.wait(2)


def test_job_thread_pools_are_named_so_they_pause() -> None:
    brain = Path(questions.__file__).parent
    for name in (
        "extract/relations.py",
        "extract/flat.py",
        "intake/clickup_projection.py",
        "intake/collect.py",
        "intake/gate.py",
        "llm_batch.py",
        "resolve/parties.py",
        "resolve/resolve.py",
    ):
        source = (brain / name).read_text(encoding="utf-8")
        calls = len(re.findall(r"ThreadPoolExecutor\(", source))
        assert calls == source.count('thread_name_prefix="brain-job"'), name
