"""Per-stage model seats, endpoints and provider keys.

When the shared POP database is configured (``SHARED_AI_DATABASE_URL``), the
POP Admin AI Settings screen is the only source of models, endpoints and keys
(Albert 2026-12-11, #1363): ``cmap.model_seat`` and every env model or key are
ignored, and a stage the screen leaves empty has no model. Without the shared
database (local dev, tests) the local page seat and env seat still apply.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import psycopg
from psycopg import errors as pg_errors

from brain.config import Settings
from brain.db import get_pool
from brain.shared_ai_store import read_runtime_config
from ops.seats import OPS_V4_SEAT_KEYS

# Embedding dimensionality lock: pgvector columns / HNSW indexes require 1536 /
# BRAIN_EMBED_DIMS = 1024; do not change the embed stage output dimension casually.
# A change in POP Admin reaches the running service this soon, without a restart.
# One thread reads at a time, so this stays far below the login's five connections.
_SHARED_CACHE_SECONDS = 300.0
_SHARED_ERROR_RETRY_SECONDS = 60.0
_shared_cache: dict[str, str] = {}
_shared_provider_rules_cache: list[dict[str, Any]] | None = None
_shared_model_routes: dict[str, str] = {}
_shared_model_fallbacks: dict[str, str] = {}
_shared_stage_fallbacks: dict[str, str] = {}
_shared_provider_keys: dict[str, str] = {}
_meta_key_generations = 0
_meta_sealed_snapshot: tuple[tuple[str, str], ...] = ()
_shared_cache_at = 0.0
_shared_next_attempt_at = 0.0
_shared_lock = threading.Lock()
# Held by the one thread that reads the shared settings (popcre/shared-db#8153).
_shared_refresh_lock = threading.Lock()

OPS_V4_STAGES = OPS_V4_SEAT_KEYS

LOCAL_STAGES = (
    "vision",
    "embed",
    "flat",
    "relations",
    "relations_second",
    "relations_messages",
    "resolve",
    "resolve_match",
    "process",
    "reports",
    "answer",
    "answer_global",
    "recommend",
    "grade",
    "contradictions",
    "converse",
    "interview_helper",
    "interview_clarify",
    "intake_gate",
    "decision",
    "workflow_vision",
    "message_function",
    "private_talk",
)
STAGES = (*LOCAL_STAGES, *OPS_V4_STAGES)

# Stages that may stay empty: the feature is off (or falls back) without a model.
OPTIONAL_STAGES = frozenset(
    {"decision", "workflow_vision", "message_function", "relations_second", "resolve_match", "ops_rerank"}
)

# Seats change rarely; a short cache keeps one lookup per call off the hot path
# while a page change still lands within seconds.
_CACHE_SECONDS = 15.0
_cache: dict[str, str] = {}
_cache_at = 0.0
_lock = threading.Lock()

logger = logging.getLogger(__name__)


def clear_cache() -> None:
    """Forget cached seats (after a change, and in tests)."""
    global _cache_at, _shared_cache_at, _shared_next_attempt_at, _shared_provider_rules_cache
    with _lock:
        _cache.clear()
        _cache_at = 0.0
    with _shared_lock:
        _shared_cache.clear()
        _shared_provider_rules_cache = None
        _shared_model_routes.clear()
        _shared_model_fallbacks.clear()
        _shared_stage_fallbacks.clear()
        _shared_provider_keys.clear()
        _shared_cache_at = 0.0
        _shared_next_attempt_at = 0.0


def _fetch_shared_ai_payload(supabase_url: str, service_role_key: str) -> dict[str, Any]:
    url = f"{supabase_url.rstrip('/')}/rest/v1/rpc/get_app_ai_runtime_config"
    body = json.dumps({"p_app_slug": "oracle"}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
            "Accept-Profile": "core",
            "Content-Profile": "core",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    try:
        routes_req = urllib.request.Request(
            f"{supabase_url.rstrip('/')}/rest/v1/rpc/get_ai_model_routes",
            data=body,
            method="POST",
            headers=dict(req.headers),
        )
        with urllib.request.urlopen(routes_req, timeout=5.0) as resp:
            payload["model_routes"] = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - older shared database: keep prefix routing
        http_code = exc.code if isinstance(exc, urllib.error.HTTPError) else None
        if http_code != 404:
            logger.warning(
                "shared AI model routes read failed (%s, HTTP %s); keeping last known routes",
                type(exc).__name__, http_code if http_code is not None else "none",
            )
            payload["model_routes_failed"] = True
    return payload


def screen_only(settings: Settings) -> bool:
    """True when POP Admin is the only source of models, endpoints and keys (#1363)."""
    return bool((settings.shared_ai_database_url or "").strip())


def _encryption_key(secret: str) -> bytes:
    """Derive the AES key as central_admin server/src/config.ts parseEncryptionSecret does."""
    raw = secret.strip()
    if len(raw) == 64 and all(c in "0123456789abcdefABCDEF" for c in raw):
        return bytes.fromhex(raw)
    try:
        decoded = base64.b64decode(raw, validate=True)
    except ValueError:
        decoded = b""
    if len(decoded) == 32:
        return decoded
    from cryptography.hazmat.primitives import hashes  # noqa: PLC0415
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: PLC0415

    return HKDF(
        algorithm=hashes.SHA256(), length=32,
        salt=b"pop-central-admin", info=b"ai-provider-keys-v1",
    ).derive(raw.encode("utf-8"))


def _unseal_keys(rows: Any, secret: str | None) -> dict[str, str]:
    """Unseal POP Admin's AES-256-GCM provider keys; never logs a value."""
    if not isinstance(rows, list) or not rows:
        return {}
    if not secret:
        logger.error("AI_KEY_ENCRYPTION_SECRET is not set; POP Admin provider keys stay sealed")
        return {}
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415

    aes = AESGCM(_encryption_key(secret))
    keys: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("provider_id"):
            continue
        provider = str(row["provider_id"]).strip().lower()
        try:
            sealed = base64.b64decode(row["ciphertext_b64"]) + base64.b64decode(row["auth_tag_b64"])
            keys[provider] = aes.decrypt(
                base64.b64decode(row["iv_b64"]), sealed, None,
            ).decode("utf-8").strip()
        except Exception:  # noqa: BLE001 - name the provider, never the value
            logger.error("POP Admin key for provider %s could not be unsealed", provider)
    return keys


def screen_provider_key(settings: Settings, provider_id: str) -> str | None:
    """The POP Admin key for a screen provider id (openai, anthropic, straitly, zai, ...)."""
    _shared_ai_seats(settings)
    with _shared_lock:
        return _shared_provider_keys.get(provider_id) or None


def meta_credential_generation(key: str | None) -> str:
    """Identify an exact Meta credential within the verified POP Admin snapshot."""
    with _shared_lock:
        generation = _meta_key_generations
    return hashlib.sha256(f"{generation}:{key or ''}".encode()).hexdigest()


def ops_seat_assignment(settings: Settings, seat_name: str) -> tuple[str | None, str | None]:
    """Read a v4 seat's primary and fallback from the same POP Admin snapshot."""
    if seat_name not in OPS_V4_STAGES:
        raise ValueError(f"unknown Oracle v4 seat {seat_name!r}")
    if not screen_only(settings):
        return None, None
    _shared_ai_seats(settings)
    with _shared_lock:
        return _shared_cache.get(seat_name), _shared_stage_fallbacks.get(seat_name)


def ops_seat(settings: Settings, feature: str) -> tuple[str | None, str | None]:
    """Resolve an operational feature for the worker entry point."""
    return ops_seat_assignment(settings, feature)


def _shared_backend_config(settings: Settings) -> tuple[str | None, str, str] | None:
    """Return shared AI backend credentials, or None when unconfigured."""
    supa_url = (settings.supabase_url or "").strip()
    supa_key = (settings.supabase_service_role_key or "").strip()
    shared_url = (settings.shared_ai_database_url or "").strip() or None
    if shared_url:
        return shared_url, supa_url, supa_key
    if supa_url and supa_key and not supa_url.startswith("http://localhost"):
        return None, supa_url, supa_key
    return None


def _shared_ai_seats(settings: Settings) -> dict[str, str]:
    """Read Oracle model assignments from shared `core.get_app_ai_runtime_config('oracle')`."""
    global _shared_provider_rules_cache
    backend = _shared_backend_config(settings)
    if backend is None:
        with _shared_lock:
            _shared_provider_rules_cache = []
        return {}
    current, loaded = _current_shared_seats()
    if current is not None:
        return current
    # One reader at a time: every worker reading at once passed the shared
    # login's limit of five connections. Others keep the last copy meanwhile;
    # only the first load has nothing to use, so it waits.
    if not _shared_refresh_lock.acquire(blocking=not loaded):
        with _shared_lock:
            return dict(_shared_cache)
    try:
        current, _ = _current_shared_seats()
        return current if current is not None else _refresh_shared_seats(settings, *backend)
    finally:
        _shared_refresh_lock.release()


def _current_shared_seats() -> tuple[dict[str, str] | None, bool]:
    """The cached seats, or None when a read is due; and whether one ever succeeded."""
    now = time.monotonic()
    with _shared_lock:
        loaded = _shared_cache_at > 0
        if now < _shared_next_attempt_at and (now - _shared_cache_at < _SHARED_CACHE_SECONDS or _shared_next_attempt_at > 0):
            return dict(_shared_cache), loaded
        return None, loaded


def _refresh_shared_seats(
    settings: Settings, shared_url: str | None, supa_url: str, supa_key: str,
) -> dict[str, str]:
    global _shared_cache_at, _shared_next_attempt_at, _shared_provider_rules_cache
    global _meta_key_generations, _meta_sealed_snapshot
    try:
        payload = (
            read_runtime_config(shared_url) if shared_url
            else _fetch_shared_ai_payload(supa_url, supa_key)
        )
        assignments = payload.get("assignments")
        next_seats: dict[str, str] = {}
        next_stage_fallbacks: dict[str, str] = {}
        if isinstance(assignments, list):
            for row in assignments:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("feature_key") or "").strip()
                model = str(row.get("primary_model") or "").strip()
                fallback_model = str(row.get("fallback_model") or "").strip()
                if key not in STAGES or (key in OPS_V4_STAGES and not shared_url):
                    continue
                if model:
                    next_seats[key] = model
                if fallback_model:
                    next_stage_fallbacks[key] = fallback_model
        rules_payload = payload.get("provider_rules")
        provider_rules = (
            [dict(row) for row in rules_payload if isinstance(row, dict)]
            if isinstance(rules_payload, list)
            else None
        )
        complete_snapshot = (
            isinstance(assignments, list)
            and provider_rules is not None
            and not payload.get("model_routes_failed")
        )
        routes_payload = payload.get("model_routes")
        next_routes = {
            str(row.get("model_id") or "").strip().lower(): str(row.get("provider_endpoint") or "").strip().lower()
            for row in (routes_payload if isinstance(routes_payload, list) else [])
            if isinstance(row, dict) and row.get("model_id") and row.get("provider_endpoint")
        }
        # popcre/shared-db#7649: endpoint retried when the chosen one fails.
        next_fallbacks = {
            str(row.get("model_id") or "").strip().lower(): str(row.get("fallback_endpoint") or "").strip().lower()
            for row in (routes_payload if isinstance(routes_payload, list) else [])
            if isinstance(row, dict) and row.get("model_id") and row.get("provider_endpoint")
        }
        keys_payload = payload.get("provider_keys")
        next_keys = (
            _unseal_keys(keys_payload, settings.ai_key_encryption_secret)
            if isinstance(keys_payload, list) else None
        )
        with _shared_lock:
            if next_keys is not None and isinstance(keys_payload, list):
                meta_snapshot = tuple(sorted(
                    (str(row["provider_id"]), hashlib.sha256(json.dumps(
                        {field: row.get(field) for field in ("iv_b64", "ciphertext_b64", "auth_tag_b64")},
                        sort_keys=True,
                    ).encode()).hexdigest())
                    for row in keys_payload if isinstance(row, dict)
                    and row.get("provider_id") in ("meta", "meta-backup")
                    and next_keys.get(row["provider_id"])
                ))
                if meta_snapshot != _meta_sealed_snapshot or any(
                    next_keys.get(name) != _shared_provider_keys.get(name) for name in ("meta", "meta-backup")
                ):
                    _meta_key_generations += 1
                _meta_sealed_snapshot = meta_snapshot
                _shared_provider_keys.clear()
                _shared_provider_keys.update(next_keys)
            if isinstance(routes_payload, list):
                _shared_model_routes.clear()
                _shared_model_routes.update(next_routes)
                _shared_model_fallbacks.clear()
                _shared_model_fallbacks.update(next_fallbacks)
            if isinstance(assignments, list):
                _shared_cache.clear()
                _shared_cache.update(next_seats)
                _shared_stage_fallbacks.clear()
                _shared_stage_fallbacks.update(next_stage_fallbacks)
            if provider_rules is not None:
                _shared_provider_rules_cache = provider_rules
            _shared_cache_at = time.monotonic()
            refresh = _SHARED_CACHE_SECONDS if complete_snapshot else _SHARED_ERROR_RETRY_SECONDS
            _shared_next_attempt_at = _shared_cache_at + refresh
            return dict(_shared_cache)
    except Exception as exc:  # noqa: BLE001 - keep last-good shared seats on transient failure
        logger.warning("shared AI runtime config read failed; keeping last known seats: %s", exc)
        with _shared_lock:
            _shared_next_attempt_at = time.monotonic() + _SHARED_ERROR_RETRY_SECONDS
            return dict(_shared_cache)


