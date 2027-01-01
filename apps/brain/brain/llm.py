"""Shared chat-completions call with per-provider routing and empty-content rescue.

Reasoning-flagged models can spend the whole ``max_tokens`` budget on thinking
and come back with ``content: null`` (measured 2026-10-30: claude-haiku-5.5
answers returned no message content on 2 of 5 eval questions; deepseek and
qwen reasoning tiers broke the relations stage the same way). One rescue retry
doubles the token budget and asks for low hidden reasoning; a second empty
response raises the caller's error class.

Provider routing (issue #426):
- ``meta-model-api/*`` and ``meta-direct/*`` go to Meta's direct API with ``BRAIN_META_API_KEY``.
- ``openai-api/*``, ``openai-direct/*``, ``openai/*``, and bare ``gpt-6-luna`` go to OpenAI's direct API when ``BRAIN_OPENAI_API_KEY`` / ``OPENAI_API_KEY`` is set.
- ``anthropic-direct/*`` goes directly to Anthropic with ``BRAIN_ANTHROPIC_API_KEY`` / ``ANTHROPIC_API_KEY``; ``anthropic/*`` and ``claude-*`` use Anthropic's direct API when keyed.
- Without a direct key, ``openai/*``, ``anthropic/*``, and ``claude-*`` use OpenRouter if keyed, otherwise Straitly if keyed.
- ``z-ai/*`` (GLM) uses the GLM subscription first when a key is configured
  (``BRAIN_GLM_API_KEY`` / ``GLM_API_KEY``). OpenRouter handles GLM requests
  when the key is absent or the subscription call fails, with price sorting
  by default (owner ruling 2026-12-02, #801).
- ``subq/*`` goes to SubQ's direct API with ``BRAIN_SUBQ_API_KEY`` /
  ``SUBQ_API_KEY``. SubQ allows 10 concurrent Savant requests per organization
  and sends no ``Retry-After``, so calls share an 8-slot gate and back off on 429.
- A POP Admin "Model Endpoints" choice for the bare model id (global or
  Oracle-specific, popcre/shared-db#7623) overrides the built-in routes.
  OpenAI and Anthropic direct calls fall back to Straitly when they fail
  (owner ruling 2026-12-11: use the direct monthly allotment first).
  Straitly has no batch or flex tier, so a model routed away from OpenAI
  skips the OpenAI batch paths and runs synchronously.
- An unset model goes to OpenRouter.
- Everything else (DeepSeek, Qwen, Gemini, etc.) goes to Straitly with ``BRAIN_STRAITLY_API_KEY`` / ``STRAITLY_API_KEY``.

Per-provider parameter gating (issues #590, #592): every payload passes
``gate_payload_for_provider`` before it is sent, so only request parameters
the active provider understands are sent — OpenRouter extensions such as
``reasoning`` never reach Meta's direct API, which rejects unknown body keys
with a 400 and thereby turns one bad parameter into a failed job.

Bounded JSON repair (issue #592): stage replies that must be JSON go through
``post_chat_json_body``, which parses the content and, when it does not
parse, makes exactly one repair re-ask with a JSON-only instruction before
raising an error that names the provider, the model and a content excerpt.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from brain import ai_cost, anthropic_batch
from brain.config import (
    Settings,
    anthropic_api_key,
    glm_api_key,
    meta_api_key,
    meta_backup_api_key,
    openai_api_key,
    openrouter_api_key,
    straitly_api_key,
    subq_api_key,
)
from brain.provider_registry import (
    ProviderRegistryUnavailable,
    apply_to_payload,
    provider_ignore_tags,
    provider_sort,
    report_observation,
)

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
META_BASE_URL = "https://api.meta.ai/v1"
OPENAI_BASE_URL = "https://api.openai.com/v1"
STRAITLY_BASE_URL = "https://api.straitly.ai/v1"
# Straitly's plan allows 64 requests in flight across all keys
# (straitly.ai/docs/errors). Relations alone ran up to 96 and drew 429s, so
# every Straitly call in the process shares this many slots (#768).
STRAITLY_MAX_IN_FLIGHT = 64
_STRAITLY_SLOTS = threading.BoundedSemaphore(STRAITLY_MAX_IN_FLIGHT)
ANTHROPIC_BASE_URL = "https://api.anthropic.com/v1"
GLM_BASE_URL = "https://api.z.ai/api/coding/paas/v4"
_GLM_PREFIX = "z-ai/"
SUBQ_BASE_URL = "https://api.subq.ai/v1"
NACE_BASE_URL = "https://console.nace.ai/v1"  # decision models only (Q168)
_SUBQ_PREFIX = "subq/"
# SubQ allows 10 concurrent Savant calls per organization (docs.subq.ai rate
# limits; measured 2026-12-07). The brain keeps 8 so AI sessions can still use
# the other 2 during the free week (owner rule, evals/bakeoffs/subq-free-week.md).
_SUBQ_SLOTS = BoundedSemaphore(8)
_SUBQ_SLOT_WAIT_SECONDS = 600.0
_SUBQ_RATE_LIMIT_RETRIES = 4
# Savant extraction calls took up to ~4 minutes in the bake-off.
_SUBQ_MIN_TIMEOUT_SECONDS = 600.0
# Brain readers and HTTP handlers share the same subscription in one process.
_GLM_SUBSCRIPTION_SLOTS = BoundedSemaphore(6)
_GLM_SLOT_WAIT_SECONDS = 45.0
_GLM_RATE_LIMIT_RETRY_SECONDS = 2.0
_OPENAI_RATE_LIMIT_RETRIES = 4
_OPENAI_RATE_LIMIT_MAX_DELAY = 30.0
_RATE_RESET_RE = re.compile(r"^(\d+(?:\.\d+)?)(ms|s)$")
_ANTHROPIC_DIRECT_PREFIX = "anthropic-direct/"
# OpenRouter writes Claude versions with dots (claude-haiku-5.5); Anthropic's
# API writes them with dashes (claude-haiku-5-5).
_CLAUDE_VERSION_DOT = re.compile(r"(?<=\d)\.(?=\d)")
# GLM requests sent to OpenRouter default to its cheapest provider.
_CHEAPEST_PROVIDER: dict[str, Any] = {"sort": "price"}
_META_PROVIDER_PREFIXES = ("meta-model-api/", "meta-direct/")
_OPENAI_PROVIDER_PREFIXES = ("openai-api/", "openai-direct/")
_OPENAI_OPENROUTER_PREFIX = "openai/"
_ANTHROPIC_PREFIXES = ("anthropic/", "claude-")
# Routing aliases are internal. Aggregators still need the publisher namespace.
_ENDPOINT_PREFIXES = (
    *_OPENAI_PROVIDER_PREFIXES, *_META_PROVIDER_PREFIXES, _ANTHROPIC_DIRECT_PREFIX,
    "google-direct/", "straitly-direct/", "subq-direct/", "zai-coding/", "openrouter/",
)
_ROUTE_PREFIXES = (
    *_ENDPOINT_PREFIXES,
    "codex-cli/",
    "openai/", "anthropic/", "google/", "z-ai/", "subq/", "deepseek/", "qwen/", "meta-llama/",
)


def _strip_model_prefixes(model: str, prefixes: tuple[str, ...]) -> str:
    while (prefix := next((p for p in prefixes if model.lower().startswith(p)), None)):
        model = model[len(prefix) :]
    return model


def strip_endpoint_prefix(model: str) -> str:
    """Drop Oracle's routing aliases; a publisher such as ``deepseek/`` stays."""
    return _strip_model_prefixes(model, _ENDPOINT_PREFIXES)


def bare_model_id(model: str) -> str:
    """``gpt-6-luna`` from ``openai/gpt-6-luna``, ``openai-direct/gpt-6-luna``, etc."""
    return _strip_model_prefixes(model.strip(), _ROUTE_PREFIXES).lower()


def _route_value(table: dict[str, str], model: str) -> str | None:
    """POP Admin value for ``model``; Claude ids match with dots or dashes (5.5 / 5-5)."""
    model_id = bare_model_id(model)
    dashed = _CLAUDE_VERSION_DOT.sub("-", model_id)
    return table.get(model_id) or next(
        (value for key, value in table.items() if _CLAUDE_VERSION_DOT.sub("-", key) == dashed), None
    )


def model_endpoint(model: str | None, settings: Settings) -> str | None:
    """The POP Admin endpoint or Oracle's default for this model, if set."""
    if not model:
        return None
    from brain.seats import shared_model_routes  # noqa: PLC0415 - seats imports llm users

    if endpoint := _route_value(shared_model_routes(settings), model):
        return endpoint
    return None

_PROVIDER_NAMES: dict[str, str] = {
    OPENROUTER_BASE_URL: "openrouter",
    META_BASE_URL: "meta",
    OPENAI_BASE_URL: "openai",
    STRAITLY_BASE_URL: "straitly",
    ANTHROPIC_BASE_URL: "anthropic",
    GLM_BASE_URL: "glm",
    SUBQ_BASE_URL: "subq",
    NACE_BASE_URL: "nace",
}

# Body keys Meta's and OpenAI's direct APIs understand. OpenRouter accepts the
# chat-completions surface plus its own extensions (``reasoning``, ``provider``
# routing, ``transforms``), so direct-provider payloads are filtered against an
# allowlist so an OpenRouter-only parameter never causes a 400
# (production 2026-11-11: ``unknown parameter: reasoning``, issue #590).
_META_ALLOWED_PARAMS = frozenset(
    {
        "model",
        "messages",
        "temperature",
        "top_p",
        "max_tokens",
        "stream",
        "stop",
        "seed",
        "user",
        "response_format",
    }
)
_META_EMBER_MIN_TOKENS = 16000
# Families whose batch work never leaves Anthropic direct (owner ruling 2026-12-11).
_BATCH_DIRECT_ONLY_FAMILIES = ("claude-haiku-",)
_OPENAI_ALLOWED_PARAMS = frozenset(
    {
        *(_META_ALLOWED_PARAMS - {"max_tokens"}),
        "max_completion_tokens",
        "reasoning_effort",
        "store",
        "service_tier",
    }
)
# https://docs.z.ai/api-reference/llm/chat-completion (reasoning_effort)
_GLM_EFFORT_LEVELS = ("low", "high", "max")
_GLM_EFFORT_BY_MODEL = {
    "glm-5.2": (*_GLM_EFFORT_LEVELS, "medium", "minimal", "none", "xhigh"),
    "glm-5.3-flash": _GLM_EFFORT_LEVELS,
    "glm-5.3": _GLM_EFFORT_LEVELS,
    "glm-5.4": _GLM_EFFORT_LEVELS,
}

