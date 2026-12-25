"""Ten brain routes with no test of who may call them or what they return."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from conftest import TEST_TOKEN
from fastapi.testclient import TestClient

from brain.config import get_settings
from brain.constitution import MAX_TOKENS, count_tokens
from brain.intake import clickup_history_recovery

URL_RULES = "/conformance-rules"
URL_RECOVERY = "/intake/clickup/history-recovery"
URL_EXCEPTION = "/decisions/exception-rollup"

RULE: dict[str, Any] = {
    "name": "synthetic precedence rule",
    "object_type": "order",
    "rule_kind": "precedence",
    "activity_a": "Synthetic approval",
    "activity_b": "Synthetic shipment",
    "max_hours": None,
    "filter_json": {"channel": "synthetic"},
    "function_id": None,
    "rationale": "Synthetic rationale.",
    "active": True,
}

ADMIN_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", URL_RULES, None),
    ("POST", URL_RULES, RULE),
    ("PUT", f"{URL_RULES}/{uuid4()}", RULE),
    ("DELETE", f"{URL_RULES}/{uuid4()}", None),
    ("POST", "/interview/tick", None),
    ("POST", "/eval/drafts", None),
    ("POST", "/intake/clickup/workspace-backfill", None),
    ("POST", URL_RECOVERY, {"limit": 1}),
]

EMPLOYEE_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", URL_EXCEPTION, None),
    ("POST", "/constitution/count", {"body_md": "Synthetic constitution text."}),
]

ALL_ROUTES = [*ADMIN_ROUTES, *EMPLOYEE_ROUTES]


@pytest.fixture(autouse=True)
def _empty_rules(db: psycopg.Connection) -> Iterator[None]:
    """cmap.conformance_rule is not in the shared clean-up list, so empty it here."""
    db.execute("DELETE FROM cmap.conformance_rule")
    db.commit()
    yield
    db.rollback()
    db.execute("DELETE FROM cmap.conformance_rule")
    db.commit()


@pytest.fixture()
def draft_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two different intake-gate and frontier models, so drafts may queue."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "test/gate-model")
    get_settings.cache_clear()


def _function(db: psycopg.Connection) -> str:
    """A synthetic function row for a rule to point at."""
    function_id = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES (%s, %s) RETURNING id::text",
        ("synthetic-rule-function", "Synthetic rule function"),
    ).fetchone()[0]
    db.commit()
    return str(function_id)


@pytest.mark.parametrize(("method", "path", "body"), ALL_ROUTES)
def test_routes_need_a_token_and_a_signed_in_person(
    method: str, path: str, body: dict[str, Any] | None, client: TestClient
) -> None:
    """No token, a wrong token, or a right token with no user id is 401 on all ten."""
    assert client.request(method, path, json=body).status_code == 401
    wrong = {"x-brain-token": "wrong"}
    assert client.request(method, path, json=body, headers=wrong).status_code == 401
    right = {"x-brain-token": TEST_TOKEN}
    assert client.request(method, path, json=body, headers=right).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_routes_refuse_ordinary_employee(
    method: str,
    path: str,
    body: dict[str, Any] | None,
    client: TestClient,
    user_headers: dict[str, str],
) -> None:
    """A signed-in employee who is not an admin gets 403 on each admin route."""
    response = client.request(method, path, json=body, headers=user_headers)
    assert response.status_code == 403


def test_admin_creates_reads_changes_and_deletes_rule(
    client: TestClient, admin_headers: dict[str, str], db: psycopg.Connection
) -> None:
    """A rule round-trips field by field, and deleting it empties the list."""
    rule = {**RULE, "function_id": _function(db)}
    created = client.post(URL_RULES, json=rule, headers=admin_headers)
    assert created.status_code == 201
    rule_id = created.json()["id"]
    assert str(UUID(rule_id)) == rule_id
    listed = client.get(URL_RULES, headers=admin_headers).json()["rules"]
    assert len(listed) == 1
    stored = listed[0]
    assert stored["id"] == rule_id
    assert {k: stored[k] for k in rule} == rule
    assert datetime.fromisoformat(stored["updated_at"]).tzinfo is not None

    changed = {
        **rule,
        "rule_kind": "max_duration",
        "max_hours": 24.0,
        "rationale": "Synthetic change.",
        "active": False,
    }
    put = client.put(f"{URL_RULES}/{rule_id}", json=changed, headers=admin_headers)
    assert put.json() == {"id": rule_id}
    stored = client.get(URL_RULES, headers=admin_headers).json()["rules"][0]
    assert {k: stored[k] for k in changed} == changed

    deleted = client.delete(f"{URL_RULES}/{rule_id}", headers=admin_headers)
    assert deleted.json() == {"deleted": rule_id}
    assert client.get(URL_RULES, headers=admin_headers).json() == {"rules": []}


def test_unknown_rule_id_is_404(client: TestClient, admin_headers: dict[str, str]) -> None:
    """Editing or deleting a rule id that does not exist is 404."""
    missing = f"{URL_RULES}/{uuid4()}"
    assert client.put(missing, json=RULE, headers=admin_headers).status_code == 404
    assert client.delete(missing, headers=admin_headers).status_code == 404


def test_duplicate_rule_name_is_422(client: TestClient, admin_headers: dict[str, str]) -> None:
    """A second rule with the same name is refused and the first one stands."""
    first = client.post(URL_RULES, json=RULE, headers=admin_headers)
    assert first.status_code == 201
    second = client.post(URL_RULES, json=RULE, headers=admin_headers)
    assert second.status_code == 422
    assert len(client.get(URL_RULES, headers=admin_headers).json()["rules"]) == 1


def test_admin_interview_tick_queues_one_job(
    client: TestClient, admin_headers: dict[str, str], db: psycopg.Connection
) -> None:
    """The admin tick queues one interview_tick job and returns its id."""
    response = client.post("/interview/tick", headers=admin_headers)
    assert response.status_code == 200
    job_id = response.json()["job_id"]
    rows = db.execute(
        "SELECT id::text, state FROM cmap.job WHERE kind = 'interview_tick'"
    ).fetchall()
    assert rows == [(job_id, "queued")]


def test_admin_eval_drafts_queue_once(
    draft_models: None,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    admin_headers: dict[str, str],
    db: psycopg.Connection,
) -> None:
    """The second draft request waits behind the first queued job."""
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "1.0")
    get_settings.cache_clear()
    first = client.post("/eval/drafts", headers=admin_headers)
    assert first.status_code == 200
    body = first.json()
    assert body["queued"] is True
    rows = db.execute(
        "SELECT id::text, state FROM cmap.job WHERE kind = 'eval_draft'"
    ).fetchall()
    assert rows == [(body["job_id"], "queued")]
    second = client.post("/eval/drafts", headers=admin_headers).json()
    assert second == {"queued": False, "detail": "a draft run is already queued or running"}
    count = db.execute("SELECT count(*) FROM cmap.job WHERE kind = 'eval_draft'")
    assert count.fetchone()[0] == 1


def test_eval_drafts_report_missing_budget(
    draft_models: None,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    admin_headers: dict[str, str],
    db: psycopg.Connection,
) -> None:
    """Without a positive intake budget no draft job is queued and the reason is given."""
    monkeypatch.delenv("BRAIN_INTAKE_MAX_USD", raising=False)
    get_settings.cache_clear()
    body = client.post("/eval/drafts", headers=admin_headers).json()
    assert body == {
        "queued": False,
        "detail": "BRAIN_INTAKE_MAX_USD must be positive to queue drafts",
    }
    count = db.execute("SELECT count(*) FROM cmap.job WHERE kind = 'eval_draft'")
    assert count.fetchone()[0] == 0


def test_workspace_backfill_queues_once(
    client: TestClient, admin_headers: dict[str, str], db: psycopg.Connection
) -> None:
    """The workspace backfill queues one clickup_workspace collect job, then refuses another."""
    first = client.post("/intake/clickup/workspace-backfill", headers=admin_headers)
    assert first.status_code == 200
    body = first.json()
    assert body["queued"] is True
    assert isinstance(body["job_id"], str)
    rows = db.execute(
        "SELECT id::text, payload->>'mode' FROM cmap.job WHERE kind = 'intake_collect'"
    ).fetchall()
    assert rows == [(body["job_id"], "clickup_workspace")]
    second = client.post("/intake/clickup/workspace-backfill", headers=admin_headers)
    assert second.json() == {"queued": False, "job_id": None}


def test_workspace_backfill_hands_on_its_limit(
    client: TestClient, admin_headers: dict[str, str], db: psycopg.Connection
) -> None:
    """A batch size reaches the job, and a batch of nothing is refused (#2555)."""
    url = "/intake/clickup/workspace-backfill"
    assert client.post(url, headers=admin_headers, json={"limit": 0}).status_code == 422
    assert client.post(url, headers=admin_headers, json={"limit": 300}).json()["queued"]
    rows = db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'intake_collect'"
    ).fetchall()
    assert rows == [({"mode": "clickup_workspace", "limit": 300},)]