def shared_model_routes(settings: Settings) -> dict[str, str]:
    """POP Admin endpoint per bare model id for Oracle (popcre/shared-db#7623)."""
    _shared_ai_seats(settings)
    with _shared_lock:
        return dict(_shared_model_routes)


def shared_model_fallbacks(settings: Settings) -> dict[str, str]:
    """POP Admin fallback endpoint per bare model id ('' = none) (popcre/shared-db#7649)."""
    _shared_ai_seats(settings)
    with _shared_lock:
        return dict(_shared_model_fallbacks)


def shared_provider_rules(settings: Settings) -> list[dict[str, Any]] | None:
    """Return last-good rules, or None until a valid rule snapshot has loaded."""
    _shared_ai_seats(settings)
    with _shared_lock:
        if _shared_provider_rules_cache is None:
            return None
        return [dict(row) for row in _shared_provider_rules_cache]


_MODEL_FIELDS = tuple(
    name for name in Settings.model_fields
    if name.startswith("brain_") and name.endswith("_model")
)


def _model_view(settings: Settings) -> Settings:
    """In screen-only mode every env model reads as unset."""
    if not screen_only(settings):
        return settings
    return settings.model_copy(update=dict.fromkeys(_MODEL_FIELDS))


def _effective_seats(settings: Settings) -> dict[str, str]:
    if screen_only(settings):
        return _shared_ai_seats(settings)
    seats = _db_seats()
    shared = _shared_ai_seats(settings)
    if not shared:
        return seats
    merged = dict(seats)
    merged.update(shared)
    return merged


