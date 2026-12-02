"""POST /jobs/retry-failed: one copy of each (kind, payload) piece of work.

Failed rows are grouped by kind and payload (jsonb equality). Only the newest
row of each group is requeued, none when the same work is already queued or
running, and the rest are marked ``superseded`` so later clicks skip them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

BASE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


def _insert_job(
    db: Any,
    kind: str,
    payload: str = "{}",
    *,
    minute: int,
    state: str = "failed",
    error: str | None = None,
) -> str:
    """Insert one ``cmap.job`` row with an explicit ``created_at``; return its id."""
    row = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, error, created_at) "
        "VALUES (%s, %s::jsonb, %s, %s, %s) RETURNING id",
        (kind, payload, state, error, BASE_TIME + timedelta(minutes=minute)),
    ).fetchone()
    return str(row[0])


def _job_states(db: Any) -> dict[str, tuple[str, str | None]]:
    rows = db.execute("SELECT id, state, error FROM cmap.job").fetchall()
    return {str(job_id): (state, error) for job_id, state, error in rows}


def test_whole_company_duplicates_requeue_once(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    ids = [_insert_job(db, "evaluate", minute=minute) for minute in (3, 0, 4, 1, 2)]
    db.commit()
    newest = ids[2]  # minute 4 is the newest of the five

    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {"requeued": 1, "by_kind": {"evaluate": 1}, "superseded": 4}
    db.commit()

    states = _job_states(db)
    assert states[newest][0] == "queued"
    for job_id in ids:
        if job_id == newest:
            continue
        assert states[job_id] == ("failed", f"superseded by retry of {newest}")


def test_per_source_jobs_all_requeue(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    ids = [
        _insert_job(
            db,
            "read_source",
            f'{{"source_id": "{source}"}}',
            minute=minute,
        )
        for minute, source in enumerate(("src-a", "src-b", "src-c"))
    ]
    db.commit()

    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {"requeued": 3, "by_kind": {"read_source": 3}, "superseded": 0}
    db.commit()

    states = _job_states(db)
    assert all(states[job_id][0] == "queued" for job_id in ids)


def test_mixed_scope_process_pass(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    whole = [_insert_job(db, "process_pass", minute=minute) for minute in range(3)]
    per_source = [
        _insert_job(db, "process_pass", '{"source_id": "src-a"}', minute=10),
        _insert_job(db, "process_pass", '{"source_id": "src-b"}', minute=11),
    ]
    db.commit()

    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {
        "requeued": 3,
        "by_kind": {"process_pass": 3},
        "superseded": 2,
    }
    db.commit()

    states = _job_states(db)
    assert states[whole[2]][0] == "queued"
    assert states[whole[0]] == ("failed", f"superseded by retry of {whole[2]}")
    assert states[whole[1]] == ("failed", f"superseded by retry of {whole[2]}")
    assert all(states[job_id][0] == "queued" for job_id in per_source)


def test_skip_when_already_queued(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    failed = [_insert_job(db, "communities", minute=minute) for minute in (0, 1)]
    _insert_job(db, "communities", minute=5, state="queued")
    db.commit()

    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {"requeued": 0, "by_kind": {}, "superseded": 2}
    db.commit()

    states = _job_states(db)
    for job_id in failed:
        assert states[job_id] == (
            "failed",
            "superseded: already queued or running",
        )


def test_second_click_does_not_replay(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    ids = [_insert_job(db, "evaluate", minute=minute) for minute in range(3)]
    db.commit()
    keeper = ids[2]

    first = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert first == {"requeued": 1, "by_kind": {"evaluate": 1}, "superseded": 2}
    db.execute("UPDATE cmap.job SET state = 'done' WHERE id = %s", (keeper,))
    db.commit()

    second = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert second == {"requeued": 0, "by_kind": {}, "superseded": 0}
    db.commit()

    states = _job_states(db)
    assert states[keeper][0] == "done"


def test_continuation_payload_is_separate(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    _insert_job(db, "communities", minute=0)
    _insert_job(db, "communities", '{"continuation": true}', minute=1)
    db.commit()

    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {"requeued": 2, "by_kind": {"communities": 2}, "superseded": 0}


def test_payload_key_order_does_not_matter(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    ids = [
        _insert_job(db, "communities", '{"a":1,"b":2}', minute=0),
        _insert_job(db, "communities", '{"b":2,"a":1}', minute=1),
    ]
    db.commit()

    body = client.post("/jobs/retry-failed", headers=admin_headers).json()
    assert body == {"requeued": 1, "by_kind": {"communities": 1}, "superseded": 1}
    db.commit()

    states = _job_states(db)
    assert states[ids[1]][0] == "queued"
    assert states[ids[0]] == ("failed", f"superseded by retry of {ids[1]}")
