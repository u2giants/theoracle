"""Jobs must not hold a pooled connection while waiting on a model (#768).

Holding one idle in transaction across a model call starved the shared
session-pooler pool and stalled the relations workers.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

from brain import function_assign, process_pass


class _Conn:
    def commit(self) -> None:
        pass

    def execute(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])


class _Pool:
    def __init__(self) -> None:
        self.open = 0

    @contextmanager
    def connection(self):
        self.open += 1
        try:
            yield _Conn()
        finally:
            self.open -= 1


def test_function_assign_releases_connection_before_model(monkeypatch):
    pool = _Pool()
    seen: list[int] = []
    monkeypatch.setattr(function_assign, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(function_assign, "_hint_prior", lambda conn, hint: {})
    monkeypatch.setattr(function_assign, "_speaker_priors", lambda conn, sp: {})

    def fake_model(*_a: Any, **_k: Any):
        seen.append(pool.open)
        return {"ops": 1.0}, "m"

    writes: list[str] = []
    monkeypatch.setattr(function_assign, "_classify_chunk_with_model", fake_model)
    monkeypatch.setattr(
        function_assign,
        "_write_chunk_functions",
        lambda conn, chunk_id, *a, **k: writes.append(chunk_id),
    )
    item = {"chunk_id": "c1", "text": "t", "department_hint": None, "speaker": None}
    function_assign._classify_and_write(item, [], {"ops": "f1"}, "h", SimpleNamespace())
    assert seen == [0]
    assert writes == ["c1"]
    assert pool.open == 0


def test_process_pass_releases_connection_before_model(monkeypatch):
    pool = _Pool()
    seen: list[int] = []
    monkeypatch.setattr(process_pass, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(process_pass, "stage_model", lambda *a, **k: "m")
    monkeypatch.setattr(process_pass, "_pending_source_ids", lambda *a, **k: ["s1"])
    context = SimpleNamespace(flow_bearing=True, entity_by_key={}, evidence_by_key={})
    monkeypatch.setattr(process_pass, "_load_context", lambda conn, t: context)

    def fake_model(*_a: Any, **_k: Any):
        seen.append(pool.open)
        return {}

    monkeypatch.setattr(process_pass, "_call_model", fake_model)
    monkeypatch.setattr(process_pass, "validate_steps", lambda *a, **k: ([], {}))
    monkeypatch.setattr(process_pass, "_attribute_process", lambda *a, **k: None)
    monkeypatch.setattr(process_pass, "_record_process_notes", lambda *a, **k: None)
    stats = process_pass.run_process_pass(settings=SimpleNamespace())
    assert seen == [0]
    assert stats["skipped"] == 1
    assert pool.open == 0


def test_pending_chunks_is_bounded_with_timeout():
    calls: list[tuple[str, Any]] = []

    class _C:
        def execute(self, sql: str, params: Any = None) -> Any:
            calls.append((sql, params))
            return SimpleNamespace(fetchall=lambda: [])

    assert function_assign._pending_chunks(_C(), "h", limit=7) == []
    assert "statement_timeout" in calls[0][0]
    sql, params = calls[1]
    assert "ORDER BY c.id LIMIT %s" in sql
    assert params == ("h", 7)


def test_final_function_batch_queues_report_refresh_in_rollup_transaction(monkeypatch):
    conn = _Conn()
    steps = Mock()
    steps.aggregate_entities.return_value = 1
    monkeypatch.setattr(conn, "commit", steps.commit)
    pool = SimpleNamespace(connection=lambda: nullcontext(conn))
    monkeypatch.setattr(function_assign, "get_pool", lambda: pool)
    monkeypatch.setattr(
        function_assign, "load_functions", lambda conn: [{"key": "ops", "id": "f1"}]
    )
    monkeypatch.setattr(function_assign, "_pending_chunks", lambda *args: [])
    monkeypatch.setattr(function_assign, "stage_model", lambda *args: "m")
    monkeypatch.setattr(function_assign, "_aggregate_sources", lambda *args: 1)
    monkeypatch.setattr(function_assign, "_aggregate_entities", steps.aggregate_entities)
    monkeypatch.setattr(function_assign, "backfill_eval_functions", lambda conn: 0)
    monkeypatch.setattr(function_assign, "insert_job", steps.insert_job)

    function_assign.run_function_assign(settings=SimpleNamespace())

    assert steps.mock_calls == [
        call.commit(),
        call.aggregate_entities(conn),
        call.insert_job(conn, "communities", {}),
        call.commit(),
    ]
