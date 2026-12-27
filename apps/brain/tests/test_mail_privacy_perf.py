"""Performance and fail-closed cache tests for mail_privacy (#2663)."""

from __future__ import annotations

import contextlib
import json
from typing import Any
from uuid import uuid4

import pytest
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route
from starlette.testclient import TestClient

from brain import db as brain_db
from brain import mail_privacy


class _Pool:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def connection(self) -> Any:
        return contextlib.nullcontext(self._conn)


class _QueryLog:
    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql: str, params: Any = None) -> Any:
        self.queries.append(sql)
        if params is None:
            return self._conn.execute(sql)
        return self._conn.execute(sql, params)


def _insert_source(
    db: Any,
    *,
    title: str,
    origin: str | None = None,
    external_ref: str | None = None,
    original_filename: str | None = None,
    retracted: bool = False,
) -> str:
    sha = uuid4().hex
    row = db.execute(
        "INSERT INTO cmap.source "
        "(kind, title, original_filename, storage_path, sha256, bytes, origin, external_ref, retracted_at) "
        "VALUES ('text', %s, %s, %s, %s, 10, %s, %s, CASE WHEN %s THEN now() ELSE NULL END) "
        "RETURNING id::text",
        (title, original_filename, f"synthetic/{sha}.txt", sha, origin, external_ref, retracted),
    ).fetchone()
    db.commit()
    return str(row[0])


def _make_app(body: bytes, path: str = "/graph", on_request: Any = None) -> TestClient:
    def handler(request: Any) -> Response:
        if on_request is not None:
            on_request()
        return Response(body, media_type="application/json")

    app = Starlette(routes=[Route(path, handler)])
    app.add_middleware(mail_privacy.MailPrivacyMiddleware)
    return TestClient(app)


