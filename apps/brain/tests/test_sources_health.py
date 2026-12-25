"""Pipeline health endpoint ``GET /sources/health`` (repair plan B4).

The admin panel on ``/map/sources`` reads this one endpoint: sources by read
state, failed and retrying jobs with their error text, passages whose
extraction failed (repair A2), the last successful graph build, and the
New York day's recorded model usage.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient


def test_sources_health_requires_admin(
    client: TestClient,
    user_headers: dict[str, str],
) -> None:
    assert client.get("/sources/health").status_code == 401
    assert client.get("/sources/health", headers=user_headers).status_code == 403


def test_sources_health_reports_zeroes_when_empty(
    client: TestClient,
    admin_headers: dict[str, str],
) -> None:
    body = client.get("/sources/health", headers=admin_headers).json()
    assert body["sources_by_state"] == {
        "queued": 0,
        "reading": 0,
        "extracting": 0,
        "read": 0,
        "partial": 0,
        "failed": 0,
        "skipped": 0,
    }
    assert body["jobs"] == {"failed": [], "retrying": []}
    assert body["failed_extractions"] == []
    assert body["last_build"] is None
    assert body["backlog"] == []
    assert body["spend_today"]["tokens"] == 0
    assert body["spend_today"]["calls"] == 0
    assert body["spend_today"]["usd"] == 0
    assert body["spend_today"]["not_priced_calls"] == 0


def test_health_surfaces_failed_and_retrying_job_errors(
    client: TestClient,
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    """A seeded failed job appears with its error text, and so does a retry."""
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, error) VALUES "
        "('read_source', '{\"source_id\": \"11111111-1111-4111-8111-111111111111\"}'::jsonb, "
        "'failed', 3, 'provider returned 503 on read_source')"
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, error, run_after) VALUES "
        "('classify_extract', '{}'::jsonb, 'queued', 1, 'provider returned 429', "
        "now() + interval '5 minutes')"
    )
    db.commit()

    body = client.get("/sources/health", headers=admin_headers).json()
    failed = body["jobs"]["failed"]
    assert [(job["kind"], job["error"], job["attempts"]) for job in failed] == [
        ("read_source", "provider returned 503 on read_source", 3)
    ]
    retrying = body["jobs"]["retrying"]
    assert [(job["kind"], job["error"], job["attempts"]) for job in retrying] == [
        ("classify_extract", "provider returned 429", 1)
    ]
    assert retrying[0]["run_after"] is not None


def test_health_reports_states_failed_extractions_build_and_spend(
    client: TestClient,
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    source_id = "22222222-2222-4222-8222-222222222222"
    db.execute(
        "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, read_state) "
        "VALUES (%s, 'text', 'Health fixture', 'cmap/x/health.txt', 'abc123', 10, 'partial')",
        (source_id,),
    )
    db.execute(
        "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) VALUES "
        "('33333333-3333-4333-8333-333333333333', %s, 1, '{\"page\": 3}', 'poison', 5)",
        (source_id,),
    )
    db.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload, error) "
        "VALUES ('33333333-3333-4333-8333-333333333333', 'flat', 'failed', '-', '{}'::jsonb, "
        "'provider returned 502')"
    )
    db.execute(
        "INSERT INTO cmap.graph_version (version, node_count, edge_count) VALUES (7, 4, 9)"
    )
    db.execute(
        "INSERT INTO cmap.community (level, entity_ids, graph_version) VALUES (0, '{}', 7)"
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts) VALUES "
        '(\'project\', \'{"usage": {"frontier_tokens": 100, "frontier_calls": 2, '
        "\"nodes\": 4}}'::jsonb, 'done', 1)"
    )
    # #1201: a healed read is dated like its old source; it was queued today.
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, created_at) VALUES "
        '(\'read_source\', \'{"usage": {"embed_tokens": 5}}\'::jsonb '
        "|| jsonb_build_object('queued_at', now()), 'done', 1, now() - interval '9 days')"
    )
    db.execute(
        "INSERT INTO cmap.ai_cost_daily (day, stage, model, provider, calls, usd, unpriced_calls) "
        "SELECT (now() AT TIME ZONE 'America/New_York')::date - d, 'flat', 'm', 'p', 3, 1.5, 1 "
        "FROM generate_series(0, 1) AS d"
    )
    # The newest finished linking run says how many rare names wait (#768).
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, created_at, finished_at) "
        "SELECT 'resolve', jsonb_build_object('usage', jsonb_build_object("
        "'names_waiting', 40 + d)), 'done', 1, now() - interval '9 days', "
        "now() - make_interval(hours => d) FROM generate_series(1, 2) AS d"
    )
    db.commit()

    body = client.get("/sources/health", headers=admin_headers).json()
    assert body["names_waiting"] == 41
    assert body["sources_by_state"]["partial"] == 1
    assert body["sources_by_state"]["read"] == 0

    extractions = body["failed_extractions"]
    assert [
        (item["source_title"], item["ordinal"], item["error"]) for item in extractions
    ] == [("Health fixture", 1, "provider returned 502")]
    assert extractions[0]["chunk_id"] == "33333333-3333-4333-8333-333333333333"
    assert extractions[0]["stage"] == "flat"

    assert body["last_build"] == {
        "version": 7,
        "projected_at": body["last_build"]["projected_at"],
        "node_count": 4,
        "edge_count": 9,
        "map_version": 7,
    }
    assert body["last_build"]["projected_at"] is not None

    spend = body["spend_today"]
    day = db.execute(
        "SELECT (now() AT TIME ZONE 'America/New_York')::date::text"
    ).fetchone()[0]
    assert spend["day"] == day
    assert spend["timezone"] == "America/New_York"
    assert spend["tokens"] == 105
    assert spend["calls"] == 2
    assert (spend["usd"], spend["ai_calls"], spend["not_priced_calls"]) == (1.5, 3, 1)
    assert spend["usage"]["frontier_tokens"] == 100
    assert spend["usage"]["nodes"] == 4


def test_health_lists_every_connector_with_lag(
    client: TestClient, admin_headers: dict[str, str], db: Any
) -> None:
    """#768 Step 1.3: one row per ``cmap.connector_state`` origin."""
    db.execute(
        "UPDATE cmap.connector_state SET status = 'auth_expired', "
        "watermark_at = now() - interval '90 minutes', last_error = 'HTTP 401', "
        "consecutive_failures = 2 WHERE origin = 'email'"
    )
    db.commit()
    try:
        body = client.get("/sources/health", headers=admin_headers).json()
        by = {c["origin"]: c for c in body["connectors"]}
        assert set(by) == {"clickup", "teams_chat", "email"}
        email = by["email"]
        assert email["status"] == "auth_expired"
        assert email["last_error"] == "HTTP 401"
        assert email["consecutive_failures"] == 2
        assert 89 <= email["lag_minutes"] <= 91
        assert set(email) == {
            "origin",
            "status",
            "watermark_at",
            "last_success_at",
            "last_error",
            "consecutive_failures",
            "backoff_until",
            "lag_minutes",
        }
    finally:
        db.execute(
            "UPDATE cmap.connector_state SET status = 'healthy', watermark_at = NULL, "
            "last_error = NULL, consecutive_failures = 0"
        )
        db.commit()


