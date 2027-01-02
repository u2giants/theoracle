"""Estimated dollars per AI call (#520 H5): recorded, priced, and never in the way."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from brain import ai_cost, llm, llm_batch
from brain.config import Settings
from brain.extract import decisions

LUNA = [
    {"tag": "openai/flex", "pricing": {"prompt": "0.00000005", "completion": "0.00000025"}},
    {"tag": "openai", "pricing": {
        "prompt": "0.0000001", "completion": "0.0000005", "input_cache_read": "0.00000001"}},
    {"tag": "openai/fast", "pricing": {"prompt": "0.0000002", "completion": "0.000001"}},
]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    ai_cost._totals.clear()
    ai_cost._prices.clear()
    monkeypatch.setattr(ai_cost, "_start_flusher", lambda: None)
    monkeypatch.setattr(ai_cost, "list_endpoints", lambda _key: LUNA)


def _reply(sent: int = 1000, received: int = 100, **usage: Any) -> dict[str, Any]:
    return {"usage": {"prompt_tokens": sent, "completion_tokens": received, **usage}}


def _record(data: Any, provider: str = "openai", **kwargs: Any) -> None:
    ai_cost.record(
        stage="flat", model="openai-direct/gpt-6-luna", provider=provider, data=data, **kwargs
    )


def _rows() -> list[tuple[Any, ...]]:
    return [ai_cost._settle(key, total) for key, total in ai_cost._totals.items()]


def test_concurrent_muse_calls_share_the_first_spending_read(monkeypatch: pytest.MonkeyPatch) -> None:
    reading, release = Event(), Event()
    pool = MagicMock()
    fetch = pool.connection.return_value.__enter__.return_value.execute.return_value.fetchone

    def read() -> tuple[float, float, float]:
        reading.set()
        assert release.wait(5)
        return (36.0, 80.0, 0.0)

    fetch.side_effect = read
    monkeypatch.setattr(ai_cost, "get_pool", lambda: pool)
    monkeypatch.setattr(ai_cost, "_spent", None)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(ai_cost.muse_openrouter_today)
        try:
            assert reading.wait(5)
            second = workers.submit(ai_cost.muse_openrouter_today)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.1)
        finally:
            release.set()
        assert first.result() == second.result() == 36.0
        assert ai_cost.all_ai_today() == 80.0
    fetch.assert_called_once()


def test_provider_figure_wins_over_the_list_price() -> None:
    _record(_reply(cost=0.25), provider="openrouter")
    ((*_, usd, unpriced),) = _rows()
    assert (usd, unpriced) == (0.25, 0)


def test_openrouter_own_key_adds_the_model_cost_to_its_fee() -> None:
    _record(
        _reply(cost=0.01, is_byok=True, cost_details={"upstream_inference_cost": 0.2}),
        provider="openrouter",
    )
    assert _rows()[0][8] == pytest.approx(0.21)


def test_list_price_is_the_standard_rate_with_cached_input_cheaper() -> None:
    _record(_reply(prompt_tokens_details={"cached_tokens": 400}))
    assert _rows()[0][8] == pytest.approx(600 * 1e-7 + 400 * 1e-8 + 100 * 5e-7)


@pytest.mark.parametrize("flex", [{"batch": True}, {}])
def test_batch_and_flex_cost_the_lower_rate(flex: dict[str, bool]) -> None:
    data = _reply() if flex else {**_reply(), "service_tier": "flex"}
    _record(data, **flex)
    assert _rows()[0][8] == pytest.approx(1000 * 5e-8 + 100 * 2.5e-7)


def test_batch_without_a_listed_batch_rate_is_half_price() -> None:
    price = ai_cost._pick_price(LUNA[1:], "openai", True)
    assert price == ai_cost._Price(5e-8, 5e-9, 2.5e-7)


def test_a_job_limit_uses_the_list_price_when_the_reply_has_no_figure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = [{"tag": "meta", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]
    asked: list[str] = []
    monkeypatch.setattr(ai_cost, "list_endpoints", lambda key: asked.append(key) or listed)
    direct = "meta-direct/muse-ember-1.1"
    assert ai_cost.reply_cost(_reply(), direct) == pytest.approx(0.0012)
    assert asked == ["meta/muse-ember-1.1"]
    assert ai_cost.reply_cost(_reply(cost=0.5), direct) == 0.5
    assert ai_cost.reply_cost({}, direct) is None


def test_a_call_with_no_known_price_is_counted_apart_never_as_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def offline(_key: str) -> list[Any]:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(ai_cost, "list_endpoints", offline)
    _record(_reply())
    _record({"id": "no usage at all"})
    ((*_, calls, _sent, _cached, _received, usd, unpriced),) = _rows()
    assert (calls, usd, unpriced) == (2, 0.0, 2)


@pytest.mark.parametrize(
    ("model", "provider", "expected"),
    [
        ("anthropic-direct/claude-haiku-5-5", "anthropic", "anthropic/claude-haiku-5.5"),
        ("claude-haiku-5.5", "straitly", "anthropic/claude-haiku-5.5"),
        ("meta-model-api/muse-ember-1.1", "meta", "meta/muse-ember-1.1"),
        ("straitly-direct/openai/gpt-5-nano", "straitly", "openai/gpt-5-nano"),
        ("openrouter/deepseek/deepseek-v4.1-flash-1214", "openrouter",
         "deepseek/deepseek-v4.1-flash-1214"),
        ("voyageai/voyage-4-lite", "openrouter", "voyageai/voyage-4-lite"),
    ],
)
def test_one_model_has_one_name_on_every_route(model: str, provider: str, expected: str) -> None:
    assert ai_cost.catalog_id(model, provider) == expected


@pytest.mark.parametrize(
    "data", [None, [], {"usage": "none"}, {"usage": {"prompt_tokens": "x", "cost": "free"}},
             {"usage": {"prompt_tokens": 5, "prompt_tokens_details": ["bad"]}}],
)
def test_recording_never_raises(data: Any) -> None:
    _record(data)


def test_a_broken_recorder_does_not_fail_the_ai_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> str:
        raise RuntimeError("bug")

    monkeypatch.setattr(ai_cost, "catalog_id", broken)
    reply = {**_reply(), "choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr(
        llm.httpx, "post",
        lambda url, **_kw: httpx.Response(200, json=reply, request=httpx.Request("POST", url)),
    )
    body = llm._post_chat_to(
        {"model": "meta-direct/muse-ember-1.1", "messages": []}, base_url=llm.META_BASE_URL,
        api_key="k", settings=Settings(), timeout=5, error_cls=RuntimeError, label="t",
        task_scopes=("text",),
    )
    assert llm.message_content(body) == "ok"


def test_the_shared_call_log_records_answered_calls_only() -> None:
    llm.log_openrouter_call(
        model="openai/gpt-6-luna", caller="embed", started=0.0, data=_reply(),
        base_url=llm.OPENAI_BASE_URL,
    )
    llm.log_openrouter_call(
        model="openai/gpt-6-luna", caller="embed", started=0.0, error_class="timeout",
        base_url=llm.OPENAI_BASE_URL,
    )
    ((key, total),) = ai_cost._totals.items()
    assert (key.stage, key.provider, total.calls) == ("embed", "openai", 1)


def test_decisions_are_counted_under_their_own_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """They use the model setting of the facts in messages, and hid in its costs."""
    reply = {**_reply(), "choices": [{"message": {"content": '{"decisions": []}'}}]}
    monkeypatch.setattr(
        llm.httpx, "post",
        lambda url, **_kw: httpx.Response(200, json=reply, request=httpx.Request("POST", url)),
    )
    settings = Settings(
        openrouter_api_key="k", brain_message_relations_model="openrouter/openai/gpt-6-luna"
    )
    decisions.call_model("text", settings, "relations_messages")
    _record(_reply())
    assert {key.stage for key in ai_cost._totals} == {"decisions", "flat"}


def test_embedding_total_only_is_priced_as_input() -> None:
    llm.log_openrouter_call(
        model="openai/test-embedding", caller="embed", started=0.0,
        data={"usage": {"total_tokens": 135}}, base_url=llm.OPENROUTER_BASE_URL,
    )
    ((*_, sent, cached, received, usd, unpriced),) = _rows()
    assert (sent, cached, received, unpriced) == (135, 0, 0, 0)
    assert usd == pytest.approx(135 * 1e-7)


def test_batch_file_lines_are_counted_under_their_job() -> None:
    row = {"custom_id": "a", "response": {"body": {"usage": {"input_tokens": 10, "output_tokens": 2}}}}
    ai_cost.record_batch_rows(
        [row, {"custom_id": "b", "error": {"code": "x"}}], model="gpt-6-luna", stage="intake_gate"
    )
    ((key, total),) = ai_cost._totals.items()
    assert (key.stage, key.half_price, total.calls, total.input_tokens) == ("intake_gate", True, 1, 10)


def test_the_job_name_is_not_part_of_the_request_sent() -> None:
    one = llm_batch.BatchItem("a", "p json")
    two = llm_batch.BatchItem("a", "p json", stage="intake_gate")
    assert llm_batch._request_hash("gpt-6-luna", one) == llm_batch._request_hash("gpt-6-luna", two)


def test_a_batch_read_twice_is_counted_once(db: Any) -> None:
    items = [llm_batch.BatchItem("a", "p json", stage="relations_messages")]
    rows = [{"custom_id": "a", "response": {"body": {"usage": {"input_tokens": 10}}}}]
    llm_batch._remember_batch("batch_1", "gpt-6-luna", items)
    llm_batch._forget_batch("batch_1", "gpt-6-luna", items, rows)
    llm_batch._forget_batch("batch_1", "gpt-6-luna", items, rows)
    ((key, total),) = ai_cost._totals.items()
    assert (key.stage, total.calls) == ("relations_messages", 1)


def test_failed_save_is_kept_and_saved_once_later(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _record(_reply())

    def down() -> Any:
        raise RuntimeError("database away")

    with monkeypatch.context() as patch:
        patch.setattr(ai_cost, "get_pool", down)
        assert ai_cost.flush() is False
    _record(_reply())
    assert ai_cost.flush() is True
    assert ai_cost.flush() is True
    _record(_reply(cost=0.5), provider="openrouter")
    assert ai_cost.flush() is True
    today = ai_cost.day_total(db)
    assert today["usd"] == pytest.approx(0.5 + 2 * (1000 * 1e-7 + 100 * 5e-7))
    assert (today["ai_calls"], today["not_priced_calls"]) == (3, 0)


def test_the_day_counts_muse_over_both_routes_and_all_ai(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """#520: from December 28, 2026 Muse was paid at Meta, which no limit counted."""
    rows = (("meta/muse-ember-1.1", "meta", 45.0), ("meta/muse-ember-1.1", "openrouter", 16.0),
            ("openai/gpt-6-luna", "straitly", 5.0))
    for model, provider, usd in rows:
        db.execute(
            "INSERT INTO cmap.ai_cost_daily (day, stage, model, provider, calls, input_tokens, "
            "cached_tokens, output_tokens, usd, unpriced_calls) VALUES "
            "((now() AT TIME ZONE 'America/New_York')::date, 'resolve', %s, %s, 1, 0, 0, 0, %s, 0)",
            (model, provider, usd),
        )
    db.commit()
    monkeypatch.setattr(ai_cost, "_spent", None)
    assert ai_cost.muse_openrouter_today() == 16.0
    assert ai_cost.all_ai_today() == 66.0
    today = ai_cost.day_total(db)
    assert (today["usd"], today["muse_usd"]) == (66.0, 61.0)


@pytest.mark.parametrize("first_read", [(0.5, 1.0, 0.0), RuntimeError("offline")])
def test_spending_cache_expires_at_new_york_midnight(
    monkeypatch: pytest.MonkeyPatch, first_read: Any
) -> None:
    clock = MagicMock()
    clock.now.return_value = datetime(2026, 12, 31, 23, 59, 59, tzinfo=ai_cost._NEW_YORK)
    pool = MagicMock()
    fetch = pool.connection.return_value.__enter__.return_value.execute.return_value.fetchone
    fetch.side_effect = [(36.0, 80.0, 90.0), first_read]
    monkeypatch.setattr(ai_cost, "datetime", clock)
    monkeypatch.setattr(ai_cost, "get_pool", lambda: pool)
    monkeypatch.setattr(ai_cost, "_spent", None)
    assert ai_cost.all_ai_today() == 80.0
    clock.now.return_value = datetime(2027, 1, 1, tzinfo=ai_cost._NEW_YORK)
    assert ai_cost._spent_today() == (first_read if isinstance(first_read, tuple) else (0, 0, 0))
    clock.now.assert_called_with(ai_cost._NEW_YORK)
    assert fetch.call_count == 2
