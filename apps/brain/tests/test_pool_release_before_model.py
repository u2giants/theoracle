"""Jobs must not hold a pooled connection while waiting on a model (#768).

Holding one idle in transaction across a model call starved the shared
session-pooler pool and stalled the relations workers.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from brain import function_assign, process_pass
from brain.intake import ingest, passwords, private_talk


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
    stats = process_pass.run_process_pass(
        settings=SimpleNamespace(brain_process_pass_parallel=4)
    )
    assert seen == [0]
    assert stats["skipped"] == 1
    assert pool.open == 0


def test_process_pass_documents_wait_for_the_model_together(monkeypatch):
    """#520: one at a time, 100 documents held the other rebuild jobs back for 85 minutes."""
    pool = _Pool()
    monkeypatch.setattr(process_pass, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(process_pass, "stage_model", lambda *a, **k: "m")
    names = [f"s{n}" for n in range(4)]
    monkeypatch.setattr(
        process_pass, "_pending_source_ids", lambda conn, h, one: [one] if one else names
    )
    monkeypatch.setattr(
        process_pass,
        "_load_context",
        lambda conn, t: SimpleNamespace(
            name=t, flow_bearing=True, entity_by_key={}, evidence_by_key={}
        ),
    )
    everyone = threading.Barrier(len(names), timeout=10)
    held: list[int] = []

    def fake_model(context: Any, _settings: Any):
        everyone.wait()  # breaks unless all of them are asked at the same time
        held.append(pool.open)
        if context.name == "s1":
            raise process_pass.ProcessPassError("unreadable reply")
        return {"from": context.name}

    monkeypatch.setattr(process_pass, "_call_model", fake_model)
    monkeypatch.setattr(process_pass, "validate_steps", lambda *a, **k: ([], {}))
    monkeypatch.setattr(process_pass, "still_shared", lambda *a, **k: True)
    pairs: list[tuple[str, str]] = []
    monkeypatch.setattr(
        process_pass,
        "_attribute_process",
        lambda payload, context, conn: pairs.append((payload["from"], context.name)),
    )
    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        process_pass,
        "_record_process_notes",
        lambda conn, target, marker: notes.append((target, marker["status"])),
    )
    stats = process_pass.run_process_pass(
        settings=SimpleNamespace(brain_process_pass_parallel=4)
    )
    good = [name for name in names if name != "s1"]
    assert pairs == [(name, name) for name in good]  # each answer with its own document
    assert notes == [(name, "failed" if name == "s1" else "unnamed") for name in names]
    assert (stats["skipped"], stats["failed"]) == (len(good), 1)
    assert set(held) == {0}

    # A refusal over billing ends the run with nothing marked failed, so the document
    # is read later, and the answers already paid for are kept.
    notes.clear()
    refusal = process_pass.ProcessPassError("provider returned HTTP 402")
    refusal.http_status = 402

    def refuse_first(context: Any, _settings: Any):
        if context.name == "s0":
            raise refusal
        return {"from": context.name}

    monkeypatch.setattr(process_pass, "_call_model", refuse_first)
    with pytest.raises(process_pass.ProcessPassError) as refused:
        process_pass.run_process_pass(settings=SimpleNamespace(brain_process_pass_parallel=4))
    assert refused.value is refusal
    assert notes == [("s1", "unnamed"), ("s2", "unnamed"), ("s3", "unnamed")]