def test_health_reports_backlog_by_stage(
    client: TestClient,
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    db.execute(
        "INSERT INTO cmap.job (kind, state, created_at) VALUES "
        "('read_source', 'queued', now() - interval '90 minutes'), "
        "('read_source', 'queued', now()), "
        "('read_source', 'running', now()), "
        "('embed', 'done', now())"
    )
    db.commit()
    body = client.get("/sources/health", headers=admin_headers).json()
    assert len(body["backlog"]) == 1
    row = body["backlog"][0]
    assert (row["stage"], row["queued"], row["running"]) == ("read_source", 2, 1)
    assert 89 <= row["oldest_queued_minutes"] <= 91


def test_health_says_that_decisions_wait_on_purpose(
    client: TestClient, admin_headers: dict[str, str], db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#520: kept back near the daily stop, they must not look stuck."""
    from brain.api import sources as sources_api

    db.execute("INSERT INTO cmap.job (kind, state) VALUES ('decisions', 'queued'), ('relations', 'queued')")
    db.commit()
    until = datetime(2026, 12, 26, tzinfo=UTC)
    for waits in (True, False):
        monkeypatch.setattr(sources_api, "kinds_waiting_for_money", lambda _s, w=waits: (("decisions",), until) if w else ((), None))
        body = client.get("/sources/health", headers=admin_headers).json()
        marks = {row["stage"]: row["waits_until"] for row in body["backlog"]}
        assert marks == {"decisions": until.isoformat() if waits else None, "relations": None}


def test_health_names_steps_without_a_success_in_a_day(
    client: TestClient, admin_headers: dict[str, str], db: Any
) -> None:
    """#520: a step that quietly stopped is visible, also when nothing failed."""
    for kind, hours in (
        ("resolve", 1), ("project", 1), ("function_assign", 1), ("process_pass", 30),
        ("contradictions", 1), ("communities", 1),
    ):
        db.execute(
            "INSERT INTO cmap.job (kind, state, finished_at) "
            "VALUES (%s, 'done', now() - make_interval(hours => %s))",
            (kind, hours),
        )
    db.commit()
    late = client.get("/sources/health", headers=admin_headers).json()["steps_without_success"]
    assert [row["stage"] for row in late] == ["process_pass", "recommend"]
    assert late[0]["last_success_at"] and late[1]["last_success_at"] is None
