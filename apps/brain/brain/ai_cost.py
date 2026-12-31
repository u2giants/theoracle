"""Estimated dollars for every AI call, by New York day, job, model and provider (#520 H5).

``record`` only adds numbers in memory: no network, no database, and it never
raises, so it can neither slow nor fail the AI call. A background thread prices
the totals and saves them to ``cmap.ai_cost_daily``. At most the last
``FLUSH_SECONDS`` are lost when the process is killed.

The provider's own figure is used when the reply carries one. Otherwise the
tokens are priced from OpenRouter's live list, never from a table in code. A
call with neither is counted in ``unpriced_calls``, never as zero dollars.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from brain.db import get_pool
from brain.intake.spend import list_endpoints

logger = logging.getLogger(__name__)

FLUSH_SECONDS = 30.0
_PRICE_CACHE_SECONDS = 3600.0
_PRICE_RETRY_SECONDS = 300.0
_NEW_YORK = ZoneInfo("America/New_York")
# A flat subscription or a free channel: one more call costs nothing.
_NO_CHARGE = frozenset({"glm", "google-free"})
# Vendor of a bare model id on a route that serves several vendors.
_VENDOR_BY_FAMILY = {"claude": "anthropic", "gpt": "openai", "muse": "meta", "glm": "z-ai"}
_VERSION_DASH = re.compile(r"(?<=\d)-(?=\d)")


@dataclass
class _Total:
    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    unpriced_calls: int = 0
    # Waiting for a list price: calls the provider put no figure on.
    pending_calls: int = 0
    pending_input: int = 0
    pending_cached: int = 0
    pending_output: int = 0

    def add(self, other: _Total) -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))


@dataclass(frozen=True)
class _Key:
    day: date
    stage: str
    model: str
    provider: str
    half_price: bool  # batch or flex


@dataclass(frozen=True)
class _Price:
    """USD per token."""

    input: float
    cached: float
    output: float

    def of(self, sent: int, cached: int, received: int) -> float:
        return (sent - cached) * self.input + cached * self.cached + received * self.output


# Work that borrows another job's model setting, under its own name in the totals.
_work: ContextVar[str | None] = ContextVar("ai_cost_work", default=None)


@contextmanager
def counted_as(work: str) -> Iterator[None]:
    """Count the AI calls inside this block as ``work``, whatever setting they use."""
    token = _work.set(work)
    try:
        yield
    finally:
        _work.reset(token)


_lock = threading.Lock()
_flush_lock = threading.Lock()
_totals: dict[_Key, _Total] = {}
_thread: threading.Thread | None = None
_prices: dict[tuple[str, bool], tuple[float, _Price | None]] = {}


def catalog_id(model: str, provider: str) -> str:
    """``anthropic/claude-haiku-5.5`` from ``claude-haiku-5-5``, however it was routed."""
    from brain.llm import strip_endpoint_prefix  # noqa: PLC0415 - llm records costs

    name = strip_endpoint_prefix(model.strip()).lower()
    vendor, sep, rest = name.partition("/")
    if not sep:
        rest = name
        vendor = _VENDOR_BY_FAMILY.get(re.split(r"[-.]", name, maxsplit=1)[0], provider)
    if vendor == "anthropic":
        rest = _VERSION_DASH.sub(".", rest)
    return f"{vendor}/{rest}"


def _count(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and value > 0 else 0


def _provider_figure(usage: dict[str, Any], provider: str) -> float | None:
    """Dollars the provider itself reported, or None."""
    cost = usage.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return None
    if usage.get("is_byok"):
        # OpenRouter's own fee; the model's cost is billed to our key beside it.
        cost += float((usage.get("cost_details") or {}).get("upstream_inference_cost") or 0)
    if not math.isfinite(cost) or cost < 0 or (cost == 0 and provider != "openrouter"):
        return None
    return float(cost)


def _tokens(usage: dict[str, Any]) -> tuple[int, int, int]:
    """Tokens sent, sent from the cache, and received."""
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    sent = _count(usage.get("prompt_tokens") or usage.get("input_tokens"))
    received = _count(usage.get("completion_tokens") or usage.get("output_tokens"))
    return sent, min(sent, _count(details.get("cached_tokens"))), received


def reply_cost(data: dict[str, Any], model: str) -> float | None:
    """Dollars one reply cost, for a job's own limit; None when nobody can say."""
    usage = data.get("usage") or {}
    figure = _provider_figure(usage, "")
    if figure is not None:
        return figure
    tokens = _tokens(usage)
    price = _price(catalog_id(model, ""), False) if any(tokens) else None
    return price.of(*tokens) if price else None


