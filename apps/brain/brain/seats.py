"""Per-stage model seats (Albert's direction 2026-11-03).

Each of the model-touching stages reads its model from
``cmap.model_seat`` when the admin model page has set one, else from the env
seat it always used (plan §11). Model ids still never appear in code: the
table holds whatever the admin picked, and the env stays the fallback.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from typing import Any

import psycopg
from psycopg import errors as pg_errors

from brain.config import Settings
from brain.db import get_pool
from brain.shared_ai_store import read_runtime_config

# Embedding dimensionality lock: pgvector columns / HNSW indexes require 1536 /
# BRAIN_EMBED_DIMS = 1024; do not change the embed stage output dimension casually.
_SHARED_CACHE_SECONDS = 3600.0
_SHARED_ERROR_RETRY_SECONDS = 60.0
_shared_cache: dict[str, str] = {}
_shared_provider_rules_cache: list[dict[str, Any]] | None = None
_shared_model_routes: dict[str, str] = {}
_shared_model_fallbacks: dict[str, str] = {}
_shared_cache_at = 0.0
_shared_next_attempt_at = 0.0
_shared_lock = threading.Lock()

STAGES = (
    "vision",
    "embed",
    "flat",
    "relations",
    "relations_messages",
    "resolve",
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
    except Exception:  # noqa: BLE001 - older shared database: keep prefix routing
        pass
    return payload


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
    global _shared_cache_at, _shared_next_attempt_at, _shared_provider_rules_cache
    backend = _shared_backend_config(settings)
    if backend is None:
        with _shared_lock:
            _shared_provider_rules_cache = []
        return {}
    shared_url, supa_url, supa_key = backend
    now = time.monotonic()
    with _shared_lock:
        if now < _shared_next_attempt_at and (now - _shared_cache_at < _SHARED_CACHE_SECONDS or _shared_next_attempt_at > 0):
            return dict(_shared_cache)
    try:
        payload = (
            read_runtime_config(shared_url) if shared_url
            else _fetch_shared_ai_payload(supa_url, supa_key)
        )
        assignments = payload.get("assignments")
        next_seats: dict[str, str] = {}
        if isinstance(assignments, list):
            for row in assignments:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("feature_key") or "").strip()
                model = str(row.get("primary_model") or "").strip()
                if key in STAGES and model:
                    next_seats[key] = model
        rules_payload = payload.get("provider_rules")
        provider_rules = (
            [dict(row) for row in rules_payload if isinstance(row, dict)]
            if isinstance(rules_payload, list)
            else None
        )
        complete_snapshot = isinstance(assignments, list) and provider_rules is not None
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
        with _shared_lock:
            if isinstance(routes_payload, list):
                _shared_model_routes.clear()
                _shared_model_routes.update(next_routes)
                _shared_model_fallbacks.clear()
                _shared_model_fallbacks.update(next_fallbacks)
            if isinstance(assignments, list):
                _shared_cache.clear()
                _shared_cache.update(next_seats)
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


def _effective_seats(settings: Settings) -> dict[str, str]:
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
    """The env seat a stage used before the admin page could choose."""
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
    if stage == "flat":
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
    model, _source = _resolve_stage(settings, stage, _effective_seats(settings))
    return model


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
        or settings.brain_message_relations_model is not None
    )


def flat_model_chosen(settings: Settings) -> bool:
    """Whether a POP Admin / page seat or ``BRAIN_FLAT_MODEL`` configures the flat model."""
    return "flat" in _effective_seats(settings) or settings.brain_flat_model is not None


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
    if stage not in STAGES:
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
