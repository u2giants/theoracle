"""Unit tests for Colab deferral bounds in apps/brain/brain/chain.py (#668 d)."""

from __future__ import annotations

from typing import Any

import pytest
from test_flat import _seed_text

from brain.chain import MAX_COLAB_DEFER_SECONDS, run_ensure_chain
from brain.config import get_settings


def _seed_colab_offload_extracting(
    db: Any, *, tag: str, job_age_minutes: int
) -> str:
    source_id = _seed_text(db, "Jessica manages licensing proofs.", tag)
    db.execute(
        "UPDATE cmap.source SET read_state = 'extracting', colab_offload = true "
        "WHERE id = %s",
        (source_id,),
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, created_at, started_at, finished_at) "
        "VALUES ('relations', jsonb_build_object('source_id', %s::text), 'done', "
        "now() - make_interval(mins => %s), "
        "now() - make_interval(mins => %s), "
        "now() - make_interval(mins => %s))",
        (source_id, job_age_minutes + 1, job_age_minutes + 1, job_age_minutes),
    )
    db.commit()
    return source_id


def test_a_withdrawn_source_is_not_queued_until_it_is_restored(db: Any) -> None:
    """#520: 148 withdrawn emails were queued again every hour, for nothing."""
    source_id = _seed_text(db, "Jessica manages licensing proofs.", "withdrawn-while-extracting")
    db.execute(
        "UPDATE cmap.source SET read_state = 'extracting', retracted_at = now() WHERE id = %s",
        (source_id,),
    )
    db.commit()
    assert run_ensure_chain()["classify_extract"] == 0
    db.execute("UPDATE cmap.source SET retracted_at = NULL WHERE id = %s", (source_id,))
    db.commit()
    assert run_ensure_chain()["classify_extract"] == 1


def test_colab_offload_defers_within_30_minutes(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#668 (d): Within MAX_COLAB_DEFER_SECONDS, ensure_chain defers without re-queueing."""
    assert MAX_COLAB_DEFER_SECONDS == 1800
    monkeypatch.setenv("BRAIN_COLAB_LEASE_ENABLED", "true")
    get_settings.cache_clear()
    try:
        source_id = _seed_colab_offload_extracting(
            db, tag="colab-defer-under-30m", job_age_minutes=10
        )
        stats = run_ensure_chain()
        assert not any(stats.values())

        db.commit()
        offload = db.execute(
            "SELECT colab_offload FROM cmap.source WHERE id = %s", (source_id,)
        ).fetchone()[0]
        assert offload is True
        queued = db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'relations' AND state = 'queued'"
        ).fetchone()[0]
        assert queued == 0
    finally:
        get_settings.cache_clear()


def test_colab_offload_defers_when_lease_is_active_or_recent(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#668 (d): Active non-expired Colab lease keeps deferral even if relations job > 30m old."""
    monkeypatch.setenv("BRAIN_COLAB_LEASE_ENABLED", "true")
    get_settings.cache_clear()
    try:
        source_id = _seed_colab_offload_extracting(
            db, tag="colab-active-lease", job_age_minutes=45
        )
        chunk_id = db.execute(
            "SELECT id::text FROM cmap.chunk WHERE source_id = %s LIMIT 1",
            (source_id,),
        ).fetchone()[0]
        lease_id = db.execute(
            "INSERT INTO cmap.colab_lease "
            "(worker_id, prompt_hash, leased_at, expires_at, state, chunk_count) "
            "VALUES ('w1', 'hash', now() - interval '5 minutes', now() + interval '10 minutes', 'active', 1) "
            "RETURNING id::text"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.colab_lease_item (lease_id, chunk_id, source_id, state) "
            "VALUES (%s, %s, %s, 'leased')",
            (lease_id, chunk_id, source_id),
        )
        db.commit()

        stats = run_ensure_chain()
        assert not any(stats.values())

        db.commit()
        offload = db.execute(
            "SELECT colab_offload FROM cmap.source WHERE id = %s", (source_id,)
        ).fetchone()[0]
        assert offload is True
        queued = db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'relations' AND state = 'queued'"
        ).fetchone()[0]
        assert queued == 0
    finally:
        get_settings.cache_clear()


