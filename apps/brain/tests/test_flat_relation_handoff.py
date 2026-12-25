from __future__ import annotations

from threading import Event
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Json

from brain import worker
from brain.config import get_settings
from brain.db import INTERVIEW_LANE
from brain.extract import flat, relations
from brain.extract.flat import FlatProgress
from brain.read.pipeline import handle_read_source
from brain.read.state import SKIPPED_SUPERSEDED, finish_source
from brain.storage import StorageError


def _source(db):
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state) "
        "VALUES ('text', 'Fixture', 'fixture', 'fixture', 10, 'extracting') RETURNING id::text"
    ).fetchone()[0]
    generation = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'Current passage', 4) RETURNING id::text",
        (source_id,),
    ).fetchone()[0]
    db.commit()
    return source_id, generation


def _finish_flat(db, source_id, generation):
    worker.insert_job(db, "classify_extract", {"source_id": source_id})
    db.commit()
    claim = worker.claim_next_job(kinds=("classify_extract",))
    assert claim is not None
    return worker.record_result(
        claim["id"],
        None,
        FlatProgress(
            {},
            relations_source_id=source_id,
            generation=generation,
            claimed_at=claim["started_at"],
        ),
    )


def test_flat_handoff_ignores_a_running_relation_from_an_old_generation(db):
    source_id, generation = _source(db)
    old_generation = str(uuid4())
    db.execute(
        "INSERT INTO cmap.job (kind, state, payload) VALUES ('relations', 'running', %s)",
        (Json({"source_id": source_id, "generation": old_generation}),),
    )
    db.commit()

    assert _finish_flat(db, source_id, generation) == "done"
    # A stale result must neither finish the replacement source nor prevent its own job.
    relations.handle_relations(
        {"payload": {"source_id": source_id, "generation": old_generation}}
    )
    assert finish_source(source_id, generation=(old_generation,)) is None
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("extracting",)
    assert _finish_flat(db, source_id, generation) == "done"
    assert db.execute(
        "SELECT payload->>'generation' FROM cmap.job WHERE kind = 'relations' AND state = 'queued'"
    ).fetchall() == [(generation,)]


def test_failed_reread_keeps_its_error_when_old_relations_finish(db, storage):
    source_id, generation = _source(db)
    worker.insert_job(db, "relations", {"source_id": source_id})
    worker.insert_job(db, "read_source", {"source_id": source_id})
    db.commit()

    relation_claim = worker.claim_next_job(kinds=("relations",))
    assert relation_claim["payload"]["generation"] == generation
    read_claim = worker.claim_next_job(kinds=("read_source",))
    with pytest.raises(StorageError, match="no such key: fixture") as error:
        handle_read_source(read_claim)
    worker.record_result(read_claim["id"], str(error.value))

    assert db.execute(
        "SELECT id::text FROM cmap.chunk WHERE source_id = %s", (source_id,)
    ).fetchall() == [(generation,)]
    assert finish_source(
        source_id, generation=(relation_claim["payload"]["generation"],)
    ) is None
    assert db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("failed", str(error.value))


def test_stale_relation_diagnostics_leave_replacement_notes_intact(db):
    source_id, generation = _source(db)
    notes = {"unreadable_regions": [{"page": 3}]}
    db.execute(
        "UPDATE cmap.source SET read_notes = %s WHERE id = %s", (Json(notes), source_id)
    )
    db.commit()

    relations._record_drop_reasons(source_id, {}, False, generation=(str(uuid4()),))
    assert db.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == (notes,)

    relations._record_drop_reasons(source_id, {}, False, generation=(generation,))
    (updated,) = db.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    assert updated == {**notes, "drop_reasons": dict.fromkeys(relations.DROP_REASONS, 0)}


@pytest.mark.parametrize(
    ("source_state", "expected_count"),
    [("extracting", 1), ("reading", 0)],
)
def test_flat_handoff_distinguishes_a_producing_read_from_a_replacement(
    db,
    source_state,
    expected_count,
):
    source_id, generation = _source(db)
    db.execute(
        "UPDATE cmap.source SET read_state = %s WHERE id = %s",
        (source_state, source_id),
    )
    db.execute(
        "INSERT INTO cmap.job (kind, state, payload) VALUES ('read_source', 'running', %s)",
        (Json({"source_id": source_id}),),
    )
    db.commit()
    assert _finish_flat(db, source_id, generation) == "done"
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'relations' AND state = 'queued'"
    ).fetchone() == (expected_count,)