def record(*, stage: str, model: str, provider: str, data: Any, batch: bool = False) -> None:
    """Count one answered call. ``data`` is the reply body. Never raises."""
    try:
        reply = data if isinstance(data, dict) else {}
        raw = reply.get("usage")
        usage = raw if isinstance(raw, dict) else {}
        sent, cached, received = _tokens(usage)
        if stage == "embed" and not sent and not received:
            # Embeddings have no output tokens, so the total is all input.
            sent = _count(usage.get("total_tokens"))
        total = _Total(calls=1, input_tokens=sent, cached_tokens=cached, output_tokens=received)
        figure = 0.0 if provider in _NO_CHARGE else _provider_figure(usage, provider)
        if figure is not None:
            total.usd = figure
        elif sent or received:
            total.pending_calls = 1
            total.pending_input, total.pending_cached = sent, cached
            total.pending_output = received
        else:
            total.unpriced_calls = 1
        key = _Key(
            datetime.now(_NEW_YORK).date(), _work.get() or stage, catalog_id(model, provider), provider,
            batch or reply.get("service_tier") == "flex",
        )
        with _lock:
            _totals.setdefault(key, _Total()).add(total)
        _start_flusher()
    except Exception:  # noqa: BLE001 - counting money must never break a call
        logger.warning("AI cost not recorded", exc_info=True)


def record_batch_rows(rows: Iterable[Any], *, model: str, stage: str) -> None:
    """Count the answered lines of one finished OpenAI batch file. Never raises."""
    for row in rows:
        response = row.get("response") if isinstance(row, dict) else None
        body = response.get("body") if isinstance(response, dict) else None
        if isinstance(body, dict) and body.get("usage"):
            record(stage=stage, model=model, provider="openai", data=body, batch=True)


def _start_flusher() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_run, name="ai-cost", daemon=True)
            _thread.start()


def _run() -> None:
    while True:
        time.sleep(FLUSH_SECONDS)
        flush()


def _pick_price(endpoints: list[Any], vendor: str, half_price: bool) -> _Price | None:
    """The vendor's own standard rate; else the highest standard rate listed."""
    listed: dict[str, _Price] = {}
    for endpoint in endpoints:
        try:
            pricing = endpoint["pricing"]
            sent, received = float(pricing["prompt"]), float(pricing["completion"])
            cached = float(pricing.get("input_cache_read") or sent)
            tag = str(endpoint.get("tag") or "")
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if all(math.isfinite(p) and p >= 0 for p in (sent, cached, received)):
            listed[tag] = _Price(sent, cached, received)
    if half_price and (flex := listed.get(f"{vendor}/flex")):
        return flex
    standard = [p for tag, p in listed.items() if not tag.endswith(("/flex", "/fast"))]
    price = listed.get(vendor) or max(standard, key=lambda p: p.input + p.output, default=None)
    if price is None or not half_price:
        return price
    # OpenAI and Anthropic both bill batch work at half the standard rate.
    return _Price(price.input / 2, price.cached / 2, price.output / 2)


def _price(model: str, half_price: bool) -> _Price | None:
    now = time.monotonic()
    hit = _prices.get((model, half_price))
    if hit is not None and now < hit[0]:
        return hit[1]
    try:
        price = _pick_price(list_endpoints(model), model.partition("/")[0], half_price)
        expires = now + _PRICE_CACHE_SECONDS
    except Exception as exc:  # noqa: BLE001 - keep the last price we had
        logger.warning("AI cost: no price for %s: %s", model, type(exc).__name__)
        price = hit[1] if hit is not None else None
        expires = now + _PRICE_RETRY_SECONDS
    _prices[(model, half_price)] = (expires, price)
    return price


def _settle(key: _Key, total: _Total) -> tuple[Any, ...]:
    """One table row: the provider's figures plus the list price of the rest."""
    usd, unpriced = total.usd, total.unpriced_calls
    if total.pending_calls:
        price = _price(key.model, key.half_price)
        if price is None:
            unpriced += total.pending_calls
        else:
            usd += price.of(total.pending_input, total.pending_cached, total.pending_output)
    return (
        key.day, key.stage, key.model, key.provider, total.calls, total.input_tokens,
        total.cached_tokens, total.output_tokens, usd, unpriced,
    )