def test_colab_offload_falls_back_to_cloud_after_30_minutes_idle(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#668 (d): Idle Colab > 30m clears colab_offload and queues cloud relations job."""
    monkeypatch.setenv("BRAIN_COLAB_LEASE_ENABLED", "true")
    get_settings.cache_clear()
    try:
        stale_idle = _seed_colab_offload_extracting(
            db, tag="colab-stale-no-lease", job_age_minutes=45
        )
        stale_expired = _seed_colab_offload_extracting(
            db, tag="colab-stale-expired-lease", job_age_minutes=60
        )
        exp_chunk = db.execute(
            "SELECT id::text FROM cmap.chunk WHERE source_id = %s LIMIT 1",
            (stale_expired,),
        ).fetchone()[0]
        old_lease = db.execute(
            "INSERT INTO cmap.colab_lease "
            "(worker_id, prompt_hash, leased_at, expires_at, state, chunk_count) "
            "VALUES ('w-old', 'hash', now() - interval '50 minutes', "
            "now() - interval '35 minutes', 'expired', 1) RETURNING id::text"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.colab_lease_item (lease_id, chunk_id, source_id, state) "
            "VALUES (%s, %s, %s, 'failed')",
            (old_lease, exp_chunk, stale_expired),
        )
        db.commit()

        stats = run_ensure_chain()
        assert stats["classify_extract"] == 2

        db.commit()
        for sid in (stale_idle, stale_expired):
            offload = db.execute(
                "SELECT colab_offload FROM cmap.source WHERE id = %s", (sid,)
            ).fetchone()[0]
            assert offload is False

        queued_rows = db.execute(
            "SELECT kind, payload->>'source_id' FROM cmap.job "
            "WHERE state = 'queued' ORDER BY payload->>'source_id'"
        ).fetchall()
        assert {(str(k), str(s)) for k, s in queued_rows} == {
            ("relations", stale_idle),
            ("relations", stale_expired),
        }

        # Second run does not duplicate queued jobs
        assert not any(run_ensure_chain().values())
    finally:
        get_settings.cache_clear()


def test_rag_only_source_queues_function_assign_and_never_classify_extract(
    db: Any,
) -> None:
    """#607 phase 1: embedded rag_only chunks missing chunk_function queue function_assign."""
    source_id = _seed_text(db, "Routine status ping for ROSS SKU.", "rag-only-chain")
    db.execute(
        "UPDATE cmap.source SET read_state = 'read', ingest_tier = 'rag_only', "
        "map_eligible = false WHERE id = %s",
        (source_id,),
    )
    vec = "[" + ",".join(["0.0"] * 1024) + "]"
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
        (vec, source_id),
    )
    db.commit()

    stats = run_ensure_chain()
    assert stats["function_assign"] == 1
    assert stats["classify_extract"] == 0

    kinds = [
        r[0]
        for r in db.execute(
            "SELECT kind FROM cmap.job WHERE state = 'queued'"
        ).fetchall()
    ]
    assert kinds == ["function_assign"]
    # Second pass while function_assign is queued does not duplicate it.
    assert run_ensure_chain()["function_assign"] == 0


def test_rag_only_source_with_empty_function_extraction_stops_requeue(
    db: Any,
) -> None:
    """#700 finding 3: rag_only chunk classified with zero matching functions must not loop."""
    from brain.function_assign import function_assign_prompt_hash

    source_id = _seed_text(db, "Routine status ping with no function match.", "rag-only-empty-fa")
    db.execute(
        "UPDATE cmap.source SET read_state = 'read', ingest_tier = 'rag_only', "
        "map_eligible = false WHERE id = %s",
        (source_id,),
    )
    vec = "[" + ",".join(["0.0"] * 1024) + "]"
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
        (vec, source_id),
    )
    chunk_id = db.execute(
        "SELECT id::text FROM cmap.chunk WHERE source_id = %s LIMIT 1",
        (source_id,),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'function', %s, 'test-model', '{\"functions\": []}'::jsonb)",
        (chunk_id, function_assign_prompt_hash()),
    )
    db.commit()

    stats = run_ensure_chain()
    assert stats["function_assign"] == 0
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'function_assign' AND state = 'queued'"
        ).fetchone()[0]
        == 0
    )


def test_healed_read_keeps_its_source_date(db: Any) -> None:
    """#768: a stranded source's healed read is dated like the source, ahead of newer backlogs."""
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "read_state, created_at) VALUES ('transcript', 'Stranded', 'cmap/heal/1', "
        "'sha-heal-1', 30, 'email', 'queued', now() - interval '1 day') RETURNING id::text"
    ).fetchone()[0]
    db.commit()

    assert run_ensure_chain()["read_source"] == 1

    db.commit()
    age = db.execute(
        "SELECT now() - created_at > interval '23 hours' "
        "AND (payload->>'queued_at')::timestamptz > now() - interval '1 hour' FROM cmap.job "
        "WHERE kind = 'read_source' AND payload->>'source_id' = %s",
        (source_id,),
    ).fetchone()[0]
    assert age is True


