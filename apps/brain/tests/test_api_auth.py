"""Repair plan: every endpoint the plan adds needs the token and an admin."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from conftest import TEST_TOKEN
from test_flat import _seed_text

from brain.api.deps import _token_ok

NEW_ENDPOINTS = [
    "/sources/reread-all",
    f"/sources/{uuid4()}/reread",
    "/jobs/retry-failed",
    "/glossary",
]


@pytest.mark.parametrize("path", NEW_ENDPOINTS)
def test_new_endpoints_require_token(
    path: str, client: Any, user_headers: dict[str, str]
) -> None:
    assert client.post(path).status_code == 401
    assert client.post(path, headers={"x-brain-token": "wrong"}).status_code == 401
    assert client.post(path, headers=user_headers).status_code == 403


@pytest.mark.parametrize("token", ["", "wrong", TEST_TOKEN[:-1], TEST_TOKEN + "x"])
def test_bad_token_is_401(token: str, client: Any) -> None:
    """#2086: wrong, empty and different-length keys are all refused."""
    assert client.get("/models", headers={"x-brain-token": token}).status_code == 401


def test_non_ascii_token_is_401_not_500(client: Any) -> None:
    """#2086: a key with non-English characters is refused, not a crash."""
    response = client.get("/models", headers={"x-brain-token": "clé".encode("latin-1")})
    assert response.status_code == 401
    assert _token_ok("密钥", TEST_TOKEN) is False
    assert _token_ok(TEST_TOKEN, TEST_TOKEN) is True


def test_reread_refuses_what_was_left_out_on_purpose(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    """A left-out source is never read by a click; a failed one still is."""
    left_out = _seed_text(db, "A newsletter.", "left-out")
    empty = _seed_text(db, "Nothing.", "empty")
    failed = _seed_text(db, "The buyer waits.", "failed")
    for source_id, state, error in (
        (left_out, "skipped", "dropped:gate"),
        (empty, "failed", "all 2 transcript JSON turns contained no text"),
        (failed, "failed", "timed out"),
    ):
        db.execute(
            "UPDATE cmap.source SET read_state = %s, read_error = %s WHERE id = %s",
            (state, error, source_id),
        )
    db.commit()

    refused = client.post(f"/sources/{left_out}/reread", headers=admin_headers)
    assert refused.status_code == 409
    assert "left out on purpose" in refused.json()["detail"]
    assert client.post(f"/sources/{failed}/reread", headers=admin_headers).json() == {
        "id": failed,
        "queued": True,
    }
    db.commit()
    db.execute("DELETE FROM cmap.job")
    db.execute(
        "UPDATE cmap.source SET read_state = 'failed', read_error = 'timed out' "
        "WHERE id = %s",
        (failed,),
    )
    db.commit()
    assert client.post("/sources/reread-all", headers=admin_headers).json() == {
        "sources": 1,
        "queued": 1,
    }
    db.commit()
    states = dict(db.execute("SELECT id::text, read_state FROM cmap.source").fetchall())
    assert states == {left_out: "skipped", empty: "failed", failed: "queued"}


def test_reread_actions_queue_once(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    """Re-read queues one job per source, never a second while one waits,
    and retry-failed puts failed jobs back with their retries restored."""
    first = _seed_text(db, "The buyer waits.", "one")
    _seed_text(db, "The vendor ships.", "two")
    db.execute("UPDATE cmap.source SET read_state = 'partial', read_error = 'x'")
    skipped = _seed_text(db, "Deliberately dropped.", "three")
    db.execute("UPDATE cmap.source SET read_state = 'skipped' WHERE id = %s", (skipped,))
    db.commit()
    assert client.post("/sources/reread-all", headers=admin_headers).json() == {
        "sources": 2,
        "queued": 2,
    }
    health = client.get("/sources/health", headers=admin_headers).json()
    assert health["sources_by_state"]["skipped"] == 1
    assert (
        client.post("/sources/reread-all", headers=admin_headers).json()["queued"] == 0
    )
    assert client.post(f"/sources/{first}/reread", headers=admin_headers).json() == {
        "id": first,
        "queued": False,
    }
    assert (
        client.post(f"/sources/{uuid4()}/reread", headers=admin_headers).status_code
        == 404
    )
    db.commit()
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.source WHERE read_state = 'queued' AND read_error IS NULL"
        ).fetchone()[0]
        == 2
    )
    db.execute("UPDATE cmap.job SET state = 'failed', attempts = 3, error = 'boom'")
    db.commit()
    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {"requeued": 2, "by_kind": {"read_source": 2}, "superseded": 0}
    db.commit()
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.job WHERE state = 'queued' AND attempts = 0"
        ).fetchone()[0]
        == 2
    )