def test_pending_chunks_is_bounded_with_timeout(monkeypatch: Any):
    calls: list[tuple[str, Any]] = []
    ranges = [("00", "07"), ("08", "0f"), ("10", "17")]
    ids = [f"chunk-{index}" for index in range(7)]

    class _C:
        def execute(self, sql: str, params: Any = None) -> Any:
            calls.append((sql, params))
            if "SELECT c.id::text FROM cmap.chunk" in sql:
                offset = 0 if params[0] == ranges[0][0] else 4
                count = 4 if offset == 0 else 3
                return SimpleNamespace(
                    fetchall=lambda: [(item,) for item in ids[offset : offset + count]]
                )
            if "SELECT c.id::text, c.text, c.locator" in sql:
                return SimpleNamespace(
                    fetchall=lambda: [
                        (item, "text", {}, None, "origin", "source") for item in ids
                    ]
                )
            return SimpleNamespace(fetchall=lambda: [])

    from brain import function_assign as fa_mod

    monkeypatch.setattr(fa_mod, "uuid_ranges", lambda _buckets: ranges)
    monkeypatch.setattr(fa_mod.random, "randrange", lambda _count: 0)
    result = function_assign._pending_chunks(_C(), "h", limit=7)
    assert [item["chunk_id"] for item in result] == ids
    assert calls[0][0] == f"SET LOCAL statement_timeout = '{fa_mod.PENDING_STATEMENT_TIMEOUT}'"
    scan_calls = [call for call in calls if "SELECT c.id::text FROM cmap.chunk" in call[0]]
    assert len(scan_calls) == 2  # stops once the limit is filled
    for (sql, params), bounds in zip(scan_calls, ranges[:2], strict=True):
        assert "c.id >= %s::uuid AND c.id <= %s::uuid" in sql
        assert params == bounds
        assert "c.text" not in sql and "cmap.source" not in sql
    detail_sql, detail_params = next(
        call for call in calls if "SELECT c.id::text, c.text, c.locator" in call[0]
    )
    assert "WHERE c.id = ANY(%s::uuid[])" in detail_sql
    assert detail_params == (ids,)
    assert calls[-1][0] == "SET LOCAL statement_timeout = DEFAULT"


def test_pending_read_failure_is_not_replaced_by_an_aborted_transaction() -> None:
    """#1921: the job must record the timeout, not the reset that followed it."""
    from brain.function_assign import _pending_chunks

    class _Failing:
        def execute(self, sql: str, params: object = None) -> object:
            if "FROM cmap.chunk c" in sql:
                raise TimeoutError("canceling statement due to statement timeout")
            assert "DEFAULT" not in sql, "reset ran in a failed transaction"
            return None

    with pytest.raises(TimeoutError):
        _pending_chunks(_Failing(), "h")


class _IntakeConn:
    def __init__(self, pool: _IntakePool) -> None:
        self.pool = pool
        self.queries: list[tuple[str, Any]] = []

    def commit(self) -> None:
        self.pool.lock_held = False

    def rollback(self) -> None:
        self.pool.lock_held = False

    def execute(self, sql: str, params: Any = None) -> Any:
        self.queries.append((sql, params))
        self.pool.queries.append((sql, params))
        if "pg_advisory_xact_lock" in sql:
            self.pool.lock_held = True
            return SimpleNamespace(fetchone=lambda: (None,), fetchall=lambda: [])
        if "COALESCE(sum(usd), 0)" in sql:
            return SimpleNamespace(fetchone=lambda: (0.0,), fetchall=lambda: [])
        if "FROM cmap.private_check" in sql and sql.startswith("SELECT"):
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
        if "private_talk_since" in sql:
            return SimpleNamespace(fetchone=lambda: (True,), fetchall=lambda: [])
        if "FROM cmap.intake_thread" in sql and sql.startswith("SELECT verdict, source_id"):
            return SimpleNamespace(fetchone=lambda: ("kept", None), fetchall=lambda: [])
        if "mandatory_erasure" in sql:
            return SimpleNamespace(fetchone=lambda: (False,), fetchall=lambda: [])
        if "FROM cmap.source WHERE sha256" in sql:
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])


class _IntakePool:
    def __init__(self) -> None:
        self.open = 0
        self.lock_held = False
        self.queries: list[tuple[str, Any]] = []

    @contextmanager
    def connection(self):
        self.open += 1
        conn = _IntakeConn(self)
        try:
            yield conn
        finally:
            self.lock_held = False
            self.open -= 1