def test_quarantined_source_is_read_only_after_release(db: Any) -> None:
    """#2056: the healer must not queue a read the collector withheld."""
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "read_state, created_at, visibility_scope, quarantine_reason, map_eligible) VALUES "
        "('transcript', 'Held', 'cmap/heal/2', 'sha-heal-2', 30, 'clickup', 'queued', "
        "now() - interval '1 day', 'quarantined', 'held', false) RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    assert run_ensure_chain()["read_source"] == 0
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'workspace', quarantine_reason = NULL "
        "WHERE id = %s",
        (source_id,),
    )
    db.commit()
    assert run_ensure_chain()["read_source"] == 1


def _job(db: Any, kind: str, hours_ago: float, state: str = "done", payload: str = "{}") -> None:
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, created_at, started_at, finished_at) "
        "SELECT %s, %s::jsonb, %s, at, at, at "
        "FROM (SELECT now() - make_interval(mins => %s) AS at) t",
        (kind, payload, state, int(hours_ago * 60)),
    )
    db.commit()


@pytest.mark.parametrize(
    ("state", "usage", "hours", "night", "due"),
    [
        ("done", '{"reports": 9}', 1, True, False),
        ("done", '{"reports": 9}', 21, True, True),
        ("done", '{"reports": 9}', 21, False, False),  # not by day
        ("done", '{"reports": 9}', 14, True, True),  # ended in the morning (#3254)
        ("done", '{"reports": 9}', 6, True, False),  # not twice in one night
        ("done", '{"reports": 9}', 31, False, True),  # a night was missed
        ("failed", "{}", 1, False, True),
        ("done", '{"reports": 9, "l0_deferred": 4}', 1, False, True),  # unfinished
        ("done", '{"reports": 0, "reports_failed": 3}', 1, False, True),  # no texts
        ("done", '{"reports": 3, "reports_failed": 3}', 1, True, False),  # some texts
    ],
)
def test_a_full_build_runs_once_a_day(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    state: str,
    usage: str,
    hours: int,
    night: bool,
    due: bool,
) -> None:
    """#3070: five builds a day wrote nearly every report again."""
    from brain import chain

    assert chain.build_due(db)  # never built
    monkeypatch.setattr(chain, "NIGHT_STARTS", 0 if night else 24)
    monkeypatch.setattr(chain, "NIGHT_ENDS", 0)
    _job(db, "communities", hours, state, f'{{"usage": {usage}}}')
    assert chain.build_due(db) is due
    db.commit()


def test_the_healer_queues_the_daily_build(db: Any) -> None:
    _job(db, "communities", 2, payload='{"usage": {"reports": 9}}')
    _job(db, "project", 1)
    assert run_ensure_chain()["communities"] == 0
    db.execute("UPDATE cmap.job SET finished_at = now() - interval '31 hours', "
               "started_at = now() - interval '31 hours' WHERE kind = 'communities'")
    db.commit()
    assert run_ensure_chain()["communities"] == 1
    assert run_ensure_chain()["communities"] == 0  # one is waiting


def test_the_daily_build_waits_for_no_other_step(db: Any) -> None:
    """#3070: the roll-up returns every half hour and would cost the night."""
    _job(db, "communities", 31, payload='{"usage": {"reports": 9}}')
    _job(db, "project", 1)
    for kind in ("function_assign", "contradictions"):
        _job(db, kind, 0, state="queued")
    assert run_ensure_chain()["communities"] == 1
    db.commit()


@pytest.mark.parametrize("asked", [False, True])
def test_a_rebuild_an_admin_presses_writes_reports_at_once(
    monkeypatch: pytest.MonkeyPatch, db: Any, asked: bool
) -> None:
    from brain.graph import project
    from brain.resolve import resolve

    _job(db, "communities", 1, payload='{"usage": {"reports": 9}}')  # not due
    resolve._enqueue_project()
    if asked:
        resolve._enqueue_project(True)  # joins the waiting projection
    db.commit()
    job_id, payload = db.execute(
        "SELECT id, payload FROM cmap.job WHERE kind = 'project'"
    ).fetchone()
    monkeypatch.setattr(project, "run_project", lambda **_: {})

    project.handle_project({"id": job_id, "payload": payload})

    db.commit()
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'communities' AND state = 'queued'"
    ).fetchone()[0] == int(asked)


