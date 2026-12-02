"""Step 1.5: admin-only thread listing, never message text."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient


def test_listing_is_admin_only_and_has_no_text(
    client: TestClient,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
        "VALUES ('email', 'api-k1', 'synthetic', 'kept') ON CONFLICT DO NOTHING"
    )
    db.commit()
    assert client.get("/intake/threads").status_code == 401
    assert client.get("/intake/threads", headers=user_headers).status_code == 403
    r = client.get("/intake/threads?verdict=kept", headers=admin_headers)
    assert r.status_code == 200
    rows = [x for x in r.json() if x["title"] == "synthetic"]
    assert rows and "body_text" not in rows[0] and "thread_key" not in rows[0]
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
