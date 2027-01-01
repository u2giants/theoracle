"""Shared OpenRouter provider directives and non-blocking observations."""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote
from urllib.request import Request, urlopen

import httpx

from brain.config import Settings, get_settings
from brain.provider_reporter import ProviderReporter
from brain.seats import shared_provider_rules
from brain.shared_ai_store import ObservationRow, ObservationStore

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
_ENDPOINT_TAG_CACHE_SECONDS = 600.0
_ENDPOINT_TIMEOUT_SECONDS = 5.0
_SLUG = re.compile(r"[a-z0-9._-]+(?:/(?:[a-z0-9._-]+|\*))?")
# "validated" replaces "prefer" (popcre/shared-db#7499); both mean try first.
_STATUSES = frozenset({"allow", "block", "prefer", "validated"})
_TRY_FIRST = frozenset({"prefer", "validated"})
_TIP_KEYS = frozenset({"image_as_base64", "no_strict_schema"})
# Stored registry prices are trusted for this long (popcre/shared-db#7499).
PRICE_FRESHNESS = timedelta(hours=8)
_ENDPOINT_LOCK = threading.Lock()
_ENDPOINT_CACHE: dict[str, tuple[float, list[str]]] = {}
# OpenRouter reports the serving host by display name ("Relace"); map it to a tag.
_PROVIDER_NAME_CACHE: dict[str, dict[str, str]] = {}
# Models with at least one host that keeps no text (OpenRouter's public list).
_ZDR_CACHE_SECONDS = 3600.0
_ZDR_LOCK = threading.Lock()
_ZDR_CACHE: tuple[float, frozenset[str]] | None = None
# Hosts running a 4-bit copy of this model did worse in our test than the 8-bit
# ones, so every call asks for 8-bit hosts that keep no text (owner, 2026-12-30;
# evals/bakeoffs/2026-12-30-ember-deepseek-1214.md).
_MODEL_HOST_DEFAULTS: dict[str, dict[str, Any]] = {
    "deepseek/deepseek-v4.1-flash-1214": {"quantizations": ["fp8"], "zdr": True},
}


def _valid_slug(slug: Any) -> bool:
    return (
        isinstance(slug, str)
        and _SLUG.fullmatch(slug) is not None
        and all(part.strip(".") for part in slug.split("/"))
    )


def provider_ignore_tags(options: Any, key: str = "ignore") -> list[str]:
    """Return only bounded provider tags (``ignore`` or ``order``) for routing proof."""
    tags = options.get(key) if isinstance(options, dict) else None
    if not isinstance(tags, list):
        return []
    return [tag for tag in tags[:20] if _valid_slug(tag) and len(tag) <= 100]


def provider_sort(options: Any) -> str | None:
    """Return the bounded OpenRouter ``provider.sort`` value for routing proof."""
    sort = options.get("sort") if isinstance(options, dict) else None
    return sort if sort in {"price", "throughput", "latency"} else None


def _model_key(model: Any) -> str:
    """OpenRouter's own model id, without a variant or our ``openrouter/`` alias."""
    key = str(model or "").split(":", 1)[0].strip().lower()
    alias, _, rest = key.partition("/")
    return rest if alias == "openrouter" and "/" in rest else key


def _expand_rule(row: dict[str, Any], endpoint_tags: list[str]) -> list[str]:
    slug = row["provider_slug"]
    if not slug.endswith("/*"):
        return [slug]
    family = slug[:-2]
    matches = [tag for tag in endpoint_tags if tag.startswith(family + "/")]
    if matches or row["status"] != "block":
        return matches
    return [family]


def _row_price(row: dict[str, Any]) -> float:
    """Stored prompt plus completion price per token; unpriced rows sort last."""
    try:
        prompt = float(row["price_prompt"])
        completion = float(row["price_completion"])
    except (KeyError, TypeError, ValueError):
        return math.inf
    if not math.isfinite(prompt) or not math.isfinite(completion) or prompt < 0 or completion < 0:
        return math.inf
    return prompt + completion