STRUCTURED_ROUTES = [
    ("get", "/structured-mappings"),
    ("post", "/structured-mappings"),
    ("delete", f"/structured-mappings/{uuid4()}"),
]


INTAKE_ADMIN_ROUTES = [
    ("get", "/intake/roster"),
    ("put", f"/intake/roster/{uuid4()}"),
    ("post", "/intake/connectors/email/pause"),
    ("post", "/intake/connectors/email/resume"),
]


@pytest.mark.parametrize(("method", "path"), INTAKE_ADMIN_ROUTES)
def test_intake_roster_and_connector_routes_are_admin_only(
    method: str, path: str, client: Any, user_headers: dict[str, str]
) -> None:
    """#768 Step 1.3."""
    call = getattr(client, method)
    assert call(path).status_code == 401
    assert call(path, headers={"x-brain-token": "wrong"}).status_code == 401
    assert call(path, headers=user_headers).status_code == 403


@pytest.mark.parametrize(("method", "path"), STRUCTURED_ROUTES)
def test_structured_mapping_routes_are_admin_only(
    method: str, path: str, client: Any, user_headers: dict[str, str]
) -> None:
    call = getattr(client, method)
    assert call(path).status_code == 401
    assert call(path, headers={"x-brain-token": "wrong"}).status_code == 401
    assert call(path, headers=user_headers).status_code == 403


AUTHORITY_ROUTES = [
    ("get", "/authority-rules"),
    ("post", "/authority-rules"),
    ("put", f"/authority-rules/{uuid4()}"),
    ("delete", f"/authority-rules/{uuid4()}"),
    ("patch", f"/flows/{uuid4()}/lifecycle"),
    ("get", "/relations/quality"),
]


@pytest.mark.parametrize(("method", "path"), AUTHORITY_ROUTES)
def test_authority_rule_routes_are_admin_only(
    method: str, path: str, client: Any, user_headers: dict[str, str]
) -> None:
    """#768 Step 3.2: authority rules and flow lifecycle are admin-only."""
    call = getattr(client, method)
    assert call(path).status_code == 401
    assert call(path, headers={"x-brain-token": "wrong"}).status_code == 401
    assert call(path, headers=user_headers).status_code == 403


def test_decision_lifecycle_patch_is_admin_only(
    client: Any, user_headers: dict[str, str]
) -> None:
    """#768 Step 4.2: listing needs a signed-in user; PATCH needs an admin."""
    path = f"/decisions/{uuid4()}"
    body = {"lifecycle_state": "reverted"}
    assert client.get("/decisions").status_code == 401
    assert client.get("/decisions", headers=user_headers).status_code == 200
    assert client.patch(path, json=body).status_code == 401
    assert (
        client.patch(path, json=body, headers={"x-brain-token": "wrong"}).status_code
        == 401
    )
    assert client.patch(path, json=body, headers=user_headers).status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/proactive/runs"),
        ("put", "/proactive/jobs/doctor_remediate"),
        ("get", "/learnings"),
        ("patch", f"/learnings/{uuid4()}"),
    ],
)
def test_proactive_routes_are_admin_only(
    method: str, path: str, client: Any, user_headers: dict[str, str]
) -> None:
    """#768 Step 8.1: the admin feed and job switches are admin-only."""
    call = getattr(client, method)
    bodies = {"put": {"enabled": False}, "patch": {"status": "rejected"}}
    kwargs = {"json": bodies[method]} if method in bodies else {}
    assert call(path, **kwargs).status_code == 401
    assert call(path, headers={"x-brain-token": "wrong"}, **kwargs).status_code == 401
    assert call(path, headers=user_headers, **kwargs).status_code == 403


TRACE_ROUTES = ["/answer/traces", f"/answer/traces/{uuid4()}"]


@pytest.mark.parametrize("path", TRACE_ROUTES)
def test_answer_trace_routes_are_admin_only(
    path: str, client: Any, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    """#768 Step 5.2: retrieval traces are admin-only reads."""
    assert client.get(path).status_code == 401
    assert client.get(path, headers=user_headers).status_code == 403
    assert client.get(path, headers=admin_headers).status_code in {200, 404}


def test_relation_quality_admin_response(client: Any, admin_headers: dict[str, str]) -> None:
    path = "/relations/quality"
    invalid = client.get(path, params={"function_id": "bad"}, headers=admin_headers)
    assert invalid.status_code == 400
    response = client.get(path, headers=admin_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["overall"]["total"] == 0
    assert body["overall"]["coverage"]["Person"]["with_relation"] == 0
    assert isinstance(body["functions"], list)
    assert body["person_role_links"] == 0
