"""OpenAI native Batch API client for relationship extraction (#607 step 2.4).

Submits a job's pending prompts as one ``/v1/responses`` JSONL batch on
``https://api.openai.com/v1/batches``, polls from the worker with bounded
exponential backoff (up to 30 minutes by default), reconciles
results strictly by ``custom_id``, and deletes temporary batch files on exit so
no source text lingers in provider file storage.

With flex salvage enabled, a batch that reports no completed or failed items
can keep the worker polling until the deadline. At that point the worker
cancels the batch and runs missing items on flex. Email and Teams relations
use this 30-minute batch-then-flex path too (#993); a caller may still opt into
a 24-hour polling window with ``long_wait``.

When ``OPENAI_API_KEY`` / ``BRAIN_OPENAI_API_KEY`` is unset, callers log a
warning and fall back cleanly to the synchronous OpenRouter path.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

import httpx

from brain import ai_cost
from brain.config import Settings, openai_api_key

logger = logging.getLogger(__name__)

OPENAI_BASE_URL = "https://api.openai.com/v1"
OPENAI_RESPONSES_ENDPOINT = "/v1/responses"
# Standing operating rule: never design or build an automated hold, wait,
# retry delay, or timeout longer than 30 minutes (1,800 seconds).
MAX_POLL_DEADLINE_SECONDS = 1800.0
DEFAULT_POLL_DEADLINE_SECONDS = 1800.0
# Owner ruling 2026-12-03 7:20 PM EST (#768): "keep the discount and let these
# reads take hours" -- only the email/Teams relations step may wait this long,
# OpenAI's own 24-hour batch window. Callers opt in with long_wait=True.
LONG_WAIT_POLL_DEADLINE_SECONDS = 24 * 3600.0
# OpenAI batches often show 0 done for several minutes before they start
# (2026-12-03: 822- and 220-item batches cancelled at 3 min with 0 done, so
# every item went through flex one by one and hit 429s for hours). #768.
DEFAULT_STALL_SALVAGE_SECONDS = 900.0
DEFAULT_CANCEL_GRACE_SECONDS = 300.0
DEFAULT_INITIAL_BACKOFF_SECONDS = 2.0
DEFAULT_MAX_BACKOFF_SECONDS = 30.0
DEFAULT_HTTP_TIMEOUT_SECONDS = 60.0
# One flex call takes ~4-5 minutes, so a job's throughput is set by how many
# windows run in one wave, not by price (flex bills at the batch rate). At 8,
# relations ran ~16 sources per 28 minutes with 12 workers (2026-12-14, #768).
# At 24 no bundle finished within 30 minutes of a clean start (2:25 AM EST,
# 2026-12-14), so it is held at 16.
# 2026-12-14 (#768): 16 drew ~1,800 OpenAI 429s (rate_limit_exceeded) in a
# few minutes and nothing finished; 8 is the last level that landed work.
FLEX_CONCURRENCY = 8
# Every flex call in the process also shares one ceiling. Pre-#1643 the
# 12 relations workers ran ~96 calls in flight and still finished work, so
# the ceiling sits at 64 and a 429 pauses every caller for its retry-after
# (capped) instead of each hammering on.
FLEX_PROCESS_INFLIGHT = 64
_FLEX_SLOTS = threading.BoundedSemaphore(FLEX_PROCESS_INFLIGHT)
_flex_pause_until = 0.0
_flex_pause_lock = threading.Lock()
FLEX_MAX_PAUSE_SECONDS = 30.0
# After this budget, flex calls stop starting new attempts. Relations can
# return early because an in-flight answer can still land in the result cache.
FLEX_CALL_DEADLINE_SECONDS = 120.0
FLEX_DEADLINE_ERROR = "flex deadline"


def _flex_retry_after(resp: httpx.Response, attempt: int) -> float:
    """Seconds to pause after a 429: the server's hint, else a growing backoff."""
    raw_ms = resp.headers.get("retry-after-ms")
    raw = resp.headers.get("retry-after")
    try:
        if raw_ms:
            wait_s = float(raw_ms) / 1000.0
        elif raw:
            wait_s = float(raw)
        else:
            wait_s = 2.0 * (2**attempt)
    except ValueError:
        wait_s = 2.0 * (2**attempt)
    return max(0.5, min(wait_s, FLEX_MAX_PAUSE_SECONDS))


def _pause_all_flex(seconds: float) -> None:
    global _flex_pause_until
    with _flex_pause_lock:
        _flex_pause_until = max(_flex_pause_until, time.monotonic() + seconds)


def _wait_flex_pause(deadline: float | None) -> None:
    while True:
        with _flex_pause_lock:
            left = _flex_pause_until - time.monotonic()
        if deadline is not None:
            left = min(left, deadline - time.monotonic())
        if left <= 0:
            return
        time.sleep(min(left, FLEX_MAX_PAUSE_SECONDS))


_OPENAI_PREFIXES: tuple[str, ...] = ("openai-api/", "openai-direct/", "openai/")
_VALID_REMOTE_ID = re.compile(r"^[A-Za-z0-9_-]{3,200}$")


class BatchError(RuntimeError):
    """Raised on batch protocol violations, expiry, timeout, or ID mismatches."""


class BatchExpiredError(BatchError):
    """Raised when the provider batch expires before completing."""


class BatchTimeoutError(BatchError):
    """Raised when polling reaches the <=30-minute deadline."""


@dataclass(frozen=True)
class BatchItem:
    """One prompt submitted inside a ``/v1/responses`` batch."""

    custom_id: str
    prompt: str
    max_output_tokens: int = 16000
    reasoning_effort: str | None = "medium"
    image_url: str | None = None
    stage: str = "batch"  # the job it is for, in the cost totals; never sent


@dataclass(frozen=True)
class BatchResult:
    """Reconciled outcome for one ``custom_id``."""

    custom_id: str
    status: str  # "ok" | "truncated" | "malformed" | "error" | "capped"
    payload: dict[str, Any] | None
    usage: dict[str, int] = field(default_factory=dict)
    error: str | None = None


