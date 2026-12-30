"""One report build a night (#3085)."""

from __future__ import annotations

from typing import Any


def _waiting(db: Any) -> list[tuple[bool, dict[str, Any]]]:
    """Each waiting report build: whether it waits for later, and its payload."""
    rows = db.execute(
        "SELECT run_after > now(), payload FROM cmap.job "
        "WHERE kind = 'communities' AND state = 'queued'"
    ).fetchall()
    db.commit()
    return rows


def _add(db: Any, kind: str, state: str, minutes_ago: int = 0) -> None:
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at, finished_at) "
        "SELECT %s, '{}', %s, at, CASE WHEN %s IN ('done', 'failed') THEN at END "
        "FROM (SELECT now() - make_interval(mins => %s) AS at) t",
        (kind, state, state, minutes_ago),
    )
    db.commit()


def test_a_change_after_tonights_build_waits_for_the_next_night(db: Any) -> None:
    from brain.graph.project import _enqueue_communities

    _enqueue_communities()  # none ran since last night: it cannot wait
    assert _waiting(db) == [(False, {})]
    db.execute("UPDATE cmap.job SET state = 'done', started_at = now(), finished_at = now()")
    db.commit()

    _enqueue_communities()
    _enqueue_communities()

    assert _waiting(db) == [(True, {})]
    hour, within_a_day = db.execute(
        "SELECT to_char(run_after AT TIME ZONE 'America/New_York', 'HH24:MI'), "
        "run_after < now() + interval '25 hours' FROM cmap.job WHERE state = 'queued'"
    ).fetchone()
    db.commit()
    assert (hour, within_a_day) == ("01:00", True)


def test_the_hourly_chain_queues_for_the_night_too(db: Any) -> None:
    from brain.chain import run_ensure_chain

    _add(db, "communities", "done")
    _add(db, "project", "done")
    db.execute("UPDATE cmap.job SET finished_at = now() + interval '1 second'")
    db.commit()

    run_ensure_chain()

    assert _waiting(db) == [(True, {})]


def test_a_failed_night_is_made_up_after_the_cooldown(db: Any) -> None:
    from brain.chain import run_ensure_chain
    from brain.graph.project import _enqueue_communities

    _add(db, "communities", "running")
    _enqueue_communities()  # a change during the build
    db.execute("UPDATE cmap.job SET state = 'failed', finished_at = now() WHERE state = 'running'")
    db.commit()

    run_ensure_chain()
    assert [later for later, _ in _waiting(db)] == [True]  # just failed: not yet

    db.execute(
        "UPDATE cmap.job SET finished_at = now() - interval '7 hours' WHERE state = 'failed'"
    )
    db.commit()
    run_ensure_chain()

    assert [later for later, _ in _waiting(db)] == [False]


def test_a_build_that_stopped_part_way_finishes_at_once(db: Any) -> None:
    from brain.graph.project import _enqueue_communities

    _add(db, "communities", "done")
    _enqueue_communities()  # waits for tonight
    rest = {"continuation_of": "1", "l0_remaining": 3}

    _enqueue_communities(rest)
    _enqueue_communities(rest)

    assert _waiting(db) == [(False, rest)]


def test_an_admins_rebuild_does_not_wait(db: Any, client: Any, admin_headers: Any) -> None:
    from brain.graph.project import _enqueue_communities

    _add(db, "communities", "done", minutes_ago=1)
    _enqueue_communities()
    assert client.post("/map/rebuild", headers=admin_headers).json()["queued"] is True
    db.execute("UPDATE cmap.job SET state = 'done', finished_at = now() WHERE kind = 'resolve'")
    db.commit()

    _enqueue_communities()  # what its graph rebuild does

    assert _waiting(db) == [(False, {})]
