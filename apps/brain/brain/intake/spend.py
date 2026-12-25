"""Per-run AI spend for one intake run: sorting plus extraction, held to one cap.

``BRAIN_INTAKE_MAX_USD`` is the total for one intake run across every provider
it calls (#768 task 5). The gate reserves each model attempt before dispatch.
Threads that cannot be sorted within the cap stay ``pending`` for the next run.
Ingest then spends only what is left.

Prices come from OpenRouter's live endpoint list, never from a table in code.
The highest listed endpoint price is used, so the cap trips early, not late.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

_ENDPOINTS_URL = "https://openrouter.ai/api/v1/models/{model}/endpoints"
_PRICE_CACHE_SECONDS = 600.0

_lock = threading.Lock()
_cache: dict[str, tuple[float, tuple[float, float] | None]] = {}


def price_key(model: str) -> str:
    """``openai-direct/gpt-6-luna`` -> ``openai/gpt-6-luna``: the catalog id."""
    key = str(model or "").split(":", 1)[0].strip().lower()
    vendor, sep, rest = key.partition("/")
    for suffix in ("-direct", "-api"):
        if vendor.endswith(suffix):
            vendor = vendor[: -len(suffix)]
    return f"{vendor}{sep}{rest}"


def list_endpoints(key: str) -> list[Any]:
    """OpenRouter's live endpoints for one catalog id; raises when it cannot say."""
    vendor, _, name = key.partition("/")
    url = _ENDPOINTS_URL.format(
        model=f"{quote(vendor, safe='')}/{quote(name, safe='')}"
    )
    response = httpx.get(url, timeout=15.0)
    response.raise_for_status()
    return (response.json().get("data") or {}).get("endpoints") or []


def _fetch_price(key: str) -> tuple[float, float] | None:
    vendor, _, name = key.partition("/")
    if not vendor or not name:
        return None
    try:
        endpoints = list_endpoints(key)
    except Exception as exc:  # noqa: BLE001 - leave unpriced models pending
        logger.warning("intake spend: no price for %s: %s", key, exc)
        return None
    best: tuple[float, float] | None = None
    for ep in endpoints:
        try:
            p = float(ep["pricing"]["prompt"])
            c = float(ep["pricing"]["completion"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(p) and math.isfinite(c) and p >= 0 and c >= 0):
            continue
        best = (max(p, best[0]), max(c, best[1])) if best else (p, c)
    return best


def usd_per_token(model: str) -> tuple[float, float] | None:
    """(prompt, completion) USD per token for ``model``; None if unpriced."""
    key = price_key(model)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _PRICE_CACHE_SECONDS:
            return hit[1]
    price = _fetch_price(key)
    with _lock:
        _cache[key] = (now, price)
    return price


class RunBudget:
    """One intake run's dollar cap and what it has spent so far."""

    def __init__(self, cap_usd: float) -> None:
        self.cap = float(cap_usd)
        self.spent = 0.0
        self._lock = threading.Lock()

    @property
    def remaining(self) -> float:
        return max(0.0, self.cap - self.spent)

    def try_charge(self, usd: float) -> bool:
        """Charge ``usd`` if it fits under the cap; otherwise charge nothing."""
        with self._lock:
            if self.spent + usd > self.cap:
                return False
            self.spent += usd
            return True

    def as_dict(self) -> dict[str, Any]:
        return {"cap_usd": self.cap, "spent_usd": round(self.spent, 4)}