def test_unchanged_payload_skips_second_json_dumps(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = b'{\n  "nodes": [ {"id": "' + str(uuid4()).encode() + b'"} ]\n}'
    dumps_calls: list[Any] = []
    real_dumps = json.dumps

    def spy_dumps(*args: Any, **kwargs: Any) -> str:
        dumps_calls.append(args[0])
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(brain_db, "get_pool", lambda: _Pool(db))
    monkeypatch.setattr(mail_privacy.json, "dumps", spy_dumps)

    client = _make_app(raw)
    response = client.get("/graph")

    assert response.status_code == 200
    assert response.content == raw
    # Only _rights_and_spaces_stamp serializes ClickUp spaces; the payload is never re-dumped.
    assert len(dumps_calls) == 1
    assert not isinstance(dumps_calls[0], dict) or "nodes" not in dumps_calls[0]

    # Confirm the spy catches json.dumps on the redacted path too.
    dumps_calls.clear()
    email_id = _insert_source(db, title="Synthetic hidden title", origin="email")
    redacted_raw = real_dumps({"rows": [{"id": email_id, "title": "Synthetic hidden title"}]}).encode(
        "utf-8"
    )
    redacted = _make_app(redacted_raw).get("/graph")
    assert redacted.status_code == 200
    assert b"Synthetic hidden title" not in redacted.content
    assert any(isinstance(arg, dict) and "rows" in arg for arg in dumps_calls)


def test_withheld_ids_skips_empty_chunk_and_source_branches(db: Any) -> None:
    log = _QueryLog(db)
    assert mail_privacy.withheld_ids(log, set(), set()) == ({}, {})
    assert log.queries == []

    log.queries.clear()
    assert mail_privacy.withheld_ids(log, {str(uuid4())}, set()) == ({}, {})
    assert any("FROM cmap.source" in q for q in log.queries)
    assert not any("FROM cmap.chunk" in q for q in log.queries)

    log.queries.clear()
    assert mail_privacy.withheld_ids(log, set(), {str(uuid4())}) == ({}, {})
    assert any("FROM cmap.chunk" in q for q in log.queries)
    assert not any("FROM cmap.source s WHERE" in q for q in log.queries)


def test_cache_eliminates_repeat_non_source_uuid_queries(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _QueryLog(db)
    monkeypatch.setattr(brain_db, "get_pool", lambda: _Pool(log))

    nodes = [{"id": str(uuid4()), "label": f"n{i}"} for i in range(2000)]
    body = json.dumps({"nodes": nodes}).encode("utf-8")
    client = _make_app(body)

    first = client.get("/graph")
    assert first.status_code == 200
    assert first.content == body
    assert sum("FROM cmap.source" in q for q in log.queries) == 4
    assert sum("FROM cmap.chunk" in q for q in log.queries) == 0

    log.queries.clear()
    second = client.get("/graph")
    assert second.status_code == 200
    assert second.content == body
    assert not any("FROM cmap.source" in q for q in log.queries)
    assert not any("FROM cmap.chunk" in q for q in log.queries)


def test_cache_still_redacts_bare_source_id(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    email_id = _insert_source(
        db,
        title="Synthetic mail subject",
        origin="email",
        original_filename="synthetic.txt",
    )
    body = json.dumps(
        {
            "sources": [
                {
                    "id": email_id,
                    "title": "Synthetic mail subject",
                    "storage_path": "synthetic/private.txt",
                }
            ]
        }
    ).encode("utf-8")
    monkeypatch.setattr(brain_db, "get_pool", lambda: _Pool(db))
    client = _make_app(body, path="/sources")

    for _ in range(2):
        resp = client.get("/sources")
        assert resp.status_code == 200
        text = resp.text
        assert "Synthetic mail subject" not in text
        assert "storage_path" not in text
        row = resp.json()["sources"][0]
        assert row["raw_withheld"] is True
        assert row["reference"] == {"system": "email"}


def test_clickup_space_flip_invalidates_cache(db: Any) -> None:
    prior_cursor = db.execute(
        "SELECT cursor FROM cmap.connector_state WHERE origin = 'clickup'"
    ).fetchone()
    task_id = f"task-{uuid4().hex[:8]}"
    ext_id = f"task:{task_id}:header"
    non_source_id = str(uuid4())
    try:
        db.execute(
            "INSERT INTO cmap.connector_state (origin, cursor) "
            "VALUES ('clickup', '{\"clickup_spaces\": {\"S1\": false}}'::jsonb) "
            "ON CONFLICT (origin) DO UPDATE SET cursor = '{\"clickup_spaces\": {\"S1\": false}}'::jsonb"
        )
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, raw) "
            "VALUES ('clickup', %s, %s, '{\"space\": {\"id\": \"S1\"}}'::jsonb)",
            (ext_id, task_id),
        )
        sid = _insert_source(
            db, title="Synthetic ClickUp title", origin="clickup", external_ref=task_id
        )
        open_out = mail_privacy.redact_mail(
            db,
            [
                {"id": sid, "title": "Synthetic ClickUp title", "quote": "open quote"},
                {"id": non_source_id, "label": "entity"},
            ],
        )
        assert "raw_withheld" not in open_out[0]
        assert open_out[0]["quote"] == "open quote"
        assert len(mail_privacy._withheld_cache) == 1

        # Flip space to private without advancing cmap.rights_version.
        db.execute(
            "UPDATE cmap.connector_state SET cursor = '{\"clickup_spaces\": {\"S1\": true}}'::jsonb "
            "WHERE origin = 'clickup'"
        )
        db.commit()
        hidden_out = mail_privacy.redact_mail(
            db, [{"id": sid, "title": "Synthetic ClickUp title", "quote": "open quote"}]
        )
        assert hidden_out[0]["raw_withheld"] is True
        assert "quote" not in hidden_out[0]
        assert "Synthetic ClickUp title" not in json.dumps(hidden_out)
        assert len(mail_privacy._withheld_cache) == 0

        # Flipping back open clears the cache again and restores visibility.
        db.execute(
            "UPDATE cmap.connector_state SET cursor = '{\"clickup_spaces\": {\"S1\": false}}'::jsonb "
            "WHERE origin = 'clickup'"
        )
        db.commit()
        reopened_out = mail_privacy.redact_mail(
            db, [{"id": sid, "title": "Synthetic ClickUp title", "quote": "open quote"}]
        )
        assert "raw_withheld" not in reopened_out[0]
        assert reopened_out[0]["quote"] == "open quote"
    finally:
        db.execute(
            "DELETE FROM cmap.intake_item WHERE origin = 'clickup' AND external_id = %s",
            (ext_id,),
        )
        if prior_cursor is None:
            db.execute("DELETE FROM cmap.connector_state WHERE origin = 'clickup'")
        else:
            db.execute(
                "UPDATE cmap.connector_state SET cursor = %s WHERE origin = 'clickup'",
                (json.dumps(prior_cursor[0]),),
            )
        db.commit()


def test_rights_move_mid_request_still_returns_503(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(brain_db, "get_pool", lambda: _Pool(db))
    cached_id = str(uuid4())
    mail_privacy.withheld_ids(db, {cached_id}, set())
    assert len(mail_privacy._withheld_cache) == 1

    def bump_rights() -> None:
        db.execute("UPDATE cmap.rights_version SET version = version + 1 WHERE id = 1")
        db.commit()

    marker = "synthetic-sensitive-marker"
    other_id = str(uuid4())
    body = json.dumps({"id": other_id, "text": marker}).encode("utf-8")
    response = _make_app(body, on_request=bump_rights).get("/graph")

    assert response.status_code == 503
    assert response.json() == {"detail": mail_privacy.NOT_SHOWN}
    assert marker not in response.text
    assert cached_id not in mail_privacy._withheld_cache._absent


def test_existing_open_source_reclassified_is_redacted(db: Any) -> None:
    open_id = _insert_source(db, title="Synthetic upload", origin=None)
    sample = [{"id": open_id, "title": "Synthetic upload", "quote": "synthetic text"}]

    first = mail_privacy.redact_mail(db, sample)
    assert "raw_withheld" not in first[0]
    assert first[0]["quote"] == "synthetic text"
    assert len(mail_privacy._withheld_cache) == 0

    # Reclassify without advancing cmap.rights_version or clickup_spaces.
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (open_id,))
    db.commit()
    second = mail_privacy.redact_mail(db, sample)
    assert second[0]["raw_withheld"] is True
    assert "quote" not in second[0]
    assert "Synthetic upload" not in json.dumps(second)

    # Retracted open uploads re-activated as withheld (visibility.py path) are also uncached.
    retracted_id = _insert_source(
        db, title="Synthetic retracted upload", origin=None, retracted=True
    )
    retracted_sample = [
        {"id": retracted_id, "title": "Synthetic retracted upload", "quote": "retracted quote"}
    ]
    assert "raw_withheld" not in mail_privacy.redact_mail(db, retracted_sample)[0]
    assert len(mail_privacy._withheld_cache) == 0

    db.execute(
        "UPDATE cmap.source SET origin = 'email', retracted_at = NULL WHERE id = %s",
        (retracted_id,),
    )
    db.commit()
    after_restore = mail_privacy.redact_mail(db, retracted_sample)
    assert after_restore[0]["raw_withheld"] is True
    assert "retracted quote" not in json.dumps(after_restore)


def test_cache_size_stays_bounded(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    mail_privacy.clear_withheld_cache()
    monkeypatch.setattr(mail_privacy._withheld_cache, "_maxsize", 200)
    mail_privacy.withheld_ids(db, {str(uuid4()) for _ in range(500)}, set())
    assert len(mail_privacy._withheld_cache) == 200

    # Verify the production cap holds when flooded past 100,000 entries.
    monkeypatch.setattr(
        mail_privacy._withheld_cache, "_maxsize", mail_privacy._CACHE_MAXSIZE
    )
    mail_privacy.clear_withheld_cache()
    stamp = (1, "null")
    mail_privacy._withheld_cache.partition(stamp, [])
    mail_privacy._withheld_cache.record_absent(
        stamp, [str(uuid4()) for _ in range(mail_privacy._CACHE_MAXSIZE + 5_000)]
    )
    assert len(mail_privacy._withheld_cache) == mail_privacy._CACHE_MAXSIZE
