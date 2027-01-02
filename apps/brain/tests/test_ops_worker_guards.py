"""Offline checks of worker decisions at provider and transaction boundaries."""

from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from brain import __main__ as entry
from brain import main
from ops import conformance
from ops import extract_observations as extraction
from ops import queue as jobs
from ops.fold_obligations import Verification
from ops.spine import runner


@pytest.mark.parametrize("during_read", [False, True])
def test_changed_context_is_distinct_from_no_observations(monkeypatch, during_read):
    conn = MagicMock()
    monkeypatch.setattr(extraction, "_focal_span", lambda *_: (1, 2, "hello", datetime.now(UTC), None, "thread"))
    monkeypatch.setattr(extraction, "_identifier_matches", lambda *_: {})
    original = object()
    contexts = [original, object()] if during_read else [object()]
    monkeypatch.setattr(extraction, "_reader_input", Mock(side_effect=contexts))
    with pytest.raises(extraction.ContextChanged):
        extraction.extract_observations(conn, 1, model=Mock(), expected=original, reader_fn=lambda *_: ())


def test_stale_item_keeps_charge_and_releases_checkpoint(monkeypatch):
    conn = MagicMock()
    monkeypatch.setattr(jobs, "connect", lambda _: nullcontext(conn))
    monkeypatch.setattr(jobs, "_check_lease", Mock())
    monkeypatch.setattr(jobs, "check_rights", lambda *a, **kw: 1)
    queue = jobs.Queue("fixture")
    assert not queue.finish_item(Mock(), 1, Mock(), 1, Decimal(".12"), Mock(), lambda _: False)
    sql = [call.args[0] for call in conn.execute.call_args_list]
    assert any("actual_usd" in query for query in sql)
    assert "DELETE FROM ops.job_checkpoint" in sql[-1]


def test_retry_must_fit_remaining_reservation(monkeypatch):
    monkeypatch.setattr(entry, "usd_per_token", lambda _: (0, 0.001))
    usage = entry.llm.OperationalUsage()
    with pytest.raises(jobs.BudgetExceeded):
        entry._check_send(usage, {"max_tokens": 251}, Decimal(".25"))
    usage.usd = 0.20
    entry._check_send(usage, {"max_tokens": 50}, Decimal(".25"))
    with pytest.raises(jobs.BudgetExceeded):
        entry._check_send(usage, {"max_tokens": 51}, Decimal(".25"))
    usage.unknown = True
    with pytest.raises(jobs.OutcomeUnknown):
        entry._check_send(usage, {}, Decimal(".25"))


def overdue(monkeypatch):
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [("request", None, "key"), (3,), (3,)]
    monkeypatch.setattr(entry, "ops_seat", lambda *_: ("fixture", None))
    monkeypatch.setattr(entry, "deliver_once", Mock())
    return conn


def test_missing_coverage_does_not_finalize_alert(monkeypatch):
    conn = overdue(monkeypatch)
    monkeypatch.setattr(entry, "verify_before_alert", Mock(return_value=Verification(
        alert_suppressed_reason="incomplete_coverage",
    )))
    assert entry._check_overdue(Mock(), conn) == "request"
    entry.deliver_once.assert_not_called()
    assert not any("INSERT INTO ops.alert_outbox" in c.args[0] for c in conn.execute.call_args_list)


@pytest.mark.parametrize("funded", [False, True])
def test_blind_read_reserves_before_sending_and_settles(monkeypatch, funded):
    conn = overdue(monkeypatch)
    ledger = MagicMock()
    monkeypatch.setattr(entry, "connect", lambda _: nullcontext(ledger))
    monkeypatch.setattr(entry, "_spend_limit", lambda _: Decimal(10))
    monkeypatch.setattr(entry, "_item_limit", lambda: Decimal(".25"))
    monkeypatch.setattr(entry, "cost_by_purpose", lambda *_: [
        (None, "answering staff", 2, 1), (None, "ops observations", 1, 1),
    ])
    reserve = Mock(return_value=(42, "attempt"), side_effect=None if funded else jobs.BudgetExceeded)
    monkeypatch.setattr(jobs.Queue, "reserve_verification", reserve)
    monkeypatch.setattr(jobs.Queue, "settle", Mock())

    def verify(*args, cutoff_at, verifier_fn):
        verifier_fn("prompt", entry.BlindInput("words", 1, (), cutoff_at))
        return Verification(alert_allowed=True, blind_verified=True)

    def send(*args):
        reserve.assert_called_once_with(ledger, "ops_blind_verify", Decimal(8), Decimal(".25"))
        args[-1]({})
        entry.llm.log_openrouter_call(model="fixture", caller="test", started=0, data={"usage": {"cost": .12}})
        return entry.BlindDecision("still_waiting")

    monkeypatch.setattr(entry, "verify_before_alert", verify)
    monkeypatch.setattr(entry, "_ask_ops", Mock(side_effect=send))
    if funded:
        entry._check_overdue(Mock(), conn)
        assert jobs.Queue.settle.call_args.args[2] == Decimal(".12")
        entry.deliver_once.assert_called_once()
    else:
        with pytest.raises(jobs.BudgetExceeded):
            entry._check_overdue(Mock(), conn)
        entry._ask_ops.assert_not_called()


def test_scheduled_refreshes(monkeypatch):
    stop = Mock()
    stop.is_set.side_effect = [False, False, True]
    monkeypatch.setenv("DFLOW_DIRECTORY_DATABASE_URL", "fixture")
    monkeypatch.setattr(entry, "connect", lambda _: nullcontext(MagicMock()))
    monkeypatch.setattr(entry, "_spend_limit", lambda _: Decimal(0))
    monkeypatch.setattr(entry, "rebuild_obligations", Mock())
    monkeypatch.setattr(runner, "refresh_spine", Mock())
    monkeypatch.setattr(conformance, "run_conformance", Mock())
    entry._maintenance(Mock(), stop, "fixture")
    runner.refresh_spine.assert_called_once()
    conformance.run_conformance.assert_called_once()
    assert entry.rebuild_obligations.call_count == 2


@pytest.mark.parametrize("connector,answer", [(True, False), (False, True), (True, True)])
def test_serving_readiness_requires_connectors_and_answer(monkeypatch, connector, answer):
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [(True,), (True,), (connector,)]
    monkeypatch.setattr(entry, "connect", lambda _: nullcontext(conn))
    monkeypatch.setattr(main, "read_runtime_config", lambda _: {"assignments": [
        {"feature_key": "ops_answer", "primary_model": "fixture"},
    ]})
    monkeypatch.setattr(entry.llm, "provider_chain", lambda *_: [("fixture", "fixture")])
    monkeypatch.setattr(entry.llm, "model_route_breaker_open", lambda *_: not answer)
    seat = main._live_ops_seat(SimpleNamespace(shared_ai_database_url="fixture"))
    monkeypatch.setattr(entry.app.state, "ops_answer_seat", seat, raising=False)
    assert entry._serving_ready().status_code == (200 if connector and answer else 503)
