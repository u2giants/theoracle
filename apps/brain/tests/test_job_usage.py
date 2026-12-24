"""One recorder for a job's model usage (#2101)."""

from __future__ import annotations

from typing import Any

import pytest

from brain import job_usage


def _job(db: Any) -> str:
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('extract_flat', '{\"keep\": 1}'::jsonb) "
        "RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    return job_id


def _payload(db: Any, job_id: str) -> dict[str, Any]:
    db.rollback()
    return db.execute("SELECT payload FROM cmap.job WHERE id = %s", (job_id,)).fetchone()[0]


def test_replaces_usage(db: Any) -> None:
    job_id = _job(db)
    job_usage.record_job_usage(job_id, {"calls": 2, "tokens": 10})
    job_usage.record_job_usage(job_id, {"calls": 3})
    assert _payload(db, job_id) == {"keep": 1, "usage": {"calls": 3}}


def test_adds_to_prior_usage(db: Any) -> None:
    job_id = _job(db)
    job_usage.record_job_usage(job_id, {"calls": 2, "tokens": 10}, add=True)
    job_usage.record_job_usage(job_id, {"calls": 3, "images": 1}, add=True)
    assert _payload(db, job_id) == {
        "keep": 1,
        "usage": {"calls": 5, "tokens": 10, "images": 1},
    }


def test_no_job_id_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected() -> None:
        pytest.fail("nothing to record must not open a connection")

    monkeypatch.setattr(job_usage, "get_pool", unexpected)
    job_usage.record_job_usage(None, {"calls": 1})
    job_usage.record_job_usage("job", {})
