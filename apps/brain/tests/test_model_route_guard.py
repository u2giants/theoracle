"""Provider refusals latch qualified stage fallbacks until an admin clears them."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from brain import llm, route_guard
from brain.config import Settings

_real_notify_owner = route_guard.notify_owner_of_guard
EMBER = "meta-direct/muse-ember-1.1"
LUNA = "gpt-6-luna"


@pytest.fixture(autouse=True)
def _quiet_guard_notify() -> None:
    route_guard.clear_cache()
    llm._route_disabled_until.clear()


def _settings(**kwargs: Any) -> Settings:
    return Settings(
        straitly_api_key="straitly-key", brain_meta_api_key="meta-key",
        brain_anthropic_api_key="anthropic-key", brain_openai_api_key=None, **kwargs,
    )


def _success() -> httpx.Response:
    return httpx.Response(200, json={"id": "fallback", "choices": [{"message": {"content": "ok"}}]})


def test_content_refusal_is_persisted_latched_and_notifies_once(
    db: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_auth_user_id = "00000000-0000-4000-8000-0000000000c2"

    db.execute(
        "INSERT INTO public.employees (id,email,name,role,is_admin) VALUES "
        "('00000000-0000-4000-8000-0000000000c1','albert@popcre.com','Albert Hazan','Owner',true) "
        "ON CONFLICT (id) DO UPDATE SET email=excluded.email, is_admin=true, disabled_at=NULL"
    )
    db.execute(
        "INSERT INTO public.employee_identities (id,employee_id,auth_user_id) VALUES "
        "('00000000-0000-4000-8000-0000000000c3','00000000-0000-4000-8000-0000000000c1',%s) "
        "ON CONFLICT (id) DO UPDATE SET employee_id=excluded.employee_id, auth_user_id=excluded.auth_user_id",
        (admin_auth_user_id,),
    )
    db.commit()
    settings = _settings(brain_web_base_url="https://web.invalid", brain_shared_token="test-token")
    requests: list[dict[str, Any]] = []
    calls: list[str] = []

    class ImmediateThread:
        def __init__(self, *, target: Any, **_kwargs: Any) -> None:
            self.target = target

        def start(self) -> None:
            self.target()

    def post(url: str, **kwargs: Any) -> httpx.Response:
        if "teams/bot/proactive" in url:
            requests.append({"headers": kwargs["headers"], "json": kwargs["json"]})
            return httpx.Response(200)
        calls.append(url)
        if "straitly.ai" in url:
            return httpx.Response(400, json={"error": {"code": "content_refused", "message": "declined to respond", "request_id": "req-123"}})
        return _success()

    monkeypatch.setattr(route_guard.threading, "Thread", ImmediateThread)
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", _real_notify_owner)
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(route_guard.httpx, "post", post)
    for _ in range(2):
        result = llm.post_chat_with_rescue(
            {"model": LUNA, "messages": []}, settings=settings, timeout=1,
            error_cls=RuntimeError, label="relations messages", stage="relations_messages",
            fallback_model=EMBER,
        )
        assert result["model"] == EMBER
        # What counts as "answers now" follows the same guard.
        assert llm.model_now(settings, "relations_messages", LUNA) == EMBER
        assert llm.model_now(settings, "decisions", LUNA) == LUNA
    assert len([url for url in calls if "straitly.ai" in url]) == 1
    db.commit()
    rows = db.execute("SELECT stage, reason, request_id, hit_count, notified_at FROM cmap.model_route_guard").fetchall()
    assert rows[0][:4] == ("relations_messages", "content_refusal", "req-123", 1)
    assert rows[0][4] is not None
    assert len(requests) == 1
    assert requests[0]["headers"]["x-user-id"] == admin_auth_user_id
    assert requests[0]["json"]["employee_id"] == "00000000-0000-4000-8000-0000000000c1"
    assert "req-123" in requests[0]["json"]["text"]
    assert "content_refused" in requests[0]["json"]["text"]
    assert "declined to respond" in requests[0]["json"]["text"]
    assert "HTTP status: 400" in requests[0]["json"]["text"]


@pytest.mark.parametrize("refusal", [
    {"finish_reason": "content_filter", "message": {"content": None}},
    {"finish_reason": "stop", "message": {"content": None, "refusal": "I cannot help"}},
])
def test_http_200_refusals_trip_guard(
    db: Any, monkeypatch: pytest.MonkeyPatch, refusal: dict[str, Any],
) -> None:
    def post(url: str, **_kwargs: Any) -> httpx.Response:
        if "straitly.ai" in url:
            return httpx.Response(200, json={"id": "refusal-id", "choices": [refusal]})
        return _success()

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.post_chat_with_rescue(
        {"model": LUNA, "messages": []}, settings=_settings(), timeout=1,
        error_cls=RuntimeError, label="relations", stage="relations_messages", fallback_model=EMBER,
    )
    assert result["model"] == EMBER
    assert db.execute("SELECT reason, http_status FROM cmap.model_route_guard").fetchone() == ("content_refusal", 200)


def test_route_disabled_is_provider_wide_and_only_notifies_once(
    db: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    notifications: list[dict[str, Any]] = []

    class ImmediateThread:
        def __init__(self, *, target: Any, **_kwargs: Any) -> None:
            self.target = target

        def start(self) -> None:
            self.target()

    def post(url: str, **kwargs: Any) -> httpx.Response:
        if "teams/bot/proactive" in url:
            notifications.append(kwargs["json"])
            return httpx.Response(200)
        calls.append(url)
        if "straitly.ai" in url:
            return httpx.Response(403, json={"error": {"code": "model_not_allowed_for_key"}})
        return _success()

    monkeypatch.setattr(route_guard.threading, "Thread", ImmediateThread)
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", _real_notify_owner)
    monkeypatch.setattr(llm.httpx, "post", post)
    settings = _settings(brain_web_base_url="https://web.invalid", brain_shared_token="test-token")
    first = llm.post_chat_with_rescue(
        {"model": LUNA, "messages": []}, settings=settings, timeout=1,
        error_cls=RuntimeError, label="relations", stage="resolve", fallback_model=EMBER,
    )
    second = llm.post_chat_with_rescue(
        {"model": LUNA, "messages": []}, settings=settings, timeout=1,
        error_cls=RuntimeError, label="vision", stage="vision", fallback_model="anthropic-direct/claude-haiku-5-5",
    )
    assert first["model"] == EMBER
    assert second["model"] == "anthropic-direct/claude-haiku-5-5"
    assert len([url for url in calls if "straitly.ai" in url]) == 1
    assert len(notifications) == 1
    row = db.execute("SELECT stage, hit_count FROM cmap.model_route_guard").fetchone()
    assert row == ("*", 1)


@pytest.mark.parametrize(("status", "code"), [(429, "rate_limit_exceeded"), (413, "invalid_attachment")])
def test_rate_limit_and_oversized_attachment_do_not_guard(
    db: Any, monkeypatch: pytest.MonkeyPatch, status: int, code: str,
) -> None:
    monkeypatch.setattr(llm, "RATE_LIMIT_RETRIES", 0)
    monkeypatch.setattr(llm, "_post_with_rate_limit_backoff", lambda send, **_kw: send())

    def post(url: str, **_kwargs: Any) -> httpx.Response:
        if "straitly.ai" in url:
            return httpx.Response(status, json={"error": {"code": code}})
        return _success()

    monkeypatch.setattr(llm.httpx, "post", post)
    call = lambda: llm.post_chat_with_rescue(  # noqa: E731
        {"model": LUNA, "messages": []}, settings=_settings(), timeout=1,
        error_cls=RuntimeError, label="relations", stage="resolve", fallback_model=EMBER,
    )
    if status == 413:
        with pytest.raises(RuntimeError):
            call()
    else:
        call()
    assert db.execute("SELECT count(*) FROM cmap.model_route_guard").fetchone()[0] == 0


def test_guard_reloads_from_database_and_admin_can_clear(
    client: Any, db: Any, admin_headers: dict[str, str], user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exc = llm.mark_non_retryable(RuntimeError("content_refused"), error_code="content_refused", status_code=400)
    guard = route_guard.trip_rejection_guard(
        stage="resolve", label="resolve", provider="straitly", primary_model=LUNA,
        fallback_model=EMBER, reason="content_refusal", exc=exc, settings=_settings(), notify_async=False,
    )
    route_guard.clear_cache()
    assert route_guard.active_guard("resolve", "STRAITLY", LUNA)["fallback_model"] == EMBER
    assert client.get("/models/route-guards", headers=admin_headers).json()["guards"]
    response = client.post(f"/models/route-guards/{guard['id']}/clear", headers=user_headers)
    assert response.status_code == 403
    response = client.post(f"/models/route-guards/{guard['id']}/clear", headers=admin_headers)
    assert response.status_code == 200
    assert route_guard.active_guard("resolve", "straitly", LUNA) is None
    assert client.post(f"/models/route-guards/{guard['id']}/clear", headers=admin_headers).status_code == 404


def test_teams_failure_does_not_block_failover_and_is_recorded(
    db: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_auth_user_id = "00000000-0000-4000-8000-0000000000a5"
    db.execute(
        "INSERT INTO public.employee_identities (id,employee_id,auth_user_id) VALUES "
        "('00000000-0000-4000-8000-0000000000a4','00000000-0000-4000-8000-0000000000a1',%s) "
        "ON CONFLICT (id) DO UPDATE SET employee_id=excluded.employee_id, auth_user_id=excluded.auth_user_id",
        (admin_auth_user_id,),
    )
    db.commit()
    settings = _settings(brain_web_base_url="https://web.invalid", brain_shared_token="test-token")
    monkeypatch.setattr(route_guard.threading, "Thread", lambda *, target, **_kw: type("T", (), {"start": lambda self: target()})())

    def provider_post(url: str, **_kwargs: Any) -> httpx.Response:
        if "teams/bot/proactive" in url:
            return httpx.Response(500)
        if "straitly.ai" in url:
            return httpx.Response(400, json={"error": {"code": "content_refused"}})
        return _success()

    monkeypatch.setattr(llm.httpx, "post", provider_post)
    result = llm.post_chat_with_rescue(
        {"model": LUNA, "messages": []}, settings=settings, timeout=1,
        error_cls=RuntimeError, label="resolve", stage="resolve", fallback_model=EMBER,
    )
    assert result["model"] == EMBER
    db.commit()
    assert "HTTP 500" in db.execute("SELECT notify_error FROM cmap.model_route_guard").fetchone()[0]


def test_sanitize_redacts_quoted_json_credentials() -> None:
    raw = '{"error":{"api_key":"secret123","token": "tok_abc","message":"Bearer supersecret"}}'
    cleaned = route_guard._sanitize(raw)
    assert "secret123" not in cleaned
    assert "tok_abc" not in cleaned
    assert "supersecret" not in cleaned


def test_guarded_fallback_does_not_call_guarded_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", lambda *_a, **_kw: False)
    settings = Settings(straitly_api_key="straitly-key", brain_meta_api_key="meta-key")
    route_guard.trip_rejection_guard(
        stage="resolve", label="resolve", provider="meta",
        primary_model=EMBER, fallback_model=LUNA, reason="content_refusal",
        exc=RuntimeError("content_refused"), settings=settings, notify_async=False,
    )
    route_guard.trip_rejection_guard(
        stage="resolve", label="resolve", provider="straitly",
        primary_model=LUNA, fallback_model=EMBER, reason="content_refusal",
        exc=RuntimeError("content_refused"), settings=settings, notify_async=False,
    )
    monkeypatch.setattr(llm.httpx, "post", lambda url, **_k: called.append(url) or _success())
    with pytest.raises(RuntimeError, match="route guard active") as caught:
        llm.post_chat_with_rescue(
            {"model": LUNA, "messages": []}, settings=settings, timeout=1,
            error_cls=RuntimeError, label="resolve", stage="resolve", fallback_model=EMBER,
        )
    assert llm.is_non_retryable_exception(caught.value)
    assert called == []


@pytest.fixture()
def billing(db: Any, monkeypatch: pytest.MonkeyPatch):
    """Meta refuses every call over billing; Teams alerts are captured."""
    db.execute(
        "INSERT INTO public.employees (id,email,name,role,is_admin) VALUES "
        "('00000000-0000-4000-8000-0000000000c1','albert@popcre.com','Albert Hazan','Owner',true) "
        "ON CONFLICT (id) DO UPDATE SET email=excluded.email, is_admin=true, disabled_at=NULL"
    )
    db.execute(
        "INSERT INTO public.employee_identities (id,employee_id,auth_user_id) VALUES "
        "('00000000-0000-4000-8000-0000000000c3','00000000-0000-4000-8000-0000000000c1',"
        "'00000000-0000-4000-8000-0000000000c2') ON CONFLICT (id) DO NOTHING"
    )
    db.commit()
    state: dict[str, Any] = {"alerts": [], "meta": 0, "teams_status": 200, "meta_ok": False}

    def post(url: str, **kwargs: Any) -> httpx.Response:
        if "teams/bot/proactive" in url:
            state["alerts"].append(kwargs["json"]["text"])
            return httpx.Response(state["teams_status"])
        if url.startswith(llm.META_BASE_URL):
            state["meta"] += 1
            if not state["meta_ok"]:
                return httpx.Response(402, json={"error": {
                    "code": "billing_not_configured", "message": "Billing is not configured for this team.",
                }})
        return _success()

    monkeypatch.setattr(route_guard.threading, "Thread", lambda *, target, **_kw: type("T", (), {"start": lambda self: target()})())
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", _real_notify_owner)
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm, "_credit_out_until", {})

    def call(fallback: str | None = LUNA) -> dict[str, Any]:
        return llm.post_chat_with_rescue(
            {"model": EMBER, "messages": []},
            settings=_settings(brain_web_base_url="https://web.invalid", brain_shared_token="test-token"),
            timeout=1, error_cls=RuntimeError, label="flat", stage="flat", fallback_model=fallback,
        )

    state["call"] = call
    return state


def _billing_rows(db: Any) -> list[tuple[Any, ...]]:
    db.commit()
    return db.execute(
        "SELECT provider, active, notified_at IS NOT NULL FROM cmap.model_route_guard "
        "WHERE reason = 'billing_refusal'"
    ).fetchall()


def test_billing_refusal_uses_the_fallback_and_alerts_once(db: Any, billing: dict[str, Any]) -> None:
    """#1922: Meta refused every call for four days and nobody was told."""
    for _ in range(3):
        assert billing["call"]()["model"] == LUNA
    assert billing["meta"] == 1, "a refusing account is not asked again for 5 minutes"
    assert _billing_rows(db) == [("meta", True, True)]
    assert len(billing["alerts"]) == 1
    assert "meta is refusing" in billing["alerts"][0] and LUNA in billing["alerts"][0]


