"""POST /jobs/retry-partial-extractions: scoped retry of failed chunk extractions."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Json

BASE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


def _seed_source(
    db: Any,
    tag: str,
    *,
    origin: str | None = "email",
    read_state: str = "partial",
    minute: int = 0,
    failed_stages: tuple[str, ...] = ("relations",),
) -> tuple[str, str]:
    """Insert one source, one chunk, and optional failed extraction rows."""
    row = db.execute(
        "INSERT INTO cmap.source "
        "(kind, title, storage_path, sha256, bytes, origin, read_state, created_at) "
        "VALUES ('text', %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            f"retry-partial {tag}",
            f"test/retry-partial-{tag}.txt",
            hashlib.sha256(tag.encode()).hexdigest(),
            12,
            origin,
            read_state,
            BASE_TIME + timedelta(minutes=minute),
        ),
    ).fetchone()
    source_id = str(row[0])
    chunk_row = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, %s, %s, %s) RETURNING id",
        (source_id, Json({}), f"chunk text {tag}", 4),
    ).fetchone()
    chunk_id = str(chunk_row[0])
    for stage in failed_stages:
        db.execute(
            "INSERT INTO cmap.extraction "
            "(chunk_id, stage, prompt_hash, model, payload, error) "
            "VALUES (%s, %s, 'failed', '-', '{}'::jsonb, 'transient 429')",
            (chunk_id, stage),
        )
    db.commit()
    return source_id, chunk_id


def test_retry_partial_requires_admin(
    client: Any, user_headers: dict[str, str]
) -> None:
    assert client.post("/jobs/retry-partial-extractions").status_code == 401
    assert (
        client.post(
            "/jobs/retry-partial-extractions", headers={"x-brain-token": "wrong"}
        ).status_code
        == 401
    )
    assert (
        client.post("/jobs/retry-partial-extractions", headers=user_headers).status_code
        == 403
    )


def test_retry_partial_scopes_origins_routes_stages_and_preserves_chunks(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    email_rel, email_rel_chunk = _seed_source(
        db,
        "email-rel",
        origin="email",
        read_state="partial",
        minute=1,
        failed_stages=("relations",),
    )
    teams_both, _ = _seed_source(
        db,
        "teams-both",
        origin="teams_chat",
        read_state="failed",
        minute=2,
        failed_stages=("flat", "relations"),
    )
    email_active, _ = _seed_source(
        db,
        "email-active",
        origin="email",
        read_state="partial",
        minute=3,
        failed_stages=("relations",),
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state) "
        "VALUES ('relations', %s, 'queued')",
        (Json({"source_id": email_active}),),
    )
    # Must not be touched when filtering origins=["email", "teams_chat"].
    clickup_src, _ = _seed_source(
        db,
        "clickup",
        origin="clickup",
        read_state="failed",
        minute=4,
        failed_stages=("flat",),
    )
    # Must not be touched when read_state is already 'read' or no extraction errors exist.
    already_read, _ = _seed_source(
        db,
        "email-read",
        origin="email",
        read_state="read",
        minute=5,
        failed_stages=("relations",),
    )
    no_err_partial, _ = _seed_source(
        db,
        "email-no-err",
        origin="email",
        read_state="partial",
        minute=6,
        failed_stages=(),
    )
    retracted, _ = _seed_source(db, "email-retracted", minute=7)
    db.execute(
        "UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (retracted,)
    )
    db.execute(
        "UPDATE cmap.source SET read_error = 'transient 429' WHERE id = ANY(%s::uuid[])",
        ([email_rel, teams_both, retracted],),
    )
    db.commit()

    state_query = "SELECT read_state, read_error FROM cmap.source WHERE id = %s"
    dry = client.post(
        "/jobs/retry-partial-extractions",
        headers=admin_headers,
        json={"origins": ["email", "teams_chat"], "dry_run": True},
    )
    assert dry.status_code == 200
    assert dry.json() == {
        "dry_run": True,
        "classify_extract_queued": 1,
        "relations_queued": 1,
        "skipped_active": 1,
        "by_origin": {"email": 1, "teams_chat": 1},
    }
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 1
    assert db.execute(state_query, (email_rel,)).fetchone() == (
        "partial",
        "transient 429",
    )
    assert db.execute(state_query, (teams_both,)).fetchone() == (
        "failed",
        "transient 429",
    )

    run = client.post(
        "/jobs/retry-partial-extractions",
        headers=admin_headers,
        json={"origins": ["email", "teams_chat"]},
    )
    assert run.status_code == 200
    assert run.json() == {
        "dry_run": False,
        "classify_extract_queued": 1,
        "relations_queued": 1,
        "skipped_active": 1,
        "by_origin": {"email": 1, "teams_chat": 1},
    }

    queued = db.execute(
        "SELECT kind, payload->>'source_id', lane FROM cmap.job "
        "WHERE payload->>'source_id' IN (%s, %s) ORDER BY kind",
        (email_rel, teams_both),
    ).fetchall()
    assert queued == [
        ("classify_extract", teams_both, "main"),
        ("relations", email_rel, "main"),
    ]
    assert db.execute(state_query, (email_rel,)).fetchone() == ("extracting", None)
    assert db.execute(state_query, (teams_both,)).fetchone() == ("extracting", None)
    assert db.execute(state_query, (retracted,)).fetchone() == (
        "partial",
        "transient 429",
    )
    # Chunks remain intact; ineligible sources get no jobs.
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.chunk WHERE id = %s", (email_rel_chunk,)
        ).fetchone()[0]
        == 1
    )
    untouched = db.execute(
        "SELECT count(*) FROM cmap.job WHERE payload->>'source_id' IN (%s, %s, %s, %s)",
        (clickup_src, already_read, no_err_partial, retracted),
    ).fetchone()[0]
    assert untouched == 0

    # Newly queued sources are now extracting and no longer candidates.
    second = client.post(
        "/jobs/retry-partial-extractions",
        headers=admin_headers,
        json={"origins": ["email", "teams_chat"]},
    )
    assert second.status_code == 200
    assert second.json() == {
        "dry_run": False,
        "classify_extract_queued": 0,
        "relations_queued": 0,
        "skipped_active": 1,
        "by_origin": {},
    }


def test_retry_partial_respects_limit_and_empty_body(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    _seed_source(db, "first", origin="email", read_state="partial", minute=1)
    _seed_source(db, "second", origin="clickup", read_state="failed", minute=2)

    limited = client.post(
        "/jobs/retry-partial-extractions",
        headers=admin_headers,
        json={"limit": 1},
    )
    assert limited.status_code == 200
    assert limited.json() == {
        "dry_run": False,
        "classify_extract_queued": 0,
        "relations_queued": 1,
        "skipped_active": 0,
        "by_origin": {"email": 1},
    }

    rest = client.post("/jobs/retry-partial-extractions", headers=admin_headers)
    assert rest.status_code == 200
    assert rest.json() == {
        "dry_run": False,
        "classify_extract_queued": 0,
        "relations_queued": 1,
        "skipped_active": 0,
        "by_origin": {"clickup": 1},
    }


def test_retry_partial_can_select_only_uploads(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    """Uploads have no origin; ``unknown`` picks them and nothing else."""
    upload, _ = _seed_source(db, "upload", origin=None, read_state="failed", minute=9)
    _seed_source(db, "older-email", origin="email", minute=1)
    _seed_source(db, "upload-no-error", origin=None, minute=2, failed_stages=())

    body = client.post(
        "/jobs/retry-partial-extractions",
        headers=admin_headers,
        json={"origins": ["unknown"]},
    ).json()

    assert body["relations_queued"] == 1
    assert body["classify_extract_queued"] == 0
    assert body["by_origin"] == {"unknown": 1}
    jobs = db.execute(
        "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'relations'"
    ).fetchall()
    assert [row[0] for row in jobs] == [upload]


def test_retry_can_rerun_uploads_read_by_an_earlier_method(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    """Only read uploads with no output from the current method are queued."""
    from brain.config import get_settings
    from brain.extract import pair_relations, relations

    current = (
        pair_relations.prompt_hash()
        if pair_relations.enabled(get_settings())
        else relations.relations_prompt_hash()
    )

    def seed(tag: str, prompt_hash: str, **kwargs: Any) -> str:
        source_id, chunk_id = _seed_source(
            db, tag, read_state="read", failed_stages=(), **kwargs
        )
        db.execute(
            "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
            "VALUES (%s, 'relations', %s, 'm', '{}'::jsonb)",
            (chunk_id, prompt_hash),
        )
        db.commit()
        return source_id

    old = seed("old-upload", "earlier-method", origin=None)
    seed("new-upload", current, origin=None)
    seed("old-email", "earlier-method", origin="email")
    _seed_source(db, "failed-upload", origin=None, read_state="failed")

    def post() -> dict[str, Any]:
        return client.post(
            "/jobs/retry-partial-extractions",
            headers=admin_headers,
            json={"outdated_uploads": True},
        ).json()

    assert post()["relations_queued"] == 1
    jobs = db.execute(
        "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'relations'"
    ).fetchall()
    assert [row[0] for row in jobs] == [old]
    assert post()["relations_queued"] == 0
    both = client.post(
        "/jobs/retry-partial-extractions",
        headers=admin_headers,
        json={"outdated_uploads": True, "origins": ["email"]},
    )
    assert both.status_code == 400
