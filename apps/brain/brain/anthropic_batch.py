"""Anthropic Message Batches client for background (non-live) calls (#768).

Albert (2026-12-02): every non-live Haiku call goes through the Batch API,
which costs half as much. ``brain.llm`` calls ``run_one`` for one
chat-completions body when the worker marks the job as background. It turns
the body into Anthropic's native Messages request, submits it as a one-item
batch, waits (never longer than 30 minutes), and returns a
chat-completions-shaped reply. Any failure raises ``AnthropicBatchError`` so
the caller can fall back to a normal call with a logged warning.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import httpx

BATCHES_URL = "https://api.anthropic.com/v1/messages/batches"
ANTHROPIC_VERSION = "2023-06-01"
# Standing rule: no automated wait longer than 30 minutes.
MAX_WAIT_SECONDS = 1800.0
DEFAULT_MAX_TOKENS = 1024
_CUSTOM_ID = "oracle-1"


class AnthropicBatchError(RuntimeError):
    """The batch could not produce a usable reply."""


def _native_request(body: dict[str, Any]) -> dict[str, Any]:
    """Chat-completions body -> Anthropic Messages params."""
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for msg in body.get("messages") or []:
        role = msg.get("role")
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(
                str(p.get("text", "")) for p in content if isinstance(p, dict)
            )
        content = str(content or "")
        if role == "system":
            system_parts.append(content)
        elif role in ("user", "assistant"):
            messages.append({"role": role, "content": content})
    if not messages:
        raise AnthropicBatchError("no user or assistant messages to send")
    params: dict[str, Any] = {
        "model": body["model"],
        "max_tokens": int(
            body.get("max_tokens") or body.get("max_completion_tokens") or DEFAULT_MAX_TOKENS
        ),
        "messages": messages,
    }
    if body.get("response_format"):
        schema = body["response_format"]["json_schema"]["schema"]
        params["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
    if system_parts:
        params["system"] = "\n\n".join(system_parts)
    stop = body.get("stop")
    if stop:
        params["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
    return params


def _as_chat_completion(message: dict[str, Any]) -> dict[str, Any]:
    text = "".join(
        str(block.get("text", ""))
        for block in message.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    )
    usage = message.get("usage") or {}
    return {
        "id": message.get("id"),
        "model": message.get("model"),
        "choices": [
            {
                "message": {"role": "assistant", "content": text},
                "finish_reason": message.get("stop_reason"),
            }
        ],
        "usage": {
            "prompt_tokens": int(usage.get("input_tokens") or 0),
            "completion_tokens": int(usage.get("output_tokens") or 0),
        },
        "batch": True,
    }


def run_one(
    body: dict[str, Any],
    *,
    api_key: str,
    wait_seconds: float = MAX_WAIT_SECONDS,
    timeout: float = 60.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Submit one request as a batch, wait for it, return a chat-completions reply."""
    wait_seconds = min(max(wait_seconds, 1.0), MAX_WAIT_SECONDS)
    headers = {
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    created = httpx.post(
        BATCHES_URL,
        headers=headers,
        json={"requests": [{"custom_id": _CUSTOM_ID, "params": _native_request(body)}]},
        timeout=timeout,
    )
    if created.status_code >= 300:
        raise AnthropicBatchError(
            f"batch create returned HTTP {created.status_code}: {created.text[:200]}"
        )
    batch = created.json()
    batch_id = str(batch.get("id") or "")
    if not batch_id:
        raise AnthropicBatchError("batch create returned no id")
    deadline = clock_fn() + wait_seconds
    delay = 2.0
    while batch.get("processing_status") != "ended":
        if clock_fn() >= deadline:
            try:
                httpx.post(f"{BATCHES_URL}/{batch_id}/cancel", headers=headers, timeout=timeout)
            except httpx.HTTPError:
                pass
            raise AnthropicBatchError(f"batch {batch_id} not done after {wait_seconds:.0f}s")
        sleep_fn(delay)
        delay = min(delay * 2, 30.0)
        polled = httpx.get(f"{BATCHES_URL}/{batch_id}", headers=headers, timeout=timeout)
        if polled.status_code >= 300:
            raise AnthropicBatchError(f"batch poll returned HTTP {polled.status_code}")
        batch = polled.json()
    results_url = batch.get("results_url") or f"{BATCHES_URL}/{batch_id}/results"
    got = httpx.get(str(results_url), headers=headers, timeout=timeout)
    if got.status_code >= 300:
        raise AnthropicBatchError(f"batch results returned HTTP {got.status_code}")
    for line in got.text.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("custom_id") != _CUSTOM_ID:
            continue
        result = row.get("result") or {}
        if result.get("type") != "succeeded":
            raise AnthropicBatchError(f"batch item {result.get('type')}")
        return _as_chat_completion(result.get("message") or {})
    raise AnthropicBatchError(f"batch {batch_id} returned no result for its request")