# Background (non-live) work runs at OpenAI's discounted "flex" tier, which is
# priced like the Batch API (#884, owner direction 2026-12-02). Live paths
# (answers, live Teams replies) never set this flag and keep the standard tier.
_BACKGROUND: ContextVar[bool] = ContextVar("brain_llm_background", default=False)
_FLEX_TIER = "flex"
# Flex promises no latency: a shorter wait abandons calls OpenAI still bills (#891).
_FLEX_MIN_TIMEOUT_SECONDS = 240.0


@contextmanager
def background_pricing() -> Iterator[None]:
    """Mark every OpenAI call inside this block as background work (flex tier)."""
    token = _BACKGROUND.set(True)
    try:
        yield
    finally:
        _BACKGROUND.reset(token)


def is_background() -> bool:
    """True inside :func:`background_pricing`, except while an employee waits.

    Interview-lane jobs process an answer the employee expects a reply to (#891).
    """
    from brain.db import INTERVIEW_LANE, current_lane  # noqa: PLC0415

    return _BACKGROUND.get() and current_lane.get() != INTERVIEW_LANE


_OPENAI_REASONING_FAMILY = re.compile(r"^(?:gpt-[56](?=[.-]|$)|o[134](?=-|$))")

# Sent only on the rescue retry, so first-attempt behaviour — including the
# frozen eval grader — is never changed by this module.
_RESCUE_REASONING: dict[str, Any] = {"effort": "low", "exclude": True}
_MIN_RESCUE_MAX_TOKENS = 4000


def _rescue_with_less_thinking(rescue: dict[str, Any], data: Any, base_url: str) -> None:
    """Second try for a Muse Ember reply whose whole budget went on hidden reasoning (#2324).

    At "low" such a try mostly runs out again and is paid in full; "minimal"
    answered 21 of 27 of those rows. It finds fewer names, so it is never the
    first try. Only the two routes known to accept "minimal" get it, and an
    effort the caller chose above "low" is kept. The limit is not doubled past
    Ember's normal one: a second runaway would cost twice the first.
    """
    if (
        base_url not in (META_BASE_URL, OPENROUTER_BASE_URL)
        or "muse-ember" not in str(rescue.get("model") or "").lower()
        or _empty_reply_facts(data)["finish_reason"] != "length"
    ):
        return
    if base_url == META_BASE_URL:
        if rescue.get("reasoning_effort", "low") != "low":
            return
        rescue["reasoning_effort"] = "minimal"
    else:
        reasoning = rescue.get("reasoning") or dict(_RESCUE_REASONING)
        if not isinstance(reasoning, dict) or reasoning.get("effort") != "low":
            return
        rescue["reasoning"] = {**reasoning, "effort": "minimal"}
    doubled = rescue["max_tokens"]
    rescue["max_tokens"] = min(doubled, max(doubled // 2, _META_EMBER_MIN_TOKENS))

# The one repair instruction appended when a stage reply is not JSON: bounded
# (a single re-ask) and model-agnostic.
_JSON_ONLY_INSTRUCTION = (
    "Your previous reply could not be parsed as JSON. Reply again with ONLY the "
    "JSON object requested earlier: no prose before or after it, no markdown "
    "fences, no comments — the raw JSON object and nothing else."
)

# A fence at either end of an otherwise bare JSON reply.
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")


def resolve_provider(model: str | None, settings: Settings) -> tuple[str, str | None]:
    """Return ``(base_url, api_key)`` for the model's provider.

    Dual routing rule for OpenAI models:
    - ``openai-api/*`` and ``openai-direct/*`` always route directly to
      ``OPENAI_BASE_URL`` with ``openai_api_key(settings)``.
    - ``openai/*`` routes directly to ``OPENAI_BASE_URL`` whenever
      ``openai_api_key(settings)`` is set (stripping ``openai/`` via
      ``strip_provider_prefix``). When no direct OpenAI key is configured, it
      uses OpenRouter if keyed, otherwise Straitly if keyed. Bare
      ``gpt-6-luna`` uses OpenAI if keyed, otherwise Straitly.
    - ``anthropic-direct/*`` always routes directly to ``ANTHROPIC_BASE_URL`` with
      ``anthropic_api_key(settings)``; ``anthropic/*`` and ``claude-*`` route to
      ``ANTHROPIC_BASE_URL`` when ``anthropic_api_key(settings)`` is set, else
      OpenRouter if keyed, otherwise Straitly if keyed.
    - ``z-ai/*`` routes to ``GLM_BASE_URL`` when ``glm_api_key(settings)`` is
      set, else ``OPENROUTER_BASE_URL`` (see ``provider_chain`` for fallback).
    - ``openrouter/*`` and empty/``None`` models route to ``OPENROUTER_BASE_URL``.
    - All other models (e.g. ``deepseek/*``, ``qwen/*``,
      ``google/*``, ``meta-llama/*``) route to ``STRAITLY_BASE_URL`` with
      ``straitly_api_key(settings)``.
    """
    endpoint = model_endpoint(model, settings)
    if endpoint == "google-direct":
        raise ValueError(f"Unsupported POP Admin endpoint {endpoint!r} for model {model!r}")
    if endpoint and (target := _endpoint_target(endpoint, settings)):
        return target
    if model and model.startswith(_META_PROVIDER_PREFIXES):
        return META_BASE_URL, meta_api_key(settings)
    if model and model.startswith(_OPENAI_PROVIDER_PREFIXES):
        return OPENAI_BASE_URL, openai_api_key(settings)
    if model == "gpt-6-luna":
        if direct_key := openai_api_key(settings):
            return OPENAI_BASE_URL, direct_key
    if model and model.startswith((_OPENAI_OPENROUTER_PREFIX, *_ANTHROPIC_PREFIXES)):
        if model.startswith(_OPENAI_OPENROUTER_PREFIX):
            direct = OPENAI_BASE_URL, openai_api_key(settings)
        else:
            direct = ANTHROPIC_BASE_URL, anthropic_api_key(settings)
        if direct[1]:
            return direct
        if not openrouter_api_key(settings) and (straitly := straitly_api_key(settings)):
            return STRAITLY_BASE_URL, straitly
        return OPENROUTER_BASE_URL, openrouter_api_key(settings)
    if model and model.startswith(_ANTHROPIC_DIRECT_PREFIX):
        return ANTHROPIC_BASE_URL, anthropic_api_key(settings)
    if model and model.startswith(_GLM_PREFIX):
        if glm_key := glm_api_key(settings):
            return GLM_BASE_URL, glm_key
        return OPENROUTER_BASE_URL, openrouter_api_key(settings)
    if model and model.startswith(_SUBQ_PREFIX):
        return SUBQ_BASE_URL, subq_api_key(settings)
    if not model or model.startswith("openrouter/"):
        return OPENROUTER_BASE_URL, openrouter_api_key(settings)
    return STRAITLY_BASE_URL, straitly_api_key(settings)


def _endpoint_target(endpoint: str, settings: Settings) -> tuple[str, str | None] | None:
    """``(base_url, api_key)`` for a POP Admin endpoint name, or None if unsupported."""
    targets: dict[str, tuple[str, str | None]] = {
        "straitly-direct": (STRAITLY_BASE_URL, straitly_api_key(settings)),
        "openai-direct": (OPENAI_BASE_URL, openai_api_key(settings)),
        "anthropic-direct": (ANTHROPIC_BASE_URL, anthropic_api_key(settings)),
        "meta-direct": (META_BASE_URL, meta_api_key(settings)),
        "subq-direct": (SUBQ_BASE_URL, subq_api_key(settings)),
        "zai-coding": (GLM_BASE_URL, glm_api_key(settings)),
        "openrouter": (OPENROUTER_BASE_URL, openrouter_api_key(settings)),
    }
    return targets.get(endpoint)


def provider_chain(
    model: str | None, settings: Settings
) -> list[tuple[str, str | None]]:
    """Every ``(base_url, api_key)`` to try, Meta's second key right after its first."""
    chain = _endpoint_chain(model, settings)
    for index, (base_url, api_key) in enumerate(chain):
        if base_url == META_BASE_URL:
            backup = meta_backup_api_key(settings)
            if backup and backup != api_key:
                chain.insert(index + 1, (base_url, backup))
            break
    return chain


_meta_primary_account: str | None = None


def _account(base_url: str, api_key: str | None, settings: Settings) -> str:
    """The name the credit breaker keeps an account under: its URL, or one per Meta key."""
    if base_url == META_BASE_URL and api_key:
        from brain.seats import meta_credential_generation

        account = f"{base_url}#{meta_credential_generation(api_key)}"
        if api_key == meta_api_key(settings):
            global _meta_primary_account
            _meta_primary_account = account
        return account
    return base_url


def _endpoint_chain(
    model: str | None, settings: Settings
) -> list[tuple[str, str | None]]:
    """Every endpoint to try for ``model``, in order.

    GLM models try the subscription first when its key is configured and
    can fall back to OpenRouter when its key is available. Without a
    subscription key, OpenRouter is the sole GLM target. Every other model
    has exactly one target.
    """
    first = resolve_provider(model, settings)
    chain = [first]
    if (
        first[0] == ANTHROPIC_BASE_URL
        and bare_model_id(model or "").startswith(_BATCH_DIRECT_ONLY_FAMILIES)
        and is_background()
        and getattr(settings, "brain_anthropic_batch_enabled", True)
    ):
        return chain
    from brain.seats import shared_model_fallbacks, shared_model_routes  # noqa: PLC0415

    if model and _route_value(shared_model_routes(settings), model):
        # POP Admin decides the fallback for a model it routes (popcre/shared-db#7649).
        fallback = _endpoint_target(_route_value(shared_model_fallbacks(settings), model) or "", settings)
        if fallback and fallback[1] and fallback[0] != first[0]:
            chain.append(fallback)
        return chain
    if first[0] in (OPENAI_BASE_URL, ANTHROPIC_BASE_URL) and (straitly := straitly_api_key(settings)):
        # Default until POP Admin routes the model: direct first, Straitly after.
        chain.append((STRAITLY_BASE_URL, straitly))
    if (
        model
        and model.startswith(_GLM_PREFIX)
        and first[0] == GLM_BASE_URL
        and openrouter_api_key(settings)
    ):
        chain.append((OPENROUTER_BASE_URL, openrouter_api_key(settings)))
    return chain


def has_provider_key(model: str | None, settings: Settings) -> bool:
    """True when ``model`` is set and its resolved provider has an API key."""
    return bool(model and resolve_provider(model, settings)[1])


def has_credit_fallback(model: str | None, settings: Settings) -> bool:
    """True when ``model`` has a keyed fallback provider after a direct endpoint."""
    chain = provider_chain(model, settings)
    return len(chain) > 1 and bool(chain[1][1])


def strip_provider_prefix(model: str, base_url: str | None = None) -> str:
    """Translate a configured model name into the selected provider's model ID."""
    if base_url in (META_BASE_URL, OPENAI_BASE_URL, ANTHROPIC_BASE_URL, GLM_BASE_URL, SUBQ_BASE_URL):
        model = _strip_model_prefixes(model.strip(), _ROUTE_PREFIXES)
        if base_url == ANTHROPIC_BASE_URL:
            return _CLAUDE_VERSION_DOT.sub("-", model)
    elif base_url == STRAITLY_BASE_URL:
        model = _strip_model_prefixes(model.strip(), (*_ENDPOINT_PREFIXES, _OPENAI_OPENROUTER_PREFIX))
        if model.lower().startswith("anthropic/claude-"):
            model = model[len("anthropic/") :]
        if model.lower().startswith("claude-"):
            model = _CLAUDE_VERSION_DOT.sub("-", model)
    elif base_url == OPENROUTER_BASE_URL:
        stripped = _strip_model_prefixes(model.strip(), _ENDPOINT_PREFIXES)
        # ``openrouter/auto`` is OpenRouter's own id, not our gateway prefix.
        own_id = "/" not in stripped and model.strip().lower() == f"openrouter/{stripped}".lower()
        model = model.strip() if own_id else stripped
        if model.lower().startswith("muse-"):
            # Meta's own API uses the bare name; OpenRouter lists it by publisher.
            model = f"meta/{model}"
    else:
        model = _strip_model_prefixes(model, (*_META_PROVIDER_PREFIXES, *_OPENAI_PROVIDER_PREFIXES))
    return model


def provider_name(base_url: str) -> str:
    """Human-facing provider label for a resolved base URL."""
    endpoint = base_url.partition("#")[0]
    return _PROVIDER_NAMES.get(endpoint, endpoint)


def _is_openai_reasoning_model(model: str) -> bool:
    """True for OpenAI reasoning families that reject non-default sampling."""
    bare = strip_provider_prefix(model, OPENAI_BASE_URL).strip().lower()
    return bool(_OPENAI_REASONING_FAMILY.match(bare))


def gate_payload_for_provider(payload: dict[str, Any], base_url: str) -> dict[str, Any]:
    """Translate OpenRouter conventions and drop parameters the active provider rejects.

    Only parameters the active provider understands are sent: OpenRouter
    payloads pass through untouched (its extension parameters stay), while
    direct Meta and OpenAI payloads translate compatible parameters and filter
    against their allowlists.
    """
    if base_url == OPENROUTER_BASE_URL and "muse-ember" in str(payload.get("model") or "").lower():
        # The same model needs the same settings as on Meta direct (below).
        normalized = dict(payload)
        if "reasoning_effort" not in normalized and not normalized.get("reasoning"):
            normalized["reasoning"] = {"effort": "low"}
        max_tokens = normalized.get("max_tokens")
        if (
            isinstance(max_tokens, int)
            and not isinstance(max_tokens, bool)
            and max_tokens < _META_EMBER_MIN_TOKENS
        ):
            normalized["max_tokens"] = _META_EMBER_MIN_TOKENS
        return normalized
    if base_url == GLM_BASE_URL:
        allowed = _META_ALLOWED_PARAMS
        normalized = dict(payload)
        model = strip_provider_prefix(str(payload.get("model") or ""), base_url)
        reasoning = normalized.pop("reasoning", None)
        effort = normalized.pop(
            "reasoning_effort", reasoning.get("effort") if isinstance(reasoning, dict) else None
        )
        if effort is not None:
            if effort in _GLM_EFFORT_BY_MODEL.get(model.lower(), ()):
                allowed = allowed | {"reasoning_effort"}
                normalized["reasoning_effort"] = effort
            else:
                logger.warning("dropping unsupported reasoning_effort for Z.ai model %s", model)
    elif base_url == SUBQ_BASE_URL:
        # Savant rejects any temperature but 1 (production 2026-12-08:
        # "'temperature' must be 1"), so sampling parameters are not sent.
        allowed = (_META_ALLOWED_PARAMS - {"temperature", "top_p"}) | {"reasoning_effort"}
        normalized = dict(payload)
        reasoning = normalized.pop("reasoning", None)
        if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), str):
            normalized.setdefault("reasoning_effort", reasoning["effort"])
    elif base_url in (META_BASE_URL, ANTHROPIC_BASE_URL):
        allowed = _META_ALLOWED_PARAMS
        normalized = payload
        if base_url == ANTHROPIC_BASE_URL:
            allowed = allowed - {"temperature", "top_p"}
            # The chat-completions compatibility API only accepts strict schemas.
            fmt = payload.get("response_format")
            if not (
                isinstance(fmt, dict)
                and fmt.get("type") == "json_schema"
                and isinstance(schema := fmt.get("json_schema"), dict)
                and schema.get("strict") is True
                and isinstance(schema.get("schema"), dict)
            ):
                allowed = allowed - {"response_format"}
        else:
            model = strip_provider_prefix(str(payload.get("model") or ""), base_url)
            if model.lower().startswith("muse-ember"):
                # Ember 1.1 defaults to max reasoning effort (>30s timeouts) and counts
                # reasoning tokens inside max_tokens, returning empty content on small caps.
                allowed = allowed | {"reasoning_effort"}
                normalized = dict(payload)
                reasoning = normalized.pop("reasoning", None)
                if (
                    "reasoning_effort" not in normalized
                    and isinstance(reasoning, dict)
                    and isinstance(reasoning.get("effort"), str)
                ):
                    normalized["reasoning_effort"] = reasoning["effort"]
                normalized.setdefault("reasoning_effort", "low")
                max_tokens = normalized.get("max_tokens")
                if (
                    isinstance(max_tokens, int)
                    and not isinstance(max_tokens, bool)
                    and max_tokens < _META_EMBER_MIN_TOKENS
                ):
                    normalized["max_tokens"] = _META_EMBER_MIN_TOKENS
    elif base_url == OPENAI_BASE_URL:
        allowed = _OPENAI_ALLOWED_PARAMS
        normalized = dict(payload)
        if "max_tokens" in normalized:
            mt = normalized.pop("max_tokens")
            if mt is not None:
                normalized.setdefault("max_completion_tokens", mt)
        if "reasoning" in normalized:
            r = normalized.pop("reasoning")
            if isinstance(r, dict):
                effort = r.get("effort")
                if isinstance(effort, str) and effort.strip():
                    normalized.setdefault("reasoning_effort", effort.strip())
        if _is_openai_reasoning_model(str(normalized.get("model") or "")):
            if "temperature" in normalized and normalized["temperature"] not in (
                None,
                1,
                1.0,
            ):
                normalized.pop("temperature")
            if "top_p" in normalized and normalized["top_p"] not in (None, 1, 1.0):
                normalized.pop("top_p")
    else:
        return payload
    dropped = sorted(key for key in normalized if key not in allowed)
    if dropped:
        logger.warning(
            "dropping request parameters %s's API does not accept: %s",
            provider_name(base_url),
            dropped,
        )
    return {key: value for key, value in normalized.items() if key in allowed}


