"""POP Admin Model Endpoints override provider routing (popcre/shared-db#7623)."""
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from brain import llm, seats
from brain.config import Settings
from brain.db import question_connections
from brain.llm import (
    ANTHROPIC_BASE_URL,
    OPENAI_BASE_URL,
    STRAITLY_BASE_URL,
    bare_model_id,
    resolve_provider,
    strip_provider_prefix,
)
from brain.llm_batch import is_openai_batch_model


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        brain_openai_api_key="openai-test",
        brain_straitly_api_key="straitly-test",
        brain_anthropic_api_key="anthropic-test",
    )


@pytest.fixture
def routes(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    table: dict[str, str] = {}
    monkeypatch.setattr(seats, "shared_model_routes", lambda _settings: dict(table))
    monkeypatch.setattr("brain.config.get_settings", _settings)
    return table


def test_bare_model_id() -> None:
    assert bare_model_id("openai/gpt-6-luna") == "gpt-6-luna"
    assert bare_model_id("openai-direct/gpt-6-luna") == "gpt-6-luna"
    assert bare_model_id("straitly-direct/gpt-6-luna") == "gpt-6-luna"


@pytest.mark.parametrize("model", ["openai/gpt-6-luna", "openai-direct/gpt-6-luna", "gpt-6-luna"])
def test_portal_straitly_route_wins(routes: dict[str, str], model: str) -> None:
    routes["gpt-6-luna"] = "straitly-direct"
    base, key = resolve_provider(model, _settings())
    assert (base, key) == (STRAITLY_BASE_URL, "straitly-test")
    assert strip_provider_prefix(model, base) == "gpt-6-luna"
    assert not is_openai_batch_model(model)


@pytest.mark.parametrize("model", ["openai/gpt-6-luna", "anthropic/claude-haiku-5.5"])
def test_direct_first_then_straitly(routes: dict[str, str], model: str) -> None:
    chain = llm.provider_chain(model, _settings())
    assert chain[0][0] in (OPENAI_BASE_URL, ANTHROPIC_BASE_URL)
    assert chain[-1] == (STRAITLY_BASE_URL, "straitly-test")
    assert len(chain) == 2


def test_luna_stays_batch_eligible_by_default(routes: dict[str, str]) -> None:
    assert is_openai_batch_model("openai/gpt-6-luna")


def test_no_portal_route_keeps_other_models_on_prefix_routing(routes: dict[str, str]) -> None:
    assert resolve_provider("openai/gpt-6", _settings())[0] == OPENAI_BASE_URL
    assert is_openai_batch_model("openai/gpt-6")


def test_portal_route_can_send_a_model_elsewhere(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    routes["claude-opus-5-5"] = "anthropic-direct"

    def post(url: str, *, headers: dict, json: dict, timeout: float) -> httpx.Response:
        assert url == f"{ANTHROPIC_BASE_URL}/chat/completions"
        assert headers["Authorization"] == "Bearer anthropic-test"
        assert json["model"] == "claude-opus-5-5"
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm, "log_openrouter_call", lambda **_: None)
    llm.post_chat_with_rescue(
        {"model": "openrouter/claude-opus-5-5", "messages": []},
        stage=None,
        settings=_settings(),
        timeout=1.0,
        error_cls=RuntimeError,
        label="portal route test",
    )
    routes["gpt-6"] = "openai-direct"
    assert is_openai_batch_model("openai/gpt-6")


@pytest.mark.parametrize("prefix", ["meta-direct/", "meta-model-api/"])
def test_portal_route_overrides_meta_prefix(routes: dict[str, str], prefix: str) -> None:
    routes["muse-ember-1.1"] = "straitly-direct"
    model = f"{prefix}muse-ember-1.1"
    assert resolve_provider(model, _settings()) == (STRAITLY_BASE_URL, "straitly-test")
    assert strip_provider_prefix(model, STRAITLY_BASE_URL) == "muse-ember-1.1"


@pytest.mark.parametrize(
    ("publisher", "model_id"),
    [("deepseek", "deepseek-v4.1-flash"), ("qwen", "qwen3.8-flash"), ("meta-llama", "muse-spark-1.3")],
)
def test_portal_route_matches_publisher_namespaces(
    routes: dict[str, str], publisher: str, model_id: str
) -> None:
    routes[model_id] = "openrouter"
    model = f"{publisher}/{model_id}"
    assert resolve_provider(model, _settings())[0] == llm.OPENROUTER_BASE_URL
    assert strip_provider_prefix(model, llm.OPENROUTER_BASE_URL) == model


def test_portal_google_direct_route_raises(routes: dict[str, str]) -> None:
    routes["gemini-3.8-flash"] = "google-direct"
    with pytest.raises(ValueError, match="Unsupported POP Admin endpoint 'google-direct'"):
        resolve_provider("google/gemini-3.8-flash", _settings())



def test_straitly_gets_plain_claude_names() -> None:
    assert strip_provider_prefix("anthropic/claude-haiku-5.5", STRAITLY_BASE_URL) == "claude-haiku-5-5"
    assert strip_provider_prefix("openai/gpt-6-luna", STRAITLY_BASE_URL) == "gpt-6-luna"


def test_portal_fallback_endpoint_drives_chain(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """popcre/shared-db#7649: POP Admin's fallback decides the second hop."""
    fallbacks: dict[str, str] = {}
    monkeypatch.setattr(seats, "shared_model_fallbacks", lambda _settings: dict(fallbacks))
    routes["claude-haiku-5-5"] = "anthropic-direct"
    assert llm.provider_chain("anthropic/claude-haiku-5.5", _settings()) == [
        (ANTHROPIC_BASE_URL, "anthropic-test")]
    fallbacks["claude-haiku-5-5"] = "straitly-direct"
    assert llm.provider_chain("anthropic/claude-haiku-5.5", _settings()) == [
        (ANTHROPIC_BASE_URL, "anthropic-test"), (STRAITLY_BASE_URL, "straitly-test")]


def test_background_anthropic_never_falls_back_to_straitly(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Owner ruling 2026-12-11: Haiku batch stays on Anthropic direct."""
    monkeypatch.setattr(llm, "is_background", lambda: True)
    assert llm.provider_chain("anthropic/claude-haiku-5.5", _settings()) == [
        (ANTHROPIC_BASE_URL, "anthropic-test")]


def test_background_opus_keeps_its_backup(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1372: the direct-only batch ruling covers Haiku, not every Claude model."""
    monkeypatch.setattr(llm, "is_background", lambda: True)
    assert llm.provider_chain("anthropic/claude-opus-5.5", _settings()) == [
        (ANTHROPIC_BASE_URL, "anthropic-test"), (STRAITLY_BASE_URL, "straitly-test")]


@pytest.mark.parametrize("fallback", ["", "openrouter"])
def test_portal_decides_glm_fallback_once(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch, fallback: str,
) -> None:
    """#1370, #1372: no OpenRouter hop unless chosen, and never two."""
    monkeypatch.setattr(seats, "shared_model_fallbacks", lambda _s: {"glm-5.3": fallback})
    routes["glm-5.3"] = "zai-coding"
    settings = Settings(_env_file=None, brain_glm_api_key="glm", openrouter_api_key="router")
    chain = [base for base, _key in llm.provider_chain("z-ai/glm-5.3", settings)]
    assert chain == [llm.GLM_BASE_URL] + ([llm.OPENROUTER_BASE_URL] if fallback else [])


def test_dashed_request_matches_dotted_route(routes: dict[str, str]) -> None:
    routes["claude-opus-5.5"] = "straitly-direct"
    assert resolve_provider("anthropic/claude-opus-5-5", _settings())[0] == STRAITLY_BASE_URL


def test_openrouter_own_ids_keep_their_prefix() -> None:
    strip = strip_provider_prefix
    assert strip("openrouter/auto", llm.OPENROUTER_BASE_URL) == "openrouter/auto"
    assert strip("openrouter/z-ai/glm-5.3", llm.OPENROUTER_BASE_URL) == "z-ai/glm-5.3"


def test_muse_ember_goes_on_through_openrouter_when_meta_refuses(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Q135 (December 25, 2026): Meta, then the same model on a host that keeps no text."""
    from brain import provider_registry, route_guard, seats

    routes["muse-ember-1.1"] = "meta-direct"
    monkeypatch.setattr(seats, "shared_model_fallbacks", lambda _s: {"muse-ember-1.1": "openrouter"})
    # Even without the list of such hosts the call must ask for one.
    monkeypatch.setattr(provider_registry, "zero_retention_models", frozenset)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: None)
    reported: list[tuple[str, str | None]] = []
    monkeypatch.setattr(
        route_guard, "report_billing_refusal",
        lambda provider, _exc, _s, *, fallback_model=None: reported.append((provider, fallback_model)),
    )
    monkeypatch.setattr(route_guard, "billing_recovered", lambda _p: None)
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(llm, "log_openrouter_call", lambda **_kw: None)
    sent: list[tuple[str, dict[str, Any]]] = []

    def post(url: str, *, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        sent.append((url, json))
        if url.startswith(llm.META_BASE_URL):
            return httpx.Response(402, json={"error": {"code": "billing_not_configured", "message": "Billing."}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    settings = Settings(openrouter_api_key="router", brain_meta_api_key="meta", straitly_api_key="s")
    for _ in range(2):
        body = llm.post_chat_with_rescue(
            {"model": "meta-direct/muse-ember-1.1", "messages": [], "max_tokens": 4000},
            settings=settings, stage="relations_messages", timeout=1, error_cls=RuntimeError, label="t",
        )
        assert llm.message_content(body) == "ok"
    urls = [url for url, _body in sent]
    assert [u.startswith(llm.META_BASE_URL) for u in urls] == [True, False, False], "Meta is asked once"
    out = sent[1][1]
    assert out["model"] == "meta/muse-ember-1.1"
    assert out["provider"]["zdr"] is True
    assert out["reasoning"] == {"effort": "low"} and out["max_tokens"] == 16000
    assert reported == [("meta", "the same model through openrouter")]


def test_decisions_leave_the_last_dollars_to_new_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    """#520: only near the stop, only while Meta refuses every key, never by guess."""
    settings = Settings(
        brain_muse_openrouter_daily_stop_usd=36, brain_muse_openrouter_reserve_usd=6)
    monkeypatch.setattr(llm, "meta_api_key", lambda _s: "one")
    monkeypatch.setattr(llm, "meta_backup_api_key", lambda _s: "two")
    monkeypatch.setattr(llm, "_credit_out_until", {})
    spent: dict[str, Any] = {"usd": 30.0}
    monkeypatch.setattr(llm.ai_cost, "muse_openrouter_today", lambda: spent["usd"])
    assert not llm.decisions_wait_for_midnight(settings), "Meta may still answer"
    llm.trip_credit_breaker(llm._account(llm.META_BASE_URL, "one", settings))
    assert not llm.decisions_wait_for_midnight(settings), "the second key may still answer"
    llm.trip_credit_breaker(llm._account(llm.META_BASE_URL, "two", settings))
    assert llm.decisions_wait_for_midnight(settings)
    spent["usd"] = 29.99
    assert not llm.decisions_wait_for_midnight(settings)
    spent["usd"] = None  # not readable
    assert not llm.decisions_wait_for_midnight(settings)


def test_old_work_that_asks_muse_waits_near_the_daily_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """#520: name matching took the dollars kept for new messages on 2026-12-26."""
    monkeypatch.setattr(llm, "openrouter_key_left", lambda _s: 90.0)
    near = {"stop": True}
    monkeypatch.setattr(llm, "decisions_wait_for_midnight", lambda _s: near["stop"])
    kinds, until = llm.kinds_waiting_for_money(Settings())
    assert {"decisions", "resolve", "contradictions"} <= set(kinds) <= set(llm.OLD_WORK_KINDS)
    assert not set(kinds) & {*llm.NEW_MESSAGE_KINDS, "communities", "interview_reply"}
    assert until is not None and until.hour == 0
    near["stop"] = False
    assert llm.kinds_waiting_for_money(Settings()) == ((), None)


def test_old_work_waits_at_the_daily_limit_for_all_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    """#520: whichever account pays; an empty setting changes nothing."""
    monkeypatch.setattr(llm, "openrouter_key_left", lambda _s: 90.0)
    monkeypatch.setattr(llm, "decisions_wait_for_midnight", lambda _s: False)
    spent = {"usd": 1000.0}
    allowed = {"usd": 0.0}
    monkeypatch.setattr(llm.ai_cost, "all_ai_today", lambda: spent["usd"])
    monkeypatch.setattr(llm.ai_cost, "allowed_today", lambda: allowed["usd"])
    monkeypatch.setenv("BRAIN_OLD_WORK_DAILY_LIMIT_USD", "")
    assert Settings().brain_old_work_daily_limit_usd is None
    assert llm.kinds_waiting_for_money(Settings()) == ((), None)
    limited = Settings(brain_old_work_daily_limit_usd=75)
    kinds, until = llm.kinds_waiting_for_money(limited)
    assert {"decisions", "resolve", "contradictions"} <= set(kinds) <= set(llm.OLD_WORK_KINDS)
    assert not set(kinds) & {*llm.NEW_MESSAGE_KINDS, "function_assign", "communities", "interview_reply"}
    assert until is not None and until.hour == 0
    allowed["usd"] = 1000.01  # an administrator let this day go on
    assert llm.kinds_waiting_for_money(limited) == ((), None)
    allowed["usd"] = 0.0
    spent["usd"] = 74.99
    assert llm.kinds_waiting_for_money(limited) == ((), None)


def test_bulk_work_leaves_the_keys_last_dollars_to_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1922: the provider's own number decides, whoever spent the rest."""
    settings = Settings(openrouter_api_key="k")
    monkeypatch.setattr(llm, "decisions_wait_for_midnight", lambda _s: False)
    clock = {"now": 1000.0}
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock["now"])
    asked: list[str] = []
    answer: dict[str, Any] = {}

    def get(url: str, **_kwargs: Any) -> httpx.Response:
        asked.append(url)
        return httpx.Response(answer["status"], json={"data": {"limit_remaining": answer["left"]}},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr(llm.httpx, "get", get)
    every = (*llm.OLD_WORK_KINDS, *llm.NEW_MESSAGE_KINDS)
    for status, left, waiting in (
        (200, 15.0, ()), (200, 14.99, llm.OLD_WORK_KINDS), (200, 5, llm.OLD_WORK_KINDS), (200, 4.99, every),
        (200, 0, every), (200, None, ()), (500, 0, ()),
    ):
        answer.update(status=status, left=left)
        monkeypatch.setattr(llm, "_key_left", None)
        kinds, until = llm.kinds_waiting_for_money(settings)
        assert kinds == waiting, (status, left)
        assert (until is not None) == bool(waiting)
        assert until is None or (until.utcoffset() == timedelta(0) and until.hour == 0 and until > datetime.now(UTC))
    asked.clear()
    llm.kinds_waiting_for_money(settings)
    assert asked == [], "asked once a minute, not at every claim"
    clock["now"] += llm.KEY_LEFT_SECONDS
    llm.kinds_waiting_for_money(settings)
    assert len(asked) == 1
    assert not {"interview_reply", "communities"} & set(every)


def test_muse_through_openrouter_stops_at_the_daily_amount(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import provider_registry, route_guard

    routes["muse-ember-1.1"] = "openrouter"
    monkeypatch.setattr(provider_registry, "zero_retention_models", frozenset)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: None)
    reported: list[str] = []
    recovered: list[str] = []
    monkeypatch.setattr(
        route_guard, "report_billing_refusal", lambda provider, *_a, **_k: reported.append(provider))
    monkeypatch.setattr(route_guard, "billing_recovered", recovered.append)
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(llm, "log_openrouter_call", lambda **_kw: None)
    sent: list[str] = []

    def post(_url: str, *, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        sent.append(json["model"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    spent = {"usd": 9.99}
    monkeypatch.setattr(llm.ai_cost, "muse_openrouter_today", lambda: spent["usd"])
    settings = Settings(openrouter_api_key="router", brain_muse_openrouter_daily_stop_usd=10)

    def call(model: str) -> Any:
        return llm.post_chat_with_rescue(
            {"model": model, "messages": []}, settings=settings, stage="relations_messages",
            timeout=1, error_cls=RuntimeError, label="t", _allow_model_fallback=False,
        )

    call("meta-direct/muse-ember-1.1")
    assert route_guard.MUSE_DAILY_STOP in recovered and not reported
    spent["usd"] = 10.0
    with pytest.raises(RuntimeError, match="today's stop") as stopped:
        call("meta-direct/muse-ember-1.1")
    assert llm.is_billing_refusal(stopped.value), "the job waits with its tries intact"
    assert reported == [route_guard.MUSE_DAILY_STOP]
    call("openrouter/z-ai/glm-5.3-flash")
    assert sent == ["meta/muse-ember-1.1", "z-ai/glm-5.3-flash"], "other models go on"
    recovered.clear()
    with question_connections():
        call("meta-direct/muse-ember-1.1")
    assert sent[-1] == "meta/muse-ember-1.1", "a person's question goes on"
    assert route_guard.MUSE_DAILY_STOP not in recovered, "and does not wake the waiting jobs"


@pytest.mark.parametrize("status", [401, 402])
def test_meta_keys_are_tried_before_openrouter(
    routes: dict[str, str], monkeypatch: pytest.MonkeyPatch, status: int,
) -> None:
    """Q135: both Meta keys, then OpenRouter."""
    from brain import provider_registry, route_guard

    routes["muse-ember-1.1"] = "meta-direct"
    monkeypatch.setattr(seats, "shared_model_fallbacks", lambda _s: {"muse-ember-1.1": "openrouter"})
    monkeypatch.setattr(llm, "meta_backup_api_key", lambda _s: "second")
    monkeypatch.setattr(llm, "_credit_out_until", {})
    monkeypatch.setattr(llm, "_credit_out_model", {})
    monkeypatch.setattr(provider_registry, "zero_retention_models", frozenset)
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: None)
    reported: list[str] = []
    monkeypatch.setattr(
        route_guard, "report_billing_refusal", lambda provider, *_a, **_k: reported.append(provider))
    monkeypatch.setattr(route_guard, "billing_recovered", lambda _p: None)
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(llm, "log_openrouter_call", lambda **_kw: None)
    monkeypatch.setattr(llm.ai_cost, "muse_openrouter_today", lambda: 0.0)
    refused = {"first"}
    sent: list[str] = []

    def post(url: str, *, headers: dict[str, str], **_kwargs: Any) -> httpx.Response:
        key = headers["Authorization"].removeprefix("Bearer ")
        sent.append(key)
        if key in refused:
            return httpx.Response(status, json={"error": {"message": "invalid_api_key or billing"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    settings = Settings(openrouter_api_key="router", brain_meta_api_key="first")

    def call() -> None:
        llm.post_chat_with_rescue(
            {"model": "meta-direct/muse-ember-1.1", "messages": []}, settings=settings,
            stage="relations_messages", timeout=1, error_cls=RuntimeError, label="t",
        )

    call()
    call()
    assert sent == ["first", "second", "second"], "a refused key is not asked again at once"
    assert reported == [], "nothing stopped, so nobody is alerted"
    refused.add("second")
    call()
    call()
    assert sent[3:] == ["second", "router", "router"]
    assert reported == ["meta"], "the owner hears of it either way"