def flush() -> bool:
    """Save what was counted since the last call; keep it for the next one on failure."""
    with _flush_lock:
        with _lock:
            batch = dict(_totals)
            _totals.clear()
        if not batch:
            return True
        try:
            # Prices come over the network, so before a connection is held.
            rows = sorted(
                (_settle(key, total) for key, total in batch.items()), key=lambda row: row[:4]
            )
            with get_pool().connection() as conn:
                for row in rows:
                    conn.execute(
                        "INSERT INTO cmap.ai_cost_daily AS c (day, stage, model, provider, calls, "
                        "input_tokens, cached_tokens, output_tokens, usd, unpriced_calls) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (day, stage, model, provider) DO UPDATE SET "
                        "calls = c.calls + EXCLUDED.calls, "
                        "input_tokens = c.input_tokens + EXCLUDED.input_tokens, "
                        "cached_tokens = c.cached_tokens + EXCLUDED.cached_tokens, "
                        "output_tokens = c.output_tokens + EXCLUDED.output_tokens, "
                        "usd = c.usd + EXCLUDED.usd, "
                        "unpriced_calls = c.unpriced_calls + EXCLUDED.unpriced_calls, "
                        "updated_at = now()",
                        row,
                    )
            return True
        except Exception as exc:  # noqa: BLE001 - try again on the next flush
            logger.warning("AI cost totals not saved, will retry: %s", type(exc).__name__)
            with _lock:
                for key, total in batch.items():
                    _totals.setdefault(key, _Total()).add(total)
            return False


_SPENT_CACHE_SECONDS = 60.0
_spent_lock = threading.Lock()
# (New York day, read again after, (Muse through OpenRouter, all AI together, today's own limit)) in dollars
_spent: tuple[date, float, tuple[float, float, float]] | None = None


def muse_openrouter_today() -> float:
    """Dollars spent today on Muse models through OpenRouter, at most two minutes old.

    When the table cannot be read, the last figure stands: this never fails a call.
    """
    return _spent_today()[0]


def all_ai_today() -> float:
    """Dollars spent today on every AI model and route, read like the figure above."""
    return _spent_today()[1]


def allowed_today() -> float:
    """The limit an administrator set for today only: 0 when nobody did, else dollars or no end."""
    return _spent_today()[2]


def _spent_today() -> tuple[float, float, float]:
    global _spent
    with _spent_lock:
        now = time.monotonic()
        day = datetime.now(_NEW_YORK).date()
        if _spent is not None and _spent[0] != day:
            _spent = None  # Yesterday's figures cannot serve even as a fallback.
        if _spent is None or now >= _spent[1]:
            dollars = _read_spending(_spent[2] if _spent else (0.0, 0.0, 0.0))
            _spent = (day, now + _SPENT_CACHE_SECONDS, dollars)
        return _spent[2]


def _read_spending(last_known: tuple[float, float, float]) -> tuple[float, float, float]:
    try:
        with get_pool().connection(timeout=2) as conn:
            row = conn.execute(
                "SELECT COALESCE(sum(usd) FILTER (WHERE provider = 'openrouter' "
                "AND model LIKE 'meta/muse-%'), 0), COALESCE(sum(usd), 0), "
                "COALESCE((SELECT COALESCE(r.allowed_usd, 'Infinity') FROM cmap.spending_report r "
                "WHERE r.day = (now() AT TIME ZONE 'America/New_York')::date "
                "AND r.allowed_at IS NOT NULL), 0) "
                "FROM cmap.ai_cost_daily "
                "WHERE day = (now() AT TIME ZONE 'America/New_York')::date"
            ).fetchone()
        return (float(row[0]), float(row[1]), float(row[2])) if row else (0.0, 0.0, 0.0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("today's AI spending not read: %s", type(exc).__name__)
        return last_known


def day_total(conn: Any) -> dict[str, Any]:
    """Today's estimated dollars (New York day) for the health panel.

    ``usd`` is all AI together; ``muse_usd`` is Muse over both routes, Meta and OpenRouter.
    """
    row = conn.execute(
        "SELECT COALESCE(sum(usd), 0), COALESCE(sum(calls), 0), COALESCE(sum(unpriced_calls), 0), "
        "COALESCE(sum(usd) FILTER (WHERE model LIKE 'meta/muse-%'), 0) "
        "FROM cmap.ai_cost_daily WHERE day = (now() AT TIME ZONE 'America/New_York')::date"
    ).fetchone()
    return {
        "usd": float(row[0]),
        "ai_calls": int(row[1]),
        "not_priced_calls": int(row[2]),
        "muse_usd": float(row[3]),
    }
