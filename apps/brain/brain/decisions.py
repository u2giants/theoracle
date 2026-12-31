"""Shared client for OpenRouter Decisions API (e.g. liquid/d1.3-ultra).

Decision models evaluate structured ``choice`` and ``noul`` questions against
an input state in a single forward pass with calibrated probabilities and zero
generated completion tokens. Calls log standard ``openrouter-call`` telemetry
through ``brain.llm``; no model ID is hard-coded here (configured via
``BRAIN_DECISION_MODEL``).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from brain.config import Settings, openrouter_api_key
from brain.llm import (
    OPENROUTER_BASE_URL,
    classify_call_error,
    is_billing_refusal,
    log_openrouter_call,
)
from brain.provider_registry import ProviderRegistryUnavailable, apply_to_payload
from brain.route_guard import billing_recovered, report_billing_refusal
from brain.seats import stage_model

logger = logging.getLogger(__name__)

OPENROUTER_DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
_RETRY_BACKOFF_SECONDS = 0.5
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


def decision_model(settings: Settings) -> str | None:
    """Return configured decision model ID, or None if unset/blank."""
    raw = stage_model(settings, "decision")
    cleaned = raw.strip() if isinstance(raw, str) else ""
    return cleaned or None


def decisions_available(settings: Settings) -> bool:
    """True when both ``BRAIN_DECISION_MODEL`` and ``OPENROUTER_API_KEY`` are set."""
    key = openrouter_api_key(settings)
    return bool(decision_model(settings) and isinstance(key, str) and key.strip())


def is_decision_model(
    model: str | None, settings: Settings | None = None
) -> bool:
    """True if ``model`` names an OpenRouter Decisions model (e.g. ``liquid/d1*``)."""
    cleaned = model.strip() if isinstance(model, str) else ""
    if not cleaned:
        return False
    if cleaned.startswith("liquid/d1"):
        return True
    if settings is not None and cleaned == decision_model(settings):
        return True
    return False


def post_decision(
    state: str,
    questions: dict[str, Any],
    *,
    settings: Settings,
    timeout: float = 30.0,
    error_cls: type[Exception] = RuntimeError,
    label: str = "decision",
    model: str | None = None,
    task_scopes: tuple[str, ...] = ("text",),
    before_send: Callable[[dict[str, Any]], None] | None = None,
    backup_model: str | None = None,
) -> dict[str, Any]:
    """POST one payload to OpenRouter ``/api/alpha/decisions`` and validate ``answers``.

    ``backup_model`` is what the caller asks next; it only words the billing alert.
    """
    chosen = (model or decision_model(settings) or "").strip()
    if not chosen:
        raise error_cls(f"{label}: BRAIN_DECISION_MODEL is not configured")
    api_key = (openrouter_api_key(settings) or "").strip()
    if not api_key:
        raise error_cls(f"{label}: OPENROUTER_API_KEY is not configured")

    payload = {
        "model": chosen,
        "state": state,
        "questions": questions,
    }
    # Shared provider rules apply to every OpenRouter call (popcre/shared-db#7499).
    try:
        payload = apply_to_payload(payload, task_scopes)
    except ProviderRegistryUnavailable as exc:
        raise error_cls(f"{label}: {exc}") from exc
    provider_options = payload.get("provider")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_exc: Exception | None = None
    for attempt in range(2):
        if before_send is not None:
            before_send(payload)
        started = time.monotonic()
        try:
            response = httpx.post(
                OPENROUTER_DECISIONS_URL,
                headers=headers,
                json=payload,
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            log_openrouter_call(
                model=chosen,
                caller=label,
                started=started,
                error_class=classify_call_error(exc, None),
                base_url=OPENROUTER_BASE_URL,
                request_url=OPENROUTER_DECISIONS_URL,
                task_scopes=task_scopes,
                provider_options=provider_options,
            )
            last_exc = exc
            if attempt == 0:
                time.sleep(_RETRY_BACKOFF_SECONDS)
                continue
            raise error_cls(f"{label}: decision HTTP error: {exc}") from exc

        if response.status_code != 200:
            err_class = classify_call_error(None, response.status_code)
            log_openrouter_call(
                model=chosen,
                caller=label,
                started=started,
                response=response,
                error_class=err_class,
                base_url=OPENROUTER_BASE_URL,
                request_url=OPENROUTER_DECISIONS_URL,
                task_scopes=task_scopes,
                provider_options=provider_options,
            )
            msg = (
                f"{label} call failed: OpenRouter decisions returned "
                f"HTTP {response.status_code}: {response.text[:200]}"
            )
            if response.status_code == 402 or is_billing_refusal(error_cls(msg)):
                report_billing_refusal(
                    "openrouter", error_cls(msg), settings, fallback_model=backup_model
                )
            if response.status_code in _RETRYABLE_STATUSES and attempt == 0:
                last_exc = error_cls(msg)
                time.sleep(_RETRY_BACKOFF_SECONDS)
                continue
            raise error_cls(msg)

        try:
            data = response.json()
        except ValueError as exc:
            log_openrouter_call(
                model=chosen,
                caller=label,
                started=started,
                response=response,
                error_class="invalid_json",
                base_url=OPENROUTER_BASE_URL,
                request_url=OPENROUTER_DECISIONS_URL,
                task_scopes=task_scopes,
                provider_options=provider_options,
            )
            raise error_cls(f"{label}: decision response is not JSON") from exc

        billing_recovered("openrouter")
        answers = data.get("answers") if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(answers, dict):
            log_openrouter_call(
                model=chosen,
                caller=label,
                started=started,
                response=response,
                data=data if isinstance(data, dict) else None,
                error_class="invalid_json",
                base_url=OPENROUTER_BASE_URL,
                request_url=OPENROUTER_DECISIONS_URL,
                task_scopes=task_scopes,
                provider_options=provider_options,
            )
            raise error_cls(f"{label}: decision response missing 'answers' object")

        log_openrouter_call(
            model=chosen,
            caller=label,
            started=started,
            response=response,
            data=data,
            error_class=None,
            base_url=OPENROUTER_BASE_URL,
            request_url=OPENROUTER_DECISIONS_URL,
            task_scopes=task_scopes,
            provider_options=provider_options,
        )
        return data

    assert last_exc is not None
    raise error_cls(str(last_exc)) from last_exc
