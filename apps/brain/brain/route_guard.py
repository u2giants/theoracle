"""Persistent provider rejection guards shared by every Brain worker thread."""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
_GUARD_CACHE_TTL = 30.0
_LOCK = threading.RLock()
_GUARD_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_CACHE_LOADED_AT = 0.0
# A billing refusal covers the provider's whole account. Its guard row only
# keeps the owner alert to one: the credit breaker picks the fallback and tries
# the account again every 5 minutes (#1922).
BILLING_REFUSAL = "billing_refusal"
BILLING_REALERT_HOURS = 6
_ROUTE_MARKERS = (
    "model_not_allowed_for_key", "model_not_found", "invalid_api_key", "key_revoked",
    "turned off for this api key",
)


def _norm_model(model: str) -> str:
    from brain.llm import _CLAUDE_VERSION_DOT, bare_model_id  # noqa: PLC0415

    return _CLAUDE_VERSION_DOT.sub("-", bare_model_id(model)).strip().lower()


def _key(stage: str, provider: str, model: str) -> tuple[str, str, str]:
    return stage, provider.strip().lower(), _norm_model(model)


def _error_info(exc: BaseException) -> tuple[str, int | None, str | None, str]:
    code = str(getattr(exc, "error_code", "") or "").lower() or None
    status = getattr(exc, "http_status", None) or getattr(exc, "status_code", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    request_id = getattr(exc, "request_id", None)
    return code or "", status, str(request_id)[:128] if request_id else None, str(exc)


def is_host_list_miss(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in ("no endpoints found", "no eligible host"))


def is_guardable_rejection(exc: BaseException) -> tuple[bool, str]:
    from brain.llm import _CONTENT_REFUSAL_RE, is_billing_refusal  # noqa: PLC0415

    code, status, _request_id, message = _error_info(exc)
    text = f"{code} {message}".lower()
    if status == 413 or "invalid_attachment" in text or "larger than the 10 mb" in text:
        return False, ""
    if is_billing_refusal(exc):
        return False, ""
    # An OpenRouter host-list miss says nothing about the next request's eligible hosts.
    if is_host_list_miss(exc):
        return False, ""
    if status == 429 or (status is not None and 500 <= status <= 599):
        return False, ""
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return False, ""
    if _CONTENT_REFUSAL_RE.search(text):
        return True, "content_refusal"
    if any(marker in text for marker in _ROUTE_MARKERS) or status in (401, 403, 404):
        return True, "route_disabled"
    return False, ""


def clear_cache() -> None:
    global _CACHE_LOADED_AT
    with _LOCK:
        _GUARD_CACHE.clear()
        _CACHE_LOADED_AT = 0.0


def _load_cache() -> None:
    global _CACHE_LOADED_AT
    now = time.monotonic()
    with _LOCK:
        if now - _CACHE_LOADED_AT < _GUARD_CACHE_TTL:
            return
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection(timeout=2) as conn:
            rows = conn.execute(
                "SELECT stage, provider, primary_model, fallback_model, reason, id::text "
                "FROM cmap.model_route_guard WHERE active"
            ).fetchall()
        loaded = {_key(row[0], row[1], row[2]): {
            "stage": row[0], "provider": row[1], "primary_model": row[2],
            "fallback_model": row[3], "reason": row[4], "id": row[5],
        } for row in rows}
        with _LOCK:
            _GUARD_CACHE.update(loaded)
            for key in list(_GUARD_CACHE):
                if key not in loaded:
                    del _GUARD_CACHE[key]
            _CACHE_LOADED_AT = now
    except Exception:  # noqa: BLE001 - offline operation retains in-memory guards
        logger.debug("route guard cache refresh unavailable", exc_info=True)
        with _LOCK:
            _CACHE_LOADED_AT = now


def active_guard(stage: str | None, provider: str, primary_model: str) -> dict[str, Any] | None:
    _load_cache()
    provider_key = provider.strip().lower()
    model_key = _norm_model(primary_model)
    with _LOCK:
        for guard_stage in ((stage or "").strip(), "*"):
            if guard_stage and (guard := _GUARD_CACHE.get((guard_stage, provider_key, model_key))):
                return dict(guard)
    return None


def _sanitize(message: str) -> str:
    text = re.sub(r"(?i)(bearer\s+)[^\s,;\"']+", r"\1[redacted]", message)
    text = re.sub(
        r'(?i)(["\']?(?:api[_ -]?key|token|secret)["\']?\s*[=:]\s*["\']?)[^"\'\s,;}\]]+',
        r"\1[redacted]",
        text,
    )
    text = re.sub(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{8,}\b", "[redacted key]", text)
    return text[:400]


def trip_rejection_guard(
    *, stage: str | None, label: str, provider: str, primary_model: str,
    fallback_model: str, reason: str, exc: BaseException, settings: Any,
    notify_async: bool = True,
) -> dict[str, Any]:
    global _CACHE_LOADED_AT
    if reason == BILLING_REFUSAL:
        guard_stage = BILLING_REFUSAL
    else:
        guard_stage = "*" if reason == "route_disabled" else (stage or label or "*")
    provider_lower = provider.strip().lower()
    norm_model = _norm_model(primary_model)
    key = (guard_stage, provider_lower, norm_model)
    code, status, request_id, message = _error_info(exc)
    cached = {
        "stage": guard_stage, "provider": provider_lower, "primary_model": norm_model,
        "fallback_model": fallback_model, "reason": reason,
    }
    with _LOCK:
        prior = _GUARD_CACHE.get(key)
        if prior:
            prior["hit_count"] = int(prior.get("hit_count", 1)) + 1
            cached.update(prior)
        _GUARD_CACHE[key] = cached
        _CACHE_LOADED_AT = time.monotonic()
    inserted = prior is None
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool(settings).connection(timeout=3) as conn:
            row = conn.execute(
                "INSERT INTO cmap.model_route_guard "
                "(stage, provider, primary_model, fallback_model, reason, error_code, "
                "http_status, request_id, error_message) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (stage, provider, primary_model) WHERE active DO UPDATE SET "
                "hit_count = cmap.model_route_guard.hit_count + 1 "
                "RETURNING id::text, (xmax = 0) AS inserted",
                (guard_stage, provider_lower, norm_model, fallback_model, reason, code or None,
                 status, request_id, _sanitize(message)),
            ).fetchone()
            with _LOCK:
                cached["id"] = row[0]
                _GUARD_CACHE[key] = dict(cached)
            # An alert that failed to send is tried again on the next refusal.
            resend = not row[1] and conn.execute(
                "UPDATE cmap.model_route_guard SET notify_error = NULL WHERE id = %s "
                "AND notified_at IS NULL AND notify_error IS NOT NULL RETURNING 1",
                (row[0],),
            ).fetchone()
            conn.commit()
        inserted = bool(row[1] or resend)
    except Exception:  # noqa: BLE001 - rejection must still fail over if persistence is unavailable
        logger.warning("could not persist model route guard for %s/%s", provider_lower, norm_model)
    snapshot = dict(cached, inserted=inserted)
    if inserted:
        task = lambda: notify_owner_of_guard(snapshot, exc, settings)  # noqa: E731
        if notify_async:
            threading.Thread(target=task, name="model-route-guard-notify", daemon=True).start()
        else:
            task()
    return snapshot


def report_billing_refusal(
    provider: str, exc: BaseException, settings: Any, *, fallback_model: str | None = None
) -> None:
    """Alert the owner once that ``provider`` refuses Oracle's calls over billing (#1922).

    Also when Meta refuses both keys themselves (Q135); the text then says so.

    OpenAI and Anthropic credit running out is routine (owner ruling
    2026-12-11), so those alert only when no fallback model takes the work.
    """
    if fallback_model and provider in ("openai", "anthropic"):
        return
    trip_rejection_guard(
        stage=None, label="", provider=provider, primary_model="*",
        fallback_model=fallback_model or "none", reason=BILLING_REFUSAL,
        exc=exc, settings=settings,
    )


def billing_recovered(provider: str) -> None:
    """Close ``provider``'s billing guard once a call succeeds again.

    Calls already in flight at the refusal can still succeed, so only a guard
    older than the credit breaker's window is closed.
    """
    from brain.llm import CREDIT_BREAKER_SECONDS  # noqa: PLC0415

    key = _key(BILLING_REFUSAL, provider, "*")
    with _LOCK:
        if key not in _GUARD_CACHE:
            return
    try:
        from brain.db import get_pool  # noqa: PLC0415

        with get_pool().connection(timeout=2) as conn:
            closed = conn.execute(
                "UPDATE cmap.model_route_guard SET active = false, cleared_at = now() "
                "WHERE active AND stage = %s AND provider = %s "
                "AND created_at < now() - make_interval(secs => %s) RETURNING 1",
                (BILLING_REFUSAL, key[1], CREDIT_BREAKER_SECONDS),
            ).fetchone()
            if closed:
                # Jobs that a refusal sent back need not wait out their delay.
                conn.execute(
                    "UPDATE cmap.job SET run_after = now(), payload = payload - 'billing_wait' "
                    "WHERE state = 'queued' AND payload ? 'billing_wait'"
                )
            conn.commit()
        if closed:
            with _LOCK:
                _GUARD_CACHE.pop(key, None)
            logger.warning("%s accepts Oracle's calls again; billing guard closed", provider)
    except Exception:  # noqa: BLE001 - bookkeeping never fails a good call
        logger.debug("could not close billing guard for %s", provider, exc_info=True)


# Not an account: today's spending stop on Muse models through OpenRouter (Q135).
MUSE_DAILY_STOP = "openrouter muse daily stop"


def stopped_stages(provider: str, settings: Any) -> list[str]:
    """Stages with no model left to call while ``provider`` refuses over billing.

    A moved stage can still use its POP Admin backup if a route is unguarded.
    """
    from brain import llm, seats  # noqa: PLC0415

    def open_routes(model: str) -> list[str]:
        return [
            name for url, key in llm.provider_chain(model, settings)
            if key and (name := llm.provider_name(url)) != provider and llm._account(url, key, settings) not in llm._credit_out_until
            and not (provider == MUSE_DAILY_STOP and name == "openrouter" and "muse-" in model.lower())
        ]

    def usable_backup(stage: str, model: str | None) -> bool:
        if not model:
            return False
        return any(active_guard(stage, route, model) is None for route in open_routes(model))

    stopped = []
    for stage in seats.STAGES:
        if stage in ("embed", "decision"):
            continue  # not chat calls: they have senders of their own
        model = seats.seat_model(settings, stage)
        if not model:
            continue
        routes = open_routes(model)
        guard = active_guard(stage, routes[0], model) if routes else None
        if routes and guard is None:
            continue
        backup = (
            guard["fallback_model"] if guard and guard["stage"] != "*"
            else seats.stage_fallback_model(settings, stage, primary_model=model)
        )
        if usable_backup(stage, backup):
            continue
        if backup and guard and guard["stage"] != "*":
            backup = seats.backup_for_moved_stage(settings, stage, model, backup)
            if usable_backup(stage, backup):
                continue
        stopped.append(stage)
    return stopped


def _billing_alert_text(
    guard: dict[str, Any], message: str, when: str, stopped: list[str] | None = None,
    *, key_refused: bool = False,
) -> str:
    fallback = guard["fallback_model"]
    now = "" if fallback == "none" else f"Oracle is using {fallback} meanwhile. "
    if stopped:
        names = ", ".join(stage.replace("_", " ") for stage in stopped)
        now += f"No fallback model is left for: {names}. That work is waiting."
    elif fallback == "none":
        now = "No fallback model is available, so this work is waiting."
    if guard["provider"] == MUSE_DAILY_STOP:
        return "\n".join([
            f"Oracle reached today's spending stop for Muse through OpenRouter. {now}",
            _sanitize(message), f"Time: {when}.", "It goes on by itself after midnight in New York.",
        ])
    if key_refused:
        return "\n".join([
            f"{guard['provider'].capitalize()} refuses our key. {now}",
            f"Error: {_sanitize(message)}", f"Time: {when}.",
            "Oracle tries the key again every 5 minutes and returns to it by itself once it is accepted.",
        ])
    return "\n".join([
        f"{guard['provider']} is refusing Oracle's calls because of billing. {now}",
        f"Error: {_sanitize(message)}", f"Time: {when}.",
        "Oracle tries the account again every 5 minutes and returns to it by itself once billing is fixed.",
    ])


def send_to_owner(text: str, settings: Any) -> None:
    """Send ``text`` to the owner through Oracle's Teams bot; raises when it did not go."""
    base = getattr(settings, "brain_web_base_url", None)
    token = getattr(settings, "brain_shared_token", None)
    if not base or not token:
        raise RuntimeError("Brain web URL or shared token is not configured")
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool(settings).connection(timeout=3) as conn:
        owner = conn.execute(
            "SELECT e.id::text, ei.auth_user_id::text, e.email "
            "FROM public.employees e JOIN public.employee_identities ei ON ei.employee_id=e.id "
            "WHERE e.is_admin=true AND e.disabled_at IS NULL "
            "ORDER BY (lower(e.email)='albert@popcre.com') DESC, e.created_at ASC LIMIT 1"
        ).fetchone()
    if not owner:
        raise RuntimeError("no active admin identity is available")
    response = httpx.post(
        f"{base.rstrip('/')}/api/teams/bot/proactive",
        json={"employee_id": owner[0], "text": text},
        headers={"x-brain-token": token, "x-user-id": owner[1]}, timeout=20.0,
    )
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"Teams proactive route returned HTTP {response.status_code}")


def notify_owner_of_guard(guard: dict[str, Any], exc: BaseException, settings: Any) -> bool:
    error: str | None = None
    try:
        from brain.db import get_pool  # noqa: PLC0415
        from brain.llm import is_billing_refusal  # noqa: PLC0415

        with get_pool(settings).connection(timeout=3) as conn:
            if guard["reason"] == BILLING_REFUSAL and conn.execute(
                "SELECT 1 FROM cmap.model_route_guard WHERE stage = %s AND provider = %s "
                "AND notified_at > now() - make_interval(hours => %s) LIMIT 1",
                (BILLING_REFUSAL, guard["provider"], BILLING_REALERT_HOURS),
            ).fetchone():
                # A flapping account does not alert every time. Recorded as an
                # error, so a lasting outage alerts once the window has passed.
                raise RuntimeError("the owner was alerted about this account recently")
        code, status, request_id, message = _error_info(exc)
        when = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %I:%M %p %Z")
        stage = "all stages" if guard["stage"] == "*" else guard["stage"]
        details = [f"Model route automatically moved for {stage}: {guard['primary_model']} ({guard['provider']}) to {guard['fallback_model']}.",
                   f"Reason: {guard['reason']}; error code: {code or 'unavailable'}; HTTP status: {status if status is not None else 'unavailable'}."]
        if request_id:
            details.append(f"Provider request_id: {request_id}.")
        details.extend([f"Error: {_sanitize(message)}", f"Time: {when}.",
                        f"Oracle will stay on {guard['fallback_model']} until this guard is cleared; it will not keep trying the rejected route."])
        text = "\n".join(details)
        if guard["reason"] == BILLING_REFUSAL:
            try:
                stopped = stopped_stages(guard["provider"], settings)
            except Exception as exc_stages:  # noqa: BLE001 - the alert goes out without the list
                logger.warning("could not list the stages %s stops: %s", guard["provider"], exc_stages)
                stopped = None
            text = _billing_alert_text(
                guard, message, when, stopped,
                key_refused=status in (401, 403) and not is_billing_refusal(exc),
            )
        send_to_owner(text, settings)
        with get_pool(settings).connection() as conn:
            conn.execute("UPDATE cmap.model_route_guard SET notified_at=now(), notify_error=NULL WHERE id=%s", (guard.get("id"),))
            conn.commit()
        return True
    except Exception as exc_notify:  # noqa: BLE001 - alerting never blocks failover
        error = str(exc_notify)[:400]
        logger.warning("model route guard owner notification failed: %s", error)
        if guard.get("id"):
            try:
                from brain.db import get_pool  # noqa: PLC0415

                with get_pool(settings).connection() as conn:
                    conn.execute("UPDATE cmap.model_route_guard SET notify_error=%s WHERE id=%s", (error, guard["id"]))
                    conn.commit()
            except Exception:  # noqa: BLE001
                logger.warning("could not record model route guard notification error")
        return False


def list_guards(conn: Any, *, include_cleared: bool = False) -> list[dict[str, Any]]:
    where = "" if include_cleared else "WHERE active"
    rows = conn.execute(
        "SELECT id::text, stage, provider, primary_model, fallback_model, reason, error_code, "
        "http_status, request_id, error_message, active, hit_count, notified_at, notify_error, "
        "created_at, cleared_at, cleared_by::text FROM cmap.model_route_guard "
        f"{where} ORDER BY created_at DESC"
    ).fetchall()
    names = ("id", "stage", "provider", "primary_model", "fallback_model", "reason", "error_code",
             "http_status", "request_id", "error_message", "active", "hit_count", "notified_at",
             "notify_error", "created_at", "cleared_at", "cleared_by")
    return [dict(zip(names, row, strict=True)) for row in rows]


def clear_guard(conn: Any, guard_id: str, cleared_by: str | None = None) -> dict[str, Any] | None:
    row = conn.execute(
        "UPDATE cmap.model_route_guard SET active=false, cleared_at=now(), cleared_by=%s "
        "WHERE id=%s AND active RETURNING id::text, stage, provider, primary_model, fallback_model, "
        "reason, error_code, http_status, request_id, error_message, active, hit_count, notified_at, "
        "notify_error, created_at, cleared_at, cleared_by::text",
        (cleared_by, guard_id),
    ).fetchone()
    if row:
        conn.commit()
        clear_cache()
        try:
            from brain import llm  # noqa: PLC0415

            prov = str(row[2]).strip().lower()
            model_norm = _norm_model(str(row[3]))
            with llm._route_lock:
                for k in list(llm._route_disabled_until):
                    if llm.provider_name(k[0]).lower() == prov and _norm_model(k[1]) == model_norm:
                        del llm._route_disabled_until[k]
        except Exception as exc:  # noqa: BLE001 - the saved block is already cleared
            logger.warning(
                "saved route block for %s / %s was cleared, but the one in memory may remain (%s)",
                row[2], row[3], type(exc).__name__,
            )
    if not row:
        return None
    names = ("id", "stage", "provider", "primary_model", "fallback_model", "reason", "error_code",
             "http_status", "request_id", "error_message", "active", "hit_count", "notified_at",
             "notify_error", "created_at", "cleared_at", "cleared_by")
    return dict(zip(names, row, strict=True))