def test_interview_flat_handoff_keeps_the_interview_lane_in_the_worker_loop(
    db, monkeypatch
):
    monkeypatch.setenv("BRAIN_INTERVIEW_LANE_ENABLED", "true")
    get_settings.cache_clear()
    source_id, generation = _source(db)
    worker.insert_job(
        db, "classify_extract", {"source_id": source_id}, lane=INTERVIEW_LANE
    )
    db.commit()
    stop = Event()

    def run_handler(claim):
        stop.set()
        return FlatProgress(
            {},
            relations_source_id=source_id,
            generation=generation,
            claimed_at=claim["started_at"],
        )

    monkeypatch.setattr(worker, "run_handler", run_handler)
    worker.run_worker(stop, lane=INTERVIEW_LANE)
    assert db.execute(
        "SELECT lane FROM cmap.job WHERE kind = 'relations' AND state = 'queued'"
    ).fetchall() == [(INTERVIEW_LANE,)]

    # Even eligible message input must stay in its own lane.
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (source_id,))
    db.commit()
    assert relations._claim_sibling_message_jobs() == []


def test_stale_tagged_relation_failure_cannot_notify_a_replacement_interview(db):
    source_id, generation = _source(db)
    conversation_id = db.execute(
        "INSERT INTO cmap.interview_conversation (employee_id, state) "
        "VALUES (%s, 'processing') RETURNING id",
        (uuid4(),),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.interview_turn (conversation_id, seq, direction, kind, source_id) "
        "VALUES (%s, 1, 'in', 'answer', %s)",
        (conversation_id, source_id),
    )
    db.commit()

    job = {
        "kind": "relations",
        "payload": {
            "source_id": source_id,
            "generation": str(uuid4()),
        },
    }
    worker.after_job_failed(job, "failed")
    assert db.execute("SELECT processed, meta FROM cmap.interview_turn").fetchone() == (
        False,
        {},
    )
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'interview_reply'"
    ).fetchone() == (0,)

    job["payload"]["generation"] = generation
    worker.after_job_failed(job, "failed")
    assert db.execute("SELECT processed, meta FROM cmap.interview_turn").fetchone() == (
        True,
        {"processing_failed": True},
    )
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'interview_reply'"
    ).fetchone() == (1,)


def test_message_sibling_keeps_its_claimed_generation_across_requeue_and_next_slice(db):
    source_id, generation = _source(db)
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (source_id,))
    job_id = worker.insert_job(db, "relations", {"source_id": source_id})
    db.commit()

    assert relations._claim_sibling_message_jobs() == [
        (UUID(job_id), source_id, generation)
    ]
    relations._finish_sibling_job(job_id, requeue=True)
    assert relations._claim_sibling_message_jobs() == [
        (UUID(job_id), source_id, generation)
    ]
    relations._queue_next_slice(job_id)
    assert db.execute(
        "SELECT DISTINCT payload->>'generation' FROM cmap.job WHERE kind = 'relations'"
    ).fetchall() == [(generation,)]


def test_legacy_relation_claim_stays_fenced_after_a_reread(db):
    source_id, generation = _source(db)
    job_id = worker.insert_job(db, "relations", {"source_id": source_id})
    conversation_id = db.execute(
        "INSERT INTO cmap.interview_conversation (employee_id, state) "
        "VALUES (%s, 'processing') RETURNING id",
        (uuid4(),),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.interview_turn (conversation_id, seq, direction, kind, source_id) "
        "VALUES (%s, 1, 'in', 'answer', %s)",
        (conversation_id, source_id),
    )
    db.commit()

    claim = worker.claim_next_job(kinds=("relations",))
    assert claim["payload"]["generation"] == generation
    db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (source_id,))
    replacement = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'Replacement passage', 4) RETURNING id::text",
        (source_id,),
    ).fetchone()[0]
    db.commit()
    assert replacement != generation

    worker.after_job_failed(claim, "failed")
    assert db.execute("SELECT processed FROM cmap.interview_turn").fetchone() == (
        False,
    )
    relations._queue_next_slice(job_id)
    continuation = worker.claim_next_job(kinds=("relations",))
    assert continuation["payload"]["generation"] == generation
    worker.run_handler(continuation)
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("extracting",)