def _parse_checked_at(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _snapshot_is_fresh(model_key: str, rules: list[dict[str, Any]], now: datetime) -> bool:
    """True when the model's newest stored price analysis is at most eight hours old."""
    checked = [
        stamp
        for row in rules
        if isinstance(row, dict) and _model_key(row.get("model_id")) == model_key
        for stamp in [_parse_checked_at(row.get("price_checked_at"))]
        if stamp is not None
    ]
    return bool(checked) and now - max(checked) <= PRICE_FRESHNESS


def resolve_directive(
    model: str,
    task_scopes: Iterable[str],
    caller_provider: dict[str, Any] | None,
    rules: list[dict[str, Any]],
    endpoint_tags: list[str],
    now: datetime | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Resolve central rules without I/O, returning provider settings and tips.

    Shared rule (popcre/shared-db#7499): blocks always apply. When the model's
    stored price snapshot is at most eight hours old, validated providers are
    tried first, cheapest first by stored price, with fallback on. Otherwise
    the validated list is skipped and OpenRouter sorts every unblocked
    provider by price.
    """
    now = now or datetime.now(UTC)
    model_key = _model_key(model)
    scopes = (
        {task_scopes}
        if isinstance(task_scopes, str)
        else {scope for scope in task_scopes if isinstance(scope, str)}
    )
    tags = [tag for tag in endpoint_tags if _valid_slug(tag)]
    matched: list[tuple[dict[str, Any], list[str]]] = []
    for row in rules:
        if not isinstance(row, dict):
            continue
        scope = row.get("task_scope")
        if (
            _model_key(row.get("model_id")) != model_key
            or row.get("status") not in _STATUSES
            or not _valid_slug(row.get("provider_slug"))
            or not isinstance(scope, str)
            or (scope != "*" and scope not in scopes)
        ):
            continue
        matched.append((row, _expand_rule(row, tags)))

    provider = dict(caller_provider or {})
    ignored = dict.fromkeys(
        tag for tag in (provider.get("ignore") or []) if _valid_slug(tag)
    )
    for row, endpoints in matched:
        if row["status"] == "block":
            ignored.update(dict.fromkeys(endpoints))

    validated: dict[str, float] = {}
    tips: dict[str, Any] = {}
    for row, endpoints in matched:
        if row["status"] == "block":
            continue
        eligible = [
            tag
            for tag in endpoints
            if tag not in ignored and tag.split("/", 1)[0] not in ignored
        ]
        if not eligible:
            continue
        if row["status"] in _TRY_FIRST:
            price = _row_price(row)
            for tag in eligible:
                validated[tag] = min(validated.get(tag, math.inf), price)
        request_tips = row.get("request_tips")
        if not isinstance(request_tips, dict):
            continue
        for tip in _TIP_KEYS:
            if request_tips.get(tip) is True:
                tips[tip] = True
        cap = request_tips.get("max_tokens_cap")
        if type(cap) is int and 1 <= cap <= 1_000_000:
            tips["max_tokens_cap"] = min(tips.get("max_tokens_cap", cap), cap)

    if ignored:
        provider["ignore"] = list(ignored)
    hard_pin = provider.get("allow_fallbacks") is False and bool(
        provider.get("only") or provider.get("order")
    )
    if hard_pin:
        return (provider or caller_provider), tips
    if validated and _snapshot_is_fresh(model_key, rules, now):
        cheapest_first = sorted(validated, key=lambda tag: (validated[tag], tag))
        provider["order"] = list(
            dict.fromkeys([*cheapest_first, *(provider.get("order") or [])])
        )
        if provider.get("allow_fallbacks") is None:
            provider["allow_fallbacks"] = True
    elif not provider.get("sort") and not provider.get("order"):
        # Stale or missing price analysis: the full unblocked list, cheapest first.
        provider["sort"] = "price"
    return (provider or caller_provider), tips


def _endpoint_price(endpoint: dict[str, Any]) -> float:
    """Input plus output price per token; unpriced endpoints sort last."""
    pricing = endpoint.get("pricing")
    try:
        prompt = float(pricing["prompt"])
        completion = float(pricing["completion"])
    except (KeyError, TypeError, ValueError):
        return float("inf")
    if not math.isfinite(prompt) or not math.isfinite(completion) or prompt < 0 or completion < 0:
        return float("inf")
    return prompt + completion


def endpoint_tags(model: str) -> list[str]:
    """Read OpenRouter endpoint tags (used to expand ``family/*`` rules), ten-minute cache."""
    key = _model_key(model)
    now = time.monotonic()
    with _ENDPOINT_LOCK:
        cached = _ENDPOINT_CACHE.get(key)
        if cached and now - cached[0] < _ENDPOINT_TAG_CACHE_SECONDS:
            return list(cached[1])
    parts = key.split("/", 1)
    if len(parts) != 2 or not all(parts):
        return []
    path_model = "/".join(quote(part, safe="") for part in parts)
    try:
        response = httpx.get(
            f"{OPENROUTER_BASE_URL}/models/{path_model}/endpoints",
            timeout=_ENDPOINT_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        body = response.json()
        data = body.get("data") if isinstance(body, dict) else None
        endpoints = data.get("endpoints") if isinstance(data, dict) else None
        tags: list[str] = []
        by_name: dict[str, list[str]] = {}
        priced = [e for e in endpoints or [] if isinstance(e, dict)]
        for endpoint in sorted(priced, key=_endpoint_price):
            tag = endpoint.get("tag") or endpoint.get("provider_slug")
            if _valid_slug(tag):
                tags.append(tag)
                name = endpoint.get("provider_name")
                if isinstance(name, str) and name.strip():
                    by_name.setdefault(name.strip().lower(), []).append(tag)
        tags = list(dict.fromkeys(tags))
        with _ENDPOINT_LOCK:
            _ENDPOINT_CACHE[key] = (time.monotonic(), tags)
            _PROVIDER_NAME_CACHE[key] = _name_to_tag(by_name)
        return list(tags)
    except Exception as exc:  # noqa: BLE001 - this must never break a business call
        logger.debug("OpenRouter endpoint tags unavailable for model %s: %s", key, type(exc).__name__)
        with _ENDPOINT_LOCK:
            tags = _ENDPOINT_CACHE.get(key, (0.0, []))[1]
            _ENDPOINT_CACHE[key] = (time.monotonic(), tags)
        return list(tags)


def _name_to_tag(by_name: dict[str, list[str]]) -> dict[str, str]:
    """One tag per provider name, or ``family/*`` when the name has several endpoints."""
    mapping: dict[str, str] = {}
    for name, tags in by_name.items():
        unique = list(dict.fromkeys(tags))
        families = {tag.split("/", 1)[0] for tag in unique}
        if len(unique) == 1:
            mapping[name] = unique[0]
        elif len(families) == 1:
            mapping[name] = f"{families.pop()}/*"
    return mapping


def provider_tag_for_name(model: str, provider: Any) -> str | None:
    """Map OpenRouter's serving-provider name to the registry tag for observations (#1493)."""
    if not isinstance(provider, str) or not provider.strip():
        return None
    provider = provider.strip()
    if "/" in provider:
        return provider if _valid_slug(provider) else None
    endpoint_tags(model)
    with _ENDPOINT_LOCK:
        tag = _PROVIDER_NAME_CACHE.get(_model_key(model), {}).get(provider.lower())
    return tag or (provider if _valid_slug(provider) else None)


def _apply_tips(payload: dict[str, Any], tips: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    cap = tips.get("max_tokens_cap")
    if type(cap) is int and 1 <= cap <= 1_000_000:
        current = out.get("max_tokens")
        if type(current) is int and current > cap:
            out["max_tokens"] = cap
    if tips.get("no_strict_schema") is True:
        response_format = out.get("response_format")
        if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
            schema = response_format.get("json_schema")
            if isinstance(schema, dict) and schema.get("strict") is True:
                schema_copy = dict(schema)
                schema_copy["strict"] = False
                format_copy = dict(response_format)
                format_copy["json_schema"] = schema_copy
                out["response_format"] = format_copy
    # Oracle's current vision caller already sends data URLs. Keep this tip
    # additive and avoid fetching arbitrary URLs inside the shared call path.
    return out


def zero_retention_models() -> frozenset[str]:
    """Models with a host that keeps no text; the last good list if a read fails."""
    global _ZDR_CACHE
    with _ZDR_LOCK:
        cached = _ZDR_CACHE
        if cached and time.monotonic() - cached[0] < _ZDR_CACHE_SECONDS:
            return cached[1]
        try:
            response = httpx.get(
                f"{OPENROUTER_BASE_URL}/endpoints/zdr", timeout=_ENDPOINT_TIMEOUT_SECONDS
            )
            response.raise_for_status()
            models = frozenset(
                _model_key(row.get("model_id")) for row in response.json()["data"]
            )
            kept_for = 0.0
        except Exception as exc:  # noqa: BLE001 - this must never break a business call
            logger.warning("OpenRouter no-retention list unavailable: %s", type(exc).__name__)
            if cached is None:
                # Keep this call available, but retry on the next request.
                return frozenset()
            models = cached[1]
            kept_for = _ZDR_CACHE_SECONDS - _ENDPOINT_TAG_CACHE_SECONDS
        _ZDR_CACHE = (time.monotonic() - kept_for, models)
        return models


def _keep_no_text(payload: dict[str, Any], task_scopes: Iterable[str] = ()) -> dict[str, Any]:
    """Ask for hosts that keep no text, when the model has one (owner, 2026-12-23).

    A model without such a host, or a call pinned to one host, stays as it was.
    Muse models carry emails and chats here when Meta refuses us, so they go to
    such a host or not at all (owner, 2026-12-25, Q135). So does a model in
    ``_MODEL_HOST_DEFAULTS``, which may also name the copies we accept.
    """
    provider = payload.get("provider")
    provider = dict(provider) if isinstance(provider, dict) else {}
    if str(payload.get("model") or "").lower().startswith("meta/muse-"):
        return {**payload, "provider": {**provider, "zdr": True}}
    if host_defaults := _MODEL_HOST_DEFAULTS.get(_model_key(payload.get("model"))):
        # A caller's own setting still wins.
        return {**payload, "provider": {**host_defaults, **provider}}
    # The approved Voyage embedding endpoint can be absent from OpenRouter's ZDR catalog.
    # Keep explicit callers' pins and central host exclusions in force.
    if "embedding" in task_scopes and _model_key(payload.get("model")) == "voyageai/voyage-4-lite":
        return payload
    if "zdr" in provider or provider.get("allow_fallbacks") is False:
        return payload
    if _model_key(payload.get("model")) not in zero_retention_models():
        return payload
    return {**payload, "provider": {**provider, "zdr": True}}


class ProviderRegistryUnavailable(RuntimeError):
    """An OpenRouter request cannot be sent before loading provider rules."""


def apply_to_payload(
    payload: dict[str, Any], task_scopes: Iterable[str]
) -> dict[str, Any]:
    """Apply the last validated rules before sending an OpenRouter request."""
    task_scopes = tuple(task_scopes)
    try:
        model = str(payload.get("model") or "")
        rules = shared_provider_rules(get_settings())
        if rules is None:
            raise ProviderRegistryUnavailable("OpenRouter provider rules are temporarily unavailable")
        if not rules:
            return _keep_no_text(payload, task_scopes)
        provider, tips = resolve_directive(
            model,
            task_scopes,
            payload.get("provider") if isinstance(payload.get("provider"), dict) else None,
            rules,
            endpoint_tags(model),
        )
        out = _apply_tips(payload, tips)
        if provider is not None:
            out["provider"] = provider
        return _keep_no_text(out, task_scopes)
    except ProviderRegistryUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - unexpected registry bugs must not break inference
        logger.warning(
            "OpenRouter provider directives unavailable; continuing without directives: %s",
            type(exc).__name__,
        )
        return _keep_no_text(payload, task_scopes)


def _http_reporting(settings: Settings) -> tuple[str, str] | None:
    url = (settings.supabase_url or "").strip()
    key = (settings.supabase_service_role_key or "").strip()
    if not url or not key or url.startswith("http://localhost"):
        return None
    return url, key


def _post_observation(url: str, key: str, row: ObservationRow) -> bool:
    model, provider_slug, task_scope, outcome, detail = row
    body = json.dumps(
        {
            "p_model_id": model[:200],
            "p_provider_slug": provider_slug[:200],
            "p_task_scope": task_scope[:100],
            "p_reporting_app": "oracle",
            "p_outcome": outcome,
            "p_detail": detail[:500] if detail else None,
        }
    ).encode("utf-8")
    request = Request(
        f"{url.rstrip('/')}/rest/v1/rpc/report_ai_provider_observation",
        data=body,
        method="POST",
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Profile": "core",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=5.0):
            return True
    except Exception as exc:  # noqa: BLE001 - observation failures are non-blocking
        logger.debug("OpenRouter provider observation failed: %s", type(exc).__name__)
        return False


_observation_store = ObservationStore()


def _send_observations(reports: list[tuple[str, str | None, str, str, str | None]]) -> int:
    """Worker thread: name lookup may read OpenRouter, so it never runs on the caller."""
    rows = [
        (model, provider_tag_for_name(model, provider) or "unknown", scope, outcome, detail)
        for model, provider, scope, outcome, detail in reports
    ]
    settings = get_settings()
    if settings.shared_ai_database_url:
        _observation_store.append(settings.shared_ai_database_url, rows)
        return len(rows)
    target = _http_reporting(settings)
    return sum(_post_observation(*target, row) for row in rows) if target else 0


# The lambda looks the sender up late, so a test can replace it.
_reporter = ProviderReporter(lambda reports: _send_observations(reports))


def observation_stats() -> dict[str, int]:
    """Queued, sent, failed and dropped report totals since this process started."""
    return _reporter.stats()


def flush_observations() -> bool:
    """Give waiting reports a few seconds to be saved before the process stops."""
    return _reporter.flush()


def report_observation(
    model: str,
    provider: str | None,
    task_scopes: Iterable[str],
    outcome: str,
    detail: str | None = None,
) -> None:
    """Queue sanitized outcomes; inference never waits for the database."""
    allowed_outcomes = {"ok", "schema_invalid", "no_image_support", "http_error", "timeout", "other"}
    if outcome not in allowed_outcomes:
        outcome = "other"
    safe_detail = detail if detail in {None, "timeout", "http_error", "invalid_json", "empty"} else "other"
    try:
        settings = get_settings()
    except Exception:  # noqa: BLE001 - this is a best-effort side channel
        return
    if not settings.shared_ai_database_url and _http_reporting(settings) is None:
        return
    scopes = (task_scopes,) if isinstance(task_scopes, str) else task_scopes
    for scope in dict.fromkeys(s for s in scopes if isinstance(s, str)):
        _reporter.submit((model, provider, scope, outcome, safe_detail))
