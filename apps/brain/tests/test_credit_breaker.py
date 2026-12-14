"""#768: an out-of-credit direct account is skipped for a while, then re-probed."""

from __future__ import annotations

from typing import Any

import pytest

from brain import llm


class _Err(RuntimeError):
    pass


def test_out_of_credit_account_is_skipped_then_reprobed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
            (llm.STRAITLY_BASE_URL, "k2"),
        ],
    )
    monkeypatch.setattr(llm, "_post_chat_to", _fake_post)
    monkeypatch.setattr(llm, "_credit_out_until", {})

    def _call() -> Any:
        return llm.post_chat_with_rescue(
            {"model": "openai/gpt-6-luna"},
            settings=None,  # type: ignore[arg-type]
            timeout=1.0,
            error_cls=_Err,
            label="t",
        )

    assert _call() == {"ok": True}
    assert calls == [llm.OPENAI_BASE_URL, llm.STRAITLY_BASE_URL]
    assert llm.credit_breaker_open(llm.OPENAI_BASE_URL)
    calls.clear()
    assert _call() == {"ok": True}
    assert calls == [llm.STRAITLY_BASE_URL], "breaker skips the doomed direct call"
    llm._credit_out_until[llm.OPENAI_BASE_URL] = 0.0
    calls.clear()
    _call()
    assert calls[0] == llm.OPENAI_BASE_URL, "after the window it re-probes"


def test_straitly_calls_share_a_process_wide_cap() -> None:
    """#768: Straitly's plan allows 64 in flight; the brain never sends more."""
    assert llm.STRAITLY_MAX_IN_FLIGHT == 64
    assert llm._STRAITLY_SLOTS._value == 64  # type: ignore[attr-defined]
