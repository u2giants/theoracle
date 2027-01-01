"""Freeze the builders while the real read and withdrawal paths keep working."""

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from test_answer import answer_env, fake_embeds  # noqa: F401
from test_process_events import _clickup_version, _task

from brain import chain, worker
from brain.chain import handle_ensure_chain, run_ensure_chain
from brain.config import FROZEN_GRAPHRAG_JOB_KINDS, get_settings
from brain.intake.clickup import header_text
from brain.intake.retract import retract_or_delete_source_data
from brain.read import pipeline
from brain.worker import claim_next_job, run_handler


@pytest.fixture
def freeze(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BRAIN_LEGACY_GRAPHRAG_FROZEN", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.parametrize("frozen", ["true", "false"])
def test_main_schedules_skip_retired_seat_polls(
    monkeypatch: pytest.MonkeyPatch, frozen: str,
) -> None:
    monkeypatch.setenv("BRAIN_LEGACY_GRAPHRAG_FROZEN", frozen)
    get_settings.cache_clear()
    monkeypatch.setattr(worker, "is_draining", lambda: False)
    retired = {
        "maybe_queue_glossary_drift",
        "maybe_queue_eval_draft",
        "maybe_queue_curate_learnings",
    }
    retained = {
        "maybe_queue_interview_tick",
        "maybe_queue_directory_sync",
        "maybe_queue_party_sync",
        "maybe_queue_designflow_journey_sync",
        "maybe_queue_business_rules_sync",
        "maybe_queue_designflow_licensing_sync",
        "maybe_queue_process_mining",
        "_queue_structured_backfill_when_due",
        "maybe_queue_intake",
        "maybe_queue_meeting_sweep",
        "maybe_queue_ensure_chain",
        "maybe_queue_consultant_refresh",
        "maybe_queue_proactive_tick",
        "close_stale_threads",
        "forget_old_repairs",
        "keep_signatures_cached",
        "check_daily_spending",
    }
    schedules = {name: Mock() for name in retired | retained}
    for name, schedule in schedules.items():
        monkeypatch.setattr(worker, name, schedule)
    sweep = Mock()
    monkeypatch.setattr(worker.conversation_mod, "sweep_conversations", sweep)

    try:
        worker._run_main_schedules()
    finally:
        get_settings.cache_clear()

    expected = retained if frozen == "true" else retained | retired
    for name, schedule in schedules.items():
        assert schedule.call_count == (1 if name in expected else 0), name
    sweep.assert_called_once_with()


def test_frozen_jobs_are_not_reported_overdue(
    db: Any, freeze: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = Mock()
    assert chain.steps_without_success(conn) == []
    conn.execute.assert_not_called()

    monkeypatch.setattr(chain, "GRAPH_STEPS", (*chain.GRAPH_STEPS, ("active_step", "resolve")))
    assert chain.steps_without_success(db) == [{"stage": "active_step", "last_success_at": None}]


def test_frozen_jobs_wait_while_healing_reads(db: Any, freeze: None) -> None:
    db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
        "read_state, created_at) VALUES "
        "('transcript', 'Unread', 'test/unread', 'unread', 1, 'queued', now() - interval '1 hour'), "
        "('transcript', 'Indexed earlier', 'test/stalled', 'stalled', 1, 'extracting', now())"
    )
    db.execute("INSERT INTO cmap.job (kind, state) VALUES ('resolve', 'done')")
    db.commit()
    handle_ensure_chain({})
    assert db.execute(
        "SELECT kind FROM cmap.job WHERE state = 'queued'"
    ).fetchall() == [("read_source",)]

    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO cmap.job (kind) VALUES (%s)",
            [(kind,) for kind in FROZEN_GRAPHRAG_JOB_KINDS],
        )
    db.commit()
    read = claim_next_job()
    assert read is not None and read["kind"] == "read_source"
    assert claim_next_job(kinds=FROZEN_GRAPHRAG_JOB_KINDS) is None
    assert claim_next_job() is None
    assert run_handler({"kind": "classify_extract"}) is None
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = ANY(%s) AND state = 'running'",
        (list(FROZEN_GRAPHRAG_JOB_KINDS),),
    ).fetchone()[0] == 0


@pytest.mark.usefixtures("answer_env")
def test_frozen_clickup_read_and_withdrawal(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, freeze: None
) -> None:
    source_id, _, text = _clickup_version(db, "open", datetime(2026, 1, 2, tzinfo=UTC))
    storage.objects["test/cu"] = json.dumps(
        [{"speaker": "ClickUp", "text": header_text(_task("open"))}]
    ).encode()
    fake_embeds(monkeypatch, {})
    pipeline.handle_read_source({"payload": {"source_id": source_id}})
    assert db.execute(
        "SELECT read_state, ingest_tier FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("read", "indexed_unextracted")
    assert db.execute(
        "SELECT embedding IS NOT NULL, text FROM cmap.chunk WHERE source_id = %s",
        (source_id,),
    ).fetchone() == (True, text)
    assert db.execute(
        "SELECT activity FROM cmap.process_event WHERE source_id = %s ORDER BY activity",
        (source_id,),
    ).fetchall() == [("Status: open",), ("Task created",)]
    assert db.execute("SELECT count(*) FROM cmap.mention").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM cmap.extraction WHERE stage = 'flat'").fetchone()[0] == 0
    retract_or_delete_source_data(db, [source_id])
    db.commit()
    assert db.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()[0]
    assert db.execute(
        "SELECT count(*) FROM cmap.process_event WHERE source_id = %s",
        (source_id,),
    ).fetchone()[0] == 0
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = ANY(%s)",
        (list(FROZEN_GRAPHRAG_JOB_KINDS),),
    ).fetchone()[0] == 0


def test_healing_resumes_indexed_sources_after_unfreeze(
    db: Any, monkeypatch: pytest.MonkeyPatch, freeze: None
) -> None:
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state, "
        "ingest_tier) VALUES ('transcript', 'Indexed', 'test/indexed', 'indexed', 1, "
        "'read', 'indexed_unextracted') RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    run_ensure_chain()
    assert claim_next_job() is None
    monkeypatch.setenv("BRAIN_LEGACY_GRAPHRAG_FROZEN", "false")
    get_settings.cache_clear()
    run_ensure_chain()
    run_ensure_chain()
    assert db.execute(
        "SELECT read_state, ingest_tier FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("extracting", "full")
    assert db.execute(
        "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'classify_extract'"
    ).fetchall() == [(source_id,)]