def _blank_topic(db: Any) -> str:
    blank = db.execute(
        "INSERT INTO cmap.community (id, level, entity_ids, graph_version, incomplete) "
        "VALUES (gen_random_uuid(), 0, '{}', 1, true) RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    return str(blank)


def _finish_repair(db: Any, state: str, failed: int) -> None:
    db.execute(
        "UPDATE cmap.job SET state = %s, finished_at = clock_timestamp(), "
        "payload = payload || jsonb_build_object('usage', "
        "jsonb_build_object('reports_failed', %s::int)) "
        "WHERE payload ? 'repair' AND state = 'queued'",
        (state, failed),
    )
    db.commit()


@pytest.mark.parametrize(
    ("state", "failed", "again"), [("done", 0, 0), ("done", 1, 1), ("failed", 0, 1)]
)
def test_one_repair_between_two_builds_and_one_after_a_failed_check(
    db: Any, state: str, failed: int, again: int
) -> None:
    """#3070: a repair reads the whole map, so it may not run every hour."""
    _job(db, "communities", 20, payload='{"usage": {"reports": 9}}')
    _blank_topic(db)
    assert run_ensure_chain()["report_repair"] == 1
    assert run_ensure_chain()["report_repair"] == 0  # one is waiting
    _finish_repair(db, state, failed)
    assert run_ensure_chain()["report_repair"] == again
    _finish_repair(db, "done", 1)
    assert run_ensure_chain()["report_repair"] == 0  # never a third
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, finished_at) "
        "VALUES ('communities', '{}', 'done', clock_timestamp())"
    )
    db.commit()
    assert run_ensure_chain()["report_repair"] == 1
    db.commit()


def test_a_last_repair_names_the_report_it_leaves_blank(
    monkeypatch: pytest.MonkeyPatch, db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    from brain.graph import communities

    blank = _blank_topic(db)
    _job(db, "communities", 1, payload='{"repair": true}')
    monkeypatch.setattr(communities, "run_communities", lambda **_: {})
    communities.handle_communities(
        {"id": None, "payload": {"repair": True, "targets": [blank]}}
    )
    assert f"report {blank} still has no text" in caplog.text


def test_a_repair_run_is_no_build(db: Any) -> None:
    from brain import chain

    _job(db, "communities", 31, payload='{"usage": {"reports": 9}}')
    _job(db, "communities", 1, payload='{"repair": true}')
    assert chain.build_due(db)
    db.commit()


def test_an_unfinished_build_goes_on_without_new_changes(db: Any) -> None:
    _job(db, "project", 3)
    _job(db, "communities", 2, payload='{"usage": {"reports": 9, "l0_deferred": 4}}')
    assert run_ensure_chain()["communities"] == 1
    db.commit()


@pytest.mark.parametrize(("hours", "queued"), [(1, 0), (31, 1)])
def test_the_roll_up_waits_for_the_daily_build_too(
    monkeypatch: pytest.MonkeyPatch, db: Any, hours: int, queued: int
) -> None:
    """#3070: a many-batch roll-up asked for a build each time it finished."""
    from brain import function_assign

    monkeypatch.setattr(function_assign, "run_function_assign", lambda full: {"more": False})
    _job(db, "communities", hours, payload='{"usage": {"reports": 9}}')
    function_assign.handle_function_assign({"payload": {"refresh_communities": True}})
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'communities' AND state = 'queued'"
    ).fetchone()[0] == queued
    db.commit()


@pytest.mark.parametrize(("hours", "queued"), [(11, 0), (13, 1)])
def test_a_scan_comes_every_12_hours_while_linking_is_busy(
    db: Any, hours: float, queued: int
) -> None:
    """#3207: linking was busy at all 23 hourly checks of a day."""
    for kind in ("contradictions", "function_assign"):
        _job(db, kind, hours)
    _job(db, "resolve", hours - 0.5)
    _job(db, "resolve", 0, state="running")
    stats = run_ensure_chain()
    assert stats["contradictions"] == queued
    assert stats["function_assign"] == 0  # the other steps still wait a day
    assert run_ensure_chain()["contradictions"] == 0  # one is waiting