def _db_seats() -> dict[str, str]:
    global _cache_at
    with _lock:
        if time.monotonic() - _cache_at < _CACHE_SECONDS:
            return dict(_cache)
    try:
        with get_pool().connection() as conn:
            rows = conn.execute("SELECT stage, model FROM cmap.model_seat").fetchall()
    except pg_errors.UndefinedTable:
        rows = []  # before migration 005: env seats apply, and that is stable
    except Exception as exc:  # noqa: BLE001 - a transient read failure
        # Never cache a failure as "no seats": that would silently swap every
        # stage back to its env seat for the cache window. Keep the last good
        # seats (if any) and retry on the next call.
        logger.warning("model seat read failed; keeping last known seats: %s", exc)
        with _lock:
            return dict(_cache)
    seats = {str(stage): str(model) for stage, model in rows}
    with _lock:
        _cache.clear()
        _cache.update(seats)
        _cache_at = time.monotonic()
    return seats


def env_model(settings: Settings, stage: str) -> str | None:
    """The env seat a stage used before the admin page could choose (None when screen-only)."""
    if stage in OPS_V4_STAGES:
        return None
    settings = _model_view(settings)
    if stage == "decision":
        return settings.brain_decision_model
    if stage == "workflow_vision":
        return settings.brain_workflow_vision_model
    if stage == "relations_second":
        return settings.brain_second_relations_model
    if stage == "message_function":
        return settings.brain_message_function_model
    if stage == "vision":
        return settings.brain_vision_model
    if stage == "embed":
        return settings.brain_embed_model
    if stage in {
        "answer",
        "answer_global",
        "interview_helper",
        "converse",
        "interview_clarify",
    }:
        # The interview composer (#604) and Muse Ember sub-seats share the chat default.
        return settings.brain_chat_model or settings.brain_frontier_model
    if stage == "grade":
        return settings.brain_eval_model or settings.brain_frontier_model
    if stage in ("flat", "private_talk"):
        return settings.brain_flat_model or settings.brain_frontier_model
    if stage == "relations_messages":
        return settings.brain_message_relations_model or settings.brain_frontier_model
    if stage == "intake_gate":
        return (
            settings.brain_intake_gate_model
            or settings.brain_message_relations_model
            or settings.brain_frontier_model
        )
    if stage == "contradictions":
        return settings.brain_contradictions_model or settings.brain_frontier_model
    return settings.brain_frontier_model


