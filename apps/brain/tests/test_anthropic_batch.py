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

    def post(url: str, **kw: Any) -> _R:
        sent.update(kw["json"])
        return _R(200, {"id": "b1", "processing_status": "in_progress"})

    polls = iter([
        _R(200, {"id": "b1", "processing_status": "ended", "results_url": "https://r"}),
        _R(200, text='{"custom_id":"oracle-1","result":{"type":"succeeded","message":'
           '{"content":[{"type":"text","text":"{}"}],"usage":{"input_tokens":3,"output_tokens":1}}}}'),
    ])
    monkeypatch.setattr(ab.httpx, "post", post)
    monkeypatch.setattr(ab.httpx, "get", lambda url, **kw: next(polls))
    out = ab.run_one(
        {"model": "claude-haiku-5-5", "max_tokens": 50,
         "response_format": {"type": "json_schema", "json_schema": {
             "name": "reply", "strict": True, "schema": schema}}, "messages": [
            {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]},
        api_key="k", sleep_fn=lambda s: None,
    )
    assert out["choices"][0]["message"]["content"] == "{}"
    params = sent["requests"][0]["params"]
    assert params["output_config"] == {"format": {"type": "json_schema", "schema": schema}}
    assert params["system"] == "be brief" and params["messages"] == [{"role": "user", "content": "hi"}]


def test_run_one_gives_up_within_thirty_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr(ab.httpx, "post", lambda url, **kw: _R(200, {"id": "b1", "processing_status": "in_progress"}))
    monkeypatch.setattr(ab.httpx, "get", lambda url, **kw: _R(200, {"id": "b1", "processing_status": "in_progress"}))

    def sleep(s: float) -> None:
        now[0] += s

    with pytest.raises(ab.AnthropicBatchError):
        ab.run_one({"model": "m", "messages": [{"role": "user", "content": "x"}]},
                   api_key="k", wait_seconds=99999, sleep_fn=sleep, clock_fn=lambda: now[0])
    assert now[0] <= ab.MAX_WAIT_SECONDS + 30
