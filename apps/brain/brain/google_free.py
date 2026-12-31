"""Google's free channel for Gemini Decision: the first calls of a Pacific day (#3071).

Google allows 200 requests and 50,000 input tokens a minute and 10,000 requests a
day per project, and the day starts at midnight Pacific. The project must have no
billing account, so the channel has its own key (``google-free`` in POP Admin).
People at Google may read what is sent here; the owner accepted that on 2026-12-30.
``BRAIN_GOOGLE_FREE_DAILY_CALLS`` turns it on (0 is off).

``post`` returns None whenever the free channel cannot take or answer a call.
The caller then uses the paid route, so nothing is lost and nothing waits.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from brain.config import Settings, google_free_api_key
from brain.db import get_pool
from brain.llm import bare_model_id, classify_call_error, log_openrouter_call

logger = logging.getLogger(__name__)

URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
PROVIDER = "google-free"
# The token limit is the tight one. A steady 40,000 a minute plus a burst of 15
# seconds' worth stays inside 50,000 in any 60 seconds.
TOKENS_PER_MINUTE = 40_000
BURST_SECONDS = 15.0
CHARS_PER_TOKEN = 3.0
TIMEOUT_SECONDS = 10.0
_FULL_PAUSE = 1.0
_MINUTE_PAUSE = 60.0
_KEY_PAUSE = 1800.0
_PACIFIC = ZoneInfo("America/Los_Angeles")

_lock = threading.Lock()
_paused_until = 0.0


def post(
    state: str, questions: dict[str, Any], *, model: str, settings: Settings, stage: str
) -> dict[str, Any] | None:
    """One free answer in the paid route's shape, or None: use the paid route."""
    limit = settings.brain_google_free_daily_calls
    if limit <= 0 or time.monotonic() < _paused_until:
        return None
    key = google_free_api_key(settings)
    if not key:
        return None
    name = bare_model_id(model)
    body = {"model": name, "input": state, "questions": questions}
    tokens = len(json.dumps(body, ensure_ascii=False)) / CHARS_PER_TOKEN
    if not _take(limit, tokens):
        _pause(_FULL_PAUSE)
        return None
    started = time.monotonic()
    response: httpx.Response | None = None
    data: dict[str, Any] | None = None
    error: str | None = None
    try:
        response = httpx.post(
            URL, headers={"x-goog-api-key": key}, json=body, timeout=TIMEOUT_SECONDS
        )
        if response.status_code == 200:
            reply = response.json()
            if isinstance(reply, dict) and isinstance(reply.get("answers"), dict):
                usage = reply.get("usage")
                sent = usage.get("total_input_tokens") if isinstance(usage, dict) else None
                data = dict(reply, usage={"input_tokens": sent or 0})
            else:
                error = "invalid_json"
        else:
            error = classify_call_error(None, response.status_code)
            _pause(_refusal_pause(response))
    except httpx.HTTPError as exc:
        error = classify_call_error(exc, None)
    except ValueError:
        error = "invalid_json"
    log_openrouter_call(
        model=f"google/{name}", caller=stage, started=started, response=response, data=data,
        error_class=error, base_url=PROVIDER,
    )
    return data


def _take(limit: int, tokens: float) -> bool:
    """Take one call from today's count and the token pace, for every process together."""
    cost = tokens / TOKENS_PER_MINUTE * 60
    try:
        with get_pool().connection(timeout=2) as conn:
            row = conn.execute(
                "INSERT INTO cmap.google_free_day AS g (day, calls, next_at) VALUES ("
                "(now() AT TIME ZONE 'America/Los_Angeles')::date, 1, now() + make_interval(secs => %s)) "
                "ON CONFLICT (day) DO UPDATE SET calls = g.calls + 1, "
                "next_at = greatest(g.next_at, now()) + make_interval(secs => %s) "
                "WHERE g.calls < %s AND g.next_at <= now() + make_interval(secs => %s) RETURNING 1",
                (cost, cost, limit, BURST_SECONDS),
            ).fetchone()
        return row is not None
    except Exception as exc:  # noqa: BLE001 - the paid route takes the call
        logger.warning("Google's free channel not counted, call is paid: %s", type(exc).__name__)
        return False


def _refusal_pause(response: httpx.Response) -> float:
    """Seconds to leave the free channel alone after a refusal."""
    if response.status_code == 429:
        if "perday" in response.text.lower().replace("_", "").replace(" ", ""):
            now = datetime.now(_PACIFIC)
            midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            return midnight.timestamp() - now.timestamp()
        return _MINUTE_PAUSE
    # 401 and 403: the key or project is refused, not this one text.
    return _KEY_PAUSE if response.status_code in (401, 403) else 0.0


def _pause(seconds: float) -> None:
    global _paused_until
    with _lock:
        _paused_until = max(_paused_until, time.monotonic() + seconds)