def message_content(body: dict[str, Any]) -> str:
    """The first choice's message content as text (``""`` when it is empty)."""
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    if isinstance(content, list):
        return "".join(
            part["text"] for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
            and part.get("type") in (None, "text", "output_text")
        ).strip()
    if isinstance(content, str):
        return content.strip()
    return ""


def parse_json_reply(content: str) -> Any:
    """Parse a model reply into JSON, tolerating fences and framing prose.

    A model asked for JSON still sometimes wraps the object in a markdown
    fence or a sentence of prose. Try the raw text, then the fence-stripped
    text, then the substring from the first ``{`` to the last ``}``; anything
    else raises ``ValueError`` for the caller's stage error.
    """
    raw = (content or "").strip()
    for candidate in (raw, _FENCE_RE.sub("", raw).strip()):
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    fenced = _FENCE_RE.sub("", raw).strip()
    start, end = fenced.find("{"), fenced.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(fenced[start : end + 1])
        except ValueError:
            pass
    raise ValueError("reply is not JSON")


def classify_call_error(exc: BaseException | None, status: int | None) -> str | None:
    """Bucket a failed provider call for the ``openrouter-call`` log line."""
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if exc is not None:
        return "invalid_json" if isinstance(exc, ValueError) else "other"
    if status == 429:
        return "http_429"
    if status is not None and 500 <= status < 600:
        return "http_5xx"
    if status is not None and status != 200:
        return "other"
    return None


