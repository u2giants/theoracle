"""Per-run AI spend for one intake run: sorting plus extraction, held to one cap.

``BRAIN_INTAKE_MAX_USD`` is the total for one intake run across every provider
it calls (#768 task 5). The gate reserves a worst-case cost for each thread it
sorts and stops once the next thread would pass the cap; the threads left over
stay ``pending`` for the next run. Ingest then spends only what is left.

Prices come from OpenRouter's live endpoint list, never from a table in code.
The highest listed endpoint price is used, so the cap trips early, not late.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

_ENDPOINTS_URL = "https://openrouter.ai/api/v1/models/{model}/endpoints"
_PRICE_CACHE_SECONDS = 600.0
# Used only when a model has no listed price, so the cap still holds.
FALLBACK_USD_PER_TOKEN = (2e-6, 8e-6)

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


def _fetch_price(key: str) -> tuple[float, float] | None:
    vendor, _, name = key.partition("/")
    if not vendor or not name:
        return None
    url = _ENDPOINTS_URL.format(
        model=f"{quote(vendor, safe='')}/{quote(name, safe='')}"
    )
    try:
        response = httpx.get(url, timeout=15.0)
        response.raise_for_status()
        endpoints = (response.json().get("data") or {}).get("endpoints") or []
    except Exception as exc:  # noqa: BLE001 - an unknown price uses the fallback
        logger.warning("intake spend: no price for %s: %s", key, exc)
        return None
    best: tuple[float, float] | None = None
    for ep in endpoints:
        try:
            p = float(ep["pricing"]["prompt"])
            c = float(ep["pricing"]["completion"])
        except (KeyError, TypeError, ValueError):
            continue
        if p < 0 or c < 0:
            continue
        best = (max(p, best[0]), max(c, best[1])) if best else (p, c)
    return best


def usd_per_token(model: str) -> tuple[float, float]:
    """(prompt, completion) USD per token for ``model``; conservative fallback if unlisted."""
    key = price_key(model)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _PRICE_CACHE_SECONDS:
            return hit[1] or FALLBACK_USD_PER_TOKEN
    price = _fetch_price(key)
    with _lock:
        _cache[key] = (now, price)
    return price or FALLBACK_USD_PER_TOKEN


class RunBudget:
    """One intake run's dollar cap and what it has spent so far."""

    def __init__(self, cap_usd: float) -> None:
        self.cap = float(cap_usd)
        self.spent = 0.0

    @property
    def remaining(self) -> float:
        return max(0.0, self.cap - self.spent)

    def try_charge(self, usd: float) -> bool:
        """Charge ``usd`` if it fits under the cap; otherwise charge nothing."""
        if self.spent + usd > self.cap:
            return False
        self.spent += usd
        return True

    def as_dict(self) -> dict[str, Any]:
        return {"cap_usd": self.cap, "spent_usd": round(self.spent, 4)}
