"""Operational provider fallbacks, routing and reconciled spending."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest

from brain import daily_spending, llm, provider_registry, route_guard, seats
from brain.config import Settings
from ops.db import connect
from ops.migrate import migrate
from ops.queue import PaidResult, Queue
from ops.triage import ModelProvenance


@pytest.mark.parametrize("failure", [402, 429, "empty", "invalid"])
def test_transient_failures_use_a_backup_for_this_request(monkeypatch, failure):
    primary, backup = "qualified/primary", "qualified/backup"
    monkeypatch.setattr(llm, "provider_chain", lambda model, _: [
        (llm.META_BASE_URL if model == primary else llm.OPENAI_BASE_URL, "fixture-key"),
    ])
    monkeypatch.setattr(llm, "_post_with_rate_limit_backoff", lambda send, **_: send())
    monkeypatch.setattr(route_guard, "report_billing_refusal", Mock())
    monkeypatch.setattr(route_guard, "billing_recovered", Mock())
    monkeypatch.setattr(llm, "trip_model_route_breaker", Mock())
    calls = []
    recovering = False

    def post(payload, **_):
        model = payload["model"]
        calls.append(model)
        if model == primary and not recovering:
            exc = RuntimeError(f"HTTP {failure}")
            exc.http_status = failure if isinstance(failure, int) else 200
            exc.empty_reply = failure in ("empty", "invalid")
            raise exc
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(llm, "_post_chat_to", post)
    kwargs = dict(settings=Settings(), timeout=1, error_cls=RuntimeError,
                  label="ops_extract", stage="ops_extract", fallback_model=backup)
    llm.post_chat_with_rescue({"model": primary}, **kwargs)
    recovering = True
    llm._credit_out_until.clear()  # Simulate the billing probe recovery.
    llm.post_chat_with_rescue({"model": primary}, **kwargs)
    assert calls == [primary, backup, primary]


def test_meta_refresh_changes_refused_generation(monkeypatch):
    settings = Settings()
    monkeypatch.setattr(seats, "_unseal_keys", lambda rows, _: rows[0])
    snapshots = iter([
        {"provider_keys": [{"meta": "first"}]},
        {"provider_keys": [{"meta": "second"}]},
        {"provider_keys": [{"meta": "first"}]},
    ])
    monkeypatch.setattr(seats, "read_runtime_config", lambda _: next(snapshots))
    seats._refresh_shared_seats(settings, "test", "", "")
    original = llm._account(llm.META_BASE_URL, "first", settings)
    llm.trip_credit_breaker(original)
    assert llm.credit_breaker_open(original)
    seats._refresh_shared_seats(settings, "test", "", "")
    assert not llm.credit_breaker_open(llm._account(llm.META_BASE_URL, "second", settings))
    seats._refresh_shared_seats(settings, "test", "", "")
    restored = llm._account(llm.META_BASE_URL, "first", settings)
    assert restored != original and not llm.credit_breaker_open(restored)
    assert "first" not in restored


def test_hidden_reasoning_retries_and_malformed_envelope_fails_over(monkeypatch):
    calls = []

    def post(url, *, json, **_):
        calls.append(json)
        if len(calls) == 1:
            return httpx.Response(200, json={
                "choices": [{"message": {"content": [{"type": "reasoning", "text": "hidden"}]},
                             "finish_reason": "length"}],
            })
        if len(calls) == 2:
            return httpx.Response(200, content=b"invalid envelope")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ready"}}]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(llm, "provider_chain", lambda *_: [(llm.META_BASE_URL, "fixture-key")])
    monkeypatch.setattr(route_guard, "billing_recovered", Mock())
    result = llm.post_chat_with_rescue(
        {"model": "qualified/primary", "max_tokens": 100, "messages": []},
        settings=Settings(), timeout=1, error_cls=RuntimeError, label="ops_extract",
        stage="ops_extract", fallback_model="qualified/backup",
    )
    assert llm.message_content(result) == "ready"
    assert calls[1]["max_tokens"] > calls[0]["max_tokens"]
    assert calls[2]["model"] == "qualified/backup"


def test_voyage_embedding_retention_exception_keeps_host_denials(monkeypatch):
    model = "voyageai/voyage-4-lite"
    rules = [
        {"model_id": model, "task_scope": "text", "status": "block", "provider_slug": "voyageai"},
        {"model_id": model, "task_scope": "embedding", "status": "block", "provider_slug": "other"},
    ]
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _: ["other", "voyageai"])
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _: rules)
    monkeypatch.setattr(provider_registry, "zero_retention_models", lambda: frozenset([model]))
    options = provider_registry.apply_to_payload({"model": model}, ("embedding",))["provider"]
    assert options["ignore"] == ["other"]
    assert not options.get("zdr")
    assert provider_registry.apply_to_payload(
        {"model": model, "provider": {"zdr": True}}, ("embedding",),
    )["provider"]["zdr"] is True


def test_spend_reconciles_actuals_and_records_each_threshold(db, monkeypatch):
    migrate()
    send = Mock()
    monkeypatch.setattr(route_guard, "send_to_owner", send)
    settings = Settings()
    today = datetime.now(ZoneInfo("America/New_York")).date()
    trace = uuid4()
    queue = Queue()
    job_id = queue.enqueue(trace.hex, "fixture", "a" * 64, {})
    lease = queue.claim(stages=("fixture",))
    assert lease is not None and lease.id == job_id
    assert queue.run_paid(
        lease, seats=("fixture",), ceiling_usd=Decimal(10), max_cost_usd=lambda _: Decimal(4),
        dispatch=lambda *_: PaidResult(None, ModelProvenance("fixture", "fixture"), Decimal(2)),
        recover=lambda *_: None, apply=lambda *_: None,
    )
    prefix = f"spend:{today}:"
    with connect() as conn:
        conn.execute("DELETE FROM ops.alert_outbox WHERE alert_key LIKE %s", (prefix + "%",))
        conn.execute(
            """INSERT INTO ops.query_trace (id, employee_id, evidence_ids, retrieval_ms,
               total_ms, token_cost_usd, rights_version) VALUES (%s, %s, '{}', 0, 0, 5, 0)""",
            (trace, uuid4()),
        )
        conn.execute(
            "INSERT INTO cmap.ai_cost_daily (day, stage, model, provider, usd) VALUES (%s, 'flat', %s, 'fixture', 1)",
            (today, trace.hex),
        )
    try:
        assert daily_spending.check_operational_spending(db, settings, 10) == 8
        with connect() as conn:
            conn.execute("UPDATE ops.query_trace SET token_cost_usd = 7 WHERE id = %s", (trace,))
        assert daily_spending.check_operational_spending(db, settings, 10) == 10
        assert daily_spending.check_operational_spending(db, settings, 10) == 10
        assert send.call_count == 2
        assert "warning" in send.call_args_list[0].args[0]
        assert "hard stop" in send.call_args_list[1].args[0]
    finally:
        with connect() as conn:
            conn.execute("DELETE FROM ops.query_trace WHERE id = %s", (trace,))
            conn.execute("DELETE FROM cmap.ai_cost_daily WHERE model = %s", (trace.hex,))
            conn.execute("DELETE FROM ops.job_provider_attempt WHERE job_id = %s", (job_id,))
            conn.execute("DELETE FROM ops.job_completion_receipt WHERE job_id = %s", (job_id,))
            conn.execute("DELETE FROM ops.job WHERE id = %s", (job_id,))
            conn.execute("DELETE FROM ops.daily_spend WHERE spend_day = %s", (today,))
            conn.execute("DELETE FROM ops.alert_outbox WHERE alert_key LIKE %s", (prefix + "%",))