def _extract_response_header(response: Any, header_name: str) -> str | None:
    """Return a non-empty response header value matched case-insensitively."""
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    items_fn = getattr(headers, "items", None)
    if callable(items_fn):
        try:
            target = header_name.lower()
            for key, value in items_fn():
                if (
                    isinstance(key, str)
                    and key.lower() == target
                    and isinstance(value, str)
                    and value.strip()
                ):
                    return value.strip()
        except Exception:  # noqa: BLE001 - best-effort header inspection
            return None
    get_fn = getattr(headers, "get", None)
    if callable(get_fn):
        try:
            value = get_fn(header_name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        except Exception:  # noqa: BLE001 - best-effort header inspection
            return None
    return None


def _url_host_label(url: str | None) -> str | None:
    """Return the provider label for a known base URL, or the URL's host."""
    if not isinstance(url, str):
        return None
    stripped = url.strip()
    if not stripped:
        return None
    normalized = stripped.rstrip("/")
    for known_base, label in _PROVIDER_NAMES.items():
        if normalized == known_base or normalized.startswith(known_base + "/"):
            return label
    parsed = urlparse(stripped)
    if parsed.netloc:
        return parsed.netloc
    return stripped


def _response_url(response: Any) -> str | None:
    """Safely read a response's URL without failing on detached ``httpx.Response``."""
    if response is None:
        return None
    try:
        value = getattr(response, "url", None)
        if value is not None:
            return str(value)
    except Exception:  # noqa: BLE001 - httpx.Response.url raises when request is unset
        pass
    try:
        req = getattr(response, "request", None)
        if req is not None:
            url = getattr(req, "url", None)
            if url is not None:
                return str(url)
    except Exception:  # noqa: BLE001 - httpx.Response.request raises when unset
        pass
    return None


def _safe_http_status(response: Any) -> int | None:
    """Return an integer HTTP status code when present, else ``None``."""
    if response is None:
        return None
    raw_status = getattr(response, "status_code", None)
    if isinstance(raw_status, int) and not isinstance(raw_status, bool):
        return raw_status
    return None


def _resolve_call_host(
    *,
    data: Any = None,
    response: Any = None,
    base_url: str | None = None,
    request_url: str | None = None,
) -> str:
    """Resolve the ``host`` field for an ``openrouter-call`` log line.

    ``host`` records the serving upstream provider when reported by OpenRouter
    (``data["provider"]`` or ``X-OpenRouter-Provider`` / ``OpenRouter-Provider``
    response header), otherwise falls back to the target provider label
    (``provider_name(base_url)`` or URL host from ``base_url``, ``request_url``,
    or ``response.url``), and ``"unknown"`` only when no provider or destination
    is known.
    """
    if isinstance(data, dict) and isinstance(data.get("provider"), str):
        provider = data["provider"].strip()
        if provider:
            return provider
    if response is not None:
        for header_name in ("x-openrouter-provider", "openrouter-provider"):
            header_val = _extract_response_header(response, header_name)
            if header_val:
                return header_val
    for candidate_url in (base_url, request_url, _response_url(response)):
        label = _url_host_label(candidate_url)
        if label:
            return label
    return "unknown"


def _known_provider(value: Any) -> str | None:
    """A reported provider name; ``unknown`` counts as not reported."""
    name = value.strip() if isinstance(value, str) else ""
    return name if name and name.lower() != "unknown" else None


# The job a chat request is for, so its call log line names it (#2101).
_CALL_STAGE: ContextVar[str | None] = ContextVar("call_stage", default=None)


def _empty_reply_facts(data: Any) -> dict[str, Any]:
    """Why a reply may be empty (#2324): how it stopped and what its tokens went on."""

    def _dict(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    choices = _dict(data).get("choices")
    usage = _dict(_dict(data).get("usage"))
    return {
        "finish_reason": _dict(choices[0] if isinstance(choices, list) and choices else None).get(
            "finish_reason"
        ),
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": _dict(usage.get("completion_tokens_details")).get("reasoning_tokens"),
    }


@dataclass
class OperationalUsage:
    usd: float = 0.0
    unknown: bool = False
    model: str = ""
    host: str = ""


_OPS_USAGE: ContextVar[OperationalUsage | None] = ContextVar("ops_usage", default=None)


@contextmanager
def operational_usage() -> Iterator[OperationalUsage]:
    usage = OperationalUsage()
    token = _OPS_USAGE.set(usage)
    try:
        yield usage
    finally:
        _OPS_USAGE.reset(token)


def log_openrouter_call(
    *,
    model: str,
    caller: str,
    started: float,
    response: httpx.Response | None = None,
    data: Any = None,
    error_class: str | None = None,
    error_code: str | None = None,
    base_url: str | None = None,
    request_url: str | None = None,
    task_scopes: tuple[str, ...] = ("text",),
    provider_options: Any = None,
) -> None:
    """Emit one structured ``openrouter-call`` JSON log line (#1493).

    ``host`` records the upstream provider that served the call when OpenRouter
    identifies it (response body ``provider`` or ``X-OpenRouter-Provider`` header),
    falling back to ``provider_name(base_url)`` or the target URL host when
    ``base_url`` / ``request_url`` is known, and ``"unknown"`` otherwise.
    """
    http_status = _safe_http_status(response)
    tracked = _OPS_USAGE.get()
    if tracked is not None and (error_class == "invalid_json" or (http_status is None and data is None)):
        tracked.unknown = True
    if isinstance(data, dict) and tracked is None:
        # An answered call is billed even when its reply is empty or refused.
        ai_cost.record(
            stage=_CALL_STAGE.get() or caller,
            model=model,
            provider=provider_name(base_url or "unknown"),
            data=data,
            batch=data.get("batch") is True,
        )
    try:
        host = _resolve_call_host(
            data=data,
            response=response,
            base_url=base_url,
            request_url=request_url,
        )
        if tracked is not None and isinstance(data, dict):
            usage = data.get("usage")
            known = ai_cost._provider_figure(usage, provider_name(base_url or "")) if isinstance(usage, dict) else None
            cost = known if known is not None else ai_cost.reply_cost(data, model)
            if cost is None:
                tracked.unknown = True
            else:
                tracked.usd += cost
            tracked.model, tracked.host = model, host
        record = {
            "event": "openrouter-call",
            "model": model,
            "host": host,
            "ok": error_class is None,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "http_status": http_status,
            "error_class": error_class,
            "caller": caller,
        }
        if (stage := _CALL_STAGE.get()) is not None:
            record["stage"] = stage
        request_id = _extract_request_id(response, data)
        if request_id is None and response is not None:
            try:
                request_id = _extract_request_id(response, response.json())
            except Exception:  # noqa: BLE001 - request-id logging is best effort
                pass
        if request_id:
            record["request_id"] = request_id
        if error_code and error_code.strip():
            record["error_code"] = error_code.strip()
        if error_class == "empty":
            record.update(_empty_reply_facts(data))
        if base_url == OPENROUTER_BASE_URL:
            record["provider.ignore"] = provider_ignore_tags(provider_options)
            record["provider.order"] = provider_ignore_tags(provider_options, "order")
            record["provider.sort"] = provider_sort(provider_options)
        logger.info("openrouter-call %s", json.dumps(record, sort_keys=True))
    except Exception:  # noqa: BLE001 - logging must never break a call
        pass
    if base_url == OPENROUTER_BASE_URL and error_class is not None:
        outcome = "other"
        if error_class == "timeout":
            outcome = "timeout"
        elif http_status is not None and http_status >= 400:
            outcome = "http_error"
        provider_name_seen: str | None = None
        if isinstance(data, dict):
            provider_name_seen = _known_provider(data.get("provider"))
        if provider_name_seen is None and response is not None:
            provider_name_seen = _known_provider(
                _extract_response_header(response, "x-openrouter-provider")
            ) or _known_provider(_extract_response_header(response, "openrouter-provider"))
        if provider_name_seen is None and response is not None:
            try:
                err_body = response.json()
                error = err_body.get("error", {}) if isinstance(err_body, dict) else {}
                metadata = error.get("metadata", {}) if isinstance(error, dict) else {}
                provider_name_seen = _known_provider(
                    metadata.get("provider_slug")
                ) or _known_provider(metadata.get("provider_name"))
            except Exception:  # noqa: BLE001 - reporting is best effort
                pass
        report_observation(
            model=model,
            provider=provider_name_seen,
            task_scopes=task_scopes,
            outcome=outcome,
            detail=error_class,
        )


# #768: a direct account out of credit fails every call until someone tops it
# up. Once one call says so, every caller skips that account for this long and
# goes straight to its fallback, or stops unsent without one. After it one call
# tests the account while the rest keep waiting for the answer.
CREDIT_BREAKER_SECONDS = 300.0
_credit_out_until: dict[str, float] = {}
_credit_probing: set[str] = set()
_not_billing: set[str] = set()  # tripped by a refused key or route, not by money
_credit_out_model: dict[str, str] = {}  # what the idle probe asks for
_credit_lock = threading.Lock()


def _primary_account(base_url: str) -> str:
    if base_url == META_BASE_URL and _meta_primary_account:
        return _meta_primary_account
    return base_url


def trip_credit_breaker(base_url: str, model: str | None = None, *, billing: bool = True) -> None:
    """Mark ``base_url`` out of credit for ``CREDIT_BREAKER_SECONDS``.

    ``billing`` is False when it refused the key or the route instead.
    """
    base_url = _primary_account(base_url)
    with _credit_lock:
        (_not_billing.discard if billing else _not_billing.add)(base_url)
        first = _credit_out_until.get(base_url, 0.0) <= time.monotonic()
        _credit_probing.discard(base_url)
        if model:
            _credit_out_model[base_url] = model
        _credit_out_until[base_url] = time.monotonic() + CREDIT_BREAKER_SECONDS
    if first:
        logger.warning(
            "%s is out of credit; using fallbacks for %.0f s",
            provider_name(base_url.removesuffix("#backup")),
            CREDIT_BREAKER_SECONDS,
        )


def credit_breaker_open(base_url: str) -> bool:
    """True while ``base_url`` is known to be out of credit."""
    base_url = _primary_account(base_url)
    with _credit_lock:
        return _credit_out_until.get(base_url, 0.0) > time.monotonic()


def decisions_wait_for_midnight(settings: Settings) -> bool:
    """True while the rest of today's Muse stop is kept for new messages (#520).

    Only while Meta refuses every key of ours: its own account has no daily stop.
    When the spending cannot be told, decisions go on.
    """
    try:
        limit = (
            settings.brain_muse_openrouter_daily_stop_usd
            - settings.brain_muse_openrouter_reserve_usd
        )
        if ai_cost.muse_openrouter_today() < limit:
            return False
        keys = [k for k in (meta_api_key(settings), meta_backup_api_key(settings)) if k]
        with _credit_lock:
            return all(_account(META_BASE_URL, k, settings) in _credit_out_until for k in keys)
    except Exception as exc:  # noqa: BLE001 - never stops the worker
        logger.warning("decisions go on, spending not known: %s", type(exc).__name__)
        return False


# Jobs that spend on the OpenRouter key in bulk: first the ones that work on what is
# already read, then the ones that read new messages. Answers and interviews are no
# jobs of these kinds, and the report build (communities) runs on another account.
OLD_WORK_KINDS = (
    "decisions", "resolve", "reembed", "function_assign", "process_pass", "contradictions",
    "glossary_drift", "structured_backfill", "count_private_descriptions",
    "check_private_messages",
)
NEW_MESSAGE_KINDS = (
    "read_source", "classify_extract", "relations", "intake_ingest", "meeting_sweep",
    "cut_private_messages", "check_held_reports",
)
# The old work that asks Muse. It leaves the last dollars of the daily Muse stop to new
# messages: name matching alone took all of them on 2026-12-26 (#520). The rest of the old
# work asks other models, so it goes on.
MUSE_OLD_WORK_KINDS = (
    "decisions", "resolve", "contradictions", "count_private_descriptions",
    "check_private_messages",
)
# What waits at the daily limit for all AI together. Not function_assign: it also
# places new messages.
DAILY_LIMIT_KINDS = tuple(k for k in OLD_WORK_KINDS if k != "function_assign")
KEY_LEFT_SECONDS = 60.0
_key_left_lock = threading.Lock()
_key_left: tuple[float, float | None] | None = None  # (read at, dollars)


def openrouter_key_left(settings: Settings) -> float | None:
    """Dollars the OpenRouter key may still spend before its own limit resets.

    The provider's number, so tests and anything else on the key count too.
    ``None`` when the key has no limit or the number cannot be read.
    """
    global _key_left
    key = openrouter_api_key(settings)
    if not key:
        return None
    with _key_left_lock:
        if _key_left is not None and time.monotonic() - _key_left[0] < KEY_LEFT_SECONDS:
            return _key_left[1]
        left: float | None = None
        try:
            reply = httpx.get(
                f"{OPENROUTER_BASE_URL}/key", headers={"Authorization": f"Bearer {key}"}, timeout=5.0
            )
            reply.raise_for_status()
            value = reply.json()["data"]["limit_remaining"]
            left = None if value is None else float(value)
        except Exception as exc:  # noqa: BLE001 - never stops the worker
            logger.warning("OpenRouter key's remaining limit not known: %s", type(exc).__name__)
        _key_left = (time.monotonic(), left)
        return left


def kinds_waiting_for_money(settings: Settings) -> tuple[tuple[str, ...], datetime | None]:
    """Job kinds that stay queued now, and when their money starts again.

    What is left serves answers first, then new messages, then old work.
    """
    left = openrouter_key_left(settings)
    if left is not None and left < settings.brain_openrouter_key_backlog_usd:
        tomorrow = datetime.now(UTC).date() + timedelta(days=1)
        reset = datetime.combine(tomorrow, datetime.min.time(), UTC)  # the key's day is a UTC day
        if left < settings.brain_openrouter_key_answers_usd:
            return (*OLD_WORK_KINDS, *NEW_MESSAGE_KINDS), reset
        return OLD_WORK_KINDS, reset
    limit = settings.brain_old_work_daily_limit_usd
    if limit is not None and ai_cost.all_ai_today() >= max(limit, ai_cost.allowed_today()):
        kinds = DAILY_LIMIT_KINDS
    elif decisions_wait_for_midnight(settings):
        kinds = MUSE_OLD_WORK_KINDS
    else:
        return (), None
    new_york = ZoneInfo("America/New_York")
    tomorrow = datetime.now(new_york).date() + timedelta(days=1)
    return kinds, datetime.combine(tomorrow, datetime.min.time(), new_york)


def credit_calls_blocked(base_url: str) -> bool:
    """Like ``credit_breaker_open``, but the first caller after the window may test."""
    base_url = _primary_account(base_url)
    with _credit_lock:
        until = _credit_out_until.get(base_url)
        if until is None:
            return False
        if until > time.monotonic():
            return True
        _credit_out_until[base_url] = time.monotonic() + CREDIT_BREAKER_SECONDS
        _credit_probing.add(base_url)
        return False


def _credit_probe_answered(base_url: str) -> None:
    """The testing call was not refused over billing: let every call through again."""
    with _credit_lock:
        if base_url in _credit_probing:
            _credit_probing.discard(base_url)
            _credit_out_until.pop(base_url, None)


def probe_refusing_accounts(settings: Settings) -> None:
    """Test each refusing account with one tiny call once its window has passed.

    Jobs that wait for the account make no calls, so none of them would test it.
    """
    with _credit_lock:
        due = [
            (url, _credit_out_model[url]) for url, until in _credit_out_until.items()
            if until <= time.monotonic() and url in _credit_out_model
        ]
    for account, model in due:
        base_url, api_key = next(
            ((url, key) for url, key in provider_chain(model, settings)
             if _account(url, key, settings) == account), ("", None))
        if api_key is None or credit_calls_blocked(account):
            continue
        try:
            _post_chat_to(
                {"model": model, "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 200},
                base_url=base_url, api_key=api_key, settings=settings, timeout=60.0,
                error_cls=RuntimeError, label="billing probe", task_scopes=("text",),
            )
        except (httpx.HTTPError, RuntimeError) as exc:
            if is_billing_refusal(exc):
                trip_credit_breaker(account)
            else:
                _credit_probe_answered(account)
            continue
        from brain import route_guard  # noqa: PLC0415

        _credit_probe_answered(account)
        route_guard.billing_recovered(provider_name(base_url))


MODEL_ROUTE_BREAKER_SECONDS = 600.0
_route_disabled_until: dict[tuple[str, str], float] = {}
_route_lock = threading.Lock()


def _route_breaker_key(base_url: str, model: str) -> tuple[str, str]:
    return (base_url, _CLAUDE_VERSION_DOT.sub("-", bare_model_id(model)))


def trip_model_route_breaker(base_url: str, model: str, seconds: float | None = None) -> None:
    """Suspend ``(base_url, model)`` after a 403/404 model disable or repeated 429s."""
    seconds = MODEL_ROUTE_BREAKER_SECONDS if seconds is None else seconds
    key = _route_breaker_key(base_url, model)
    with _route_lock:
        first = _route_disabled_until.get(key, 0.0) <= time.monotonic()
        _route_disabled_until[key] = max(
            _route_disabled_until.get(key, 0.0), time.monotonic() + seconds
        )
    if first:
        logger.warning(
            "model %s unavailable on %s; suspending that route for %.0f s",
            key[1],
            provider_name(base_url),
            seconds,
        )


RATE_LIMIT_RETRIES = 3
RATE_LIMIT_BASE_DELAY = 2.0
RATE_LIMIT_BREAKER_SECONDS = 120.0


def _is_rate_limited_error(exc: BaseException) -> bool:
    """A retryable provider 429 (not an out-of-credit 429)."""
    text = str(exc)
    return (
        "HTTP 429" in text
        and not is_non_retryable_exception(exc)
        and not _is_credit_exhausted(text)
    )


def _post_with_rate_limit_backoff(
    send: Callable[[], dict[str, Any]], *, label: str, model: str, base_url: str
) -> dict[str, Any]:
    """Retry a provider 429 with jittered exponential backoff, then re-raise."""
    for retry in range(RATE_LIMIT_RETRIES + 1):
        try:
            return send()
        except Exception as exc:  # noqa: BLE001
            if retry == RATE_LIMIT_RETRIES or not _is_rate_limited_error(exc):
                raise
            delay = RATE_LIMIT_BASE_DELAY * 2**retry * (0.5 + random.random() / 2)
            logger.warning(
                "%s: provider %s rate-limited model %s; retry %d in %.1f s",
                label, provider_name(base_url), model, retry + 1, delay,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")


def model_route_breaker_open(base_url: str, model: str) -> bool:
    """True while ``(base_url, model)`` is suspended after model unavailability (403/404)."""
    with _route_lock:
        return _route_disabled_until.get(_route_breaker_key(base_url, model), 0.0) > time.monotonic()


def _is_route_disabled_error(exc: BaseException) -> bool:
    status = getattr(exc, "http_status", None)
    code = str(getattr(exc, "error_code", None) or "").lower()
    text = str(exc).lower()
    if code in ("model_not_allowed_for_key", "model_not_found"):
        return True
    if status in (403, 404) and any(
        m in text for m in ("model_not_allowed_for_key", "turned off for this api key", "model_not_found")
    ):
        return True
    return False


_CONTENT_REFUSAL_RE = re.compile(
    r"content[ _-](?:refused|filter|policy)|policy_violation|moderation|declined to respond"
)


def is_account_or_route_error(exc: BaseException) -> bool:
    """True when a non-retryable error is a key/route failure rather than a prompt/content failure."""
    status = getattr(exc, "http_status", None)
    code = str(getattr(exc, "error_code", None) or "").lower()
    text = str(exc).lower()
    if "route guard active" in text:
        return True  # the call was never sent, so the text asked about is not at fault
    if _CONTENT_REFUSAL_RE.search(f"{code} {text}"):
        return False  # some providers send a policy refusal as a 403
    if status in (401, 403, 404):
        return True
    if code in ("invalid_api_key", "key_revoked", "model_not_allowed_for_key", "model_not_found"):
        return True
    return any(
        m in text
        for m in (
            "invalid_api_key", "key_revoked", "model_not_allowed_for_key", "model_not_found",
            "http 401:", "http 403:", "http 404:",
        )
    )


def _is_payload_too_large_error(exc: BaseException) -> bool:
    status = getattr(exc, "http_status", None)
    code = str(getattr(exc, "error_code", None) or "").lower()
    text = str(exc).lower()
    return (
        status == 413
        or code in ("invalid_attachment", "http_413")
        or "invalid_attachment" in text
        or "larger than the 10 mb" in text
    )


_GUARD_REASON = "rejection guard active"


def _guard_backup(
    guard: dict[str, Any], model: str, second_best: Callable[[], str | None]
) -> str | None:
    """The model that answers instead of ``model`` while ``guard`` is active."""
    backup = second_best() if guard["stage"] == "*" else guard["fallback_model"]
    if backup and _CLAUDE_VERSION_DOT.sub("-", bare_model_id(backup)) != (
        _CLAUDE_VERSION_DOT.sub("-", bare_model_id(model))
    ):
        return backup
    return None


def model_now(settings: Settings, stage: str, model: str) -> str:
    """The model whose answers count for ``stage`` now: ``model``, or its stand-in under a guard.

    Only a lasting guard (``cmap.model_route_guard``) counts, on any route of ``model``.
    An outage, missing credit or one refused call passes, so it changes nothing here.
    """
    from brain import route_guard  # noqa: PLC0415
    from brain.seats import stage_fallback_model  # noqa: PLC0415

    for base_url, _key in provider_chain(model, settings):
        guard = route_guard.active_guard(stage, provider_name(base_url), model)
        if base_url == META_BASE_URL and guard and guard.get("reason") == "route_disabled":
            guard = None
        if guard is not None and (
            backup := _guard_backup(
                guard, model, lambda: stage_fallback_model(settings, stage, primary_model=model)
            )
        ):
            return backup
    return model


def post_chat_with_rescue(  # noqa: C901 - over the limit before the check existed
    payload: dict[str, Any],
    *,
    settings: Settings,
    timeout: float,
    error_cls: type[Exception],
    label: str,
    task_scopes: tuple[str, ...] = ("text",),
    before_send: Callable[[dict[str, Any]], None] | None = None,
    stage: str | None,
    fallback_model: str | None = None,
    _allow_model_fallback: bool = True,
) -> dict[str, Any]:
    """POST one chat-completions payload; retry once when content is empty.

    GLM requests sent to OpenRouter default to price sorting, both when
    the subscription key is absent and when a subscription call fails.
    If supplied, ``before_send`` receives each provider-translated request body
    just before dispatch. It can raise to block the request.
    """
    from brain.db import for_question  # noqa: PLC0415

    model = str(payload.get("model") or "")
    chain = provider_chain(model, settings)
    asked = for_question()

    def _resolve_second_best() -> str | None:
        if not _allow_model_fallback:
            return None
        from brain.seats import stage_fallback_model  # noqa: PLC0415

        fb = fallback_model or stage_fallback_model(
            settings, stage, primary_model=model, task_scopes=task_scopes
        )
        if not fb or _CLAUDE_VERSION_DOT.sub("-", bare_model_id(fb)) == _CLAUDE_VERSION_DOT.sub("-", bare_model_id(model)):
            return None
        return fb

    fallback_target: tuple[str, str, str] | None = None
    meta_billing_blocked = False
    for index, (base_url, api_key) in enumerate(chain):
        is_last = index == len(chain) - 1
        account = _account(base_url, api_key, settings)
        same_provider_next = not is_last and chain[index + 1][0] == base_url
        credit_only_backup = not is_last and chain[index + 1][0] == STRAITLY_BASE_URL
        # A credit-only backup cannot take over for a rate-limited route.
        last_for_rate_limits = is_last or credit_only_backup
        muse_stand_in = base_url == OPENROUTER_BASE_URL and "muse-" in model.lower()
        # A person's question goes on: the stop is for queued work (#1922).
        if (
            muse_stand_in
            and not asked
            and ai_cost.muse_openrouter_today() >= settings.brain_muse_openrouter_daily_stop_usd
        ):
            stop = error_cls(
                f"{label} call not sent: today's stop of "
                f"${settings.brain_muse_openrouter_daily_stop_usd:.0f} for Muse through OpenRouter "
                "is reached; it ends at midnight in New York"
            )
            # Counts as a billing refusal: the job waits and keeps its tries.
            stop.http_status = 402  # type: ignore[attr-defined]
            fb = _resolve_second_best() if is_last else None
            from brain import route_guard  # noqa: PLC0415

            route_guard.report_billing_refusal(
                route_guard.MUSE_DAILY_STOP, stop, settings, fallback_model=fb
            )
            if not is_last:
                continue
            if fb is None:
                raise stop
            fallback_target = (fb, "daily stop", provider_name(base_url))
            break
        if credit_calls_blocked(account):
            if not is_last:
                meta_billing_blocked |= base_url == META_BASE_URL and account not in _not_billing
                continue
            if (fb := _resolve_second_best()) is not None:
                fallback_target = (fb, "billing refusal", provider_name(base_url))
                break
            unsent = error_cls(
                f"{label} call not sent: provider {provider_name(base_url)} refuses calls "
                "over billing (HTTP 402); it is tested every few minutes"
            )
            unsent.http_status = 402  # type: ignore[attr-defined]
            raise unsent
        from brain import route_guard  # noqa: PLC0415

        guard = route_guard.active_guard(stage or label, provider_name(base_url), model)
        if base_url == META_BASE_URL and guard and guard.get("reason") == "route_disabled":
            guard = None
        if guard is not None:
            if not _allow_model_fallback:
                if not is_last:
                    continue
                raise mark_non_retryable(
                    error_cls(f"{label}: route guard active for {provider_name(base_url)}/{model}"),
                    error_code=guard["reason"],
                    provider=provider_name(base_url),
                )
            if fb := _guard_backup(guard, model, _resolve_second_best):
                fallback_target = (fb, f"{_GUARD_REASON} ({guard['reason']})", provider_name(base_url))
                break
            if not last_for_rate_limits:
                continue
            raise mark_non_retryable(
                error_cls(f"{label}: route guard active for {provider_name(base_url)}/{model} with no qualified fallback"),
                error_code=guard["reason"],
                provider=provider_name(base_url),
            )
        if model_route_breaker_open(account, model):
            if not last_for_rate_limits:
                continue
            fb = _resolve_second_best()
            if fb is not None:
                fallback_target = (fb, "route suspended", provider_name(base_url))
                break
        attempt_payload = payload
        if model.startswith(_GLM_PREFIX) and base_url == OPENROUTER_BASE_URL:
            attempt_payload = dict(payload)
            provider_opts = dict(attempt_payload.get("provider") or {})
            for key, value in _CHEAPEST_PROVIDER.items():
                provider_opts.setdefault(key, value)
            attempt_payload["provider"] = provider_opts
        try:
            def send(
                attempt_payload: dict[str, Any] = attempt_payload,
                base_url: str = base_url,
                api_key: str | None = api_key,
                muse_stand_in: bool = muse_stand_in,
                account: str = account,
            ) -> dict[str, Any]:
                token = _CALL_STAGE.set(stage)
                try:
                    body = _post_chat_to(
                        attempt_payload,
                        base_url=base_url,
                        api_key=api_key,
                        settings=settings,
                        timeout=timeout,
                        error_cls=error_cls,
                        label=label,
                        task_scopes=task_scopes,
                        before_send=before_send,
                    )
                finally:
                    _CALL_STAGE.reset(token)
                _credit_probe_answered(account)
                route_guard.billing_recovered(provider_name(base_url))
                if muse_stand_in and not asked:
                    route_guard.billing_recovered(route_guard.MUSE_DAILY_STOP)
                return body

            # These providers already handle retries and Retry-After in _post_chat_to.
            if not last_for_rate_limits or base_url in (OPENAI_BASE_URL, SUBQ_BASE_URL, GLM_BASE_URL):
                return send()
            return _post_with_rate_limit_backoff(
                send, label=label, model=model, base_url=base_url
            )
        except (httpx.HTTPError, error_cls) as exc:
            if base_url == META_BASE_URL and is_billing_refusal(exc):
                meta_billing_blocked = True
            if same_provider_next and (is_billing_refusal(exc) or is_account_or_route_error(exc)):
                # Only this key is refused: the provider's other key goes next.
                trip_credit_breaker(account, model, billing=is_billing_refusal(exc))
                logger.warning("%s: %s refuses the first key; trying its second", label, provider_name(base_url))
                continue
            if not is_billing_refusal(exc):
                # Q135: after both Meta keys fail, try the configured same-model route.
                if (
                    base_url == META_BASE_URL and account != base_url
                    and not is_last and chain[index + 1][0] == OPENROUTER_BASE_URL
                    and is_account_or_route_error(exc)
                ):
                    trip_credit_breaker(account, model, billing=False)
                    if getattr(exc, "http_status", None) in (401, 403):
                        route_guard.report_billing_refusal(
                            provider_name(base_url), exc, settings,
                            fallback_model="the same model through OpenRouter",
                        )
                    continue
                _credit_probe_answered(account)
            if last_for_rate_limits and _is_rate_limited_error(exc):
                # #768 C1: repeated 429s after backoff suspend the route briefly
                # and move to the stage's 2nd-best seat (#1687 breaker pattern).
                trip_model_route_breaker(account, model, seconds=RATE_LIMIT_BREAKER_SECONDS)
                fb = _resolve_second_best()
                if fb is not None:
                    fallback_target = (fb, "repeated rate limits", provider_name(base_url))
                    break
                raise
            if is_non_retryable_exception(exc):
                if _is_route_disabled_error(exc) and not route_guard.is_host_list_miss(exc):
                    trip_model_route_breaker(account, model)
                if not _is_payload_too_large_error(exc):
                    fb = _resolve_second_best()
                    should_guard, guard_reason = route_guard.is_guardable_rejection(exc)
                    if should_guard and fb is not None and (
                        base_url != META_BASE_URL or guard_reason == "content_refusal"
                    ):
                        route_guard.trip_rejection_guard(
                            stage=stage, label=label,
                            provider=getattr(exc, "provider", None) or provider_name(base_url),
                            primary_model=model, fallback_model=fb, reason=guard_reason,
                            exc=exc, settings=settings,
                        )
                    if fb is not None:
                        fallback_target = (
                            fb,
                            f"non-retryable error ({getattr(exc, 'error_code', None) or 'non_retryable'})",
                            getattr(exc, "provider", None) or provider_name(base_url),
                        )
                        break
                    if meta_billing_blocked and muse_stand_in and getattr(exc, "http_status", None) == 404:
                        # No eligible host. Preserve the billing wait while Meta is unavailable.
                        wait = error_cls(f"{label}: Meta refused billing and OpenRouter has no eligible host")
                        wait.http_status = 402  # type: ignore[attr-defined]
                        wait.non_retryable = False  # type: ignore[attr-defined]
                        raise wait from exc
                raise
            if getattr(exc, "empty_reply", False) and last_for_rate_limits:
                # Both replies were empty: another model may read it (#2324).
                fb = _resolve_second_best()
                if fb is None:
                    raise
                fallback_target = (fb, "empty reply twice", provider_name(base_url))
                break
            refused = is_billing_refusal(exc)
            if refused:
                trip_credit_breaker(account, model)
            if is_last:
                if not refused:
                    raise
                # No other account serves this model (#1922).
                fb = _resolve_second_best()
                route_guard.report_billing_refusal(
                    provider_name(base_url), exc, settings, fallback_model=fb
                )
                if fb is None:
                    raise
                fallback_target = (fb, "billing refusal", provider_name(base_url))
                break
            if refused:
                # The owner hears of it although the next account takes the work.
                route_guard.report_billing_refusal(
                    provider_name(base_url), exc, settings,
                    fallback_model=f"the same model through {provider_name(chain[index + 1][0])}",
                )
            if credit_only_backup and not refused:
                raise  # Straitly backs up direct accounts only when credit runs out
            logger.warning(
                "%s: provider %s failed for model %s; falling back to %s: %s",
                label,
                provider_name(base_url),
                model,
                provider_name(chain[index + 1][0]),
                type(exc).__name__ if _OPS_USAGE.get() else str(exc)[:200],
            )
    else:
        raise error_cls(f"{label}: no provider for model {model!r}")

    # Dispatch outside the except handler so a transient fallback failure
    # never inherits the primary non-retryable exception via __context__.
    fb, reason, from_provider = fallback_target
    logger.warning(
        "%s: %s from %s on model %s; falling back to 2nd-best model %s",
        label, reason, from_provider, model, fb,
    )
    fb_payload = dict(payload, model=fb)
    fb_payload.pop("_anthropic_effort", None)
    if isinstance(hosts := fb_payload.get("provider"), dict) and "quantizations" in hosts:
        # It names the first model's tested copies; the backup may have none of that kind.
        fb_payload["provider"] = {k: v for k, v in hosts.items() if k != "quantizations"}
    if stage == "workflow_vision":
        fb_payload.pop("reasoning", None)
        fb_payload.pop("provider", None)

    def dispatch(backup: str) -> dict[str, Any]:
        body = post_chat_with_rescue(
            dict(fb_payload, model=backup), settings=settings, timeout=timeout,
            error_cls=error_cls, label=label, task_scopes=task_scopes,
            before_send=before_send, stage=stage, fallback_model=None,
            _allow_model_fallback=False,
        )
        return dict(body, model=backup)

    last_backup: str | None = None
    try:
        return dispatch(fb)
    except error_cls as exc:
        if reason.startswith(_GUARD_REASON) and (
            is_billing_refusal(exc) or is_account_or_route_error(exc)
        ):
            from brain.seats import backup_for_moved_stage  # noqa: PLC0415

            last_backup = backup_for_moved_stage(settings, stage, model, fb)
        if last_backup is None:
            raise
        logger.warning(
            "%s: backup %s has no account left; using the backup POP Admin names, %s: %s",
            label, fb, last_backup, str(exc)[:200],
        )
    return dispatch(last_backup)


_CREDIT_EXHAUSTED_MARKERS = (
    "insufficient_quota",
    "no credits remaining",
    "credit balance is too low",
    "exceeded your current quota",
    "credit_balance_exhausted",
    "billing_hard_limit_reached",
    "billing hard limit has been reached",
    "billing_not_configured",
    "key limit exceeded",  # OpenRouter's 403 at the key's own spending limit; it resets by itself
)


def _is_credit_exhausted(message: str) -> bool:
    """True when a direct OpenAI/Anthropic error says the account is out of credit."""
    text = message.lower()
    return any(marker in text for marker in _CREDIT_EXHAUSTED_MARKERS)


def is_billing_refusal(exc: BaseException) -> bool:
    """True when a provider refused the call over billing, whatever its wording (#1922)."""
    return getattr(exc, "http_status", None) == 402 or _is_credit_exhausted(str(exc))


def _extract_request_id(response: Any, data: Any = None) -> str | None:
    for name in ("x-request-id", "request-id", "openai-request-id", "x-straitly-request-id"):
        value = _extract_response_header(response, name) if response is not None else None
        if value and value.strip():
            return value.strip()[:128]
    value = data.get("id") if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        error = data.get("error") if isinstance(data, dict) else None
        value = error.get("request_id") if isinstance(error, dict) else None
    return value.strip()[:128] if isinstance(value, str) and value.strip() else None


def _parse_provider_error(response: Any) -> tuple[int | None, str, str, str, bool | None, str | None]:
    status = _safe_http_status(response)
    try:
        data = response.json()
    except Exception:  # noqa: BLE001 - providers may return plain text
        data = None
    err = data.get("error") if isinstance(data, dict) else None
    err = err if isinstance(err, dict) else {}
    retryable = err.get("retryable") if isinstance(err.get("retryable"), bool) else None
    return (
        status,
        str(err.get("type") or "").strip().lower(),
        str(err.get("code") or "").strip().lower(),
        str(err.get("message") or getattr(response, "text", "") or "").strip().lower(),
        retryable,
        _extract_request_id(response, data),
    )


_NON_RETRYABLE_CODES = {
    "content_refused", "content_filter", "content_policy_violation", "policy_violation",
    "model_not_allowed_for_key", "context_length_exceeded", "invalid_api_key", "key_revoked",
    "model_not_found", "invalid_attachment",
}


def is_non_retryable_http_error(response: Any) -> tuple[bool, str | None]:
    status, err_type, err_code, err_msg, retryable, _request_id = _parse_provider_error(response)
    if status in (402, 429):
        return False, None
    if _is_credit_exhausted(err_msg):
        return False, None
    if retryable is False:
        return True, err_code or f"http_{status}"
    if retryable is True:
        return False, None
    markers = (err_code, err_type, err_msg)
    matched = next(
        (code for code in _NON_RETRYABLE_CODES if any(code in marker for marker in markers)),
        None,
    )
    if matched:
        return True, err_code or matched
    if status in {400, 401, 403, 404, 413, 422}:
        return True, err_code or f"http_{status}"
    return False, None


def mark_non_retryable(
    exc: BaseException, *, status_code: int | None = None, error_code: str | None = None,
    provider: str | None = None, request_id: str | None = None,
) -> BaseException:
    exc.non_retryable = True
    if status_code is not None:
        exc.http_status = status_code
    if error_code:
        exc.error_code = error_code
    if provider:
        exc.provider = provider
    if request_id:
        exc.request_id = request_id
    return exc


def is_non_retryable_exception(exc: BaseException) -> bool:
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    markers = (*_NON_RETRYABLE_CODES, '"retryable":false', '"retryable": false',
               "http 400:", "http 401:", "http 403:", "http 404:", "http 413:", "http 422:",
               "encrypted pdf", "pdf exceeds page limit")
    while pending:
        cur = pending.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        classification = getattr(cur, "non_retryable", None)
        if classification is not None:
            return bool(classification)
        message = str(cur)
        if _is_credit_exhausted(message):
            return False
        text = message.lower()
        if any(marker in text for marker in markers):
            return True
        for linked in (cur.__cause__, cur.__context__):
            if linked is not None:
                pending.append(linked)
    return False


def _response_refusal_reason(data: Any) -> str | None:
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    choice = choices[0]
    if str(choice.get("finish_reason") or "").strip().lower() == "content_filter":
        return "content_filter"
    msg = choice.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("refusal"), str) and msg["refusal"].strip():
        return "content_refused"
    return None


def is_credit_exhausted(message: str) -> bool:
    """True when a direct OpenAI/Anthropic error says the account is out of credit."""
    return _is_credit_exhausted(message)


def _openai_error_info(response: Any) -> tuple[str, str, str]:
    """Extract lowercase ``(type, code, message)`` from an OpenAI error response."""
    try:
        data = response.json()
    except Exception:  # noqa: BLE001
        text = getattr(response, "text", "") or ""
        return "", "", str(text).lower()
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return "", "", ""
    return (
        str(err.get("type") or "").strip().lower(),
        str(err.get("code") or "").strip().lower(),
        str(err.get("message") or "").strip().lower(),
    )


def _is_insufficient_quota(response: Any) -> bool:
    """True when an OpenAI 429 is billing/credit exhaustion (retrying won't help)."""
    if getattr(response, "status_code", None) != 429:
        return False
    err_type, err_code, err_msg = _openai_error_info(response)
    return (
        err_type == "insufficient_quota"
        or err_code
        in (
            "insufficient_quota",
            "credit_balance_exhausted",
            "billing_hard_limit_reached",
        )
        or "no credits remaining" in err_msg
        or "exceeded your current quota" in err_msg
        or "billing hard limit" in err_msg
    )


def _is_openai_rate_limit(response: Any) -> bool:
    """True when an OpenAI 429 is a transient RPM/TPM limit worth backing off on."""
    if getattr(response, "status_code", None) != 429 or _is_insufficient_quota(response):
        return False
    err_type, err_code, _ = _openai_error_info(response)
    if err_type == "rate_limit_exceeded" or err_code == "rate_limit_exceeded":
        return True
    if _extract_response_header(response, "retry-after") is not None:
        return True
    return (
        _extract_response_header(response, "x-ratelimit-remaining-requests") == "0"
        or _extract_response_header(response, "x-ratelimit-remaining-tokens") == "0"
    )


def _parse_retry_after(response: Any, cap: float = _OPENAI_RATE_LIMIT_MAX_DELAY) -> float | None:
    """Parse ``Retry-After`` or ``x-ratelimit-reset-*`` seconds, capped at ``cap``."""
    raw = _extract_response_header(response, "retry-after")
    if raw is not None:
        try:
            return min(max(float(raw), 0.0), cap)
        except ValueError:
            pass
    for hdr in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        val = _extract_response_header(response, hdr)
        if val is None:
            continue
        match = _RATE_RESET_RE.match(val.strip().lower())
        if match:
            secs = float(match.group(1))
            if match.group(2) == "ms":
                secs /= 1000.0
            return min(max(secs, 0.0), cap)
    return None


def _post_glm_subscription(
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: float,
    post: Callable[..., httpx.Response] | None = None,
) -> httpx.Response:
    """Keep concurrent readers from overwhelming the subscription endpoint."""
    slot_wait = min(_GLM_SLOT_WAIT_SECONDS, max(0.0, timeout))
    if not _GLM_SUBSCRIPTION_SLOTS.acquire(timeout=slot_wait):
        raise httpx.PoolTimeout("Timed out waiting for a Z.ai subscription slot")
    send = post or httpx.post
    try:
        response = send(url, headers=headers, json=body, timeout=timeout)
        if response.status_code != 429:
            return response
        try:
            data = response.json()
        except ValueError:
            return response
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict) or str(error.get("code")) != "1302":
            return response
        retry_after = _extract_response_header(response, "retry-after")
        if retry_after is not None:
            # Respect any longer backoff requested by Z.ai. The caller can use
            # the configured fallback instead of retrying early.
            try:
                retry_seconds = float(retry_after)
            except ValueError:
                return response
            if not 0 <= retry_seconds <= _GLM_RATE_LIMIT_RETRY_SECONDS:
                return response
        else:
            retry_seconds = _GLM_RATE_LIMIT_RETRY_SECONDS
        time.sleep(retry_seconds)
        return send(url, headers=headers, json=body, timeout=timeout)
    finally:
        _GLM_SUBSCRIPTION_SLOTS.release()


def _post_subq(
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: float,
    post: Callable[..., httpx.Response] | None = None,
) -> httpx.Response:
    """Hold one of SubQ's 10 slots; back off with jitter on 429 (no Retry-After)."""
    if not _SUBQ_SLOTS.acquire(timeout=_SUBQ_SLOT_WAIT_SECONDS):
        raise httpx.PoolTimeout("Timed out waiting for a SubQ slot")
    send = post or httpx.post
    try:
        for attempt in range(_SUBQ_RATE_LIMIT_RETRIES + 1):
            response = send(url, headers=headers, json=body, timeout=timeout)
            if response.status_code != 429 or attempt == _SUBQ_RATE_LIMIT_RETRIES:
                return response
            time.sleep(min(60.0, 5.0 * 2**attempt) * (0.5 + random.random() / 2))
        return response
    finally:
        _SUBQ_SLOTS.release()


def _post_chat_to(  # noqa: C901 - over the limit before the check existed
    payload: dict[str, Any],
    *,
    base_url: str,
    api_key: str | None,
    settings: Settings,
    timeout: float,
    error_cls: type[Exception],
    label: str,
    task_scopes: tuple[str, ...],
    before_send: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """POST to one provider; retry once when content is empty."""
    model = str(payload.get("model") or "")
    provider = provider_name(base_url)
    if api_key is None:
        raise error_cls(f"{label}: no API key for provider {provider} model {model!r}")
    body = dict(payload)
    body["model"] = strip_provider_prefix(model, base_url)
    native_effort = body.pop("_anthropic_effort", None)
    if native_effort and base_url == STRAITLY_BASE_URL:
        body["reasoning"] = {"effort": native_effort, "exclude": True}
        native_effort = None
    if native_effort and base_url != ANTHROPIC_BASE_URL:
        raise error_cls(f"{label}: native Anthropic reasoning requires an Anthropic route")
    if base_url == OPENROUTER_BASE_URL:
        try:
            body = apply_to_payload(body, task_scopes)
        except ProviderRegistryUnavailable as exc:
            raise error_cls(str(exc)) from exc
    body = gate_payload_for_provider(body, base_url)
    if native_effort:
        body["reasoning_effort"] = native_effort
    if base_url == OPENAI_BASE_URL and is_background():
        body.setdefault("service_tier", _FLEX_TIER)
        timeout = max(timeout, _FLEX_MIN_TIMEOUT_SECONDS)

    def post(
        url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: float
    ) -> httpx.Response:
        if base_url == STRAITLY_BASE_URL:
            if not _STRAITLY_SLOTS.acquire(timeout=max(0.0, timeout)):
                raise httpx.PoolTimeout("Timed out waiting for a Straitly slot")
            try:
                if before_send is not None:
                    before_send(json)
                return httpx.post(url, headers=headers, json=json, timeout=timeout)
            finally:
                _STRAITLY_SLOTS.release()
        if before_send is not None:
            before_send(json)
        return httpx.post(url, headers=headers, json=json, timeout=timeout)

    if (
        base_url == ANTHROPIC_BASE_URL
        and is_background()
        and getattr(settings, "brain_anthropic_batch_enabled", True)
    ):
        started = time.monotonic()
        try:
            if before_send is not None:
                before_send(body)
            batch_options = {"wait_seconds": timeout} if native_effort else {}
            data = anthropic_batch.run_one(
                body, api_key=api_key, timeout=max(timeout, 60.0), **batch_options
            )
        except (httpx.HTTPError, anthropic_batch.AnthropicBatchError, ValueError) as exc:
            logger.warning(
                "%s: Anthropic batch failed; falling back to a normal call: %s",
                label,
                str(exc)[:200],
            )
        else:
            log_openrouter_call(
                model=model,
                caller=f"{label} (batch)",
                started=started,
                data=data,
                error_class=None if message_content(data) else "empty",
                base_url=base_url,
                task_scopes=task_scopes,
            )
            if message_content(data):
                return data
    request_url = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"}
    if native_effort:
        request_url = anthropic_batch.MESSAGES_URL
        headers = {"x-api-key": api_key, "anthropic-version": anthropic_batch.ANTHROPIC_VERSION}
    for attempt in range(2):
        started = time.monotonic()
        try:
            if base_url == GLM_BASE_URL:
                response = _post_glm_subscription(
                    request_url, headers=headers, body=body, timeout=timeout, post=post
                )
            elif base_url == SUBQ_BASE_URL:
                response = _post_subq(
                    request_url,
                    headers=headers,
                    body=body,
                    timeout=max(timeout, _SUBQ_MIN_TIMEOUT_SECONDS),
                    post=post,
                )
            elif native_effort:
                response = post(
                    request_url,
                    headers=headers,
                    json=anthropic_batch._native_request(body),
                    timeout=timeout,
                )
            else:
                response = post(request_url, headers=headers, json=body, timeout=timeout)
        except httpx.HTTPError as exc:
            log_openrouter_call(
                model=model,
                caller=label,
                started=started,
                error_class=classify_call_error(exc, None),
                base_url=base_url,
                request_url=request_url,
                task_scopes=task_scopes,
                provider_options=body.get("provider"),
            )
            raise
        if response.status_code == 429:
            if base_url == OPENAI_BASE_URL and _is_insufficient_quota(response):
                # Billing/credit exhaustion will not clear on retry or tier fallback.
                pass
            else:
                if (
                    body.get("service_tier") == _FLEX_TIER
                    and not (base_url == OPENAI_BASE_URL and _is_openai_rate_limit(response))
                ):
                    # Flex capacity is not guaranteed; finish the call at the standard
                    # tier rather than failing the job.
                    logger.warning(
                        "%s: flex tier unavailable (429); retrying at standard tier", label
                    )
                    body = {k: v for k, v in body.items() if k != "service_tier"}
                    response = post(
                        request_url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=body,
                        timeout=timeout,
                    )
                if base_url == OPENAI_BASE_URL and _is_openai_rate_limit(response):
                    for retry in range(_OPENAI_RATE_LIMIT_RETRIES):
                        delay = _parse_retry_after(response)
                        if delay is None:
                            delay = min(_OPENAI_RATE_LIMIT_MAX_DELAY, 1.0 * 2**retry) * (
                                0.5 + random.random() / 2
                            )
                        time.sleep(delay)
                        response = post(
                            request_url, headers=headers, json=body, timeout=timeout
                        )
                        if (
                            response.status_code != 429
                            or not _is_openai_rate_limit(response)
                        ):
                            break
        if response.status_code != 200:
            non_retryable, reason = is_non_retryable_http_error(response)
            _status, _err_type, err_code, _err_msg, _retryable, request_id = _parse_provider_error(response)
            log_openrouter_call(
                model=model,
                caller=label,
                started=started,
                response=response,
                error_class=classify_call_error(None, response.status_code),
                error_code=err_code or None,
                base_url=base_url,
                request_url=request_url,
                task_scopes=task_scopes,
                provider_options=body.get("provider"),
            )
            exc = error_cls(
                f"{label} call failed: provider {provider} returned "
                f"HTTP {response.status_code}: {response.text[:200]}"
            )
            if non_retryable:
                mark_non_retryable(exc, status_code=response.status_code, error_code=reason,
                                   provider=provider, request_id=request_id)
            else:
                exc.non_retryable = False
                exc.http_status = response.status_code
            raise exc
        try:
            data = response.json()
        except ValueError as exc:
            log_openrouter_call(
                model=model,
                caller=label,
                started=started,
                response=response,
                error_class="invalid_json",
                base_url=base_url,
                request_url=request_url,
                task_scopes=task_scopes,
                provider_options=body.get("provider"),
            )
            malformed = error_cls(
                f"{label} response is not JSON: provider {provider} returned "
                f"HTTP {response.status_code} with a non-JSON body: "
                f"{response.text[:200]}"
            )
            malformed.empty_reply = True
            raise malformed from exc
        if native_effort and isinstance(data, dict):
            data = anthropic_batch._as_chat_completion(data, batch=False)
        has_content = bool(message_content(data))
        refusal_reason = _response_refusal_reason(data) if not has_content else None
        if refusal_reason:
            log_openrouter_call(
                model=model, caller=label, started=started, response=response, data=data,
                error_class="other", error_code=refusal_reason, base_url=base_url,
                request_url=request_url, task_scopes=task_scopes,
                provider_options=body.get("provider"),
            )
            exc = error_cls(
                f"{label} call refused by content filter ({refusal_reason}) "
                f"(provider {provider}, model {model!r})"
            )
            raise mark_non_retryable(
                exc, status_code=200, error_code=refusal_reason, provider=provider,
                request_id=_extract_request_id(response, data),
            )
        log_openrouter_call(
            model=model,
            caller=label,
            started=started,
            response=response,
            data=data,
            error_class=None if has_content else "empty",
            base_url=base_url,
            request_url=request_url,
            task_scopes=task_scopes,
            provider_options=body.get("provider"),
        )
        if has_content:
            return data
        if attempt == 0:
            rescue = dict(body)
            budget = (
                int(body.get("max_completion_tokens") or body.get("max_tokens") or 0)
                * 2
            )
            rescue.pop("max_completion_tokens", None)
            rescue["max_tokens"] = max(budget, _MIN_RESCUE_MAX_TOKENS)
            # ``reasoning`` is an OpenRouter parameter; Meta's direct API
            # rejects it with a 400, which turned every empty reply into a
            # failed passage (seen in production 2026-11-11). The gate above
            # strips it again for Meta, keeping one seam for every parameter.
            if not native_effort and (
                base_url != OPENAI_BASE_URL or _is_openai_reasoning_model(model)
            ):
                rescue.setdefault("reasoning", dict(_RESCUE_REASONING))
            _rescue_with_less_thinking(rescue, data, base_url)
            if base_url == OPENROUTER_BASE_URL:
                try:
                    rescue = apply_to_payload(rescue, task_scopes)
                except ProviderRegistryUnavailable as exc:
                    raise error_cls(str(exc)) from exc
            body = gate_payload_for_provider(rescue, base_url)
            if native_effort:
                body["reasoning_effort"] = native_effort
    empty = error_cls(
        f"{label} response has no message content (provider {provider}, "
        f"model {model!r})"
    )
    empty.empty_reply = True  # type: ignore[attr-defined]
    raise empty


def post_chat_json_body(
    payload: dict[str, Any],
    *,
    settings: Settings,
    timeout: float,
    error_cls: type[Exception],
    label: str,
    parse: Callable[[str], Any],
    task_scopes: tuple[str, ...] = ("text",),
    before_send: Callable[[dict[str, Any]], None] | None = None,
    stage: str | None,
    fallback_model: str | None = None,
    _allow_model_fallback: bool = True,
) -> dict[str, Any]:
    """POST one chat-completions payload whose reply content must be JSON.

    ``parse`` turns the reply content into the stage payload and raises
    ``error_cls`` when the reply is not the JSON the prompt asked for. When
    the first reply does not parse, exactly one repair re-ask is made — the
    offending reply quoted back with a JSON-only instruction and a doubled
    token budget, so a truncated object also gets room to finish — and the
    body whose content parsed is returned. When the repair also fails,
    ``error_cls`` is raised naming the provider, the model and a content
    excerpt (issue #592: one malformed reply must not read as a bare
    "not JSON" failure, and must not burn a whole job attempt on its own).
    """
    model = str(payload.get("model") or "")
    base_url, _api_key = resolve_provider(model, settings)
    provider = provider_name(base_url)
    body = post_chat_with_rescue(
        payload,
        settings=settings,
        timeout=timeout,
        error_cls=error_cls,
        label=label,
        task_scopes=task_scopes,
        before_send=before_send,
        stage=stage, fallback_model=fallback_model,
        _allow_model_fallback=_allow_model_fallback,
    )
    content = message_content(body)
    try:
        parse(content)
        return body
    except error_cls:
        logger.warning(
            "%s: reply is not JSON (provider %s, model %s); making one repair re-ask",
            label,
            provider,
            model,
        )
    repair = dict(payload)
    repair["messages"] = [
        *(payload.get("messages") or []),
        {"role": "assistant", "content": content[:2000]},
        {"role": "user", "content": _JSON_ONLY_INSTRUCTION},
    ]
    # Double what the provider was really sent: the gate can raise a small budget.
    limits = {k: payload[k] for k in ("model", "max_tokens", "max_completion_tokens") if k in payload}
    sent = {**limits, **gate_payload_for_provider(limits, base_url)}
    budget = int(sent.get("max_completion_tokens") or sent.get("max_tokens") or 0) * 2
    if budget:
        repair.pop("max_completion_tokens", None)
        repair["max_tokens"] = budget
    retry_body = post_chat_with_rescue(
        repair,
        settings=settings,
        timeout=timeout,
        error_cls=error_cls,
        label=label,
        task_scopes=task_scopes,
        before_send=before_send,
        stage=stage, fallback_model=fallback_model,
        _allow_model_fallback=_allow_model_fallback,
    )
    retry_content = message_content(retry_body)
    try:
        parse(retry_content)
        return retry_body
    except error_cls as exc:
        from brain.seats import stage_fallback_model

        backup = fallback_model or stage_fallback_model(
            settings, stage, primary_model=model, task_scopes=task_scopes,
        )
        if _allow_model_fallback and backup and bare_model_id(backup) != bare_model_id(model):
            backup_payload = {**payload, "model": backup}
            for option in ("provider", "reasoning", "reasoning_effort"):
                backup_payload.pop(option, None)
            return post_chat_json_body(
                backup_payload, settings=settings, timeout=timeout, error_cls=error_cls,
                label=label, parse=parse, task_scopes=task_scopes, before_send=before_send,
                stage=stage, _allow_model_fallback=False,
            )
        raise error_cls(
            f"{label} response is not JSON after one repair retry "
            f"(provider {provider}, model {model!r}): {retry_content[:300]!r}"
        ) from exc
