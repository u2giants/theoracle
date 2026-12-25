"""Step 1.5: admin-only thread listing, never message text."""

from __future__ import annotations

import hashlib
from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient


def test_cost_log_credential_reads_only_hourly_costs(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.intake import ingest
    from brain.main import app

    token = "R" * 48
    headers = {"Authorization": f"Bearer {token}"}
    settings = SimpleNamespace(
        brain_intake_log_reader_sha256=hashlib.sha256(token.encode()).hexdigest(),
        brain_shared_token="a different test token",
    )
    monkeypatch.setattr("brain.api.intake.get_settings", lambda: settings)
    monkeypatch.setattr("brain.api.deps.get_settings", lambda: settings)
    monkeypatch.setattr(ingest, "get_settings", lambda: settings)
    monkeypatch.setattr(ingest, "_recent_cost_logs", deque(maxlen=100))
    monkeypatch.setattr(
        ingest, "run", lambda *args, **kwargs: {
            "gate_usd": 0.03, "estimated_usd": 0.07, "diagnostic": "private",
        },
    )
    ingest.handle_intake_ingest({"payload": {"origin": "email"}})
    assert ingest.recent_intake_cost_logs() == []
    ingest.handle_intake_ingest({"payload": {"hourly_sweep": True}})
    path = "/intake/cost-logs"
    with TestClient(app) as client:
        assert client.get(path, params={"token": token}).status_code == 401
        assert client.get(path, headers={"Authorization": f"Bearer {'W' * 48}"}).status_code == 401
        assert client.get("/intake/threads", headers=headers).status_code == 401
        assert client.get("/worker/drain", headers=headers).status_code == 401
        assert client.get("/worker/drain", headers={"x-brain-token": token}).status_code == 401
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        records = response.json()["runs"]
        assert len(records) == 1
        assert set(records[0]) == {"timestamp", "gate_usd", "estimated_usd"}
        assert records[0]["gate_usd"] == 0.03
        assert records[0]["estimated_usd"] == 0.07
        assert "private" not in response.text
        settings.brain_intake_log_reader_sha256 = None
        assert client.get(path, headers=headers).status_code == 401


def test_listing_is_admin_only_and_has_no_text(
    client: TestClient,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
        "VALUES ('clickup', 'api-k1', 'synthetic', 'kept'), "
        "('email', 'api-k2', 'hidden subject', 'kept'), "
        "('teams_chat', 'api-k3', 'hidden chat name', 'kept') ON CONFLICT DO NOTHING"
    )
    db.commit()
    assert client.get("/intake/threads").status_code == 401
    assert client.get("/intake/threads", headers=user_headers).status_code == 403
    r = client.get("/intake/threads?verdict=kept", headers=admin_headers)
    assert r.status_code == 200
    rows = [x for x in r.json() if x["title"] == "synthetic"]
    assert rows and "body_text" not in rows[0] and "thread_key" not in rows[0]
    assert "hidden" not in r.text
    assert (
        client.get("/intake/threads?verdict=bad", headers=admin_headers).status_code
        == 422
    )


EMP = "00000000-0000-4000-8000-00000000c013"


def test_roster_put_validates_and_queues_backfill(
    client: TestClient,
    admin_headers: dict[str, str],
    db: Any,
    monkeypatch: Any,
) -> None:
    """#768 Step 1.3: roster GET/PUT; activating an unbackfilled member queues backfill."""
    from brain import config

    db.execute("TRUNCATE cmap.intake_roster")
    db.execute(
        "INSERT INTO public.employees (id, email, name) VALUES "
        "(%s, 'roster13@test.invalid', 'Roster Person') ON CONFLICT (id) DO NOTHING",
        (EMP,),
    )
    db.execute("DELETE FROM cmap.job WHERE kind = 'intake_collect'")
    db.commit()
    monkeypatch.setattr(
        "brain.api.intake.get_settings",
        lambda: config.get_settings().model_copy(
            update={"brain_intake_collect_enabled": True}
        ),
    )
    url = f"/intake/roster/{EMP}"
    assert (
        client.put(url, json={"origins": ["slack"]}, headers=admin_headers).status_code
        == 422
    )
    assert (
        client.put(
            "/intake/roster/00000000-0000-4000-8000-00000000dead",
            json={},
            headers=admin_headers,
        ).status_code
        == 404
    )
    r = client.put(
        url, json={"active": True, "origins": ["email"]}, headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["backfill_queued"] is True and r.json()["origins"] == ["email"]
    # A second toggle never queues a duplicate while one waits.
    r = client.put(url, json={"active": True}, headers=admin_headers)
    assert r.json()["backfill_queued"] is False
    roster = client.get("/intake/roster", headers=admin_headers).json()
    assert [x["employee_id"] for x in roster] == [EMP]
    assert "email" not in roster[0]
    r = client.put(url, json={"active": False}, headers=admin_headers)
    assert r.json()["active"] is False
    db.execute("TRUNCATE cmap.intake_roster")
    db.execute("DELETE FROM cmap.job WHERE kind = 'intake_collect'")
    db.commit()


def test_connector_pause_resume_clears_backoff(
    client: TestClient, admin_headers: dict[str, str], db: Any
) -> None:
    db.execute(
        "UPDATE cmap.connector_state SET status = 'rate_limited', "
        "backoff_until = now() + interval '10 minutes' WHERE origin = 'clickup'"
    )
    db.commit()
    r = client.post("/intake/connectors/clickup/pause", headers=admin_headers)
    assert r.json() == {"origin": "clickup", "status": "paused"}
    row = db.execute(
        "SELECT status, backoff_until FROM cmap.connector_state WHERE origin = 'clickup'"
    ).fetchone()
    db.commit()
    assert row == ("paused", None)
    r = client.post("/intake/connectors/clickup/resume", headers=admin_headers)
    assert r.json()["status"] == "healthy"
    assert (
        client.post("/intake/connectors/slack/pause", headers=admin_headers).status_code
        == 404
    )


@pytest.mark.parametrize(
    ("was_active", "change", "expected_origins"),
    [
        (False, {"active": True}, ["email"]),
        (True, {"backfill_days": 120}, ["email"]),
        (True, {"origins": ["email", "clickup"]}, ["email", "clickup"]),
    ],
)
def test_roster_change_requeues_completed_backfill(
    client: TestClient,
    admin_headers: dict[str, str],
    db: Any,
    monkeypatch: pytest.MonkeyPatch,
    was_active: bool,
    change: dict[str, Any],
    expected_origins: list[str],
) -> None:
    from brain import config

    db.execute("TRUNCATE cmap.intake_roster")
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, active, origins, backfill_done_at) "
        "VALUES (%s, %s, ARRAY['email'], now())",
        ("00000000-0000-4000-8000-0000000000b1", was_active),
    )
    db.commit()
    monkeypatch.setattr(
        "brain.api.intake.get_settings",
        lambda: config.get_settings().model_copy(
            update={"brain_intake_collect_enabled": True}
        ),
    )
    url = "/intake/roster/00000000-0000-4000-8000-0000000000b1"
    response = client.put(url, json=change, headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["backfill_done_at"] is None
    assert response.json()["origins"] == expected_origins
    assert response.json()["backfill_queued"] is True
    assert not client.put(url, json=change, headers=admin_headers).json()["backfill_queued"]
    db.execute("TRUNCATE cmap.intake_roster")
    db.commit()


def test_clickup_activity_requires_admin_and_preserves_task_paths(
    client: TestClient,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    from datetime import UTC, datetime

    task_id = "synthetic-activity-task"
    db.execute(
        "INSERT INTO cmap.clickup_task_event (event_key, task_id, kind, field, at) "
        "SELECT kind || ':synthetic', %s, kind, 'status', to_timestamp(1790000000) "
        "FROM unnest(ARRAY['inferred', 'history', 'webhook']) AS kind",
        (task_id,),
    )
    db.commit()

    items = [
        {"field": "created", "date": 1790000000000, "before": None, "after": None},
        {
            "field": "list",
            "date": 1790000001000,
            "before": {"name": "Planning", "id": "s1"},
            "after": {"name": "Design"},
            "actor_ref": "synthetic-actor",
        },
        {
            "id": "synthetic-native-row",
            "field": "status",
            "date": 1790000002000,
            "before": "queued",
            "after": "open",
        },
        {
            "field": "assignee",
            "date": 1790000003000,
            "before": ["synthetic-person"],
            "after": [],
        },
    ]
    url = "/intake/clickup/activity"
    payload = {"task_id": task_id, "items": items}
    assert client.post(url, json=payload).status_code == 401
    assert client.post(url, json=payload, headers=user_headers).status_code == 403
    invalid = {"task_id": task_id, "items": [items[0], {**items[1], "date": 0}]}
    assert client.post(url, json=invalid, headers=admin_headers).status_code == 422
    assert client.post(url, json=payload, headers=admin_headers).json() == {
        "recorded": 4
    }
    items[1]["before"] = {"id": "s1", "name": "Planning"}
    assert client.post(url, json=payload, headers=admin_headers).json() == {
        "recorded": 0
    }
    assert client.post(
        url,
        json={"task_id": "second-synthetic-task", "items": [items[2]]},
        headers=admin_headers,
    ).json() == {"recorded": 1}

    rows = db.execute(
        "SELECT kind, field, actor_ref, before, after, at "
        "FROM cmap.clickup_task_event WHERE task_id = %s ORDER BY at, id",
        (task_id,),
    ).fetchall()
    assert {row[0] for row in rows} == {"inferred", "history", "webhook", "activity"}
    assert [row[1:5] for row in rows if row[0] == "activity"] == [
        ("created", None, None, None),
        (
            "list",
            "synthetic-actor",
            {"name": "Planning", "id": "s1"},
            {"name": "Design"},
        ),
        ("status", None, "queued", "open"),
        ("assignee", None, ["synthetic-person"], []),
    ]
    assert rows[0][5] == datetime.fromtimestamp(1790000000, tz=UTC)
