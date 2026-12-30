import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from brain import anthropic_batch as ab


class _StreamR:
    def __init__(
        self,
        status: int,
        body: Any = None,
        text: str = "",
        chunks: list[bytes] | None = None,
        on_chunk: Any = None,
    ) -> None:
        self.status_code = status
        self.encoding = "utf-8"
        if chunks is not None:
            self._chunks = chunks
        elif body is not None:
            self._chunks = [json.dumps(body).encode("utf-8")]
        else:
            self._chunks = [text.encode("utf-8")]
        self._on_chunk = on_chunk

    def iter_bytes(self) -> Any:
        for chunk in self._chunks:
            if self._on_chunk is not None:
                self._on_chunk()
            yield chunk


def _stream_ctx(resp: _StreamR, closed: list[bool] | None = None) -> Any:
    @contextmanager
    def _cm() -> Any:
        try:
            yield resp
        finally:
            if closed is not None:
                closed.append(True)

    return _cm()


def test_run_one_submits_polls_and_returns_chat_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, Any] = {}
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    responses = iter([
        _StreamR(200, {"id": "b1", "processing_status": "in_progress"}),
        _StreamR(200, {"id": "b1", "processing_status": "ended", "results_url": "https://r"}),
        _StreamR(200, text='{"custom_id":"oracle-1","result":{"type":"succeeded","message":'
                 '{"content":[{"type":"text","text":"{}"}],"usage":{"input_tokens":3,"output_tokens":1}}}}'),
    ])

    def stream(self: Any, method: str, url: str, **kw: Any) -> Any:
        assert kw["headers"] == {"x-api-key": "k", "anthropic-version": ab.ANTHROPIC_VERSION}
        assert 0.1 <= kw["timeout"] <= 60.0
        if method == "POST":
            sent.update(kw["json"])
        return _stream_ctx(next(responses))

    monkeypatch.setattr(ab.httpx.Client, "stream", stream)
    out = ab.run_one(
        {"model": "claude-haiku-5-5", "max_tokens": 50,
         "response_format": {"type": "json_schema", "json_schema": {
             "name": "reply", "strict": True, "schema": schema}}, "messages": [
            {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]},
        api_key="k", sleep_fn=lambda _s: None,
    )
    assert out["choices"][0]["message"]["content"] == "{}"
    params = sent["requests"][0]["params"]
    assert params["output_config"] == {"format": {"type": "json_schema", "schema": schema}}
    assert params["system"] == "be brief" and params["messages"] == [{"role": "user", "content": "hi"}]


def test_run_one_gives_up_within_thirty_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    calls = []
    timeouts: list[float] = []

    def stream(self: Any, method: str, url: str, **kw: Any) -> Any:
        calls.append(url)
        timeouts.append(kw["timeout"])
        now[0] += 1 if method == "POST" else 3
        return _stream_ctx(_StreamR(200, {"id": "b1", "processing_status": "in_progress"}))

    monkeypatch.setattr(ab.httpx.Client, "stream", stream)

    def sleep(s: float) -> None:
        now[0] += s

    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]},
                   api_key="k", wait_seconds=99999, sleep_fn=sleep, clock_fn=lambda: now[0])
    assert now[0] <= ab.MAX_WAIT_SECONDS
    assert all(0.1 <= t <= 60.0 for t in timeouts)
    assert calls[-1].endswith("/cancel")


def test_run_one_reuses_sync_client_without_spawning_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ab, "_SHARED_CLIENT", None)
    real_init = httpx.Client.__init__
    inits = 0
    clients_seen: list[httpx.Client] = []
    headers_seen: list[dict[str, str]] = []

    def counted_init(self: httpx.Client, *args: Any, **kwargs: Any) -> None:
        nonlocal inits
        inits += 1
        real_init(self, *args, **kwargs)

    def fail_executor(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("run_one must not spawn ThreadPoolExecutor")

    def fail_asyncio_run(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("run_one must not call asyncio.run")

    def stream(self: httpx.Client, method: str, url: str, **kw: Any) -> Any:
        clients_seen.append(self)
        headers_seen.append(kw["headers"])
        if method == "POST":
            return _stream_ctx(
                _StreamR(200, {"id": "b1", "processing_status": "ended", "results_url": "https://r"})
            )
        return _stream_ctx(
            _StreamR(
                200,
                text='{"custom_id":"oracle-1","result":{"type":"succeeded","message":'
                '{"content":[{"type":"text","text":"ok"}],"usage":{"input_tokens":1,"output_tokens":1}}}}',
            )
        )

    monkeypatch.setattr(httpx.Client, "__init__", counted_init)
    monkeypatch.setattr(ThreadPoolExecutor, "__init__", fail_executor)
    monkeypatch.setattr(asyncio, "run", fail_asyncio_run)
    monkeypatch.setattr(ab.httpx.Client, "stream", stream)

    for key in ("k1", "k2"):
        out = ab.run_one(
            {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "hi"}]},
            api_key=key,
        )
        assert out["choices"][0]["message"]["content"] == "ok"

    assert inits == 1
    assert len(clients_seen) == 4
    assert all(c is clients_seen[0] for c in clients_seen)
    assert [h["x-api-key"] for h in headers_seen] == ["k1", "k1", "k2", "k2"]


def test_native_vision_preserves_image_and_prompt() -> None:
    blocks = [{"type": "text", "text": "Describe"},
              {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    params = ab._native_request({"model": "m", "messages": [{"role": "user", "content": blocks}]})
    assert params["messages"][0]["content"] == [
        blocks[0], {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                               "data": "AAAA"}}]


def test_malformed_create_uses_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def stream(self: Any, method: str, url: str, **kw: Any) -> Any:
        return _stream_ctx(_StreamR(200, []))

    monkeypatch.setattr(ab.httpx.Client, "stream", stream)
    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]}, api_key="k")


def test_stalled_create_is_interrupted(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_timeouts: list[float] = []

    def stream(self: Any, method: str, url: str, **kw: Any) -> Any:
        seen_timeouts.append(kw["timeout"])
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(ab.httpx.Client, "stream", stream)
    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]},
                   api_key="k", wait_seconds=1, timeout=60.0)
    assert seen_timeouts and seen_timeouts[0] <= 1.0


def test_run_one_interrupts_trickling_response_at_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    chunks_read = [0]
    closed: list[bool] = []

    def tick() -> None:
        chunks_read[0] += 1
        now[0] += 0.4

    def stream(self: Any, method: str, url: str, **kw: Any) -> Any:
        return _stream_ctx(
            _StreamR(200, chunks=[b"{"] * 10, on_chunk=tick),
            closed=closed,
        )

    monkeypatch.setattr(ab.httpx.Client, "stream", stream)
    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one(
            {"model": "m", "messages": [{"role": "user", "content": "x"}]},
            api_key="k",
            wait_seconds=1.0,
            timeout=60.0,
            clock_fn=lambda: now[0],
        )
    assert closed == [True]
    assert chunks_read[0] == 3
    assert now[0] >= 1.0