def _resolve_stage(
    settings: Settings, stage: str, seats: dict[str, str]
) -> tuple[str | None, str]:
    """Return ``(model, source)`` for ``stage``, keeping stage_model and seat_report aligned."""
    if stage not in STAGES:
        raise ValueError(f"unknown model stage {stage!r}")
    if screen_only(settings):
        model = seats.get(stage) or (seats.get("resolve") if stage == "resolve_match" else None)
        return (model, "page") if model else (None, "env")
    if stage in OPS_V4_STAGES:
        return None, "env"
    if stage == "relations_messages":
        if seats.get("relations_messages"):
            return seats["relations_messages"], "page"
        if settings.brain_message_relations_model:
            return settings.brain_message_relations_model, "env"
        if seats.get("relations"):
            return seats["relations"], "page"
        return settings.brain_frontier_model, "env"
    if stage == "intake_gate":
        if seats.get("intake_gate"):
            return seats["intake_gate"], "page"
        if settings.brain_intake_gate_model:
            return settings.brain_intake_gate_model, "env"
        if seats.get("relations_messages"):
            return seats["relations_messages"], "page"
        if settings.brain_message_relations_model:
            return settings.brain_message_relations_model, "env"
        return settings.brain_frontier_model, "env"
    if stage in {"answer_global", "interview_helper"}:
        if seats.get(stage):
            return seats[stage], "page"
        if seats.get("answer"):
            return seats["answer"], "page"
        return env_model(settings, stage), "env"
    if stage == "resolve_match" and not seats.get(stage):
        # Empty: names are matched by the model that describes them, as before.
        return _resolve_stage(settings, "resolve", seats)
    if stage == "interview_clarify":
        if seats.get("interview_clarify"):
            return seats["interview_clarify"], "page"
        if seats.get("converse"):
            return seats["converse"], "page"
        return env_model(settings, stage), "env"
    if seats.get(stage):
        return seats[stage], "page"
    return env_model(settings, stage), "env"


