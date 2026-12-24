"""The answer seat falls back to an already-seated model when its provider is down."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import httpx
import pytest

from brain.answer import answer as answer_mod
from brain.config import Settings

SEATS = {"answer": "meta/primary", "reports": "openai/reports-model", "recommend": None}
BASES = {"meta/primary": "https://meta", "openai/reports-model": "https://openai"}
GOOD = {
    "choices": [
        {"message": {"content": json.dumps({"answer_md": "ok", "citations": []})}}
    ]
}


@pytest.fixture
def seated(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        answer_mod, "stage_model", lambda _s, stage: SEATS.get(stage, None)
    )
    monkeypatch.setattr(
        answer_mod,
        "resolve_provider",
        lambda model, _s: (BASES.get(model, "https://other"), "key"),
    )
    return calls


def _post(calls: list[str], failure: Exception):
    def post(payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        calls.append(payload["model"])
        if payload["model"] == "meta/primary":
            raise failure
        return GOOD

    return post


def _settings() -> Settings:
    return Settings.model_construct(brain_max_frontier_calls_per_job=10)


@pytest.mark.parametrize(
    "failure",
    [
        answer_mod.AnswerError(
            "frontier answer call failed: provider meta returned HTTP 503: down"
        ),
        httpx.ReadTimeout("timed out"),
    ],
)
def test_outage_falls_back_to_seated_model(
    seated: list[str], monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    monkeypatch.setattr(answer_mod, "post_chat_with_rescue", _post(seated, failure))
    usage: dict[str, int] = {}
    result = answer_mod._ask("q", _settings(), usage)
    assert result["answer_md"] == "ok"
    assert seated == ["meta/primary", "openai/reports-model"]
    assert usage["answer_fallback"] == 1
    assert answer_mod._MODEL_OVERRIDE.get() is None


def test_eval_outage_never_substitutes_another_model(
    seated: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def post(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        assert not kwargs["_allow_model_fallback"]
        seated.append(payload["model"])
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(answer_mod, "post_chat_with_rescue", post)
    monkeypatch.setattr(answer_mod, "_record_trace", lambda *args: None)
    monkeypatch.setattr(
        answer_mod, "_answer_question_inner", lambda *a, **kw: answer_mod._ask("q", _settings(), {})
    )
    with pytest.raises(answer_mod.AnswerError):
        answer_mod.answer_question("q", surface="eval")
    assert seated == ["meta/primary"] * answer_mod.ASK_ATTEMPTS
    assert answer_mod._ALLOW_MODEL_FALLBACK.get()


def test_client_error_does_not_switch_model(
    seated: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = answer_mod.AnswerError("provider meta returned HTTP 400: bad request")
    monkeypatch.setattr(answer_mod, "post_chat_with_rescue", _post(seated, failure))
    with pytest.raises(answer_mod.AnswerError):
        answer_mod._ask("q", _settings(), {})
    assert set(seated) == {"meta/primary"}


def test_no_fallback_on_same_provider(
    seated: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(BASES, "openai/reports-model", "https://meta")
    failure = answer_mod.AnswerError("provider meta returned HTTP 503: down")
    monkeypatch.setattr(answer_mod, "post_chat_with_rescue", _post(seated, failure))
    with pytest.raises(answer_mod.AnswerError):
        answer_mod._ask("q", _settings(), {})
    assert set(seated) == {"meta/primary"}


def test_unexpected_answer_error_is_502_json(
    monkeypatch: pytest.MonkeyPatch, client: Any, user_headers: dict[str, str]
) -> None:
    """An unexpected failure becomes a 502 JSON message, never a bare 500."""
    from brain.api import answer as api_answer

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(api_answer, "answer_question", boom)
    response = client.post(
        "/answer", json={"question": "who approves art?"}, headers=user_headers
    )
    assert response.status_code == 502
    assert "try again" in response.json()["detail"]


class _Rows:
    def fetchall(self) -> list[Any]:
        return []

    def fetchone(self) -> None:
        return None


class _SlowNearConn:
    def execute(self, sql: str, *_a: Any, **_k: Any) -> _Rows:
        if "binary_quantize" in sql:
            from psycopg.errors import QueryCanceled

            raise QueryCanceled("canceling statement due to statement timeout")
        return _Rows()

    def transaction(self) -> Any:
        import contextlib

        return contextlib.nullcontext()

    def __enter__(self) -> _SlowNearConn:
        return self

    def __exit__(self, *_a: Any) -> None:
        return None


def test_nearest_entity_timeout_degrades_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live 2026-12-14 500: a timed-out nearest-entity query must not fail the answer."""

    class _Pool:
        def connection(self, *_a: Any, **_k: Any) -> _SlowNearConn:
            return _SlowNearConn()

    monkeypatch.setattr(answer_mod, "get_pool", lambda *_a, **_k: _Pool())
    strategies: list[str] = []
    rows = answer_mod._select_entities(
        "who approves packaging artwork?", [0.0] * 4, strategies=strategies, employee_id=None
    )
    assert rows == []
    assert "skipped_entity_nearest_timeout" in strategies