def test_billing_refusal_without_a_fallback_alerts_and_fails(db: Any, billing: dict[str, Any]) -> None:
    with pytest.raises(RuntimeError, match="billing_not_configured"):
        billing["call"](None)
    assert _billing_rows(db) == [("meta", True, True)]
    assert "waiting" in billing["alerts"][0]


def test_a_refused_key_is_not_called_a_billing_problem(
    db: Any, billing: dict[str, Any]
) -> None:
    refused = RuntimeError("HTTP 401: Incorrect API key provided")
    refused.http_status = 401  # type: ignore[attr-defined]
    settings = _settings(brain_web_base_url="https://web.invalid", brain_shared_token="test-token")
    for _ in range(2):
        route_guard.report_billing_refusal(
            "meta", refused, settings, fallback_model="the same model through OpenRouter")
    [alert] = billing["alerts"]
    assert alert.startswith("Meta refuses our key. Oracle is using the same model through OpenRouter")
    assert "billing" not in alert and "credit" not in alert


def test_billing_alert_that_failed_is_sent_on_the_next_refusal(
    db: Any, billing: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    billing["teams_status"] = 500
    billing["call"]()
    assert _billing_rows(db) == [("meta", True, False)]
    billing["teams_status"] = 200
    monkeypatch.setattr(llm, "_credit_out_until", {})  # 5 minutes later
    billing["call"]()
    assert _billing_rows(db) == [("meta", True, True)]
    assert len(billing["alerts"]) == 2


def test_billing_guard_closes_itself_once_calls_succeed(
    db: Any, billing: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    billing["call"]()
    db.execute("UPDATE cmap.model_route_guard SET created_at = now() - interval '1 hour'")
    db.commit()
    billing["meta_ok"] = True
    monkeypatch.setattr(llm, "_credit_out_until", {})
    billing["call"]()
    assert billing["meta"] == 2
    assert _billing_rows(db) == [("meta", False, True)]


def test_second_outage_soon_after_the_first_alerts_once_the_window_passes(
    db: Any, billing: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    billing["call"]()
    db.execute("UPDATE cmap.model_route_guard SET active = false, cleared_at = now()")
    db.commit()
    route_guard.clear_cache()
    monkeypatch.setattr(llm, "_credit_out_until", {})
    billing["call"]()
    assert len(billing["alerts"]) == 1, "an account that flaps does not alert every time"
    db.execute("UPDATE cmap.model_route_guard SET notified_at = now() - interval '7 hours' WHERE NOT active")
    db.commit()
    monkeypatch.setattr(llm, "_credit_out_until", {})
    billing["call"]()
    assert len(billing["alerts"]) == 2


def test_embedding_success_closes_its_own_billing_guard(
    db: Any, billing: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain import embed

    settings = _settings(openrouter_api_key="or-key", brain_embed_model="test/embed")
    route_guard.report_billing_refusal("openrouter", RuntimeError("HTTP 402"), settings)
    db.execute("UPDATE cmap.model_route_guard SET created_at = now() - interval '1 hour'")
    db.commit()
    vector = [0.1] * settings.brain_embed_dims
    monkeypatch.setattr(
        embed.httpx, "post",
        lambda *_a, **_k: httpx.Response(200, json={"data": [{"index": 0, "embedding": vector}], "usage": {}}),
    )
    embed._post_embeddings(["text"], settings)
    assert [row[:2] for row in _billing_rows(db)] == [("openrouter", False)]


def test_routine_credit_exhaustion_with_a_fallback_stays_silent(db: Any, billing: dict[str, Any]) -> None:
    """Owner ruling 2026-12-11: OpenAI and Anthropic running out is normal."""
    exc = RuntimeError("insufficient_quota")
    for provider in ("openai", "anthropic"):
        route_guard.report_billing_refusal(provider, exc, _settings(), fallback_model=EMBER)
    assert _billing_rows(db) == [] and billing["alerts"] == []


class _SavedGuardCleared:
    """Fake connection: the saved block clears, and the RETURNING row is the guard's columns."""

    def execute(self, _sql: str, _params: Any = None) -> _SavedGuardCleared:
        return self

    def fetchone(self) -> tuple[Any, ...]:
        return (
            "guard-1", "*", "straitly", "gpt-6-luna", "fallback-model", "route_disabled",
            "model_not_found", 404, None, "synthetic error", False, 1, None, None, None, None, None,
        )

    def commit(self) -> None:
        return None


class _MemoryFailure:
    def __iter__(self) -> Any:
        raise RuntimeError("synthetic in-memory failure")


def test_clear_guard_reports_memory_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(llm, "_route_disabled_until", _MemoryFailure())
    with caplog.at_level(logging.WARNING):
        cleared = route_guard.clear_guard(_SavedGuardCleared(), "guard-1", "tester")
    assert cleared is not None and cleared["id"] == "guard-1"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "straitly" in message and "gpt-6-luna" in message
    assert "RuntimeError" in message and "may remain" in message


def _moved_resolve(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """December 25, 2026: resolve sits on Luna, a safety block moved it to Ember."""
    from brain import seats

    models = {"resolve": LUNA, "flat": EMBER, "reports": LUNA}
    monkeypatch.setattr(seats, "seat_model", lambda _s, stage: models.get(stage))
    monkeypatch.setattr(seats, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(llm, "_credit_out_until", {})
    monkeypatch.setattr(llm, "_credit_out_model", {})
    monkeypatch.setattr(llm, "_credit_probing", set())
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    guard = {"stage": "resolve", "provider": "straitly", "primary_model": "gpt-6-luna",
             "fallback_model": EMBER, "reason": "content_refusal", "id": "g"}
    monkeypatch.setattr(
        route_guard, "active_guard",
        lambda stage, provider, model: dict(guard) if (stage, provider) == ("resolve", "straitly") else None,
    )
    sent: list[str] = []

    def post(url: str, **_kwargs: Any) -> httpx.Response:
        sent.append(url)
        assert url.startswith(llm.META_BASE_URL), "the blocked route is never used again"
        return httpx.Response(402, json={"error": {"code": "billing_not_configured", "message": "Billing Issue."}})

    monkeypatch.setattr(llm.httpx, "post", post)
    return sent


def test_moved_stage_stops_on_a_billing_refusal_and_the_alert_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _moved_resolve(monkeypatch)
    settings = _settings(openrouter_api_key="router-key")
    texts: list[str] = []

    def alert(provider: str, exc: BaseException, cfg: Any, *, fallback_model: str | None = None) -> None:
        guard = {"provider": provider, "fallback_model": fallback_model or "none"}
        texts.append(route_guard._billing_alert_text(
            guard, str(exc), "now", route_guard.stopped_stages(provider, cfg)))

    monkeypatch.setattr(route_guard, "report_billing_refusal", alert)
    for _ in range(3):
        with pytest.raises(RuntimeError) as refused:
            llm.post_chat_with_rescue(
                {"model": LUNA, "messages": []}, settings=settings, timeout=1,
                error_cls=RuntimeError, label="t", stage="resolve",
            )
        assert llm.is_billing_refusal(refused.value), "the job keeps its tries"
    assert len(sent) == len(texts) == 1
    # flat has its own backup and reports still reaches Luna: only resolve stops.
    assert "No fallback model is left for: resolve." in texts[0]


def test_billing_alert_names_no_stage_when_every_stage_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _moved_resolve(monkeypatch)
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: None)
    assert route_guard.stopped_stages("meta", _settings(openrouter_api_key="router-key")) == []


def test_moved_stage_uses_the_backup_pop_admin_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import seats

    _moved_resolve(monkeypatch)
    monkeypatch.setattr(route_guard, "report_billing_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(route_guard, "billing_recovered", lambda _p: None)
    asked: list[str] = []

    def post(url: str, *, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        asked.append(json["model"])
        if url.startswith(llm.META_BASE_URL):
            return httpx.Response(402, json={"error": {"code": "billing_not_configured", "message": "Billing."}})
        return _success()

    monkeypatch.setattr(llm.httpx, "post", post)
    settings = _settings()

    def call() -> Any:
        return llm.post_chat_with_rescue(
            {"model": LUNA, "messages": []}, settings=settings, timeout=1,
            error_cls=RuntimeError, label="t", stage="resolve",
        )

    monkeypatch.setitem(seats._shared_stage_fallbacks, "resolve", LUNA)
    with pytest.raises(RuntimeError):
        call()  # the blocked model is never the way on
    monkeypatch.setitem(seats._shared_stage_fallbacks, "resolve", "anthropic-direct/claude-haiku-5-5")
    assert llm.message_content(call()) == "ok"
    assert asked == ["muse-ember-1.1", "claude-haiku-5-5"]
    assert "resolve" not in route_guard.stopped_stages("meta", settings)


def test_moved_stage_waits_when_meta_refuses_and_no_private_host_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import seats

    _moved_resolve(monkeypatch)
    monkeypatch.setattr(seats, "_shared_stage_fallbacks", {})
    monkeypatch.setattr(seats, "shared_model_routes", lambda _: {"muse-ember-1.1": "meta-direct"})
    monkeypatch.setattr(seats, "shared_model_fallbacks", lambda _: {"muse-ember-1.1": "openrouter"})
    monkeypatch.setattr(route_guard, "report_billing_refusal", lambda *_a, **_kw: None)
    monkeypatch.setattr(llm.ai_cost, "muse_openrouter_today", lambda: 0)
    monkeypatch.setattr(llm, "log_openrouter_call", lambda **_kw: None)
    monkeypatch.setattr("brain.provider_registry.zero_retention_models", frozenset)
    monkeypatch.setattr("brain.provider_registry.shared_provider_rules", lambda _: [])
    sent: list[str] = []

    def post(url: str, **_kwargs: Any) -> httpx.Response:
        sent.append(url.removesuffix("/chat/completions"))
        if url.startswith(llm.META_BASE_URL):
            return httpx.Response(402, json={"error": {"message": "Billing refused"}})
        return httpx.Response(404, json={"error": {"message": "No endpoints found matching your data policy"}})

    monkeypatch.setattr(llm.httpx, "post", post)
    for _ in range(2):  # also while Meta's billing refusal is cached
        with pytest.raises(RuntimeError) as refused:
            llm.post_chat_with_rescue(
                {"model": LUNA, "messages": []}, settings=_settings(openrouter_api_key="router-key"),
                timeout=1, error_cls=RuntimeError, label="t", stage="resolve",
            )
        assert llm.is_billing_refusal(refused.value)
        assert not llm.is_non_retryable_exception(refused.value)
    assert sent == [llm.META_BASE_URL, llm.OPENROUTER_BASE_URL, llm.OPENROUTER_BASE_URL]

    # A refused key is no money problem: the error shows instead of waiting for ever.
    llm.trip_credit_breaker(llm.META_BASE_URL, billing=False)
    with pytest.raises(RuntimeError) as shown:
        llm.post_chat_with_rescue(
            {"model": LUNA, "messages": []}, settings=_settings(openrouter_api_key="router-key"),
            timeout=1, error_cls=RuntimeError, label="t", stage="resolve",
        )
    assert not llm.is_billing_refusal(shown.value)


def test_billing_alert_excludes_guarded_backup_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import seats

    _moved_resolve(monkeypatch)
    monkeypatch.setattr(seats, "STAGES", ("flat",))
    monkeypatch.setattr(seats, "stage_fallback_model", lambda *_a, **_kw: LUNA)
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: {"stage": "*"})
    assert route_guard.stopped_stages("meta", _settings()) == ["flat"]