def stage_model(settings: Settings, stage: str) -> str | None:
    """The model a stage should call: POP Admin shared seat, else local page seat, else env seat."""
    model = seat_model(settings, stage)
    if not model and stage not in OPTIONAL_STAGES and (screen_only(settings) or stage in OPS_V4_STAGES):
        logger.error("POP Admin AI Settings has no model for stage %s", stage)
    return model


def seat_model(settings: Settings, stage: str) -> str | None:
    """``stage_model`` without its error log, for listing every stage."""
    if stage in OPS_V4_STAGES:
        return ops_seat_assignment(settings, stage)[0]
    return _resolve_stage(settings, stage, _effective_seats(settings))[0]


# Runner-ups are drawn from the blind stage and image-reading evaluations in
# evals/bakeoffs/muse-ember-1.1-2026-12.md,
# evals/bakeoffs/image-reading-2026-12-10/results.md, and
# evals/bakeoffs/company-map-model-stage-results.md.
_STAGE_RUNNER_UPS: dict[str, dict[str, str]] = {
    "relations_messages": {"gpt-6-luna": "meta-direct/muse-ember-1.1", "muse-ember-1.1": "openai-direct/gpt-6-luna"},
    "vision": {"gpt-6-luna": "anthropic-direct/claude-haiku-5-5", "claude-haiku-5-5": "meta-direct/muse-ember-1.1"},
    "flat": {"muse-ember-1.1": "z-ai/glm-5.3-flash", "glm-5.3-flash": "meta-direct/muse-ember-1.1"},
}
for _stage in ("resolve", "contradictions", "reports", "process", "recommend", "intake_gate", "grade"):
    _STAGE_RUNNER_UPS[_stage] = {"gpt-6-luna": "meta-direct/muse-ember-1.1", "muse-ember-1.1": "openai-direct/gpt-6-luna"}
