import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from brain import anthropic_batch as ab


class _R:
    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        self.status_code, self._body, self.text = status, body, text

    def json(self) -> Any:
        return self._body


def test_run_one_submits_polls_and_returns_chat_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, Any] = {}
    schema = {"type": "object", "properties": {}, "additionalProperties": False}

    async def post(self: Any, url: str, **kw: Any) -> _R:
        sent.update(kw["json"])
        assert kw["headers"] == {"x-api-key": "k", "anthropic-version": ab.ANTHROPIC_VERSION}
        assert 0.1 <= kw["timeout"] <= 60.0
        return _R(200, {"id": "b1", "processing_status": "in_progress"})

    polls = iter([
        _R(200, {"id": "b1", "processing_status": "ended", "results_url": "https://r"}),
        _R(200, text='{"custom_id":"oracle-1","result":{"type":"succeeded","message":'
           '{"content":[{"type":"text","text":"{}"}],"usage":{"input_tokens":3,"output_tokens":1}}}}'),
    ])
    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)

    async def get(self: Any, url: str, **kw: Any) -> _R:
        assert kw["headers"] == {"x-api-key": "k", "anthropic-version": ab.ANTHROPIC_VERSION}
        assert 0.1 <= kw["timeout"] <= 60.0
        return next(polls)

    monkeypatch.setattr(ab.httpx.AsyncClient, "get", get)
    out = ab.run_one(
        {"model": "claude-haiku-5-5", "max_tokens": 50,
         "response_format": {"type": "json_schema", "json_schema": {
             "name": "reply", "strict": True, "schema": schema}}, "messages": [
            {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]},
        api_key="k", sleep_fn=lambda _s: asyncio.sleep(0),
    )
    assert out["choices"][0]["message"]["content"] == "{}"
    params = sent["requests"][0]["params"]
    assert params["output_config"] == {"format": {"type": "json_schema", "schema": schema}}
    assert params["system"] == "be brief" and params["messages"] == [{"role": "user", "content": "hi"}]


def test_run_one_gives_up_within_thirty_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    calls = []
    timeouts: list[float] = []

    async def post(self: Any, url: str, **kw: Any) -> _R:
        calls.append(url)
        timeouts.append(kw["timeout"])
        now[0] += 1
        return _R(200, {"id": "b1", "processing_status": "in_progress"})

    async def get(self: Any, url: str, **kw: Any) -> _R:
        timeouts.append(kw["timeout"])
        now[0] += 3
        return _R(200, {"id": "b1", "processing_status": "in_progress"})

    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(ab.httpx.AsyncClient, "get", get)

    async def sleep(s: float) -> None:
        now[0] += s

    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]},
                   api_key="k", wait_seconds=99999, sleep_fn=sleep, clock_fn=lambda: now[0])
    assert now[0] <= ab.MAX_WAIT_SECONDS
    assert all(0.1 <= t <= 60.0 for t in timeouts)
    assert calls[-1].endswith("/cancel")


def test_run_one_reuses_client_and_loop_across_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ab, "_SHARED_CLIENT", None)
    real_init = httpx.AsyncClient.__init__
    inits = 0
    clients_seen: list[httpx.AsyncClient] = []
    headers_seen: list[dict[str, str]] = []

    def counted_init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        nonlocal inits
        inits += 1
        real_init(self, *args, **kwargs)

    def fail_executor(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("run_one must not spawn ThreadPoolExecutor")

    def fail_asyncio_run(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("run_one must not call asyncio.run")

    async def post(self: httpx.AsyncClient, url: str, **kw: Any) -> _R:
        clients_seen.append(self)
        headers_seen.append(kw["headers"])
        return _R(200, {"id": "b1", "processing_status": "ended", "results_url": "https://r"})

    async def get(self: httpx.AsyncClient, url: str, **kw: Any) -> _R:
        clients_seen.append(self)
        headers_seen.append(kw["headers"])
        return _R(
            200,
            text='{"custom_id":"oracle-1","result":{"type":"succeeded","message":'
            '{"content":[{"type":"text","text":"ok"}],"usage":{"input_tokens":1,"output_tokens":1}}}}',
        )

    monkeypatch.setattr(httpx.AsyncClient, "__init__", counted_init)
    monkeypatch.setattr(ThreadPoolExecutor, "__init__", fail_executor)
    monkeypatch.setattr(asyncio, "run", fail_asyncio_run)
    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(ab.httpx.AsyncClient, "get", get)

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
    async def post(self: Any, url: str, **kw: Any) -> _R:
        return _R(200, [])

    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)
    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]}, api_key="k")


def test_stalled_create_is_interrupted(monkeypatch: pytest.MonkeyPatch) -> None:
    interrupted = threading.Event()

    async def post(self: Any, url: str, **kw: Any) -> _R:
        assert 0 < kw["timeout"] <= 1.0
        try:
            for _ in range(60):
                await asyncio.sleep(0.05)  # Progress well inside each read timeout.
        except asyncio.CancelledError:
            interrupted.set()
            raise
        pytest.fail("create outlived the deadline")

    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)
    with pytest.raises(ab.AnthropicBatchError, match="timed out"):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]},
                   api_key="k", wait_seconds=1, timeout=60.0)
    assert interrupted.wait(timeout=1)