def test_invalid_legacy_relation_payload_still_enters_normal_retries(db):
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('relations', %s) RETURNING id",
        (Json(None),),
    ).fetchone()[0]
    db.commit()

    claim = worker.claim_next_job(kinds=("relations",))
    assert claim["id"] == job_id
    with pytest.raises(ValueError, match="relations job has no source_id") as error:
        worker.run_handler(claim)
    assert worker.record_result(job_id, str(error.value)) == "queued"


def test_drained_worker_claims_no_sibling_message_jobs(db):
    source_id, generation = _source(db)
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (source_id,))
    job_id = worker.insert_job(db, "relations", {"source_id": source_id})
    db.execute("UPDATE cmap.worker_setting SET draining = true")
    db.commit()
    try:
        assert relations._claim_sibling_message_jobs() == []
    finally:
        db.execute("UPDATE cmap.worker_setting SET draining = false")
        db.commit()
    assert relations._claim_sibling_message_jobs() == [
        (UUID(job_id), source_id, generation)
    ]


def _fail_source(db, source_id):
    db.execute(
        "UPDATE cmap.source SET read_state = 'failed', read_error = 'provider credit' "
        "WHERE id = %s",
        (source_id,),
    )
    db.commit()


def _run_next(db, kind):
    """Run the next job as the worker does; return the note it left on itself."""
    claim = worker.claim_next_job(kinds=(kind,))
    outcome = worker.run_handler(claim)
    assert worker.record_result(claim["id"], None, outcome) == "done"
    return db.execute(
        "SELECT payload->>'skipped' FROM cmap.job WHERE id = %s", (claim["id"],)
    ).fetchone()[0]


def _extracted(db, chunk_id):
    """The passage is chatter read before, so neither step has to ask a model."""
    db.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'flat', %s, 'test', '{}'::jsonb)",
        (chunk_id, flat.frontier_prompt_hash()),
    )
    db.execute("UPDATE cmap.chunk SET passage_kind = 'chatter' WHERE id = %s", (chunk_id,))
    db.commit()


def test_a_job_queued_again_on_a_failed_source_does_its_work(db):
    source_id, generation = _source(db)
    _extracted(db, generation)
    source = Json({"source_id": source_id})
    db.execute(
        "INSERT INTO cmap.job (kind, state, payload, finished_at) VALUES "
        "('read_source', 'failed', %s, now() - interval '2 days'), "
        "('read_source', 'done', %s, now() - interval '1 day')",
        (source, source),
    )
    _fail_source(db, source_id)
    worker.insert_job(
        db, "classify_extract", {"source_id": source_id, "skipped": "an earlier note"}
    )
    db.commit()
    assert _run_next(db, "classify_extract") is None
    assert db.execute(
        "SELECT payload->>'generation' FROM cmap.job WHERE kind = 'relations'"
    ).fetchall() == [(generation,)]

    # The same for a relations job alone, the step the outage had failed.
    _fail_source(db, source_id)
    db.execute(
        "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE kind = 'relations'",
        (Json({"skipped": "an earlier note"}),),
    )
    db.commit()
    assert _run_next(db, "relations") is None
    assert db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("read", None)


@pytest.mark.parametrize("reading", ["failed", "queued"])
def test_a_failed_reading_keeps_the_source_failed_and_the_jobs_say_so(db, reading):
    source_id, generation = _source(db)
    _extracted(db, generation)
    db.execute(
        "INSERT INTO cmap.job (kind, state, payload, run_after, finished_at) VALUES "
        "('read_source', %s, %s, now() + interval '1 hour', "
        "CASE WHEN %s = 'failed' THEN now() END)",
        (reading, Json({"source_id": source_id}), reading),
    )
    _fail_source(db, source_id)
    for kind in ("classify_extract", "relations"):
        worker.insert_job(db, kind, {"source_id": source_id})
        db.commit()
        assert _run_next(db, kind) == SKIPPED_SUPERSEDED
    assert db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("failed", "provider credit")
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'relations' AND state = 'queued'"
    ).fetchone() == (0,)


def test_a_superseded_job_says_so_and_leaves_the_failed_source_alone(db):
    source_id, _generation = _source(db)
    _fail_source(db, source_id)
    old = str(uuid4())
    worker.insert_job(db, "relations", {"source_id": source_id, "generation": old})
    worker.insert_job(
        db,
        "classify_extract",
        {"source_id": source_id, "flat_checkpoint": {"generation": old, "ordinal": 3}},
    )
    db.commit()
    assert _run_next(db, "relations") == SKIPPED_SUPERSEDED
    assert _run_next(db, "classify_extract") == SKIPPED_SUPERSEDED
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("failed",)
