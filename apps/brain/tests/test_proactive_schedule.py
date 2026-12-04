"""Daily scheduling and dispatch for enabled proactive jobs."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, Mock

from brain import proactive as pro


def test_daily_schedule() -> None:
    slot = datetime(2026, 1, 2, 7, 30, tzinfo=UTC)
    cron = "30 7 * * *"
    assert not pro._cron_due(cron, None, slot - timedelta(seconds=1))
    assert pro._cron_due(cron, None, slot)
    assert pro._cron_due(cron, slot - timedelta(days=1), slot)
    assert not pro._cron_due(cron, slot, slot + timedelta(hours=1))


def test_tick_dispatches_due_or_requested_job(monkeypatch) -> None:
    cfg = Mock(brain_proactive_jobs_enabled=True)
    monkeypatch.setattr(pro, "get_settings", lambda: cfg)
    pool = MagicMock()
    monkeypatch.setattr(pro, "get_pool", lambda: pool)
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchall.return_value = [
        ("doctor_remediate", "0 0 * * *", None),
        ("role_change_gap_trigger", "0 0 * * *", datetime.max.replace(tzinfo=UTC)),
    ]
    run = Mock()
    monkeypatch.setattr(pro, "run_job", run)
    pro.handle_proactive_tick({})
    run.assert_called_once_with("doctor_remediate", cfg)
    run.reset_mock()
    pro.handle_proactive_tick({"payload": {"job_key": "role_change_gap_trigger"}})
    run.assert_called_once_with("role_change_gap_trigger", cfg)
