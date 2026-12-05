import asyncio
from typing import Any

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
        return _R(200, {"id": "b1", "processing_status": "in_progress"})

    polls = iter([
        _R(200, {"id": "b1", "processing_status": "ended", "results_url": "https://r"}),
        _R(200, text='{"custom_id":"oracle-1","result":{"type":"succeeded","message":'
           '{"content":[{"type":"text","text":"{}"}],"usage":{"input_tokens":3,"output_tokens":1}}}}'),
    ])
    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)
    async def get(self: Any, url: str) -> _R:
        return next(polls)

    monkeypatch.setattr(ab.httpx.AsyncClient, "get", get)
    out = ab.run_one(
        {"model": "claude-haiku-5-5", "max_tokens": 50,
         "response_format": {"type": "json_schema", "json_schema": {
             "name": "reply", "strict": True, "schema": schema}}, "messages": [
            {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]},
        api_key="k", sleep_fn=lambda s: asyncio.sleep(0),
    )
    assert out["choices"][0]["message"]["content"] == "{}"
    params = sent["requests"][0]["params"]
    assert params["output_config"] == {"format": {"type": "json_schema", "schema": schema}}
    assert params["system"] == "be brief" and params["messages"] == [{"role": "user", "content": "hi"}]


def test_run_one_gives_up_within_thirty_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    calls = []

    async def post(self: Any, url: str, **kw: Any) -> _R:
        calls.append(url)
        now[0] += 1
        return _R(200, {"id": "b1", "processing_status": "in_progress"})

    async def get(self: Any, url: str) -> _R:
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
    assert calls[-1].endswith("/cancel")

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
    interrupted = []

    async def post(self: Any, url: str, **kw: Any) -> _R:
        try:
            await asyncio.sleep(3)
        except asyncio.CancelledError:
            interrupted.append(True)
            raise
        pytest.fail("create outlived the deadline")

    monkeypatch.setattr(ab.httpx.AsyncClient, "post", post)
    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]},
                   api_key="k", wait_seconds=1)
    assert interrupted == [True]