# #768 C1 (coordinator, 2026-12-14): OpenAI direct is out of credit and Meta
# rate-limits resolve, so resolve falls back to gpt-5-nano on Straitly
# ($0.05/$0.40 per 1M, cheaper than both muse-ember and Luna).
_STAGE_RUNNER_UPS["resolve"] = {
    "gpt-6-luna": "meta-direct/muse-ember-1.1",
    "muse-ember-1.1": "straitly-direct/openai/gpt-5-nano",
}
# Owner, 2026-12-30 (Q208, Q215): Gemini Decision 2 matches names, DeepSeek 1214
# stands in for it, and Ember for DeepSeek.
_STAGE_RUNNER_UPS["resolve_match"] = {
    **_STAGE_RUNNER_UPS["resolve"],
    "google/gemini-decision-2": "openrouter/deepseek/deepseek-v4.1-flash-1214",
    "deepseek/deepseek-v4.1-flash-1214": "meta-direct/muse-ember-1.1",
}
for _stage in ("answer", "converse", "interview_clarify"):
    _STAGE_RUNNER_UPS[_stage] = {"claude-haiku-5-5": "meta-direct/muse-ember-1.1"}
for _stage in ("answer_global", "interview_helper"):
    _STAGE_RUNNER_UPS[_stage] = {"muse-ember-1.1": "anthropic-direct/claude-haiku-5-5"}
# Owner, 2026-12-30 (Q168): Drex checks an answer's sentences when the flat model
# cannot be reached. It only picks from a list, so rewriting keeps the backup above.
SUPPORT_CHECK_BACKUP = "nace/drex-max-v2.5"
_GENERIC_RUNNER_UPS = {
    "gpt-6-luna": "meta-direct/muse-ember-1.1",
    "muse-ember-1.1": "openai-direct/gpt-6-luna",
    "claude-haiku-5-5": "meta-direct/muse-ember-1.1",
    "glm-5.3-flash": "meta-direct/muse-ember-1.1",
}