def test_optional_arm_skips_on_error_and_over_budget() -> None:
    """An optional evidence arm never fails an answer; the skip is recorded."""
    import time as _time

    strategies: list[str] = []

    def broken() -> list[str]:
        raise RuntimeError("slow store")

    now = _time.monotonic()
    assert answer_mod._optional("flow", broken, [], strategies, now) == []
    assert answer_mod._optional("decisions", lambda: ["x"], [], strategies, now) == ["x"]
    late = now - answer_mod.OPTIONAL_ARMS_BUDGET_S - 1
    assert answer_mod._optional("journey", lambda: ["y"], [], strategies, late) == []
    assert strategies == ["skipped_flow", "skipped_journey_budget"]


def test_map_step_stops_at_answer_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow map batch is dropped at the budget; finished batches are kept."""
    import time as _time

    def fake_batch(_t: str, _q: str, batch: list[Any], idx: int, *_a: Any) -> Any:
        if idx == 1:
            _time.sleep(3)
        return ([{"relevance": 1, "_order": (idx, 0), "text": f"b{idx}"}], {})

    monkeypatch.setattr(answer_mod, "_map_batch", fake_batch)
    monkeypatch.setattr(answer_mod, "FINAL_CALL_RESERVE_S", 0.0)
    reports = [{"title": str(i)} for i in range(answer_mod.MAP_BATCH * 2)]
    stops: list[str] = []
    d = answer_mod._DEADLINE.set(_time.monotonic() + 1.0)
    s = answer_mod._BUDGET_STOPS.set(stops)
    try:
        started = _time.monotonic()
        consulted: list[dict[str, Any]] = []
        points = answer_mod._map_points("q", reports, _settings(), {}, consulted)
        took = _time.monotonic() - started
    finally:
        answer_mod._DEADLINE.reset(d)
        answer_mod._BUDGET_STOPS.reset(s)
    assert [p["text"] for p in points] == ["b0"]
    assert consulted == reports[: answer_mod.MAP_BATCH]
    assert stops == ["answer_budget_map"]
    assert took < 2.5


def test_slow_arm_is_abandoned_at_its_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hung arm is cut off at its cap instead of holding the answer."""
    import time as _time

    monkeypatch.setattr(answer_mod, "ARM_TIMEOUT_S", 1.0)
    strategies: list[str] = []
    t0 = _time.monotonic()
    out = answer_mod._optional("chunks", lambda: _time.sleep(4) or ["late"], [], strategies, t0)
    assert out == []
    assert strategies == ["skipped_chunks_timeout"]
    assert _time.monotonic() - t0 < 2.5


def test_finished_parallel_arm_is_used_even_over_budget() -> None:
    import time

    from brain.answer import answer as answer_mod

    prefetched = answer_mod._prefetch(lambda: ["item line"])
    prefetched[0].result(timeout=5)
    strategies: list[str] = []
    result = answer_mod._optional(
        "item_trace",
        lambda: ["unused"],
        [],
        strategies,
        time.monotonic() - 10_000,
        prefetched,
    )
    assert result == ["item line"]
    assert strategies == []


def test_expired_map_never_submits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answer_mod, "_time_left", lambda: answer_mod.FINAL_CALL_RESERVE_S)
    monkeypatch.setattr(answer_mod, "ThreadPoolExecutor", lambda **kw: pytest.fail("submitted"))
    assert answer_mod._map_points("q", [{}], _settings(), {}) == []


