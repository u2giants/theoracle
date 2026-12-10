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

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
BATCHES_URL = f"{MESSAGES_URL}/batches"
ANTHROPIC_VERSION = "2023-06-01"
# Standing rule: no automated wait longer than 30 minutes.
MAX_WAIT_SECONDS = 1800.0
DEFAULT_MAX_TOKENS = 1024
_CUSTOM_ID = "oracle-1"


class AnthropicBatchError(RuntimeError):
    """The batch could not produce a usable reply."""


def _native_request(body: dict[str, Any]) -> dict[str, Any]:
    """Chat-completions body -> Anthropic Messages params."""
    if body.keys() - {"model", "messages", "max_tokens", "max_completion_tokens",
                      "response_format", "stop", "stream", "reasoning_effort"} or body.get("stream"):
        raise AnthropicBatchError("unsupported batch request parameter")
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for msg in body.get("messages") or []:
        role = msg.get("role")
        content = msg.get("content")
        if isinstance(content, list):
            blocks = []
            for part in content:
                if part["type"] == "text":
                    blocks.append({"type": "text", "text": part["text"]})
                elif part["type"] == "image_url" and role == "user":
                    url = part["image_url"]["url"]
                    header, separator, data = url.partition(";base64,")
                    if not (header.startswith("data:image/") and separator and data):
                        raise AnthropicBatchError("unsupported batch image URL")
                    blocks.append({"type": "image", "source": {
                        "type": "base64", "media_type": header[5:], "data": data,
                    }})
                else:
                    raise AnthropicBatchError("unsupported batch content block")
            content = blocks if role != "system" else "".join(p["text"] for p in blocks)
        if role == "system":
            system_parts.append(content)
        elif role in ("user", "assistant"):
            messages.append({"role": role, "content": content})
        else:
            raise AnthropicBatchError("unsupported batch message role")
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
    if effort := body.get("reasoning_effort"):
        params["thinking"] = {"type": "adaptive"}
        params.setdefault("output_config", {})["effort"] = effort
    if system_parts:
        params["system"] = "\n\n".join(system_parts)
    stop = body.get("stop")
    if stop:
        params["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
    return params


def _as_chat_completion(message: dict[str, Any], *, batch: bool = True) -> dict[str, Any]:
    text = "".join(
        str(block.get("text", ""))
        for block in message.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    )
    usage = message.get("usage") or {}
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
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
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        "batch": batch,
    }


def run_one(
    body: dict[str, Any],
    *,
    api_key: str,
    wait_seconds: float = MAX_WAIT_SECONDS,
    timeout: float = 60.0,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Submit one request as a batch, wait for it, return a chat-completions reply."""
    wait_seconds = min(max(wait_seconds, 1.0), MAX_WAIT_SECONDS)
    deadline = clock_fn() + wait_seconds

    async def submit() -> dict[str, Any]:
        async with asyncio.timeout(max(0, deadline - clock_fn())):
            async with httpx.AsyncClient(headers={
                "x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION,
            }, timeout=timeout) as client:
                return await _run(client, body, deadline, clock_fn, sleep_fn)

    try:
        # Sync callers may already be running an event loop on this thread.
        with ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(asyncio.run, submit()).result()
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise AnthropicBatchError(f"batch request failed ({type(exc).__name__})") from exc


async def _run(
    client: httpx.AsyncClient, body: dict[str, Any], deadline: float,
    clock_fn: Callable[[], float], sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    created = await client.post(
        BATCHES_URL,
        json={"requests": [{"custom_id": _CUSTOM_ID, "params": _native_request(body)}]},
    )
    if created.status_code >= 300:
        raise AnthropicBatchError(
            f"batch create returned HTTP {created.status_code}: {created.text[:200]}"
        )
    batch = created.json()
    batch_id = str(batch.get("id") or "")
    if not batch_id:
        raise AnthropicBatchError("batch create returned no id")
    # Reserve part of the same wall-clock budget for best-effort cancellation.
    poll_deadline = deadline - min(5.0, max(0, deadline - clock_fn()) / 10)
    delay = 2.0
    try:
        async with asyncio.timeout(max(0, poll_deadline - clock_fn())):
            while batch.get("processing_status") != "ended":
                await sleep_fn(min(delay, max(0, poll_deadline - clock_fn())))
                if clock_fn() >= poll_deadline:
                    raise TimeoutError
                delay = min(delay * 2, 30.0)
                polled = await client.get(f"{BATCHES_URL}/{batch_id}")
                if polled.status_code >= 300:
                    raise AnthropicBatchError(f"batch poll returned HTTP {polled.status_code}")
                batch = polled.json()
    except (TimeoutError, httpx.HTTPError, ValueError, AttributeError, AnthropicBatchError):
        if clock_fn() < deadline:
            await client.post(f"{BATCHES_URL}/{batch_id}/cancel")
        raise
    results_url = batch.get("results_url") or f"{BATCHES_URL}/{batch_id}/results"
    got = await client.get(str(results_url))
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