def test_private_talk_releases_connection_before_model(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _IntakePool()
    seen: list[tuple[int, bool]] = []
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "stage_model", lambda *a, **k: "test-model")
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 30.0)

    def fake_chat(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append((pool.open, pool.lock_held))
        return {
            "choices": [{"message": {"content": '{"private": [{"first": 0, "last": 0, "kind": "health"}]}'}}],
            "usage": {"cost": 0.001},
        }

    monkeypatch.setattr(private_talk, "stage_chat", fake_chat)
    turns = [
        {"speaker": "Kim", "text": "Out for knee surgery.", "timestamp": "2026-12-25T10:00:00+00:00"},
        {"speaker": "Kim", "text": "PO 4471 ships Friday.", "timestamp": "2026-12-25T10:01:00+00:00"},
    ]
    res = private_talk.drop_private(None, turns, "email")
    assert res is not None and res.lines == 1
    assert [t["text"] for t in res.turns] == ["PO 4471 ships Friday."]

    page = private_talk.business_of_page(None, ["Out for knee surgery.", "Steps: pack box"])
    assert page == {1: "Steps: pack box"}

    assert seen == [(0, False), (0, False)]
    assert pool.open == 0
    inserts = [q for q in pool.queries if q[0].startswith("INSERT INTO cmap.private_check")]
    assert len(inserts) == 2


def test_passwords_releases_connection_before_model(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _IntakePool()
    seen: list[tuple[int, bool]] = []
    secret = "Kite" + "!2041x"
    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(passwords, "stage_model", lambda *a, **k: "test-model")

    def fake_chat(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append((pool.open, pool.lock_held))
        return {
            "choices": [
                {"message": {"content": f'{{"secrets": [{{"line": 1, "value": "{secret}"}}]}}'}}
            ]
        }

    monkeypatch.setattr(passwords, "stage_chat", fake_chat)
    rows = [{"body_text": "NAS password?", "raw": {}}, {"body_text": secret, "raw": {}}]
    removed = passwords.strip_passwords(rows, use_pool=True)
    assert removed.values == 1 and not removed.guessed
    assert rows[1]["body_text"] == passwords.PASSWORD_REMOVED
    assert seen == [(0, False)]
    assert pool.open == 0
    assert any(q[0].startswith("INSERT INTO cmap.private_check") for q in pool.queries)


def test_ingest_thread_releases_lock_and_connection_before_private_talk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _IntakePool()
    seen: list[tuple[str, int, bool]] = []
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    item_reads = 0
    uploaded: list[bytes] = []

    class _Store:
        def upload(self, _path: str, data: bytes, _ctype: str) -> None:
            uploaded.append(data)

    def fake_items(_conn: Any, _origin: str, _key: str) -> list[dict[str, Any]]:
        nonlocal item_reads
        item_reads += 1
        # Simulate a message arriving between pre-check (read 1) and lock (read 2).
        text = "PO 4471 ships Friday." if item_reads == 1 else "PO 4471 ships Monday."
        return [
            {
                "id": "m1",
                "author_ref": "a",
                "sent_at": t0,
                "body_text": text,
                "raw": {},
                "drop_reason": None,
                "collected_at": t0,
                "files": None,
            }
        ]

    def fake_chat(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append(("private_talk", pool.open, pool.lock_held))
        return {"choices": [{"message": {"content": '{"private": []}'}}], "usage": {"cost": 0.001}}

    monkeypatch.setattr(ingest, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(passwords, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "stage_model", lambda *a, **k: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", fake_chat)
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 30.0)
    monkeypatch.setattr(ingest, "_items", fake_items)
    monkeypatch.setattr(ingest.storage_mod, "get_storage", _Store)

    outcome, _ = ingest.ingest_thread(None, "teams_chat", "k1", "t", t0)
    assert outcome == "created"
    assert len(seen) == 2
    assert all((op, held) == (0, False) for _, op, held in seen)
    assert pool.open == 0 and not pool.lock_held
    assert uploaded and b"Monday" in uploaded[-1]


def test_private_talk_and_passwords_release_pool_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _IntakePool()
    seen: list[tuple[int, bool]] = []
    passwords._ask.cache_clear()
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(passwords, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "stage_model", lambda *a, **k: "test-model")
    monkeypatch.setattr(passwords, "stage_model", lambda *a, **k: "test-model")
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 30.0)

    def fail_private(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append((pool.open, pool.lock_held))
        raise private_talk.PrivateTalkError("HTTP 500 timeout")

    def fail_passwords(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append((pool.open, pool.lock_held))
        raise passwords.PasswordCheckError("HTTP 500 timeout")

    monkeypatch.setattr(private_talk, "stage_chat", fail_private)
    monkeypatch.setattr(passwords, "stage_chat", fail_passwords)

    turns = [{"speaker": "Kim", "text": "PO 4471 ships.", "timestamp": "2026-12-25T10:00:00+00:00"}]
    with pytest.raises(private_talk.PrivateTalkError, match="HTTP 500"):
        private_talk.drop_private(None, turns, "email")
    assert pool.open == 0

    rows = [{"body_text": "NAS password?", "raw": {}}, {"body_text": "Kite!2041x", "raw": {}}]
    with pytest.raises(passwords.PasswordCheckError, match="HTTP 500"):
        passwords.strip_passwords(rows, use_pool=True)
    assert seen == [(0, False), (0, False)]
    assert pool.open == 0
    assert not any(q[0].startswith("INSERT INTO cmap.private_check") for q in pool.queries)