def test_history_recovery_needs_clickup_token(
    client: TestClient, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a ClickUp token the recovery page is refused with 503."""
    monkeypatch.delenv("CLICKUP_API_TOKEN", raising=False)
    get_settings.cache_clear()
    response = client.post(URL_RECOVERY, json={"limit": 1}, headers=admin_headers)
    assert response.status_code == 503
    assert response.json() == {"detail": "CLICKUP_API_TOKEN is not set"}


def test_history_recovery_passes_page_to_writeback(
    client: TestClient, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recovery page reaches the writeback with its cursor, limit and ids, and returns its result."""
    result: dict[str, Any] = {
        "next_after": None,
        "failed": False,
        "counts": {"tasks": 2},
        "gap_reasons": {},
        "history_api_errors": {},
        "newly_complete_verified": 0,
    }
    seen: dict[str, Any] = {}

    def fake_writeback(
        conn: Any,
        http: httpx.Client,
        *,
        after: str | None = None,
        limit: int = 200,
        task_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        seen.update(
            after=after,
            limit=limit,
            task_ids=task_ids,
            authorization=http.headers["Authorization"],
        )
        return result

    monkeypatch.setenv("CLICKUP_API_TOKEN", "synthetic-clickup-token")
    get_settings.cache_clear()
    monkeypatch.setattr(
        clickup_history_recovery, "writeback_incomplete_page", fake_writeback
    )
    body = {
        "after": "synthetic-task-0",
        "limit": 5,
        "task_ids": ["synthetic-task-1", "synthetic-task-2"],
    }
    response = client.post(URL_RECOVERY, json=body, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == result
    assert seen == {
        "after": "synthetic-task-0",
        "limit": 5,
        "task_ids": ["synthetic-task-1", "synthetic-task-2"],
        "authorization": "synthetic-clickup-token",
    }


def test_history_recovery_limit_must_be_positive(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    """A recovery page of zero tasks is refused before any work starts."""
    response = client.post(URL_RECOVERY, json={"limit": 0}, headers=admin_headers)
    assert response.status_code == 422


def test_exception_rollup_on_empty_database(
    client: TestClient, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    """An employee and an admin both get the empty rollup shape, echoing months."""
    for headers in (user_headers, admin_headers):
        response = client.get(URL_EXCEPTION, headers=headers)
        assert response.status_code == 200
        assert response.json() == {"months": 12, "cells": [], "undated_exceptions": 0}
    six = client.get(URL_EXCEPTION, params={"months": 6}, headers=user_headers)
    assert six.json() == {"months": 6, "cells": [], "undated_exceptions": 0}
    zero = client.get(URL_EXCEPTION, params={"months": 0}, headers=user_headers)
    assert zero.status_code == 422


def test_constitution_count_for_any_employee(
    client: TestClient, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    """Any signed-in employee gets the real token count and the module's limit."""
    text = "Synthetic constitution sentence for counting."
    for headers in (user_headers, admin_headers):
        response = client.post(
            "/constitution/count", json={"body_md": text}, headers=headers
        )
        assert response.status_code == 200
        body = response.json()
        assert body == {"token_count": count_tokens(text), "max_tokens": MAX_TOKENS}
        assert body["token_count"] > 0


def test_constitution_count_of_empty_text_is_zero(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    """Empty text counts as zero tokens."""
    response = client.post(
        "/constitution/count", json={"body_md": ""}, headers=user_headers
    )
    assert response.json() == {"token_count": 0, "max_tokens": MAX_TOKENS}
