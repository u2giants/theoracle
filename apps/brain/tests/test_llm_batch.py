"""Unit tests for OpenAI native batch submission & ID reconciliation (#607 step 2.4).

Covers:
- Successful 3-round batch execution with ``cached_tokens`` accounting
- Partial per-item failures inside a completed batch (error file / non-200)
- Expired batch handling and clean fallback to synchronous extraction
- <=30-minute poll deadline cap and best-effort cancellation on timeout
- Missing, duplicate, and foreign ``custom_id`` rejection (§9a ``test_result_id_mismatch_rejected``)
- Missing ``OPENAI_API_KEY`` warning and fallback to synchronous ``_process_window``
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import pytest

from brain import llm_batch
from brain.config import Settings, get_settings
from brain.extract import relations as rel_mod
from brain.llm_batch import (
    MAX_POLL_DEADLINE_SECONDS,
    BatchError,
    BatchExpiredError,
    BatchItem,
    BatchResult,
    BatchTimeoutError,
    build_responses_batch_jsonl,
    reconcile_batch_results,
    submit_and_wait_batch,
)


class _FakeHttpResp:
    def __init__(
        self,
        body: dict[str, Any] | bytes,
        status_code: int = 200,
    ) -> None:
        self.status_code = status_code
        if isinstance(body, bytes):
            self.content = body
            self.text = body.decode("utf-8", errors="replace")
            self._json: dict[str, Any] | None = None
        else:
            self._json = body
            self.text = json.dumps(body)
            self.content = self.text.encode("utf-8")

    def json(self) -> dict[str, Any]:
        if self._json is None:
            return json.loads(self.text)
        return self._json


def _responses_line(
    custom_id: str,
    payload: dict[str, Any] | str,
    *,
    status_code: int = 200,
    body_status: str = "completed",
    input_tokens: int = 500,
    cached_tokens: int = 128,
    output_tokens: int = 200,
) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {
        "id": f"batch_req_{custom_id}",
        "custom_id": custom_id,
        "response": {
            "status_code": status_code,
            "body": {
                "status": body_status,
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ],
                "usage": {
                    "input_tokens": input_tokens,
                    "input_tokens_details": {"cached_tokens": cached_tokens},
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                },
            },
        },
        "error": None,
    }


def test_build_jsonl_appends_json_hint_and_strips_prefix() -> None:
    raw = build_responses_batch_jsonl(
        "openai/gpt-5.2",
        [
            BatchItem(custom_id="p1", prompt="Extract operational facts."),
            BatchItem(custom_id="p2", prompt="Return JSON only for this passage."),
        ],
    )
    rows = [json.loads(line) for line in raw.splitlines()]
    assert [r["custom_id"] for r in rows] == ["p1", "p2"]
    assert rows[0]["body"]["model"] == "gpt-5.2"
    assert rows[0]["url"] == "/v1/responses"
    assert "json" in rows[0]["body"]["input"][0]["content"].lower()
    assert (
        rows[1]["body"]["input"][0]["content"] == "Return JSON only for this passage."
    )


def test_result_id_mismatch_rejected() -> None:
    """§9a adversarial gate: missing, duplicate, or foreign passage ids raise BatchError."""
    valid_a = _responses_line("chunk-a", {"relations": [], "new_mentions": []})
    valid_b = _responses_line("chunk-b", {"relations": [], "new_mentions": []})
    foreign = _responses_line("chunk-foreign", {"relations": [], "new_mentions": []})

    # 1. Foreign passage ID in output
    with pytest.raises(BatchError, match="foreign custom_id"):
        reconcile_batch_results(
            ["chunk-a"],
            [valid_a, foreign],
            parse=rel_mod.parse_relations_json,
        )

    # 2. Foreign passage ID in error file
    with pytest.raises(BatchError, match="foreign custom_id"):
        reconcile_batch_results(
            ["chunk-a"],
            [valid_a],
            [{"custom_id": "chunk-intruder", "error": {"message": "boom"}}],
            parse=rel_mod.parse_relations_json,
        )

    # 3. Duplicate passage ID in output
    with pytest.raises(BatchError, match="duplicate custom_id"):
        reconcile_batch_results(
            ["chunk-a", "chunk-b"],
            [valid_a, valid_a, valid_b],
            parse=rel_mod.parse_relations_json,
        )

    # 4. Duplicate passage ID across output and error files
    with pytest.raises(BatchError, match="duplicate custom_id"):
        reconcile_batch_results(
            ["chunk-a"],
            [valid_a],
            [{"custom_id": "chunk-a", "error": {"message": "dup"}}],
            parse=rel_mod.parse_relations_json,
        )

    # 5. Missing requested passage ID
    with pytest.raises(BatchError, match="missing 1 requested custom_id"):
        reconcile_batch_results(
            ["chunk-a", "chunk-b"],
            [valid_a],
            parse=rel_mod.parse_relations_json,
        )


def test_submit_and_wait_batch_success_partial_failure_and_file_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mocked OpenAI /v1/batches: polls through validating -> completed, preserves
    healthy items on partial failure, records cached_tokens, and deletes temp files."""
    deleted_files: list[str] = []
    polls = [0]

    out_jsonl = (
        json.dumps(
            _responses_line(
                "c-ok",
                {"relations": [{"from": "m1", "to": "m2"}], "new_mentions": []},
                input_tokens=600,
                cached_tokens=256,
                output_tokens=140,
            )
        )
        + "\n"
    ).encode("utf-8")
    err_jsonl = (
        json.dumps({"custom_id": "c-err", "error": {"message": "rate_limit_exceeded"}})
        + "\n"
    ).encode("utf-8")

    def fake_post(url: str, **kw: Any) -> _FakeHttpResp:
        if url.endswith("/files"):
            assert kw["data"] == {"purpose": "batch"}
            return _FakeHttpResp({"id": "file_in_123"}, 200)
        if url.endswith("/batches"):
            assert kw["json"]["input_file_id"] == "file_in_123"
            assert kw["json"]["endpoint"] == "/v1/responses"
            return _FakeHttpResp({"id": "batch_abc_123", "status": "validating"}, 200)
        raise AssertionError(f"unexpected POST {url}")

    def fake_get(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        if url.endswith("/batches/batch_abc_123"):
            polls[0] += 1
            if polls[0] == 1:
                return _FakeHttpResp(
                    {"id": "batch_abc_123", "status": "in_progress"}, 200
                )
            return _FakeHttpResp(
                {
                    "id": "batch_abc_123",
                    "status": "completed",
                    "output_file_id": "file_out_456",
                    "error_file_id": "file_err_789",
                },
                200,
            )
        if url.endswith("/files/file_out_456/content"):
            return _FakeHttpResp(out_jsonl, 200)
        if url.endswith("/files/file_err_789/content"):
            return _FakeHttpResp(err_jsonl, 200)
        raise AssertionError(f"unexpected GET {url}")

    def fake_delete(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        deleted_files.append(url.rsplit("/", 1)[-1])
        return _FakeHttpResp({"deleted": True}, 200)

    monkeypatch.setattr(llm_batch.httpx, "post", fake_post)
    monkeypatch.setattr(llm_batch.httpx, "get", fake_get)
    monkeypatch.setattr(llm_batch.httpx, "delete", fake_delete)

    res = submit_and_wait_batch(
        "openai/gpt-5.2",
        [
            BatchItem(custom_id="c-ok", prompt="Return JSON."),
            BatchItem(custom_id="c-err", prompt="Return JSON."),
        ],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        sleep_fn=lambda _s: None,
    )
    assert res["c-ok"].status == "ok"
    assert res["c-ok"].payload == {
        "relations": [{"from": "m1", "to": "m2"}],
        "new_mentions": [],
    }
    assert res["c-ok"].usage == {
        "prompt_tokens": 600,
        "completion_tokens": 140,
        "cached_tokens": 256,
        "total_tokens": 740,
    }
    assert res["c-err"].status == "error"
    assert res["c-err"].payload is None
    assert set(deleted_files) == {"file_in_123", "file_out_456", "file_err_789"}


def test_submit_and_wait_batch_expiry_and_thirty_minute_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expired batches raise BatchExpiredError; deadlines >30m are rejected;
    timeouts cancel the remote batch and raise BatchTimeoutError."""
    with pytest.raises(ValueError, match="poll_deadline_seconds"):
        submit_and_wait_batch(
            "openai/gpt-5.2",
            [BatchItem(custom_id="c1", prompt="Return JSON.")],
            settings=Settings(openai_api_key="sk-test"),
            parse=rel_mod.parse_relations_json,
            poll_deadline_seconds=MAX_POLL_DEADLINE_SECONDS + 1.0,
        )

    monkeypatch.setattr(
        llm_batch.httpx,
        "post",
        lambda url, **_kw: _FakeHttpResp(
            {"id": "file_in_exp"}
            if url.endswith("/files")
            else {"id": "batch_exp", "status": "expired"},
            200,
        ),
    )
    monkeypatch.setattr(
        llm_batch.httpx,
        "delete",
        lambda *_a, **_kw: _FakeHttpResp({"deleted": True}, 200),
    )
    with pytest.raises(BatchExpiredError, match="expired"):
        submit_and_wait_batch(
            "openai/gpt-5.2",
            [BatchItem(custom_id="c1", prompt="Return JSON.")],
            settings=Settings(openai_api_key="sk-test"),
            parse=rel_mod.parse_relations_json,
            sleep_fn=lambda _s: None,
        )

    cancelled: list[str] = []

    def post_timeout(url: str, **_kw: Any) -> _FakeHttpResp:
        if url.endswith("/files"):
            return _FakeHttpResp({"id": "file_in_to"}, 200)
        if url.endswith("/batches"):
            return _FakeHttpResp({"id": "batch_to", "status": "in_progress"}, 200)
        if url.endswith("/batches/batch_to/cancel"):
            cancelled.append("batch_to")
            return _FakeHttpResp({"id": "batch_to", "status": "cancelling"}, 200)
        raise AssertionError(url)

    clock = [0.0]

    def fake_clock() -> float:
        val = clock[0]
        clock[0] += 10.0
        return val

    monkeypatch.setattr(llm_batch.httpx, "post", post_timeout)
    monkeypatch.setattr(
        llm_batch.httpx,
        "get",
        lambda *_a, **_kw: _FakeHttpResp(
            {"id": "batch_to", "status": "in_progress"}, 200
        ),
    )
    with pytest.raises(BatchTimeoutError, match="deadline"):
        submit_and_wait_batch(
            "openai/gpt-5.2",
            [BatchItem(custom_id="c1", prompt="Return JSON.")],
            settings=Settings(openai_api_key="sk-test"),
            parse=rel_mod.parse_relations_json,
            poll_deadline_seconds=15.0,
            sleep_fn=lambda _s: None,
            clock_fn=fake_clock,
        )
    assert cancelled == ["batch_to"]


def test_handle_relations_message_batch_three_rounds_and_missing_key_fallback(
    db: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """handle_relations uses 3 batch rounds when OPENAI_API_KEY is set on an
    openai/* message seat, and logs a warning + falls back to sync when unset."""
    from psycopg.types.json import Json

    from tests.conftest import fake_embeddings

    fake_embeddings(monkeypatch)
    monkeypatch.setattr(rel_mod, "after_source_relations", lambda _sid: None)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_RELATIONS_FLEX", "false")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("BRAIN_OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()

    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin) "
        "VALUES ('transcript', 'Batch msg test', 'cmap/b/1', 'sha-b1', 40, 'teams_chat') "
        "RETURNING id::text"
    ).fetchone()[0]
    passage = "Dana: Send the Fall mug spec before Friday."
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, %s, %s, 12)",
        (sid, Json({"turn": 1, "speaker": "Dana"}), passage),
    )
    db.commit()

    sync_calls: list[int] = []
    valid_payload = {
        "relations": [
            {
                "from": "x1",
                "to": "x2",
                "type": "APPLIES_TO",
                "description": "Dana asked to send the Fall mug spec before Friday.",
                "stance": "report",
                "confidence": 0.9,
                "quote": "Send the Fall mug spec before Friday.",
            }
        ],
        "new_mentions": [
            {
                "key": "x1",
                "type": "Artifact",
                "name": "Fall mug spec",
                "quote": "Send the Fall mug spec before Friday.",
            },
            {
                "key": "x2",
                "type": "Product",
                "name": "Fall mug",
                "quote": "Send the Fall mug spec before Friday.",
            },
        ],
    }

    def fake_sync_post(
        messages: list[dict[str, Any]], settings: Any, max_tokens: int = 8000
    ) -> dict[str, Any]:
        del messages, settings, max_tokens
        sync_calls.append(1)
        return {
            "choices": [{"message": {"content": json.dumps(valid_payload)}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        }

    monkeypatch.setattr(rel_mod, "_post_chat", fake_sync_post)

    with caplog.at_level(logging.WARNING):
        rel_mod.handle_relations({"payload": {"source_id": sid}})
    assert len(sync_calls) == 3
    assert any("OPENAI_API_KEY is not set" in rec.message for rec in caplog.records)

    # Reset extraction and run with OPENAI_API_KEY set -> 3 native batch rounds, 0 sync calls
    db.execute("DELETE FROM cmap.extraction WHERE stage = 'relations'")
    db.execute("DELETE FROM cmap.relation")
    db.commit()
    sync_calls.clear()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-batch-live-test")
    get_settings.cache_clear()

    batch_rounds: list[list[str]] = []

    def fake_submit_batch(
        model: str,
        items: list[BatchItem],
        *,
        settings: Settings,
        parse: Any,
        **_kw: Any,
    ) -> dict[str, BatchResult]:
        del settings, parse
        assert model == "openai/gpt-5.2"
        batch_rounds.append([it.custom_id for it in items])
        return {
            it.custom_id: BatchResult(
                custom_id=it.custom_id,
                status="ok",
                payload=valid_payload,
                usage={
                    "prompt_tokens": 200,
                    "completion_tokens": 80,
                    "cached_tokens": 64,
                    "total_tokens": 280,
                },
            )
            for it in items
        }

    monkeypatch.setattr(rel_mod, "submit_and_wait_batch", fake_submit_batch)
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) "
        "VALUES ('relations', %s, 'running') RETURNING id",
        (Json({"source_id": sid}),),
    ).fetchone()[0]
    db.commit()

    rel_mod.handle_relations({"id": job_id, "payload": {"source_id": sid}})
    get_settings.cache_clear()

    assert len(batch_rounds) == 3, (
        "Pass 1, Pass 2, and Pass 3 each ran as a batch round"
    )
    assert sync_calls == []
    stored_rels = db.execute(
        "SELECT rel_type, quote FROM cmap.relation r JOIN cmap.chunk c ON c.id = r.chunk_id "
        "WHERE c.source_id = %s",
        (sid,),
    ).fetchall()
    assert stored_rels == [("APPLIES_TO", "Send the Fall mug spec before Friday.")]
    usage = db.execute(
        "SELECT payload->'usage' FROM cmap.job WHERE id = %s", (job_id,)
    ).fetchone()[0]
    assert usage["batch_rounds"] == 3
    assert usage["frontier_cached_tokens"] == 192


def test_submit_and_wait_batch_salvages_stalled_tail_via_flex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When /v1/batches stalls on tail items, salvage_with_flex cancels the batch,
    harvests completed output_file_id rows, and completes remaining items on flex."""
    cancelled: list[str] = []
    flex_seen: list[str] = []
    polls = [0]
    partial_seen: list[tuple[list[str], list[str]]] = []

    out_jsonl = (
        json.dumps(
            _responses_line(
                "c-done",
                {"relations": [], "new_mentions": []},
                input_tokens=300,
                cached_tokens=64,
                output_tokens=50,
            )
        )
        + "\n"
    ).encode("utf-8")

    def fake_post(url: str, **kw: Any) -> _FakeHttpResp:
        if url.endswith("/files"):
            return _FakeHttpResp({"id": "file_in_s"}, 200)
        if url.endswith("/batches"):
            return _FakeHttpResp(
                {
                    "id": "batch_stall",
                    "status": "in_progress",
                    "request_counts": {"total": 2, "completed": 1, "failed": 0},
                },
                200,
            )
        if url.endswith("/batches/batch_stall/cancel"):
            cancelled.append("batch_stall")
            return _FakeHttpResp({"id": "batch_stall", "status": "cancelling"}, 200)
        if url.endswith("/responses"):
            assert kw["json"]["service_tier"] == "flex"
            flex_seen.append(kw["json"]["model"])
            return _FakeHttpResp(
                {
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": '{"relations": [{"from": "m1", "to": "m2"}], "new_mentions": []}',
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": 310,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens": 60,
                        "total_tokens": 370,
                    },
                },
                200,
            )
        raise AssertionError(url)

    def fake_get(url: str, **_kw: Any) -> _FakeHttpResp:
        if url.endswith("/batches/batch_stall"):
            polls[0] += 1
            if cancelled:
                return _FakeHttpResp(
                    {
                        "id": "batch_stall",
                        "status": "cancelled",
                        "output_file_id": "file_out_partial",
                    },
                    200,
                )
            return _FakeHttpResp(
                {
                    "id": "batch_stall",
                    "status": "in_progress",
                    "request_counts": {"total": 2, "completed": 1, "failed": 0},
                },
                200,
            )
        if url.endswith("/files/file_out_partial/content"):
            return _FakeHttpResp(out_jsonl, 200)
        raise AssertionError(url)

    clock = [0.0]

    def fake_clock() -> float:
        val = clock[0]
        clock[0] += 5.0
        return val

    monkeypatch.setattr(llm_batch.httpx, "post", fake_post)
    monkeypatch.setattr(llm_batch.httpx, "get", fake_get)
    monkeypatch.setattr(
        llm_batch.httpx,
        "delete",
        lambda *_a, **_kw: _FakeHttpResp({"deleted": True}, 200),
    )

    out = submit_and_wait_batch(
        "openai/gpt-5.2",
        [
            BatchItem(custom_id="c-done", prompt="Return JSON."),
            BatchItem(custom_id="c-tail", prompt="Return JSON."),
        ],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        salvage_with_flex=True,
        stall_salvage_seconds=5.0,
        sleep_fn=lambda _s: None,
        clock_fn=fake_clock,
        on_partial=lambda r: partial_seen.append((sorted(r), list(flex_seen))),
    )
    # #768: completed items reach the caller before the flex tail runs.
    assert partial_seen == [(["c-done"], [])]
    assert cancelled == ["batch_stall"]
    assert flex_seen == ["gpt-5.2"]
    assert out["c-done"].status == "ok"
    assert out["c-tail"].status == "ok"
    assert len(out["c-tail"].payload["relations"]) == 1


@pytest.mark.parametrize("status", ["validating", "in_progress", "finalizing"])
def test_zero_done_batch_polls_until_deadline_before_flex(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    now = 0.0
    poll_times: list[float] = []
    cancel_times: list[float] = []
    flex_times: list[float] = []
    batch = {
        "id": "batch_zero",
        "status": status,
        "request_counts": {"total": 1, "completed": 0, "failed": 0},
    }
    payload = {"relations": [], "new_mentions": []}

    def fake_post(url: str, **kwargs: Any) -> _FakeHttpResp:
        if url.endswith("/files"):
            return _FakeHttpResp({"id": "file_in_zero"})
        if url.endswith("/batches"):
            return _FakeHttpResp(batch)
        if url.endswith("/batches/batch_zero/cancel"):
            cancel_times.append(now)
            return _FakeHttpResp({"id": "batch_zero", "status": "cancelling"})
        if url.endswith("/responses"):
            assert cancel_times == [now]
            assert kwargs["json"]["service_tier"] == "flex"
            flex_times.append(now)
            return _FakeHttpResp(_responses_line("c1", payload)["response"]["body"])
        raise AssertionError(url)

    def fake_get(url: str, **_kwargs: Any) -> _FakeHttpResp:
        assert url.endswith("/batches/batch_zero")
        assert cancel_times == []
        assert flex_times == []
        poll_times.append(now)
        return _FakeHttpResp(batch)

    def fake_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(llm_batch.httpx, "post", fake_post)
    monkeypatch.setattr(llm_batch.httpx, "get", fake_get)
    monkeypatch.setattr(
        llm_batch.httpx, "delete", lambda *_a, **_kw: _FakeHttpResp({"deleted": True})
    )

    out = submit_and_wait_batch(
        "openai/gpt-5.2",
        [BatchItem(custom_id="c1", prompt="Return JSON.")],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        salvage_with_flex=True,
        stall_salvage_seconds=2.0,
        poll_deadline_seconds=5.0,
        initial_backoff_seconds=1.0,
        max_backoff_seconds=1.0,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now,
    )

    assert poll_times == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert cancel_times == [5.0]
    assert flex_times == [5.0]
    assert out["c1"].status == "ok"
    assert out["c1"].payload == payload


def test_handle_relations_coalesces_queued_message_jobs_into_three_batch_rounds(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Multiple queued message-source relations jobs coalesce into 3 batch rounds total."""
    from psycopg.types.json import Json

    from tests.conftest import fake_embeddings

    fake_embeddings(monkeypatch)
    monkeypatch.setattr(rel_mod, "after_source_relations", lambda _sid: None)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_RELATIONS_FLEX", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-coalesce")
    get_settings.cache_clear()

    sids: list[str] = []
    jids: list[Any] = []
    for idx in range(3):
        sid = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, read_state) "
            "VALUES ('transcript', %s, %s, %s, 30, 'email', 'extracting') RETURNING id::text",
            (f"Thread {idx}", f"cmap/c/{idx}", f"sha-coal-{idx}"),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, %s, %s, 10)",
            (sid, Json({"turn": 1}), f"Alex: Approve tooling spec {idx}."),
        )
        state = "running" if idx == 0 else "queued"
        jid = db.execute(
            "INSERT INTO cmap.job (kind, payload, state) "
            "VALUES ('relations', %s, %s) RETURNING id",
            (Json({"source_id": sid}), state),
        ).fetchone()[0]
        sids.append(str(sid))
        jids.append(jid)
    db.commit()

    rounds: list[int] = []

    def fake_submit_batch(
        model: str,
        items: list[BatchItem],
        **_kw: Any,
    ) -> dict[str, BatchResult]:
        assert model == "openai/gpt-5.2"
        rounds.append(len(items))
        out: dict[str, BatchResult] = {}
        for item in items:
            m_idx = 0
            for k in range(3):
                if f"tooling spec {k}." in item.prompt:
                    m_idx = k
                    break
            quote = f"Approve tooling spec {m_idx}."
            out[item.custom_id] = BatchResult(
                custom_id=item.custom_id,
                status="ok",
                payload={
                    "relations": [
                        {
                            "from": "x1",
                            "to": "x2",
                            "type": "APPLIES_TO",
                            "description": f"Alex asked to approve tooling spec {m_idx}.",
                            "stance": "report",
                            "confidence": 0.9,
                            "quote": quote,
                        }
                    ],
                    "new_mentions": [
                        {
                            "key": "x1",
                            "type": "Decision",
                            "name": f"approval {m_idx}",
                            "quote": quote,
                        },
                        {
                            "key": "x2",
                            "type": "Artifact",
                            "name": f"tooling spec {m_idx}",
                            "quote": quote,
                        },
                    ],
                },
                usage={
                    "prompt_tokens": 100,
                    "completion_tokens": 40,
                    "cached_tokens": 0,
                    "total_tokens": 140,
                },
            )
        return out

    monkeypatch.setattr(rel_mod, "submit_and_wait_batch", fake_submit_batch)
    rel_mod.handle_relations({"id": jids[0], "payload": {"source_id": sids[0]}})
    get_settings.cache_clear()

    assert rounds == [3, 3, 3], "all 3 sources ran together in 3 batch rounds total"
    sibling_states = db.execute(
        "SELECT state FROM cmap.job WHERE id = ANY(%s) ORDER BY id",
        ([jids[1], jids[2]],),
    ).fetchall()
    assert sibling_states == [("done",), ("done",)]
    source_states = db.execute(
        "SELECT read_state FROM cmap.source WHERE id::text = ANY(%s)", (sids,)
    ).fetchall()
    assert source_states == [("read",), ("read",), ("read",)]


def test_long_wait_allows_24h_deadline_only_when_opted_in() -> None:
    """Owner ruling 2026-12-03: only long_wait callers may wait past 30 minutes."""
    with pytest.raises(BatchError, match="OPENAI_API_KEY is not set"):
        llm_batch.submit_and_wait_batch(
            "m",
            [],
            settings=Settings(brain_openai_api_key="", openai_api_key=""),
            parse=lambda t: t,
            long_wait=True,
            poll_deadline_seconds=llm_batch.LONG_WAIT_POLL_DEADLINE_SECONDS,
        )
    with pytest.raises(ValueError):
        llm_batch.submit_and_wait_batch(
            "m",
            [],
            settings=None,
            parse=lambda t: t,
            poll_deadline_seconds=llm_batch.LONG_WAIT_POLL_DEADLINE_SECONDS,
        )
    with pytest.raises(ValueError):
        llm_batch.submit_and_wait_batch(
            "m",
            [],
            settings=None,
            parse=lambda t: t,
            long_wait=True,
            poll_deadline_seconds=llm_batch.LONG_WAIT_POLL_DEADLINE_SECONDS + 1,
        )


def test_message_relations_fall_back_to_flex_after_30_minutes() -> None:
    """#993: thread relations wait 30 minutes on batch, then finish on flex."""
    from brain.extract import relations  # noqa: PLC0415

    assert relations.MESSAGE_BATCH_WAIT == {
        "poll_deadline_seconds": 1800.0,
        "salvage_with_flex": True,
    }


def test_restart_resumes_sent_batch_instead_of_resending(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A requeued job waits on the batch a killed worker already sent (#993).

    Only requests not already in a live batch go out as a new batch; a resumed
    batch's other callers' rows (and its files) are kept for them.
    """
    model = "openai/gpt-5.2"
    old_item = BatchItem(custom_id="c-old", prompt="Return JSON. old")
    new_item = BatchItem(custom_id="c-new", prompt="Return JSON. new")
    other = BatchItem(custom_id="c-other", prompt="Return JSON. other")
    # The killed worker had sent c-old together with another job's request.
    llm_batch._remember_batch("batch_old", model, [old_item, other])

    payload = {"relations": [], "new_mentions": []}
    old_out = (
        json.dumps(_responses_line("c-old", payload))
        + "\n"
        + json.dumps(_responses_line("c-other", payload))
        + "\n"
    ).encode("utf-8")
    new_out = (json.dumps(_responses_line("c-new", payload)) + "\n").encode("utf-8")
    created: list[list[str]] = []
    deleted: list[str] = []

    def fake_post(url: str, **kw: Any) -> _FakeHttpResp:
        if url.endswith("/files"):
            lines = kw["files"]["file"][1].decode("utf-8").splitlines()
            created.append([json.loads(line)["custom_id"] for line in lines])
            return _FakeHttpResp({"id": "file_in_new"}, 200)
        if url.endswith("/batches"):
            return _FakeHttpResp({"id": "batch_new", "status": "validating"}, 200)
        raise AssertionError(f"unexpected POST {url}")

    def fake_get(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        if url.endswith("/batches/batch_old"):
            return _FakeHttpResp(
                {
                    "id": "batch_old",
                    "status": "completed",
                    "input_file_id": "file_in_old",
                    "output_file_id": "file_out_old",
                },
                200,
            )
        if url.endswith("/batches/batch_new"):
            return _FakeHttpResp(
                {
                    "id": "batch_new",
                    "status": "completed",
                    "output_file_id": "file_out_new",
                },
                200,
            )
        if url.endswith("/files/file_out_old/content"):
            return _FakeHttpResp(old_out, 200)
        if url.endswith("/files/file_out_new/content"):
            return _FakeHttpResp(new_out, 200)
        raise AssertionError(f"unexpected GET {url}")

    def fake_delete(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        deleted.append(url.rsplit("/", 1)[-1])
        return _FakeHttpResp({"deleted": True}, 200)

    monkeypatch.setattr(llm_batch.httpx, "post", fake_post)
    monkeypatch.setattr(llm_batch.httpx, "get", fake_get)
    monkeypatch.setattr(llm_batch.httpx, "delete", fake_delete)

    res = submit_and_wait_batch(
        model,
        [old_item, new_item],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        sleep_fn=lambda _s: None,
    )
    assert list(res) == ["c-old", "c-new"]
    assert res["c-old"].status == "ok"
    assert res["c-new"].status == "ok"
    assert created == [["c-new"]]  # c-old was not sent again
    # The other job still waits on batch_old: its row and files stay.
    left = db.execute(
        "SELECT batch_id, count(*) FROM cmap.openai_batch_item GROUP BY 1"
    ).fetchall()
    assert left == [("batch_old", 1)]
    assert "file_out_old" not in deleted
    assert {"file_in_new", "file_out_new"} <= set(deleted)


def test_dead_remembered_batch_is_resent(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A remembered batch that failed or was cancelled is not reused (#993)."""
    model = "openai/gpt-5.2"
    item = BatchItem(custom_id="c-1", prompt="Return JSON.")
    llm_batch._remember_batch("batch_dead", model, [item])
    out = (
        json.dumps(_responses_line("c-1", {"relations": [], "new_mentions": []})) + "\n"
    ).encode("utf-8")
    posts: list[str] = []

    def fake_post(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        posts.append(url)
        if url.endswith("/files"):
            return _FakeHttpResp({"id": "file_in_1"}, 200)
        return _FakeHttpResp({"id": "batch_fresh", "status": "validating"}, 200)

    def fake_get(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        if url.endswith("/batches/batch_dead"):
            return _FakeHttpResp({"id": "batch_dead", "status": "cancelled"}, 200)
        if url.endswith("/batches/batch_fresh"):
            return _FakeHttpResp(
                {"id": "batch_fresh", "status": "completed", "output_file_id": "f_o"},
                200,
            )
        if url.endswith("/files/f_o/content"):
            return _FakeHttpResp(out, 200)
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(llm_batch.httpx, "post", fake_post)
    monkeypatch.setattr(llm_batch.httpx, "get", fake_get)
    monkeypatch.setattr(
        llm_batch.httpx, "delete", lambda *_a, **_k: _FakeHttpResp({}, 200)
    )
    res = submit_and_wait_batch(
        model,
        [item],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        sleep_fn=lambda _s: None,
    )
    assert res["c-1"].status == "ok"
    assert len(posts) == 2
    assert db.execute("SELECT count(*) FROM cmap.openai_batch_item").fetchone()[0] == 0


def test_run_flex_reports_each_result_as_it_lands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: the gate's flex path gets every result through ``on_result``."""
    from brain import llm_batch as lb

    def _fake_post(model: str, item: Any, **kwargs: Any) -> Any:
        assert kwargs["base_url"] == lb.OPENAI_BASE_URL
        return lb.BatchResult(custom_id=item.custom_id, status="ok", payload={"n": 1})

    monkeypatch.setattr(lb, "_post_flex_response", _fake_post)
    seen: list[str] = []
    items = [lb.BatchItem(custom_id=f"c{i}", prompt="p json") for i in range(3)]
    out = lb.run_flex(
        "openai/gpt-5.2",
        items,
        settings=lb.Settings(brain_openai_api_key="sk-test"),
        parse=lambda s: {},
        on_result=lambda r: seen.append(r.custom_id),
    )
    assert sorted(out) == sorted(seen) == ["c0", "c1", "c2"]
    for name in ("OPENAI_API_KEY", "BRAIN_OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(lb.BatchError):
        lb.run_flex("openai/gpt-5.2", items, settings=lb.Settings(), parse=lambda s: {})


def test_post_flex_response_stops_retrying_on_credit_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flex must fail fast on 429 credit_balance_exhausted so callers fall back at once."""
    from brain import llm_batch as lb

    calls = 0
    delays: list[float] = []

    def _fake_post(url: str, **kwargs: Any) -> Any:
        nonlocal calls
        del url, kwargs
        calls += 1
        return lb.httpx.Response(
            429,
            json={
                "error": {
                    "code": "credit_balance_exhausted",
                    "message": "You have no credits remaining.",
                }
            },
        )

    monkeypatch.setattr(lb.httpx, "post", _fake_post)
    monkeypatch.setattr(lb.time, "sleep", delays.append)
    res = lb._post_flex_response(
        "openai-direct/gpt-6-luna",
        lb.BatchItem(custom_id="c1", prompt="Return JSON."),
        api_key="sk-test",
        base_url=lb.OPENAI_BASE_URL,
        parse=lambda s: {},
        timeout=5.0,
    )
    assert res.status == "error"
    assert "credit_balance_exhausted" in (res.error or "")
    assert calls == 1
    assert delays == []


def test_resumed_old_batch_keeps_its_deadline_and_salvages_at_once(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#993: a restart does not reset the 30-minute clock.

    A batch sent 40 minutes ago is cancelled as soon as it is resumed; its
    finished results are kept and only the unfinished request runs on flex.
    """
    model = "openai/gpt-5.2"
    done_item = BatchItem(custom_id="c-done", prompt="Return JSON. done")
    tail_item = BatchItem(custom_id="c-tail", prompt="Return JSON. tail")
    llm_batch._remember_batch("batch_old", model, [done_item, tail_item])
    payload = {"relations": [], "new_mentions": []}
    out = (json.dumps(_responses_line("c-done", payload)) + "\n").encode("utf-8")
    state = {"cancelled": False}
    flex: list[str] = []
    sent_at = time.time() - 2400

    def fake_post(url: str, **kw: Any) -> _FakeHttpResp:
        if url.endswith("/batches/batch_old/cancel"):
            state["cancelled"] = True
            return _FakeHttpResp({"id": "batch_old", "status": "cancelling"}, 200)
        if url.endswith("/responses"):
            assert kw["json"]["service_tier"] == "flex"
            flex.append(kw["json"]["input"][0]["content"])
            return _FakeHttpResp(
                {
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {"type": "output_text", "text": json.dumps(payload)}
                            ],
                        }
                    ],
                },
                200,
            )
        raise AssertionError(f"unexpected POST {url}")

    def fake_get(url: str, **kw: Any) -> _FakeHttpResp:
        del kw
        if url.endswith("/batches/batch_old"):
            if state["cancelled"]:
                return _FakeHttpResp(
                    {
                        "id": "batch_old",
                        "status": "cancelled",
                        "created_at": sent_at,
                        "output_file_id": "file_out_old",
                        "request_counts": {"total": 2, "completed": 1, "failed": 0},
                    },
                    200,
                )
            return _FakeHttpResp(
                {
                    "id": "batch_old",
                    "status": "in_progress",
                    "created_at": sent_at,
                    "input_file_id": "file_in_old",
                    "request_counts": {"total": 2, "completed": 1, "failed": 0},
                },
                200,
            )
        if url.endswith("/files/file_out_old/content"):
            return _FakeHttpResp(out, 200)
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(llm_batch.httpx, "post", fake_post)
    monkeypatch.setattr(llm_batch.httpx, "get", fake_get)
    monkeypatch.setattr(
        llm_batch.httpx, "delete", lambda *_a, **_k: _FakeHttpResp({}, 200)
    )
    res = submit_and_wait_batch(
        model,
        [done_item, tail_item],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        poll_deadline_seconds=1800.0,
        salvage_with_flex=True,
        sleep_fn=lambda _s: None,
    )
    assert res["c-done"].status == "ok"
    assert res["c-tail"].status == "ok"
    assert state["cancelled"] is True
    assert len(flex) == 1 and "tail" in flex[0]


def test_message_relations_run_on_flex_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#993: thread relations use OpenAI flex, not batch, unless turned off."""
    calls: list[str] = []

    def fake_flex(model: str, items: Any, **kw: Any) -> dict[str, Any]:
        calls.append("flex")
        return {}

    def fake_batch(model: str, items: Any, **kw: Any) -> dict[str, Any]:
        calls.append("batch")
        return {}

    monkeypatch.setattr(rel_mod, "run_flex", fake_flex)
    monkeypatch.setattr(rel_mod, "submit_and_wait_batch", fake_batch)
    monkeypatch.delenv("BRAIN_RELATIONS_FLEX", raising=False)
    items = [BatchItem(custom_id="c", prompt="Return JSON.")]
    rel_mod._message_model_call("openai/gpt-5.2", items, settings=Settings())
    rel_mod._message_model_call(
        "openai/gpt-5.2", items, settings=Settings(brain_relations_flex=False)
    )
    assert calls == ["flex", "batch"]


def test_flex_bundle_stops_at_window_cap(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768: a sibling that would overflow a flex bundle goes back to the queue."""
    from psycopg.types.json import Json

    from tests.conftest import fake_embeddings

    fake_embeddings(monkeypatch)
    monkeypatch.setattr(rel_mod, "after_source_relations", lambda _sid: None)
    monkeypatch.setattr(rel_mod, "FLEX_BUNDLE_MAX_WINDOWS", 2)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_RELATIONS_FLEX", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-flex-cap")
    get_settings.cache_clear()

    sids: list[str] = []
    jids: list[Any] = []
    for idx in range(3):
        sid = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, read_state) "
            "VALUES ('transcript', %s, %s, %s, 30, 'email', 'extracting') RETURNING id::text",
            (f"Cap {idx}", f"cmap/cap/{idx}", f"sha-cap-{idx}"),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, %s, %s, 10)",
            (sid, Json({"turn": 1}), f"Alex: Approve tooling spec {idx}."),
        )
        state = "running" if idx == 0 else "queued"
        jid = db.execute(
            "INSERT INTO cmap.job (kind, payload, state, created_at) "
            "VALUES ('relations', %s, %s, now() + make_interval(secs => %s)) RETURNING id",
            (Json({"source_id": sid}), state, idx),
        ).fetchone()[0]
        sids.append(str(sid))
        jids.append(jid)
    db.commit()

    rounds: list[int] = []

    def fake_flex(
        model: str, items: list[BatchItem], **_kw: Any
    ) -> dict[str, BatchResult]:
        rounds.append(len(items))
        return {
            item.custom_id: BatchResult(
                custom_id=item.custom_id,
                status="ok",
                payload={"relations": [], "new_mentions": []},
                usage={},
            )
            for item in items
        }

    monkeypatch.setattr(rel_mod, "run_flex", fake_flex)
    rel_mod.handle_relations({"id": jids[0], "payload": {"source_id": sids[0]}})
    get_settings.cache_clear()

    assert rounds and max(rounds) == 2, "bundle held at the 2-window cap"
    states = db.execute(
        "SELECT state FROM cmap.job WHERE id = ANY(%s) ORDER BY created_at",
        ([jids[1], jids[2]],),
    ).fetchall()
    assert states == [("done",), ("queued",)]


def test_long_flex_thread_runs_one_slice_per_job(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768: a thread over the window cap saves one slice and queues the rest."""
    from psycopg.types.json import Json

    from brain.read.state import record_chunk_failure
    from brain.worker import claim_next_job
    from tests.conftest import fake_embeddings

    fake_embeddings(monkeypatch)
    monkeypatch.setattr(rel_mod, "after_source_relations", lambda _sid: None)
    monkeypatch.setattr(rel_mod, "FLEX_BUNDLE_MAX_WINDOWS", 2)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai/gpt-5.2")
    monkeypatch.setenv("BRAIN_RELATIONS_FLEX", "true")
    # One window per chunk, so three chunks make three windows.
    monkeypatch.setattr(rel_mod, "MESSAGE_INTACT_MAX_CHUNKS", 1)
    monkeypatch.setattr(rel_mod, "MESSAGE_SPLIT_MAX_CHUNKS", 1)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-flex-slice")
    get_settings.cache_clear()

    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, read_state) "
        "VALUES ('transcript', 'Long', 'cmap/slice/0', 'sha-slice-0', 30, 'email', "
        "'extracting') RETURNING id::text",
    ).fetchone()[0]
    for ordinal in range(3):
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, 10)",
            (
                sid,
                ordinal,
                Json({"turn": ordinal + 1}),
                f"Alex: Approve spec {ordinal}.",
            ),
        )
    jid = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) "
        "VALUES ('relations', %s, 'running') RETURNING id",
        (Json({"source_id": sid}),),
    ).fetchone()[0]
    db.commit()

    chunk_ids = [
        str(row[0])
        for row in db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (sid,)
        ).fetchall()
    ]
    # A window that failed before waits until the unread ones are done.
    record_chunk_failure(chunk_ids[0], "relations", "upstream 500")
    rounds: list[list[str]] = []

    def fake_flex(
        model: str, items: list[BatchItem], **_kw: Any
    ) -> dict[str, BatchResult]:
        rounds.append([item.custom_id for item in items])
        return {
            item.custom_id: BatchResult(
                custom_id=item.custom_id,
                status="ok",
                payload={"relations": [], "new_mentions": []},
                usage={},
            )
            for item in items
        }

    monkeypatch.setattr(rel_mod, "run_flex", fake_flex)
    rel_mod.handle_relations({"id": jid, "payload": {"source_id": sid}})

    assert rounds == [chunk_ids[1:]] * 2, "extraction and audit of the first slice"
    assert (
        db.execute("SELECT state FROM cmap.job WHERE id = %s", (jid,)).fetchone()[0]
        == "done"
    ), "the finished slice cannot be requeued beside its successor"
    nxt = db.execute(
        "SELECT j.id FROM cmap.job j JOIN cmap.job o ON o.id = %s "
        "WHERE j.kind = 'relations' AND j.state = 'queued' "
        "AND j.payload->>'source_id' = %s AND j.created_at = o.created_at",
        (jid, sid),
    ).fetchall()
    assert len(nxt) == 1, "the rest is queued in the job's place"
    assert (
        db.execute(
            "SELECT read_state FROM cmap.source WHERE id = %s", (sid,)
        ).fetchone()[0]
        == "extracting"
    ), "source not finished after the first slice"

    db.commit()
    continuation = claim_next_job(kinds=("relations",))
    assert continuation is not None and continuation["id"] == nxt[0][0]
    rel_mod.handle_relations(continuation)
    get_settings.cache_clear()
    assert rounds[2:] == [chunk_ids[:1]] * 2, "the last window runs once"
    assert (
        db.execute(
            "SELECT read_state FROM cmap.source WHERE id = %s", (sid,)
        ).fetchone()[0]
        == "read"
    ), "last slice finishes the source"


def test_run_flex_replays_finished_answers_after_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: a restarted bundle reuses finished flex answers, not new calls."""
    from brain import llm_batch as lb

    posts: list[str] = []

    def _fake_post(model: str, item: Any, **kwargs: Any) -> Any:
        posts.append(item.custom_id)
        return lb.BatchResult(custom_id=item.custom_id, status="ok", payload={"n": 1})

    monkeypatch.setattr(lb, "_post_flex_response", _fake_post)
    items = [lb.BatchItem(custom_id=f"r{i}", prompt="p json") for i in range(2)]
    settings = lb.Settings(brain_openai_api_key="sk-test")
    first = lb.run_flex(
        "openai/gpt-5.2", items, settings=settings, parse=lambda s: {}, cache=True
    )
    second = lb.run_flex(
        "openai/gpt-5.2", items, settings=settings, parse=lambda s: {}, cache=True
    )
    assert sorted(posts) == ["r0", "r1"]
    # Callers that do not opt in (e.g. the intake gate) never use the cache.
    lb.run_flex("openai/gpt-5.2", items, settings=settings, parse=lambda s: {})
    assert sorted(posts) == ["r0", "r0", "r1", "r1"]
    assert {k: v.payload for k, v in second.items()} == {
        k: v.payload for k, v in first.items()
    }


def test_flex_cache_expires_within_hours(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 privacy: cached model output older than FLEX_CACHE_HOURS is never replayed."""
    from psycopg.types.json import Json

    from brain import llm_batch as lb

    db.execute(
        "INSERT INTO cmap.flex_result_cache (request_hash, payload, created_at) "
        "VALUES ('old', %s, now() - make_interval(hours => %s))",
        (Json({"n": 1}), lb.FLEX_CACHE_HOURS + 1),
    )
    db.commit()
    assert lb._load_flex_cache(["old"]) == {}


def test_run_flex_gives_up_a_call_past_its_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: one slow flex call no longer holds the whole round."""
    import threading

    from brain import llm_batch as lb

    release = threading.Event()
    finished = threading.Event()

    def _fake_post(model: str, item: Any, **kwargs: Any) -> Any:
        if item.custom_id == "slow":
            release.wait(5)
        return lb.BatchResult(custom_id=item.custom_id, status="ok", payload={"n": 1})

    monkeypatch.setattr(lb, "_post_flex_response", _fake_post)
    monkeypatch.setattr(lb, "_load_flex_cache", lambda _: {})
    monkeypatch.setattr(lb, "_store_flex_cache", lambda *_: finished.set())
    monkeypatch.setattr(lb, "FLEX_CALL_DEADLINE_SECONDS", 0.2)
    monkeypatch.setattr(lb, "FLEX_CONCURRENCY", 1)
    items = [lb.BatchItem(custom_id=c, prompt="p json") for c in ("slow", "queued")]
    settings = lb.Settings(brain_openai_api_key="sk-test")
    try:
        out = lb.run_flex(
            "openai/gpt-5.2", items, settings=settings, parse=lambda s: {}, cache=True
        )
    finally:
        release.set()
        assert finished.wait(2)
    assert out["slow"].error == lb.FLEX_DEADLINE_ERROR
    assert out["queued"].error == lb.FLEX_DEADLINE_ERROR


def test_run_flex_delivers_late_uncached_success(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import llm_batch as lb

    wait = lb.wait

    def post(_model: str, item: Any, *, deadline: float, **_kwargs: Any) -> Any:
        lb.time.sleep(max(0, deadline - lb.time.monotonic()) + 0.1)
        return lb.BatchResult(custom_id=item.custom_id, status="ok", payload={"n": 1})

    monkeypatch.setattr(lb, "_post_flex_response", post)
    monkeypatch.setattr(
        lb,
        "wait",
        lambda futures, *, timeout, return_when: wait(
            futures, timeout=min(timeout, 0.01), return_when=return_when
        ),
    )
    monkeypatch.setattr(lb, "FLEX_CALL_DEADLINE_SECONDS", 0.01)
    seen: list[Any] = []
    out = lb.run_flex(
        "openai/gpt-5.2",
        [lb.BatchItem(custom_id="late", prompt="p json")],
        settings=lb.Settings(brain_openai_api_key="sk-test"),
        parse=lambda _: {},
        on_result=seen.append,
    )
    assert out["late"].status == "ok"
    assert seen == [out["late"]]


def test_flex_does_not_retry_after_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import llm_batch as lb

    clock = [0.0]
    calls: list[bool] = []

    def post(*_args: Any, **_kwargs: Any) -> Any:
        calls.append(True)
        clock[0] = 2.0
        return lb.httpx.Response(503)

    monkeypatch.setattr(lb, "_flex_pause_until", 0.0)
    monkeypatch.setattr(lb.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(lb.time, "sleep", lambda _: None)
    monkeypatch.setattr(lb.httpx, "post", post)
    result = lb._post_flex_response(
        "openai/gpt-5.2",
        lb.BatchItem(custom_id="expired", prompt="p json"),
        api_key="sk-test",
        base_url="https://example.invalid",
        parse=lambda _: {},
        timeout=1.0,
        deadline=1.0,
    )
    assert result.error == lb.FLEX_DEADLINE_ERROR
    assert calls == [True]


def test_flex_429_pauses_with_retry_after_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: a rate-limit 429 honours retry-after once, for every caller."""
    import httpx

    from brain import llm_batch as lb

    calls: list[int] = []

    def _fake_post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(
                429,
                headers={"retry-after": "0.5"},
                json={"error": {"code": "rate_limit_exceeded"}},
            )
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "{}"}],
                    }
                ],
            },
        )

    monkeypatch.setattr(lb.httpx, "post", _fake_post)
    monkeypatch.setattr(lb, "_flex_pause_until", 0.0)
    assert (
        lb._flex_retry_after(httpx.Response(429, headers={"retry-after": "3"}), 0) == 3
    )
    res = lb._post_flex_response(
        "openai/gpt-5.2",
        lb.BatchItem(custom_id="r", prompt="p json"),
        api_key="sk-test",
        base_url="https://example.invalid",
        parse=lambda s: {},
        timeout=1.0,
    )
    assert len(calls) == 2
    assert res.custom_id == "r"
    assert lb._flex_pause_until > 0


def test_failed_download_keeps_the_paid_answers_for_the_retry(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1066: one bad download threw away a finished batch, so it was bought again."""
    model = "openai/gpt-5.2"
    item = BatchItem(custom_id="c-1", prompt="Return JSON.")
    line = json.dumps(_responses_line("c-1", {"relations": [], "new_mentions": []})) + "\n"
    downloads = iter([_FakeHttpResp(b"", 503), _FakeHttpResp(line.encode(), 200)])
    sent: list[str] = []
    deleted: list[str] = []

    def post(url: str, **_kw: Any) -> _FakeHttpResp:
        sent.append(url)
        if url.endswith("/files"):
            return _FakeHttpResp({"id": "file_in"}, 200)
        return _FakeHttpResp({"id": "batch_1", "status": "validating"}, 200)

    def get(url: str, **_kw: Any) -> _FakeHttpResp:
        if url.endswith("/content"):
            return next(downloads)
        return _FakeHttpResp(
            {"id": "batch_1", "status": "completed", "input_file_id": "file_in", "output_file_id": "file_out"}, 200
        )

    monkeypatch.setattr(llm_batch.httpx, "post", post)
    monkeypatch.setattr(llm_batch.httpx, "get", get)
    monkeypatch.setattr(
        llm_batch.httpx, "delete", lambda url, **_kw: deleted.append(url) or _FakeHttpResp({}, 200)
    )

    def run() -> dict[str, BatchResult]:
        return submit_and_wait_batch(
            model, [item], settings=Settings(openai_api_key="sk-test"),
            parse=rel_mod.parse_relations_json, sleep_fn=lambda _s: None,
        )

    with pytest.raises(BatchError, match="download failed"):
        run()
    assert deleted == []
    assert run()["c-1"].status == "ok"
    assert len(sent) == 2, "uploaded and created once"
    assert len(deleted) == 2


def test_duplicate_ids_and_provider_reasons_are_reported() -> None:
    item = BatchItem(custom_id="c", prompt="Return JSON.")
    with pytest.raises(BatchError, match="duplicate"):
        submit_and_wait_batch(
            "openai/gpt-5.2", [item, item], settings=Settings(), parse=rel_mod.parse_relations_json
        )
    row = {
        "custom_id": "c",
        "response": {"status_code": 429, "body": {"error": {"code": "insufficient_quota"}}},
    }
    result = llm_batch.reconcile_batch_results(["c"], [row], parse=rel_mod.parse_relations_json)["c"]
    assert result.error is not None and "insufficient_quota" in result.error


def test_run_flex_turns_an_unexpected_error_into_one_failed_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1081: one item's crash lost every other paid answer."""

    def post(_model: str, item: BatchItem, **_kw: Any) -> BatchResult:
        if item.custom_id == "bad":
            raise RuntimeError("unexpected")
        return BatchResult(custom_id=item.custom_id, status="ok", payload={})

    monkeypatch.setattr(llm_batch, "_post_flex_response", post)
    landed: list[str] = []
    out = llm_batch.run_flex(
        "openai/gpt-5.2",
        [BatchItem(custom_id=cid, prompt="p") for cid in ("bad", "good")],
        settings=Settings(openai_api_key="sk-test"),
        parse=rel_mod.parse_relations_json,
        on_result=lambda res: landed.append(res.custom_id),
    )
    assert (out["bad"].status, out["good"].status) == ("error", "ok")
    assert sorted(landed) == ["bad", "good"]
