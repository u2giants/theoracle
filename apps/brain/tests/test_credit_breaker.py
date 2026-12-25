"""#768: an out-of-credit direct account is skipped for a while, then re-probed."""

from __future__ import annotations

import threading
from typing import Any

import httpx
import pytest

from brain import embed, llm, llm_batch, route_guard
from brain.config import Settings


class _Err(RuntimeError):
    pass


@pytest.mark.parametrize("fallback", [llm.STRAITLY_BASE_URL, llm.OPENROUTER_BASE_URL])
def test_out_of_credit_account_is_skipped_then_reprobed(
    monkeypatch: pytest.MonkeyPatch, fallback: str,
) -> None:
    monkeypatch.setattr(route_guard, "active_guard", lambda *_: None)
    calls: list[str] = []

    def _fake_post(payload: dict[str, Any], *, base_url: str, **kwargs: Any) -> Any:
        calls.append(base_url)
        if base_url == llm.OPENAI_BASE_URL:
            raise _Err("HTTP 429 credit_balance_exhausted: no credits remaining")
        return {"ok": True}

    monkeypatch.setattr(
        llm,
        "provider_chain",
        lambda model, settings: [
            (llm.OPENAI_BASE_URL, "k1"),
            (fallback, "k2"),
        ],
    )
    monkeypatch.setattr(llm, "_post_chat_to", _fake_post)
    monkeypatch.setattr(llm, "_credit_out_until", {})

    def _call() -> Any:
        return llm.post_chat_with_rescue(
            {"model": "openai/gpt-6-luna"},
            stage=None,
            settings=None,  # type: ignore[arg-type]
            timeout=1.0,
            error_cls=_Err,
            label="t",
        )

    assert _call() == {"ok": True}
    assert calls == [llm.OPENAI_BASE_URL, fallback]
    assert llm.credit_breaker_open(llm.OPENAI_BASE_URL)
    calls.clear()
    assert _call() == {"ok": True}
    assert calls == [fallback], "breaker skips the doomed direct call"
    llm._credit_out_until[llm.OPENAI_BASE_URL] = 0.0
    calls.clear()
    _call()
    assert calls[0] == llm.OPENAI_BASE_URL, "after the window it re-probes"


def test_straitly_calls_share_a_process_wide_cap() -> None:
    """#768: Straitly's plan allows 64 in flight; the brain never sends more."""
    assert llm.STRAITLY_MAX_IN_FLIGHT == 64
    assert llm._STRAITLY_SLOTS._value == 64  # type: ignore[attr-defined]


def test_queued_flex_skips_reservation_and_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm, "_credit_out_until", {})
    llm.trip_credit_breaker(llm.OPENAI_BASE_URL)
    monkeypatch.setattr(llm_batch.httpx, "post", lambda *a, **kw: pytest.fail("sent"))
    result = llm_batch._post_flex_response(
        "openai/gpt-6-luna",
        llm_batch.BatchItem(custom_id="queued", prompt="Return JSON."),
        api_key="test",
        base_url=llm.OPENAI_BASE_URL,
        parse=lambda _: {},
        timeout=1,
        reserve_flex=lambda _: pytest.fail("reserved"),
    )
    assert result.status == "error"
    assert result.error and llm.is_credit_exhausted(result.error)


def _straitly(timeout: float) -> Any:
    return llm._post_chat_to(
        {"model": "deepseek/x", "messages": []}, base_url=llm.STRAITLY_BASE_URL, api_key="k",
        settings=None, timeout=timeout, error_cls=_Err, label="t", task_scopes=("text",),  # type: ignore[arg-type]
    )


def test_straitly_wait_is_bounded_and_needs_a_free_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1692: no slot within the caller's timeout is a timeout, never a late send."""
    slots = threading.BoundedSemaphore(1)
    sent = threading.Event()

    def post(*_a: Any, **_k: Any) -> httpx.Response:
        sent.set()
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm, "_STRAITLY_SLOTS", slots)
    monkeypatch.setattr(llm.httpx, "post", post)
    slots.acquire()
    with pytest.raises(httpx.PoolTimeout):
        _straitly(0.05)
    assert not sent.is_set()
    waiter = threading.Thread(target=_straitly, args=(10.0,))
    waiter.start()
    assert not sent.wait(0.1)
    slots.release()
    assert sent.wait(5)
    waiter.join(5)
    assert slots.acquire(blocking=False), "the slot is given back"


