"""Regression checks for email collection windows without provider or DB access."""
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from brain.config import Settings
from brain.intake import collect


@pytest.mark.parametrize("history_days", [None, 270])
def test_mail_backfill_cutoff(monkeypatch: pytest.MonkeyPatch, history_days: int | None) -> None:
    monday = datetime(2026, 12, 7, 12, tzinfo=UTC)
    now = monday

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    employee = "00000000-0000-4000-8000-0000000000a1"
    done = now - timedelta(days=60) if history_days else None
    conn = MagicMock()
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conn
    states = {
        "email": {"status": "healthy", "cursor": {}, "backoff_until": None},
        "teams_chat": {"status": "paused", "cursor": {}, "backoff_until": None},
    }
    email_cursor = states["email"]["cursor"]
    seen = []

    def fetch(_conn, person, since):
        seen.append((since, collect._catch_up_floor(person)))
        return collect.PartitionResult()

    monkeypatch.setattr(collect, "datetime", Clock)
    monkeypatch.setattr(collect, "get_pool", lambda _: pool)
    monkeypatch.setattr(collect, "_states", lambda _: states)
    monkeypatch.setattr(collect, "seed_roster_if_empty", lambda *_: None)
    monkeypatch.setattr(collect, "_roster", lambda *_: [
        collect.Person(employee, "test@example.invalid", "Test", list(states), 90, done, monday)
    ])
    monkeypatch.setitem(collect.FETCHERS, "email", fetch)
    settings = Settings(brain_intake_enabled=False)

    collect.run_collect(settings, mode="backfill", employee_id=employee, history_days=history_days)
    expected = monday - timedelta(days=history_days or 90)
    assert seen == [(expected, expected)]
    cutoff_writes = [
        call.args[1] for call in conn.execute.call_args_list
        if "AND NOT (cursor ?" in call.args[0]
    ]
    if history_days:
        assert cutoff_writes == []
        return

    # The email result commits even though Teams holds up roster completion.
    [saved] = cutoff_writes
    assert saved["floor"] == expected.isoformat()
    assert not any("SET backfill_done_at" in call.args[0] for call in conn.execute.call_args_list)
    email_cursor.update({saved["key"]: saved["floor"], employee: monday.isoformat()})
    now = monday + timedelta(days=2)
    done = now
    collect.run_collect(settings)
    assert seen[-1] == (monday - collect.CLOCK_SKEW_OVERLAP, expected)