def test_unfinished_map_call_spends_its_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def slow(*args: Any) -> dict[str, Any]:
        calls.append(1)
        release.wait(3)
        raise answer_mod.AnswerError("late response")

    original = answer_mod._map_batch

    def batch(*args: Any) -> Any:
        try:
            return original(*args)
        finally:
            finished.set()

    monkeypatch.setattr(answer_mod, "_post_chat", slow)
    monkeypatch.setattr(answer_mod, "_map_batch", batch)
    settings = _settings()
    usage = {"frontier_calls": 8}
    reports = [{"title": "Sales", "summary": "", "findings": []}]
    token = answer_mod._DEADLINE.set(time.monotonic() + answer_mod.FINAL_CALL_RESERVE_S + 0.3)
    try:
        assert answer_mod._map_points("q", reports, settings, usage) == []
        assert usage["frontier_calls"] == 9
        monkeypatch.setattr(answer_mod, "_post_chat", lambda *_: GOOD)
        answer_mod._ask("final", settings, usage)
        with pytest.raises(answer_mod.AnswerCapReached):
            answer_mod._ask("extra", settings, usage)
    finally:
        release.set()
        answer_mod._DEADLINE.reset(token)
    assert finished.wait(2)
    assert calls == [1]
    assert usage["frontier_calls"] == 10


@pytest.mark.parametrize("stage", ["answer", "check", "rewrite"])
def test_deadline_bounds_provider_and_retries(monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    timeouts = []
    release = threading.Event()
    blocked = threading.Event()

    def post(payload: Any, **kwargs: Any) -> dict[str, Any]:
        timeouts.append(kwargs["timeout"])
        release.wait(3)
        try:
            kwargs["before_send"](payload)
        except answer_mod.AnswerError:
            blocked.set()
            raise
        return GOOD

    monkeypatch.setattr(answer_mod, "stage_model", lambda *_: "test")
    monkeypatch.setattr(answer_mod, "post_chat_with_rescue", post)
    started = time.monotonic()
    token = answer_mod._DEADLINE.set(started + 0.3)
    try:
        if stage == "answer":
            with pytest.raises(answer_mod.AnswerError):
                answer_mod._ask("q", _settings(), {})
        else:
            assert answer_mod._check_wave(
                [(0, "claim", ["quote"])], _settings(), rewrite=stage == "rewrite"
            ) == ({}, 0)
        assert time.monotonic() - started < 2
        assert len(timeouts) == 1 and 0 < timeouts[0] <= 0.3
    finally:
        release.set()
        answer_mod._DEADLINE.reset(token)
    assert blocked.wait(2)


def test_no_arm_starts_once_only_the_final_answer_time_is_left() -> None:
    """#1675: a lookup whose result cannot be used is never sent."""
    ran: list[int] = []
    strategies: list[str] = []
    token = answer_mod._DEADLINE.set(time.monotonic() + answer_mod.FINAL_CALL_RESERVE_S - 1)
    try:
        prefetched = answer_mod._prefetch(lambda: ran.append(1))
        assert prefetched is None
        out = answer_mod._optional(
            "flow", lambda: ran.append(1), [], strategies, time.monotonic(), prefetched
        )
    finally:
        answer_mod._DEADLINE.reset(token)
    assert out == [] and ran == []
    assert strategies == ["skipped_flow_budget"]


def test_overdue_arms_are_dropped_at_once_and_queued_ones_never_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1675: no extra second per late lookup, and none runs after it is given up."""
    from concurrent.futures import ThreadPoolExecutor

    release = threading.Event()
    ran: list[str] = []
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(answer_mod, "_ARM_POOL", pool)
    monkeypatch.setattr(answer_mod, "ARM_TIMEOUT_S", 0.0)
    strategies: list[str] = []
    try:
        running = answer_mod._prefetch(lambda: release.wait(5))
        queued = answer_mod._prefetch(lambda: ran.append("queued"))
        started = time.monotonic()
        for name, prefetched in (("flow", running), ("decisions", queued)):
            assert answer_mod._optional(name, None, [], strategies, started, prefetched) == []
        assert time.monotonic() - started < 0.9
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert strategies == ["skipped_flow_timeout", "skipped_decisions_timeout"]
    assert ran == []