def _refusing_meta(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Meta refuses over billing until ``ok``; no backup model is set."""
    state: dict[str, Any] = {"sent": 0, "ok": False, "recovered": [], "clock": 1000.0}

    def post(url: str, **_kwargs: Any) -> httpx.Response:
        assert url.startswith(llm.META_BASE_URL)
        state["sent"] += 1
        if state["ok"]:
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})
        return httpx.Response(402, json={"error": {"code": "billing_not_configured", "message": "Billing Issue."}})

    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(llm.time, "monotonic", lambda: state["clock"])
    monkeypatch.setattr(llm, "provider_chain", lambda *_a: [(llm.META_BASE_URL, "k")])
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: None)
    monkeypatch.setattr(route_guard, "report_billing_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(route_guard, "billing_recovered", state["recovered"].append)
    for name in ("_credit_out_until", "_credit_out_model"):
        monkeypatch.setattr(llm, name, {})
    monkeypatch.setattr(llm, "_credit_probing", set())

    def call() -> Any:
        return llm.post_chat_with_rescue(
            {"model": "meta-direct/muse-ember-1.1", "messages": []}, stage=None, settings=Settings(brain_meta_api_key="k"),
            timeout=1.0, error_cls=_Err, label="t", _allow_model_fallback=False,
        )

    state["call"] = call
    return state


def test_refusing_account_without_a_backup_gets_no_more_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-25: 5,654 calls went to a refusing account in 23 minutes."""
    meta = _refusing_meta(monkeypatch)
    for _ in range(5):
        with pytest.raises(_Err) as refused:
            meta["call"]()
        assert llm.is_billing_refusal(refused.value)
    assert meta["sent"] == 1
    assert "not sent" in str(refused.value)


def test_one_call_tests_the_account_while_the_rest_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    meta = _refusing_meta(monkeypatch)
    with pytest.raises(_Err):
        meta["call"]()
    meta["clock"] += llm.CREDIT_BREAKER_SECONDS + 1
    assert not llm.credit_calls_blocked(llm.META_BASE_URL), "the first caller tests it"
    assert llm.credit_calls_blocked(llm.META_BASE_URL), "the others wait for the answer"


def test_probe_reopens_the_account_without_a_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    meta = _refusing_meta(monkeypatch)
    with pytest.raises(_Err):
        meta["call"]()
    llm.probe_refusing_accounts(Settings(brain_meta_api_key="k"))
    assert meta["sent"] == 1, "not before the window has passed"
    meta["clock"] += llm.CREDIT_BREAKER_SECONDS + 1
    llm.probe_refusing_accounts(Settings(brain_meta_api_key="k"))
    llm.probe_refusing_accounts(Settings(brain_meta_api_key="k"))
    assert meta["sent"] == 2 and meta["recovered"] == [], "still refused: one call, still closed"
    with pytest.raises(_Err):
        meta["call"]()
    assert meta["sent"] == 2
    meta["ok"] = True
    meta["clock"] += llm.CREDIT_BREAKER_SECONDS + 1
    llm.probe_refusing_accounts(Settings(brain_meta_api_key="k"))
    assert meta["recovered"] == ["meta"]
    for _ in range(3):
        assert llm.message_content(meta["call"]()) == "OK"
    assert meta["sent"] == 6


def test_a_key_at_its_own_spending_limit_waits_and_sets_no_route_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-25: OpenRouter answered 403 at the key's daily limit; 3,249 jobs failed for good in 11 minutes."""
    text = "Key limit exceeded (daily limit). Manage it using https://openrouter.ai/workspaces/default/keys/x"
    reply = httpx.Response(403, json={"error": {"message": text, "code": 403}})
    assert llm.is_non_retryable_http_error(reply) == (False, None)
    refused = _Err(f"call failed: provider openrouter returned HTTP 403: {reply.text}")
    refused.http_status = 403  # type: ignore[attr-defined]
    assert llm.is_billing_refusal(refused)
    assert not llm.is_non_retryable_exception(refused)
    assert route_guard.is_guardable_rejection(refused) == (False, "")
    denied = httpx.Response(403, json={"error": {"message": "Forbidden", "code": 403}})
    assert llm.is_non_retryable_http_error(denied)[0], "any other 403 still fails at once"

    reported: list[str] = []
    monkeypatch.setattr(embed.httpx, "post", lambda *_a, **_k: reply)
    monkeypatch.setattr(embed, "log_openrouter_call", lambda **_k: None)
    monkeypatch.setattr(embed, "report_billing_refusal", lambda provider, *_a, **_k: reported.append(provider))
    with pytest.raises(embed.EmbedError) as failed:
        embed.embed_texts(["x"], Settings(openrouter_api_key="k", brain_embed_model="voyageai/x"))
    assert llm.is_billing_refusal(failed.value) and not llm.is_non_retryable_exception(failed.value)
    assert set(reported) == {"openrouter"}
