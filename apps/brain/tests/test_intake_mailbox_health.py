"""Connector health decisions with stubbed mailbox reads and database writes."""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from brain.intake import collect


@pytest.fixture
def run_mail(monkeypatch):
    def run(statuses, *, mode="delta"):
        now = datetime.now(UTC)
        people = [
            collect.Person(str(i), f"{i}@test.invalid", "", ["email"], 30, now, now)
            for i in range(len(statuses))
        ]
        state = {
            "status": "degraded",
            "backoff_until": None,
            "cursor": {person.employee_id: now.isoformat() for person in people},
        }

        def fetch(conn, person, since):
            code = statuses[int(person.employee_id)]
            if code != 200:
                response = httpx.Response(
                    code, request=httpx.Request("GET", "https://test.invalid")
                )
                response.raise_for_status()
            return collect.PartitionResult()

        connection = Mock()
        pool = SimpleNamespace(connection=lambda: nullcontext(connection))
        failure, success = Mock(), Mock()
        monkeypatch.setattr(collect, "get_pool", lambda settings: pool)
        monkeypatch.setattr(collect, "seed_roster_if_empty", Mock())
        monkeypatch.setattr(collect, "_roster", lambda conn, employee_id: people)
        monkeypatch.setattr(collect, "_states", lambda conn: {"email": state})
        monkeypatch.setattr(collect, "_record_mail_failure", Mock(return_value=True))
        monkeypatch.setattr(collect, "_record_failure", failure)
        monkeypatch.setattr(collect, "_record_success", success)
        monkeypatch.setattr(collect, "_refresh_watermark", Mock())
        monkeypatch.setitem(collect.FETCHERS, "email", fetch)
        collect.run_collect(
            SimpleNamespace(brain_intake_enabled=False),
            mode=mode,
            employee_id="0" if mode == "backfill" else None,
        )
        return connection, failure, success

    return run


@pytest.mark.parametrize(("code", "status"), [(401, "auth_expired"), (429, "rate_limited")])
@pytest.mark.parametrize("wide_first", [False, True])
def test_connector_error_takes_priority(run_mail, code, status, wide_first):
    statuses = [code, 500] if wide_first else [500, code]
    conn, failure, success = run_mail(statuses)
    failure.assert_called_once_with(conn, "email", status, f"HTTP {code}")
    success.assert_not_called()


def test_single_mailbox_backfill_failure_stays_local(run_mail):
    _, failure, success = run_mail([500], mode="backfill")
    failure.assert_not_called()
    success.assert_not_called()


@pytest.mark.parametrize("statuses", [[404, 500], [500, 404]])
def test_missing_mailbox_does_not_mask_failure(run_mail, statuses):
    conn, failure, success = run_mail(statuses)
    failure.assert_called_once_with(conn, "email", "degraded", "HTTP 500")
    success.assert_not_called()


def test_successful_mailbox_read_clears_failure(run_mail):
    conn, failure, success = run_mail([404, 500, 200])
    failure.assert_not_called()
    success.assert_called_once_with(conn, "email")


def test_only_missing_mailboxes_leave_health_unchanged(run_mail):
    _, failure, success = run_mail([404, 404])
    failure.assert_not_called()
    success.assert_not_called()
