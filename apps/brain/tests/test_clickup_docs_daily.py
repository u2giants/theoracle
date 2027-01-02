"""#3150: ClickUp Docs are read once a day by themselves. Synthetic data only."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from brain.config import get_settings
from brain.intake import clickup_docs_daily as daily
from tests.test_clickup_permissions import _client, _open_only, _workspace

BASE = "/api/v3/workspaces/W1/docs"


class _Site:
    """A ClickUp workspace with one Doc per name, all in space S."""

    def __init__(self) -> None:
        self.docs = ["D1"]
        self.routes = _workspace({"id": "S", "private": False})
        self.page("D1", "Synthetic guidance")

    def page(self, doc: str, *texts: str) -> None:
        pages = [
            {"id": f"P{n}", "name": f"Page {n}", "content": t, "date_edited": str(1000 + len(t))}
            for n, t in enumerate(texts, 1)
        ]
        self.routes[f"{BASE}/{doc}/pages"] = {"pages": pages}
        self.routes[f"{BASE}/{doc}/page_listing"] = {"pages": pages}

    def space(self, *members: int, private: bool = True) -> None:
        people = [{"user": {"id": m}} for m in members]
        self.routes["/api/v2/team/W1/space"] = _open_only(
            "spaces", [{"id": "S", "private": private, "members": people}]
        )

    def run(self) -> dict[str, Any]:
        self.routes[BASE] = _open_only(
            "docs",
            [{"id": d, "name": d, "parent": {"id": "S", "type": 4}} for d in self.docs],
        )
        with _client(self.routes) as cli:
            return daily.run(get_settings(), client=cli)


@pytest.fixture
def site(db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch) -> _Site:
    def no_wait(cli: httpx.Client, url: str, **kw: Any) -> httpx.Response:
        resp = cli.get(url, **kw)
        resp.raise_for_status()
        return resp

    for module in ("clickup_files", "clickup_docs", "clickup_inventory", "sizing"):
        monkeypatch.setattr(f"brain.intake.{module}.get_retry", no_wait)
    db.execute(
        "INSERT INTO cmap.connector_state (origin) VALUES ('clickup') "
        "ON CONFLICT (origin) DO UPDATE SET cursor = '{}', status = 'healthy', "
        "backoff_until = NULL, last_error = NULL, consecutive_failures = 0"
    )
    db.execute("UPDATE cmap.intake_roster SET active = false")
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, origins) VALUES (%s, ARRAY['clickup'])",
        (uuid.uuid4(),),
    )
    db.commit()
    return _Site()


def _pages(db: Any) -> dict[str, tuple[str, int]]:
    """Live pages: their scope and how many people a limited one is open to."""
    db.rollback()
    return {
        r[0]: (r[1], r[2])
        for r in db.execute(
            "SELECT provider_item_id, visibility_scope, cardinality(allowed_employee_ids) "
            "FROM cmap.source WHERE provider_item_type = 'doc_page' AND retracted_at IS NULL"
        ).fetchall()
    }


def _live(db: Any) -> list[str]:
    return sorted(k for k, (scope, _) in _pages(db).items() if scope != "quarantined")


def _late(db: Any) -> list[dict[str, Any]]:
    db.rollback()
    return daily.without_success(db)


def _forget_success(db: Any) -> None:
    db.execute("UPDATE cmap.connector_state SET cursor = '{}' WHERE origin = 'clickup'")
    db.commit()


def test_new_changed_and_deleted_pages(site: _Site, db: Any) -> None:
    first = site.run()
    assert (first["pages_created"], first["jobs_queued"]) == (1, 1)
    site.page("D1", "Synthetic guidance", "A new page")
    assert site.run()["pages_created"] == 1

    site.page("D1", "Changed guidance", "A new page")
    changed = site.run()
    assert changed["pages_versioned"] + changed["pages_created"] == 1
    assert len(_pages(db)) == 2

    site.page("D1", "Changed guidance")
    assert site.run()["pages_retracted"] == 1
    assert _pages(db) == {"D1:P1": ("workspace", 0)}


def test_permission_changes_apply_in_the_same_run(site: _Site, db: Any) -> None:
    site.run()
    for members, expected in (
        ((1, 2), ("restricted", 2)),
        ((1,), ("restricted", 1)),
        ((1, 2), ("restricted", 2)),
        ((), ("workspace", 0)),
    ):
        site.space(*members, private=bool(members))
        site.run()
        assert _pages(db) == {"D1:P1": expected}


def test_an_opened_page_has_its_names_read(site: _Site, db: Any) -> None:
    """Unchanged text is not read again, and a limited page gave no names."""

    def jobs() -> int:
        return db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'classify_extract'"
        ).fetchone()[0]

    site.run()
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT id, 0, '{}', 'Synthetic guidance', 2 FROM cmap.source "
        "WHERE provider_item_id = 'D1:P1'"
    )
    db.commit()
    site.space(1)
    closed = site.run()
    assert (closed["pages_limited"], closed["pages_opened"], jobs()) == (1, 0, 0)
    site.space(private=False)
    opened = site.run()
    assert (opened["pages_limited"], opened["pages_opened"], jobs()) == (0, 1, 1)
    again = site.run()
    assert (again["pages_limited"], again["pages_opened"], jobs()) == (0, 0, 1)


def test_the_collection_queues_and_runs_it(
    site: _Site, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.intake import collect

    cfg = get_settings().model_copy(
        update={"brain_intake_collect_enabled": True, "brain_intake_max_usd": 1.0}
    )
    assert collect.maybe_queue_intake_collect(cfg)
    db.rollback()
    (payload,) = db.execute(
        "SELECT payload FROM cmap.job WHERE payload->>'mode' = 'clickup_docs'"
    ).fetchone()
    ran = []
    monkeypatch.setattr(daily, "run", lambda _settings: ran.append(1) or {})
    collect.handle_intake_collect({"payload": payload})
    assert ran == [1]


def test_a_failed_doc_stops_no_other_and_is_no_success(site: _Site, db: Any) -> None:
    site.docs = ["D1", "D2"]
    site.page("D2", "Second guidance")
    site.run()
    assert _late(db) == []
    _forget_success(db)

    site.space(1)
    site.routes[f"{BASE}/D1/pages"] = (500, {})
    site.page("D2", "Second guidance", "Written meanwhile")
    with pytest.raises(httpx.HTTPStatusError):
        site.run()
    # The unread Doc lost its wider access too, and D2 was read.
    limited = ("restricted", 1)
    assert _pages(db) == {"D1:P1": limited, "D2:P1": limited, "D2:P2": limited}
    assert [r["stage"] for r in _late(db)] == ["clickup_docs"]
    # The collection of tasks goes on as if nothing happened.
    assert db.execute(
        "SELECT status, consecutive_failures, backoff_until FROM cmap.connector_state "
        "WHERE origin = 'clickup'"
    ).fetchone() == ("healthy", 0, None)

    site.page("D1", "Synthetic guidance")
    site.run()
    assert _late(db) == []


def test_a_retry_reads_only_the_unread_docs(site: _Site, db: Any) -> None:
    """A Doc that can never be read must not have every Doc listed again and again."""
    site.docs = ["D1", "D2"]
    site.page("D2", "Second guidance")
    good = site.routes[f"{BASE}/D1/pages"]
    asked: list[str] = []

    def answer(doc: str, body: Any) -> Any:
        return lambda _r: asked.append(doc) or body

    site.routes[f"{BASE}/D1/pages"] = answer("D1", None)
    site.routes[f"{BASE}/D2/pages"] = answer("D2", site.routes[f"{BASE}/D2/pages"])
    for expected in (["D1", "D2"], ["D1"], ["D1"]):
        asked.clear()
        with pytest.raises(ValueError):
            site.run()
        assert asked == expected
        assert len(_late(db)) == 1

    # A day after the last whole reading every Doc is read again.
    db.execute(
        "UPDATE cmap.connector_state SET cursor = jsonb_set(cursor, "
        "'{clickup_docs_rest,at}', to_jsonb(now() - interval '24 hours')) "
        "WHERE origin = 'clickup'"
    )
    db.commit()
    asked.clear()
    with pytest.raises(ValueError):
        site.run()
    assert asked == ["D1", "D2"]

    def cursor(path: str) -> str:
        db.rollback()
        return db.execute(
            f"SELECT cursor#>>'{path}' FROM cmap.connector_state WHERE origin = 'clickup'"
        ).fetchone()[0]

    # The success counts from the last whole reading, so the next is not put off.
    whole = cursor("{clickup_docs_rest,at}")
    site.routes[f"{BASE}/D1/pages"] = answer("D1", good)
    asked.clear()
    site.run()
    assert asked == ["D1"]
    assert cursor("{clickup_content_docs_at}") == whole
    assert _late(db) == []
    asked.clear()
    site.run()
    assert asked == ["D1", "D2"]


def test_an_unread_doc_deleted_meanwhile_is_not_tried_again(site: _Site, db: Any) -> None:
    site.docs = ["D1", "D2"]
    site.page("D2", "Second guidance")
    site.run()
    _forget_success(db)
    site.routes[f"{BASE}/D1/pages"] = (500, {})
    with pytest.raises(httpx.HTTPStatusError):
        site.run()
    site.docs = ["D2"]
    # The retry has nothing left to read; the next whole reading withdraws it.
    assert site.run()["docs_withdrawn"] == 0
    assert _late(db) == []
    assert site.run()["docs_withdrawn"] == 1
    assert _live(db) == ["D2:P1"]


def test_an_unread_doc_never_gets_wider_access(site: _Site, db: Any) -> None:
    site.space(1)
    site.run()
    site.routes[f"{BASE}/D1/pages"] = (500, {})
    for members in ((1, 2), ()):
        site.space(*members, private=bool(members))
        with pytest.raises(httpx.HTTPStatusError):
            site.run()
        assert _pages(db) == {"D1:P1": ("restricted", 1)}


def test_a_refused_list_is_no_success_and_withdraws_nothing(site: _Site, db: Any) -> None:
    site.run()
    _forget_success(db)
    site.routes[BASE] = (403, {})
    with _client(site.routes) as cli, pytest.raises(RuntimeError, match="list of Docs"):
        daily.run(get_settings(), client=cli)
    assert _pages(db) == {"D1:P1": ("workspace", 0)}
    assert len(_late(db)) == 1


def test_queued_once_a_day_and_again_after_a_failure(site: _Site, db: Any) -> None:
    def job(state: str, minutes: int) -> None:
        db.execute(
            "UPDATE cmap.job SET state = %s, finished_at = now() - make_interval(mins => %s) "
            "WHERE payload->>'mode' = 'clickup_docs'",
            (state, minutes),
        )

    def success(hours: int) -> None:
        db.execute(
            "UPDATE cmap.connector_state SET cursor = jsonb_build_object("
            "'clickup_content_docs_at', now() - make_interval(hours => %s)) "
            "WHERE origin = 'clickup'",
            (hours,),
        )

    assert daily.queue_when_due(db)
    assert not daily.queue_when_due(db)
    job("failed", 10)
    assert not daily.queue_when_due(db)
    job("failed", 31)
    assert daily.queue_when_due(db)
    job("done", 31)
    success(22)
    assert not daily.queue_when_due(db)
    success(25)
    db.execute("UPDATE cmap.connector_state SET status = 'paused' WHERE origin = 'clickup'")
    assert not daily.queue_when_due(db)
    assert daily.without_success(db) == []
    db.execute("UPDATE cmap.connector_state SET status = 'healthy' WHERE origin = 'clickup'")
    assert daily.queue_when_due(db)
    db.rollback()


def test_health_page_names_a_reading_that_stopped(
    site: _Site, client: Any, admin_headers: dict[str, str]
) -> None:
    def late() -> list[dict[str, Any]]:
        return client.get("/sources/health", headers=admin_headers).json()[
            "steps_without_success"
        ]

    assert {"stage": "clickup_docs", "last_success_at": None} in late()
    site.run()
    assert "clickup_docs" not in [row["stage"] for row in late()]


def test_both_page_requests_missing_narrows_and_retries(site: _Site, db: Any) -> None:
    site.run()
    _forget_success(db)
    site.space(1)
    for path in ("page_listing", "pages"):
        site.routes[f"{BASE}/D1/{path}"] = (404, {})
    with pytest.raises(RuntimeError, match="404"):
        site.run()
    assert _pages(db) == {"D1:P1": ("restricted", 1)}
    assert _late(db)
    site.page("D1", "Synthetic guidance")
    site.run()
    assert not _late(db)


def test_content_collects_sibling_files_before_reporting_failure(
    site: _Site, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.intake import collect

    site.routes[BASE] = _open_only(
        "docs", [{"id": d, "parent": {"type": 4, "id": "S"}} for d in ("D1", "D2")]
    )
    site.routes[f"{BASE}/D1/pages"] = (500, {})
    site.page("D2", "See https://example.invalid/guide.pdf")
    saved: list[str] = []

    def save(conn: Any, client: Any, cand: Any, **kwargs: Any) -> dict[str, str]:
        saved.append(cand.parent_id)
        return {"status": "created"}

    monkeypatch.setattr("brain.intake.clickup_files.ingest_attachment_candidate", save)
    with _client(site.routes) as cli:
        result = collect.run_clickup_content(
            get_settings(), client=cli, include_fields_refresh=False
        )
    assert saved == ["D2:P1"]
    assert result["interrupted"]
    assert _late(db)


@pytest.mark.parametrize("refused", [True, False])
def test_partial_content_cannot_postpone_daily_run(
    site: _Site, db: Any, refused: bool
) -> None:
    from brain.intake import collect

    listing = _open_only("docs", [{"id": "D1", "parent": {"type": 4, "id": "S"}}])
    site.routes[BASE] = lambda r: (
        (403, {}) if refused and r.url.params.get("archived") == "true" else listing(r)
    )
    with _client(site.routes) as cli:
        result = collect.run_clickup_content(
            get_settings(), client=cli, include_files=refused, include_fields_refresh=False
        )
    assert result["docs"]["pages_created"] == 1
    assert bool(result.get("interrupted")) == refused
    assert _late(db)