def stage_fallback_model(
    settings: Settings,
    stage: str | None = None,
    *,
    primary_model: str | None = None,
    task_scopes: tuple[str, ...] = ("text",),
) -> str | None:
    """Return POP Admin's v4 fallback, or the first keyed runner-up for a legacy stage."""
    if stage in OPS_V4_STAGES:
        return ops_seat_assignment(settings, stage)[1]

    from brain.llm import _CLAUDE_VERSION_DOT, bare_model_id, has_provider_key  # noqa: PLC0415

    def _norm(model_name: str) -> str:
        return _CLAUDE_VERSION_DOT.sub("-", bare_model_id(model_name))

    _shared_ai_seats(settings)
    primary = _norm(primary_model or "")
    candidates: list[str] = []
    if stage:
        with _shared_lock:
            configured = _shared_stage_fallbacks.get(stage)
        if configured:
            candidates.append(configured)
        # Keys are matched normalized: "muse-ember-1.1" normalizes to
        # "muse-ember-1-1", so a raw lookup never found its runner-up.
        stage_table = {_norm(k): v for k, v in _STAGE_RUNNER_UPS.get(stage, {}).items()}
        if (candidate := stage_table.get(primary)):
            candidates.append(candidate)
    generic = {_norm(k): v for k, v in _GENERIC_RUNNER_UPS.items()}
    if primary == "gpt-6-luna" and any("vision" in scope for scope in task_scopes):
        candidates.append("anthropic-direct/claude-haiku-5-5")
    elif primary in generic:
        candidates.append(generic[primary])
    for candidate in candidates:
        if _norm(candidate) != primary and has_provider_key(candidate, settings):
            return candidate
    return None


def backup_for_moved_stage(
    settings: Settings, stage: str | None, blocked: str, used: str
) -> str | None:
    """The backup POP Admin names for a stage that a safety block moved to ``used``.

    Only POP Admin's own choice counts here, never a runner-up from code, and
    never the blocked model again (owner, 2026-12-25, Q135).
    """
    from brain.llm import _CLAUDE_VERSION_DOT, bare_model_id, has_provider_key  # noqa: PLC0415

    if not stage:
        return None
    _shared_ai_seats(settings)
    with _shared_lock:
        named = _shared_stage_fallbacks.get(stage)
    tried = {_CLAUDE_VERSION_DOT.sub("-", bare_model_id(m)) for m in (blocked, used)}
    if not named or _CLAUDE_VERSION_DOT.sub("-", bare_model_id(named)) in tried:
        return None
    return named if has_provider_key(named, settings) else None


def frontier_model(settings: Settings) -> str | None:
    """The general frontier model: env off the shared DB, else the screen's reports seat."""
    if screen_only(settings):
        return stage_model(settings, "reports")
    return settings.brain_frontier_model


CODEX_PREFIX = "codex-cli/"


def grade_api_model(model: str | None) -> str | None:
    """Resolve the API equivalent of a subscription-only grade seat."""
    if model and model.startswith(CODEX_PREFIX):
        return "openai/" + model.removeprefix(CODEX_PREFIX)
    return model


def message_relations_chosen(settings: Settings) -> bool:
    """Whether a dedicated message-relations seat or env model is configured (#607)."""
    return (
        "relations_messages" in _effective_seats(settings)
        or _model_view(settings).brain_message_relations_model is not None
    )


def seat_report(settings: Settings) -> dict[str, dict[str, Any]]:
    """Every stage's live model and whether the page or the env set it."""
    seats = _effective_seats(settings)
    report: dict[str, dict[str, Any]] = {}
    for stage in STAGES:
        model, source = _resolve_stage(settings, stage, seats)
        report[stage] = {
            "model": model,
            "source": source,
            "env_model": env_model(settings, stage),
        }
    return report


def set_seat(
    stage: str,
    model: str,
    updated_by: str | None,
    conn: psycopg.Connection | None = None,
) -> None:
    """Store the page's choice for one stage.

    With ``conn`` the write joins the caller's transaction (the caller commits
    and then calls ``clear_cache``); without it the seat commits on its own.
    """
    if stage not in LOCAL_STAGES:
        raise ValueError(f"unknown model stage {stage!r}")
    if conn is not None:
        _write_seat(conn, stage, model, updated_by)
        return
    with get_pool().connection() as own:
        _write_seat(own, stage, model, updated_by)
        own.commit()
    clear_cache()


def _write_seat(
    conn: psycopg.Connection, stage: str, model: str, updated_by: str | None
) -> None:
    conn.execute(
        "INSERT INTO cmap.model_seat (stage, model, updated_by) VALUES (%s, %s, %s) "
        "ON CONFLICT (stage) DO UPDATE SET model = EXCLUDED.model, "
        "updated_at = now(), updated_by = EXCLUDED.updated_by",
        (stage, model, updated_by),
    )