def openai_batch_key(settings: Settings) -> str | None:
    """Return the direct OpenAI API key configured for native batch calls."""
    return openai_api_key(settings)


def is_openai_batch_model(model: str | None) -> bool:
    """True when ``model`` names an OpenAI model eligible for ``/v1/batches``.

    Models routed away from OpenAI are ineligible, including Luna on Straitly.
    """
    if not model:
        return False
    from brain.config import get_settings  # noqa: PLC0415
    from brain.llm import model_endpoint  # noqa: PLC0415 - llm imports llm_batch users

    endpoint = model_endpoint(model, get_settings())
    if endpoint is not None and endpoint != "openai-direct":
        return False
    return any(model.startswith(prefix) for prefix in _OPENAI_PREFIXES)


def openai_model_name(model: str) -> str:
    """Strip ``openai/``, ``openai-api/``, or ``openai-direct/`` so OpenAI's API sees its bare model id."""
    for prefix in _OPENAI_PREFIXES:
        if model.startswith(prefix):
            bare = model[len(prefix) :].strip()
            if not bare:
                raise BatchError(f"empty OpenAI model identifier in {model!r}")
            return bare
    return model.strip()


def build_responses_batch_jsonl(model: str, items: Sequence[BatchItem]) -> bytes:
    """Serialize ``items`` into OpenAI ``/v1/responses`` batch JSONL bytes."""
    if not items:
        raise BatchError("cannot build an empty OpenAI batch")
    bare_model = openai_model_name(model)
    seen: set[str] = set()
    lines: list[bytes] = []
    for item in items:
        cid = (item.custom_id or "").strip()
        if not cid:
            raise BatchError("batch request item has an empty custom_id")
        if cid in seen:
            raise BatchError(f"duplicate request custom_id {cid!r}")
        seen.add(cid)
        content = item.prompt
        # OpenAI /v1/responses rejects json_object format with HTTP 400 unless
        # the literal word "json" appears in the input messages (#607 dead end).
        if "json" not in content.lower():
            content = f"{content}\n\nReturn JSON only."
        message_content: str | list[dict[str, Any]] = content
        if item.image_url is not None:
            message_content = [
                {"type": "input_text", "text": content},
                {"type": "input_image", "image_url": item.image_url},
            ]
        body: dict[str, Any] = {
            "model": bare_model,
            "input": [{"role": "user", "content": message_content}],
            "max_output_tokens": int(item.max_output_tokens),
            "text": {"format": {"type": "json_object"}},
            "store": False,
        }
        if item.reasoning_effort:
            body["reasoning"] = {"effort": item.reasoning_effort}
        record = {
            "custom_id": cid,
            "method": "POST",
            "url": OPENAI_RESPONSES_ENDPOINT,
            "body": body,
        }
        lines.append((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    return b"".join(lines)


def _extract_response_text(body: dict[str, Any]) -> str:
    """Extract assistant text from a ``/v1/responses`` (or chat) response body."""
    output = body.get("output")
    if isinstance(output, list):
        parts: list[str] = []
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for block in item.get("content") or []:
                if isinstance(block, dict) and block.get("type") in {
                    "output_text",
                    "text",
                }:
                    parts.append(str(block.get("text") or ""))
        return "".join(parts).strip()
    choices = body.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        msg = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = msg.get("content")
        if isinstance(content, str):
            return content.strip()
    return ""


def _extract_usage(body: dict[str, Any]) -> dict[str, int]:
    """Normalize token usage (including ``cached_tokens``) into integer counts."""
    raw = body.get("usage")
    if not isinstance(raw, dict):
        return {}
    prompt_tokens = int(raw.get("input_tokens") or raw.get("prompt_tokens") or 0)
    completion_tokens = int(
        raw.get("output_tokens") or raw.get("completion_tokens") or 0
    )
    details = raw.get("input_tokens_details") or raw.get("prompt_tokens_details") or {}
    cached_tokens = (
        int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    )
    total_tokens = int(raw.get("total_tokens") or (prompt_tokens + completion_tokens))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cached_tokens": cached_tokens,
        "total_tokens": total_tokens,
    }


def reconcile_batch_results(
    expected_ids: Sequence[str],
    output_rows: Sequence[dict[str, Any]],
    error_rows: Sequence[dict[str, Any]] = (),
    *,
    parse: Callable[[str], dict[str, Any]],
) -> dict[str, BatchResult]:
    """Map batch JSONL output/error rows strictly onto ``expected_ids``.

    Rejects missing, duplicate, or foreign ``custom_id`` entries with
    ``BatchError`` (plan_pm_message_intake.md §9a ``test_result_id_mismatch_rejected``).
    Per-item HTTP or error-file failures become ``status='error'`` so healthy
    items in a partially failed batch are preserved while failed items retry.
    """
    expected = list(expected_ids)
    expected_set = set(expected)
    if len(expected_set) != len(expected):
        raise BatchError("expected_ids contains duplicate passage ids")

    results: dict[str, BatchResult] = {}

    def _claim_id(row: Any, source_label: str) -> str:
        if not isinstance(row, dict):
            raise BatchError(f"batch {source_label} line is not a JSON object")
        cid = row.get("custom_id")
        if not isinstance(cid, str) or not cid.strip():
            raise BatchError(f"batch {source_label} line has missing custom_id")
        if cid not in expected_set:
            raise BatchError(f"batch {source_label} contains foreign custom_id {cid!r}")
        if cid in results:
            raise BatchError(
                f"batch {source_label} contains duplicate custom_id {cid!r}"
            )
        return cid

    for row in output_rows:
        cid = _claim_id(row, "output")
        row_error = row.get("error")
        resp = row.get("response") if isinstance(row.get("response"), dict) else {}
        status_code = resp.get("status_code")
        body = resp.get("body") if isinstance(resp.get("body"), dict) else {}
        usage = _extract_usage(body)
        if row_error is not None or status_code != 200:
            err_msg = (
                str(row_error.get("message") or row_error)
                if isinstance(row_error, dict)
                else f"HTTP {status_code}: {json.dumps(body.get('error') or body)[:200]}"
            )
            results[cid] = BatchResult(
                custom_id=cid,
                status="error",
                payload=None,
                usage=usage,
                error=err_msg,
            )
            continue
        incomplete_reason = (
            (body.get("incomplete_details") or {}).get("reason")
            if isinstance(body.get("incomplete_details"), dict)
            else None
        )
        body_status = body.get("status")
        if (
            body_status == "incomplete"
            or incomplete_reason == "max_output_tokens"
            or (
                isinstance(body.get("choices"), list)
                and body["choices"]
                and isinstance(body["choices"][0], dict)
                and body["choices"][0].get("finish_reason") == "length"
            )
        ):
            results[cid] = BatchResult(
                custom_id=cid,
                status="truncated",
                payload=None,
                usage=usage,
                error="response incomplete (max_output_tokens)",
            )
            continue
        text = _extract_response_text(body)
        if not text:
            results[cid] = BatchResult(
                custom_id=cid,
                status="malformed",
                payload=None,
                usage=usage,
                error="empty response text",
            )
            continue
        try:
            parsed = parse(text)
        except Exception as exc:  # noqa: BLE001 - caller parser error class varies
            results[cid] = BatchResult(
                custom_id=cid,
                status="malformed",
                payload=None,
                usage=usage,
                error=str(exc),
            )
            continue
        if not isinstance(parsed, dict):
            results[cid] = BatchResult(
                custom_id=cid,
                status="malformed",
                payload=None,
                usage=usage,
                error="parsed response is not a JSON object",
            )
            continue
        results[cid] = BatchResult(
            custom_id=cid,
            status="ok",
            payload=parsed,
            usage=usage,
        )

    for row in error_rows:
        cid = _claim_id(row, "error")
        row_error = row.get("error")
        resp = row.get("response") if isinstance(row.get("response"), dict) else {}
        err_msg = (
            str(row_error.get("message") or row_error)
            if isinstance(row_error, dict)
            else f"HTTP {resp.get('status_code', 'error')}: {json.dumps(resp.get('body'))[:200]}"
        )
        results[cid] = BatchResult(
            custom_id=cid,
            status="error",
            payload=None,
            usage={},
            error=err_msg,
        )

    missing = [cid for cid in expected if cid not in results]
    if missing:
        raise BatchError(
            f"batch output missing {len(missing)} requested custom_id(s): {missing[:5]}"
        )
    return results


def _validate_remote_id(value: Any, kind: str) -> str:
    if not isinstance(value, str) or not _VALID_REMOTE_ID.match(value):
        raise BatchError(f"invalid OpenAI {kind} identifier: {value!r}")
    return value


def _parse_jsonl_bytes(raw: bytes, label: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except ValueError as exc:
            raise BatchError(
                f"OpenAI batch {label} line {index} is not valid JSON"
            ) from exc
        if not isinstance(item, dict):
            raise BatchError(f"OpenAI batch {label} line {index} is not a JSON object")
        rows.append(item)
    return rows


def _delete_remote_file(
    file_id: str | None, *, api_key: str, base_url: str, timeout: float
) -> None:
    if not file_id or not _VALID_REMOTE_ID.match(file_id):
        return
    try:
        httpx.delete(
            f"{base_url}/files/{file_id}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort cleanup
        logger.debug("best-effort delete of batch file %s failed: %s", file_id, exc)


def _cancel_remote_batch(
    batch_id: str, *, api_key: str, base_url: str, timeout: float
) -> None:
    try:
        httpx.post(
            f"{base_url}/batches/{batch_id}/cancel",
            headers={"Authorization": f"Bearer {api_key}"},
            json={},
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort cancellation
        logger.warning("failed to cancel timed-out batch %s: %s", batch_id, exc)


def _flex_deadline_result(item: BatchItem) -> BatchResult:
    return BatchResult(
        custom_id=item.custom_id, status="error", payload=None, error=FLEX_DEADLINE_ERROR
    )


FLEX_UNSUPPORTED_ERROR = "flex tier is not offered for this model"


def _post_flex_response(
    model: str,
    item: BatchItem,
    *,
    api_key: str,
    base_url: str,
    parse: Callable[[str], dict[str, Any]],
    timeout: float,
    reserve_flex: Callable[[dict[str, Any]], bool] | None = None,
    deadline: float | None = None,
) -> BatchResult:
    """Complete one stalled batch tail item via ``/v1/responses`` ``service_tier='flex'``."""
    from brain.llm import credit_breaker_open, is_credit_exhausted, trip_credit_breaker

    bare_model = openai_model_name(model)
    content = item.prompt
    if "json" not in content.lower():
        content = f"{content}\n\nReturn JSON only."
    body: dict[str, Any] = {
        "model": bare_model,
        "input": [{"role": "user", "content": content}],
        "max_output_tokens": int(item.max_output_tokens),
        "text": {"format": {"type": "json_object"}},
        "service_tier": "flex",
        "store": False,
    }
    if item.reasoning_effort:
        body["reasoning"] = {"effort": item.reasoning_effort}
    resp: httpx.Response | None = None
    last_exc: Exception | None = None
    for attempt in range(3):
        _wait_flex_pause(deadline)
        remaining = None if deadline is None else deadline - time.monotonic()
        if (remaining is not None and remaining <= 0) or not _FLEX_SLOTS.acquire(
            timeout=remaining
        ):
            return _flex_deadline_result(item)
        try:
            try:
                if credit_breaker_open(base_url):
                    return BatchResult(
                        custom_id=item.custom_id,
                        status="error",
                        payload=None,
                        error="flex credit_balance_exhausted",
                    )
                if reserve_flex is not None and not reserve_flex(body):
                    return BatchResult(
                        custom_id=item.custom_id, status="capped", payload=None
                    )
                if deadline is not None and time.monotonic() >= deadline:
                    return _flex_deadline_result(item)
                resp = httpx.post(
                    f"{base_url}/responses",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=body,
                    timeout=max(timeout, 240.0),
                )
                if resp.status_code == 429 and is_credit_exhausted(resp.text):
                    trip_credit_breaker(base_url)
                    break
            finally:
                _FLEX_SLOTS.release()
            if resp.status_code == 429:
                _pause_all_flex(_flex_retry_after(resp, attempt))
                if attempt == 2:
                    break
                continue
            if resp.status_code not in {500, 502, 503, 504} or attempt == 2:
                break
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt == 2:
                return BatchResult(
                    custom_id=item.custom_id,
                    status="error",
                    payload=None,
                    usage={},
                    error=f"flex transport error: {exc}",
                )
        time.sleep(1.5 * (attempt + 1))
    assert resp is not None or last_exc is not None
    if resp is None:
        return BatchResult(
            custom_id=item.custom_id,
            status="error",
            payload=None,
            usage={},
            error=f"flex transport error: {last_exc}",
        )
    if resp.status_code != 200:
        unsupported = resp.status_code == 400 and "service_tier" in resp.text
        return BatchResult(
            custom_id=item.custom_id,
            status="error",
            payload=None,
            usage={},
            error=FLEX_UNSUPPORTED_ERROR
            if unsupported
            else f"flex HTTP {resp.status_code}: {resp.text[:200]}",
        )
    try:
        data = resp.json()
    except ValueError:
        return BatchResult(
            custom_id=item.custom_id,
            status="malformed",
            payload=None,
            usage={},
            error="flex response is not JSON",
        )
    if not isinstance(data, dict):
        return BatchResult(
            custom_id=item.custom_id,
            status="malformed",
            payload=None,
            usage={},
            error="flex response is not a JSON object",
        )
    usage = _extract_usage(data)
    ai_cost.record(
        stage=item.stage, model=bare_model, provider="openai", data=data, batch=True
    )
    if data.get("status") == "incomplete":
        return BatchResult(
            custom_id=item.custom_id,
            status="truncated",
            payload=None,
            usage=usage,
            error="flex response incomplete (max_output_tokens)",
        )
    text = _extract_response_text(data)
    if not text:
        return BatchResult(
            custom_id=item.custom_id,
            status="malformed",
            payload=None,
            usage=usage,
            error="empty flex response text",
        )
    try:
        parsed = parse(text)
    except Exception as exc:  # noqa: BLE001
        return BatchResult(
            custom_id=item.custom_id,
            status="malformed",
            payload=None,
            usage=usage,
            error=str(exc),
        )
    if not isinstance(parsed, dict):
        return BatchResult(
            custom_id=item.custom_id,
            status="malformed",
            payload=None,
            usage=usage,
            error="flex parsed response is not a JSON object",
        )
    return BatchResult(
        custom_id=item.custom_id,
        status="ok",
        payload=parsed,
        usage=usage,
    )


_RESUMABLE_STATUSES = frozenset(
    {"validating", "in_progress", "finalizing", "completed"}
)
# A batch the previous worker was already cancelling for flex salvage: its
# finished results are still collected and only the rest run on flex.
_SALVAGE_RESUMABLE_STATUSES = frozenset({"cancelling", "cancelled"})


def _request_hash(model: str, item: BatchItem) -> str:
    """Hash of the exact request line, so only an identical request is reused."""
    line = build_responses_batch_jsonl(model, [item])
    return hashlib.sha256(line).hexdigest()


def _remember_batch(batch_id: str, model: str, items: Sequence[BatchItem]) -> None:
    """Record which batch each request went into (#993); best effort."""
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection() as conn:
            for item in items:
                conn.execute(
                    "INSERT INTO cmap.openai_batch_item (request_hash, batch_id) "
                    "VALUES (%s, %s) ON CONFLICT (request_hash) DO UPDATE "
                    "SET batch_id = EXCLUDED.batch_id, created_at = now()",
                    (_request_hash(model, item), batch_id),
                )
            conn.commit()
    except Exception:  # noqa: BLE001 - memory is an optimisation only
        logger.warning("could not record OpenAI batch %s for resume", batch_id)


def _forget_batch(
    batch_id: str,
    model: str,
    items: Sequence[BatchItem],
    answers: Sequence[dict[str, Any]] = (),
) -> int:
    """Drop this call's rows for ``batch_id``; return rows other callers still hold.

    A batch can be read again by a retry or a second worker. Only the caller that
    removes the rows counts the cost of ``answers``, so it is counted once.
    """
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection() as conn:
            settled = conn.execute(
                "DELETE FROM cmap.openai_batch_item "
                "WHERE batch_id = %s AND request_hash = ANY(%s)",
                (batch_id, [_request_hash(model, item) for item in items]),
            ).rowcount
            row = conn.execute(
                "SELECT count(*) FROM cmap.openai_batch_item WHERE batch_id = %s",
                (batch_id,),
            ).fetchone()
            conn.commit()
        if settled:
            ai_cost.record_batch_rows(answers, model=model, stage=items[0].stage)
        return int(row[0]) if row else 0
    except Exception:  # noqa: BLE001
        logger.warning("could not clear OpenAI batch %s resume rows", batch_id)
        return 0


def _live_batches(
    model: str,
    items: Sequence[BatchItem],
    *,
    api_key: str,
    base_url: str,
    timeout: float,
    salvage_with_flex: bool = False,
) -> list[tuple[dict[str, Any], list[BatchItem]]]:
    """Batches already sent for some of ``items`` that are still usable (#993).

    A restart kills the worker while it waits on a batch; the requeued job
    then finds its requests here and waits on that batch instead of sending
    them again.
    """
    by_hash = {_request_hash(model, item): item for item in items}
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection() as conn:
            conn.execute(
                "DELETE FROM cmap.openai_batch_item "
                "WHERE created_at < now() - interval '24 hours'"
            )
            rows = conn.execute(
                "SELECT request_hash, batch_id FROM cmap.openai_batch_item "
                "WHERE request_hash = ANY(%s)",
                (list(by_hash),),
            ).fetchall()
            conn.commit()
    except Exception:  # noqa: BLE001
        logger.warning("could not read OpenAI batch resume rows; sending fresh")
        return []
    grouped: dict[str, list[BatchItem]] = {}
    for request_hash, batch_id in rows:
        grouped.setdefault(str(batch_id), []).append(by_hash[str(request_hash)])
    live: list[tuple[dict[str, Any], list[BatchItem]]] = []
    for batch_id, group in grouped.items():
        try:
            resp = httpx.get(
                f"{base_url}/batches/{_validate_remote_id(batch_id, 'batch')}",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=timeout,
            )
            data = resp.json() if resp.status_code == 200 else None
        except (httpx.HTTPError, ValueError, BatchError):
            data = None
        usable = set(_RESUMABLE_STATUSES)
        if salvage_with_flex:
            usable |= _SALVAGE_RESUMABLE_STATUSES
        if isinstance(data, dict) and data.get("status") in usable:
            logger.info(
                "resuming OpenAI batch %s for %d request(s) instead of resending",
                batch_id,
                len(group),
            )
            live.append((data, group))
    return live


def run_flex(
    model: str,
    items: Sequence[BatchItem],
    *,
    settings: Settings,
    parse: Callable[[str], dict[str, Any]],
    on_result: Callable[[BatchResult], None] | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    reserve_flex: Callable[[dict[str, Any]], bool] | None = None,
    cache: bool = False,
) -> dict[str, BatchResult]:
    """Run each item on ``service_tier='flex'``: batch price, no batch queue (#768).

    ``cache=True`` (relations only) replays answers finished within
    ``FLEX_CACHE_HOURS`` so a restarted bundle does not ask again.

    ``on_result`` runs in the caller's thread as each item finishes, so a
    caller can save every result at once.
    """
    api_key = openai_batch_key(settings)
    if not api_key:
        raise BatchError("OPENAI_API_KEY is not set for OpenAI flex calls")
    results: dict[str, BatchResult] = {}
    if not items:
        return results
    hashes = {item.custom_id: _request_hash(model, item) for item in items}
    cached = _load_flex_cache(list(hashes.values())) if cache else {}
    todo: list[BatchItem] = []
    for item in items:
        hit = cached.get(hashes[item.custom_id])
        if hit is None:
            todo.append(item)
            continue
        payload, usage = hit
        res = BatchResult(
            custom_id=item.custom_id, status="ok", payload=payload, usage=usage
        )
        results[res.custom_id] = res
        if on_result is not None:
            on_result(res)
    if not todo:
        return results
    deadlines: dict[str, float] = {}

    def _one(item: BatchItem) -> BatchResult:
        deadline = time.monotonic() + FLEX_CALL_DEADLINE_SECONDS
        deadlines[item.custom_id] = deadline
        res = _post_flex_response(
            model,
            item,
            api_key=api_key,
            base_url=OPENAI_BASE_URL,
            parse=parse,
            timeout=timeout,
            reserve_flex=reserve_flex,
            deadline=deadline,
        )
        if cache and res.status == "ok" and res.payload is not None:
            _store_flex_cache(hashes[res.custom_id], res.payload, res.usage)
        return res

    def _result(fut: Any, item: BatchItem) -> BatchResult:
        try:
            return fut.result()
        except Exception as exc:  # noqa: BLE001 - one item never costs the others (#1081)
            return BatchResult(
                custom_id=item.custom_id, status="error", payload=None, error=f"flex failed: {exc}"
            )

    def _finish(res: BatchResult) -> None:
        results[res.custom_id] = res
        if on_result is not None:
            on_result(res)

    pool = ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=min(FLEX_CONCURRENCY, len(todo)))
    try:
        pending = {pool.submit(_one, item): item for item in todo}
        # Queued work gets another wave while workers are making progress.
        # Uncached intake waits for in-flight HTTP responses so it can save
        # paid decisions, including responses received after the retry budget.
        queue_budget = FLEX_CALL_DEADLINE_SECONDS
        if not cache:
            queue_budget += max(timeout, 240.0)
        queue_deadline = time.monotonic() + queue_budget
        while pending:
            done, _ = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
            if done:
                queue_deadline = time.monotonic() + queue_budget
            for fut in done:
                _finish(_result(fut, pending.pop(fut)))
            now = time.monotonic()
            for fut, item in list(pending.items()):
                deadline = deadlines.get(item.custom_id)
                if now >= queue_deadline and fut.cancel():
                    pending.pop(fut)
                    _finish(_flex_deadline_result(item))
                elif cache and deadline is not None and now >= deadline:
                    pending.pop(fut)
                    _finish(_result(fut, item) if fut.done() else _flex_deadline_result(item))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return results


# Finished flex answers survive a brain restart (#768): a bundle restarted
# mid-round replays its finished requests from here instead of re-asking.
# Rows are model output derived from already-screened chunk text and are not
# tied to a source, so they live only a few hours: a retraction or quarantine
# is never shadowed for longer than that, and nothing outlives a bundle's
# restart window.
FLEX_CACHE_HOURS = 6


def _load_flex_cache(
    request_hashes: list[str],
) -> dict[str, tuple[dict[str, Any], dict[str, int]]]:
    """Cached payloads for ``request_hashes``; empty on any database error."""
    if not request_hashes:
        return {}
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection() as conn:
            rows = conn.execute(
                "SELECT request_hash, payload FROM cmap.flex_result_cache "
                "WHERE request_hash = ANY(%s) "
                "AND created_at > now() - make_interval(hours => %s)",
                (request_hashes, FLEX_CACHE_HOURS),
            ).fetchall()
            conn.commit()
    except Exception:  # noqa: BLE001 - the cache is an optimisation only
        logger.warning("flex result cache read failed", exc_info=True)
        return {}
    hits = {}
    for key, value in rows:
        if isinstance(value, dict):  # Legacy rows have no usage.
            hits[str(key)] = (value, {})
        elif isinstance(value, str):
            try:
                result = json.loads(value)
            except ValueError:
                continue
            if not (
                isinstance(result, dict)
                and isinstance(result.get("payload"), dict)
                and isinstance(result.get("usage"), dict)
            ):
                continue
            hits[str(key)] = (result["payload"], result["usage"])
    return hits


def _store_flex_cache(
    request_hash: str, payload: dict[str, Any], usage: dict[str, int]
) -> None:
    """Remember one finished flex answer; best effort."""
    try:
        from psycopg.types.json import Json  # noqa: PLC0415

        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection() as conn:
            conn.execute(
                "INSERT INTO cmap.flex_result_cache (request_hash, payload) "
                "VALUES (%s, %s) ON CONFLICT (request_hash) DO UPDATE "
                "SET payload = EXCLUDED.payload, created_at = now()",
                # Store a JSON string so jsonb cannot reorder nested fields
                # embedded in later prompts and change their request hashes.
                (request_hash, Json(json.dumps({"payload": payload, "usage": usage}))),
            )
            conn.execute(
                "DELETE FROM cmap.flex_result_cache WHERE created_at < "
                "now() - make_interval(hours => %s) AND request_hash IN ("
                "SELECT request_hash FROM cmap.flex_result_cache WHERE created_at < "
                "now() - make_interval(hours => %s) LIMIT 50)",
                (FLEX_CACHE_HOURS, FLEX_CACHE_HOURS),
            )
            conn.commit()
    except Exception:  # noqa: BLE001 - the cache is an optimisation only
        logger.warning("flex result cache write failed", exc_info=True)


def _check_poll_deadline(seconds: float, long_wait: bool) -> None:
    cap = LONG_WAIT_POLL_DEADLINE_SECONDS if long_wait else MAX_POLL_DEADLINE_SECONDS
    if seconds <= 0 or seconds > cap:
        raise ValueError(f"poll_deadline_seconds must be in (0, {cap}]")


def submit_and_wait_batch(
    model: str,
    items: Sequence[BatchItem],
    *,
    settings: Settings,
    parse: Callable[[str], dict[str, Any]],
    base_url: str = OPENAI_BASE_URL,
    poll_deadline_seconds: float = DEFAULT_POLL_DEADLINE_SECONDS,
    stall_salvage_seconds: float | None = None,
    salvage_with_flex: bool = False,
    long_wait: bool = False,
    initial_backoff_seconds: float = DEFAULT_INITIAL_BACKOFF_SECONDS,
    max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
    timeout: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    on_partial: Callable[[dict[str, BatchResult]], None] | None = None,
    reserve_flex: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, BatchResult]:
    """Run ``items`` as OpenAI batches, reusing any batch already sent for them.

    Requests a previous (restarted) worker already sent are collected from
    that batch; only the rest go out as a new batch (#993).
    """
    _check_poll_deadline(poll_deadline_seconds, long_wait)
    if len({item.custom_id for item in items}) != len(items):
        raise BatchError("batch items contain duplicate custom_id")
    kwargs: dict[str, Any] = {
        "settings": settings,
        "parse": parse,
        "base_url": base_url,
        "poll_deadline_seconds": poll_deadline_seconds,
        "stall_salvage_seconds": stall_salvage_seconds,
        "salvage_with_flex": salvage_with_flex,
        "long_wait": long_wait,
        "initial_backoff_seconds": initial_backoff_seconds,
        "max_backoff_seconds": max_backoff_seconds,
        "timeout": timeout,
        "sleep_fn": sleep_fn,
        "clock_fn": clock_fn,
        "on_partial": on_partial,
        "reserve_flex": reserve_flex,
    }
    if not items:
        return _submit_and_wait_one(model, items, **kwargs)
    api_key = openai_batch_key(settings)
    if not api_key:
        return _submit_and_wait_one(model, items, **kwargs)
    results: dict[str, BatchResult] = {}
    covered: set[str] = set()
    for batch_data, group in _live_batches(
        model,
        items,
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        salvage_with_flex=salvage_with_flex,
    ):
        results.update(_submit_and_wait_one(model, group, resume=batch_data, **kwargs))
        covered.update(item.custom_id for item in group)
    rest = [item for item in items if item.custom_id not in covered]
    if rest:
        results.update(_submit_and_wait_one(model, rest, **kwargs))
    return {item.custom_id: results[item.custom_id] for item in items}


def _submit_and_wait_one(  # noqa: C901 - over the limit before the check existed
    model: str,
    items: Sequence[BatchItem],
    *,
    settings: Settings,
    parse: Callable[[str], dict[str, Any]],
    base_url: str = OPENAI_BASE_URL,
    poll_deadline_seconds: float = DEFAULT_POLL_DEADLINE_SECONDS,
    stall_salvage_seconds: float | None = None,
    salvage_with_flex: bool = False,
    long_wait: bool = False,
    initial_backoff_seconds: float = DEFAULT_INITIAL_BACKOFF_SECONDS,
    max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
    timeout: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    on_partial: Callable[[dict[str, BatchResult]], None] | None = None,
    resume: dict[str, Any] | None = None,
    reserve_flex: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, BatchResult]:
    """Upload ``items`` as an OpenAI ``/v1/responses`` batch, poll, and reconcile.

    With ``resume`` (a batch object already sent for these items), skip the
    upload and wait on that batch instead.

    ``on_partial`` receives the batch-completed results of a salvaged batch
    before its flex tail runs, so a caller can save them first (#768).
    """
    _check_poll_deadline(poll_deadline_seconds, long_wait)
    api_key = openai_batch_key(settings)
    if not api_key:
        raise BatchError("OPENAI_API_KEY is not set for OpenAI batch submission")

    jsonl_bytes = build_responses_batch_jsonl(model, items)
    expected_ids = [item.custom_id for item in items]
    item_by_id = {item.custom_id: item for item in items}
    auth_headers = {"Authorization": f"Bearer {api_key}"}

    input_file_id: str | None = None
    output_file_id: str | None = None
    error_file_id: str | None = None
    batch_id: str | None = None
    expected_set = set(expected_ids)
    uncollected = False
    output_rows: list[dict[str, Any]] = []
    try:
        if resume is not None:
            batch_data = resume
            batch_id = _validate_remote_id(resume.get("id"), "batch")
            if resume.get("input_file_id"):
                input_file_id = _validate_remote_id(resume["input_file_id"], "file")
        else:
            upload_resp = httpx.post(
                f"{base_url}/files",
                headers=auth_headers,
                data={"purpose": "batch"},
                files={
                    "file": (
                        "oracle-relations-batch.jsonl",
                        jsonl_bytes,
                        "application/jsonl",
                    )
                },
                timeout=timeout,
            )
            if upload_resp.status_code not in (200, 201):
                raise BatchError(
                    f"OpenAI batch file upload failed: HTTP {upload_resp.status_code}: "
                    f"{upload_resp.text[:200]}"
                )
            try:
                upload_data = upload_resp.json()
            except ValueError as exc:
                raise BatchError("OpenAI batch file upload returned non-JSON") from exc
            input_file_id = _validate_remote_id(
                upload_data.get("id") if isinstance(upload_data, dict) else None, "file"
            )

            create_resp = httpx.post(
                f"{base_url}/batches",
                headers=auth_headers,
                json={
                    "input_file_id": input_file_id,
                    "endpoint": OPENAI_RESPONSES_ENDPOINT,
                    "completion_window": "24h",
                },
                timeout=timeout,
            )
            if create_resp.status_code not in (200, 201, 202):
                raise BatchError(
                    f"OpenAI batch create failed: HTTP {create_resp.status_code}: "
                    f"{create_resp.text[:200]}"
                )
            try:
                batch_data = create_resp.json()
            except ValueError as exc:
                raise BatchError("OpenAI batch create returned non-JSON") from exc
            batch_id = _validate_remote_id(
                batch_data.get("id") if isinstance(batch_data, dict) else None, "batch"
            )
            _remember_batch(batch_id, model, items)

        started = clock_fn()
        last_progress_at = started
        last_done_count = -1
        last_status = ""
        cancel_sent = False
        cancel_sent_at = 0.0
        if resume is not None:
            # The deadline counts from when the batch was sent, not from this
            # restart, so frequent releases cannot keep resetting it (#993).
            try:
                sent_at = float(resume.get("created_at") or 0)
            except (TypeError, ValueError):
                sent_at = 0.0
            if sent_at > 0:
                started -= max(0.0, time.time() - sent_at)
            if str(resume.get("status")) in _SALVAGE_RESUMABLE_STATUSES:
                cancel_sent = True
                cancel_sent_at = clock_fn()
        salvaged_incomplete = False
        delay = max(0.01, initial_backoff_seconds)
        effective_stall = (
            stall_salvage_seconds
            if stall_salvage_seconds is not None
            else (DEFAULT_STALL_SALVAGE_SECONDS if salvage_with_flex else None)
        )

        while True:
            status_str = str(
                batch_data.get("status") if isinstance(batch_data, dict) else ""
            )
            counts = (
                batch_data.get("request_counts")
                if isinstance(batch_data, dict)
                and isinstance(batch_data.get("request_counts"), dict)
                else {}
            )
            done_count = int(counts.get("completed") or 0) + int(
                counts.get("failed") or 0
            )
            if done_count > last_done_count or (
                last_status == "validating" and status_str == "in_progress"
            ):
                last_done_count = max(last_done_count, done_count)
                last_progress_at = clock_fn()
            last_status = status_str

            if status_str == "completed":
                raw_out_id = batch_data.get("output_file_id")
                raw_err_id = batch_data.get("error_file_id")
                if raw_out_id:
                    output_file_id = _validate_remote_id(raw_out_id, "output_file")
                if raw_err_id:
                    error_file_id = _validate_remote_id(raw_err_id, "error_file")
                break
            if status_str == "expired":
                if not salvage_with_flex:
                    raise BatchExpiredError(
                        f"OpenAI batch {batch_id} expired before completing"
                    )
                salvaged_incomplete = True
                raw_out_id = batch_data.get("output_file_id")
                raw_err_id = batch_data.get("error_file_id")
                if raw_out_id:
                    output_file_id = _validate_remote_id(raw_out_id, "output_file")
                if raw_err_id:
                    error_file_id = _validate_remote_id(raw_err_id, "error_file")
                break
            if status_str == "cancelled" and cancel_sent and salvage_with_flex:
                salvaged_incomplete = True
                raw_out_id = batch_data.get("output_file_id")
                raw_err_id = batch_data.get("error_file_id")
                if raw_out_id:
                    output_file_id = _validate_remote_id(raw_out_id, "output_file")
                if raw_err_id:
                    error_file_id = _validate_remote_id(raw_err_id, "error_file")
                break
            if status_str in {"failed", "cancelled"} or (
                status_str == "cancelling" and not cancel_sent
            ):
                raise BatchError(
                    f"OpenAI batch {batch_id} ended in terminal status {status_str!r}"
                )

            now_val = clock_fn()
            if (
                cancel_sent
                and salvage_with_flex
                and status_str
                in {"cancelling", "validating", "in_progress", "finalizing"}
                and (now_val - cancel_sent_at) >= DEFAULT_CANCEL_GRACE_SECONDS
            ):
                salvaged_incomplete = True
                break
            elapsed = now_val - started
            remaining = poll_deadline_seconds - elapsed
            # With no reported completions or failures, give OpenAI until the
            # deadline. The batch may be queued or, in finalizing, preparing
            # its results. Cancelling early can send every item to flex one by
            # one and hit rate limits (#768).
            if (
                salvage_with_flex
                and effective_stall is not None
                and not cancel_sent
                and status_str in {"validating", "in_progress", "finalizing"}
                and last_done_count > 0
                and (now_val - last_progress_at) >= effective_stall
            ):
                logger.info(
                    "OpenAI batch %s stalled at %d/%d for >=%.1fs; cancelling to "
                    "salvage completed items and finish tail via service_tier=flex",
                    batch_id,
                    max(0, last_done_count),
                    len(items),
                    effective_stall,
                )
                _cancel_remote_batch(
                    batch_id, api_key=api_key, base_url=base_url, timeout=timeout
                )
                cancel_sent = True
                cancel_sent_at = now_val

            if remaining <= 0 and salvage_with_flex and last_done_count > 0:
                # Some requests finished: cancel, then wait (up to the cancel
                # grace) for the cancelled batch's results before flex (#993).
                if not cancel_sent:
                    _cancel_remote_batch(
                        batch_id, api_key=api_key, base_url=base_url, timeout=timeout
                    )
                    cancel_sent = True
                    cancel_sent_at = now_val
                remaining = DEFAULT_CANCEL_GRACE_SECONDS
            elif remaining <= 0:
                _cancel_remote_batch(
                    batch_id, api_key=api_key, base_url=base_url, timeout=timeout
                )
                if salvage_with_flex:
                    salvaged_incomplete = True
                    break
                raise BatchTimeoutError(
                    f"OpenAI batch {batch_id} exceeded {poll_deadline_seconds}s deadline"
                )
            sleep_fn(min(delay, remaining))
            delay = min(max_backoff_seconds, delay * 2.0)

            try:
                poll_resp = httpx.get(
                    f"{base_url}/batches/{batch_id}",
                    headers=auth_headers,
                    timeout=timeout,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "OpenAI batch %s poll transport error (%s); retrying",
                    batch_id,
                    exc,
                )
                continue
            if poll_resp.status_code != 200:
                logger.warning(
                    "OpenAI batch %s poll returned HTTP %d; retrying",
                    batch_id,
                    poll_resp.status_code,
                )
                continue
            try:
                batch_data = poll_resp.json()
            except ValueError as exc:
                raise BatchError("OpenAI batch poll returned non-JSON") from exc

        uncollected = True
        output_bytes = error_bytes = b""
        if output_file_id is not None:
            out_resp = httpx.get(
                f"{base_url}/files/{output_file_id}/content",
                headers=auth_headers,
                timeout=timeout,
            )
            if out_resp.status_code != 200:
                raise BatchError(
                    f"OpenAI batch output download failed: HTTP {out_resp.status_code}"
                )
            output_bytes = out_resp.content

        if error_file_id is not None:
            err_resp = httpx.get(
                f"{base_url}/files/{error_file_id}/content",
                headers=auth_headers,
                timeout=timeout,
            )
            if err_resp.status_code != 200:
                raise BatchError(
                    f"OpenAI batch error download failed: HTTP {err_resp.status_code}"
                )
            error_bytes = err_resp.content
        uncollected = False
        output_rows = _parse_jsonl_bytes(output_bytes, "output")
        error_rows = _parse_jsonl_bytes(error_bytes, "error")

        if resume is not None:
            # A resumed batch may also hold other callers' requests.
            output_rows = [r for r in output_rows if r.get("custom_id") in expected_set]
            error_rows = [r for r in error_rows if r.get("custom_id") in expected_set]

        if not salvaged_incomplete:
            return reconcile_batch_results(
                expected_ids, output_rows, error_rows, parse=parse
            )

        # Partial salvage: reconcile all present IDs strictly (still rejecting
        # duplicate or foreign IDs), then run missing IDs on service_tier="flex".
        present_ids: list[str] = []
        for row in [*output_rows, *error_rows]:
            cid = row.get("custom_id") if isinstance(row, dict) else None
            if not isinstance(cid, str) or cid not in expected_set:
                raise BatchError(f"batch output contains foreign custom_id {cid!r}")
            present_ids.append(cid)
        if len(set(present_ids)) != len(present_ids):
            raise BatchError("batch output contains duplicate custom_id")

        partial = (
            reconcile_batch_results(present_ids, output_rows, error_rows, parse=parse)
            if present_ids
            else {}
        )
        missing_ids = [cid for cid in expected_ids if cid not in partial]
        if missing_ids and partial and on_partial is not None:
            on_partial(dict(partial))
        if missing_ids:
            with ThreadPoolExecutor(
                thread_name_prefix="brain-job", max_workers=min(FLEX_CONCURRENCY, len(missing_ids))
            ) as pool:
                futs = [
                    pool.submit(
                        _post_flex_response,
                        model,
                        item_by_id[cid],
                        api_key=api_key,
                        base_url=base_url,
                        parse=parse,
                        timeout=timeout,
                        reserve_flex=reserve_flex,
                    )
                    for cid in missing_ids
                ]
                for fut in futs:
                    res = fut.result()
                    partial[res.custom_id] = res
        return {cid: partial[cid] for cid in expected_ids}
    finally:
        # Keep the files while another caller still waits on this batch, or when
        # the download failed: the retry collects these paid answers (#1066).
        if uncollected or (
            batch_id is not None and _forget_batch(batch_id, model, items, output_rows) > 0
        ):
            input_file_id = output_file_id = error_file_id = None
        for fid in (input_file_id, output_file_id, error_file_id):
            _delete_remote_file(
                fid, api_key=api_key, base_url=base_url, timeout=timeout
            )
