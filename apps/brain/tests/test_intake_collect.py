"""#768 Step 1.2: continuous incremental ``intake_collect`` and commit-time forgetting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from brain.answer.answer import drop_retracted_refs
from brain.config import get_settings
from brain.graph.project import _load_edges, _load_entities
from brain.intake import (
    clickup_projection,
    clickup_restore,
    collect,
    graph_chats,
    ingest,
)
from brain.intake.collect import PartitionResult
from brain.intake.retract import retract_intake_item, retract_or_delete_source_data
from brain.read.transcript import parse_turns

EMP_A = "00000000-0000-4000-8000-0000000000a1"
EMP_B = "00000000-0000-4000-8000-0000000000b1"
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reset(db: Any) -> None:
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread, cmap.intake_roster CASCADE")
    db.execute(
        "UPDATE cmap.connector_state SET status = 'healthy', cursor = '{}'::jsonb, "
        "watermark_at = NULL, last_error = NULL, last_error_at = NULL, "
        "consecutive_failures = 0, backoff_until = NULL"
    )
    db.commit()


def _settings(**over: Any) -> Any:
    base = {
        "brain_intake_collect_enabled": True,
        "brain_intake_max_usd": 5.0,
        "brain_intake_initial_roster": None,
    }
    base.update(over)
    return get_settings().model_copy(update=base)


def _roster(db: Any, emp: str, origins: list[str], *, backfilled: bool = True) -> None:
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, "
        "backfill_done_at) VALUES (%s, %s, 'x', %s, %s)",
        (emp, f"{emp[-2:]}@test.invalid", origins, T0 if backfilled else None),
    )
    db.commit()


def _cursor(db: Any, origin: str, **marks: datetime) -> None:
    db.execute(
        "UPDATE cmap.connector_state SET cursor = %s::jsonb WHERE origin = %s",
        (
            __import__("json").dumps({k: v.isoformat() for k, v in marks.items()}),
            origin,
        ),
    )
    db.commit()


def _state(db: Any, origin: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT status, cursor, watermark_at, consecutive_failures, backoff_until, "
        "last_error FROM cmap.connector_state WHERE origin = %s",
        (origin,),
    ).fetchone()
    db.commit()
    keys = ("status", "cursor", "watermark_at", "failures", "backoff_until", "error")
    return dict(zip(keys, row, strict=True))


def _http_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://example.invalid/users/someone@x/chats")
    return httpx.HTTPStatusError(
        "boom", request=req, response=httpx.Response(code, request=req)
    )


def _fetchers(monkeypatch: pytest.MonkeyPatch, **by_origin: Any) -> dict[str, int]:
    calls = {o: 0 for o in collect.ORIGINS}

    def make(origin: str) -> Any:
        def fetch(conn: Any, person: Any, since: datetime) -> PartitionResult:
            calls[origin] += 1
            behaviour = by_origin.get(origin, PartitionResult())
            if callable(behaviour):
                return behaviour(conn, person, since)
            if isinstance(behaviour, Exception):
                raise behaviour
            return behaviour

        return fetch

    monkeypatch.setattr(collect, "FETCHERS", {o: make(o) for o in collect.ORIGINS})
    return calls


def _item(db: Any, origin: str, ext: str, key: str, body: str, sent: datetime) -> None:
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
        "body_text, content_hash) VALUES (%s, %s, %s, %s, %s, md5(%s))",
        (origin, ext, key, sent, body, body),
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES (%s, %s, 'kept', 1) ON CONFLICT (origin, thread_key) DO UPDATE "
        "SET item_count = cmap.intake_thread.item_count + 1",
        (origin, key),
    )
    db.commit()


def test_collect_disabled_queues_nothing(db: Any) -> None:
    _roster(db, EMP_A, ["email"], backfilled=False)
    assert not collect.maybe_queue_intake_collect(
        _settings(brain_intake_collect_enabled=False)
    )
    assert not collect.maybe_queue_intake_collect(_settings(brain_intake_max_usd=None))
    assert not collect.maybe_queue_intake_collect(_settings(brain_intake_max_usd=0.0))
    n = db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'intake_collect'"
    ).fetchone()[0]
    assert n == 0


def test_delta_and_backfill_do_not_starve_each_other(db: Any) -> None:
    _roster(db, EMP_A, ["email"], backfilled=True)
    _roster(db, EMP_B, ["email"], backfilled=False)
    # A long backfill is running: the delta still queues.
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES ('intake_collect', "
        "jsonb_build_object('mode', 'backfill', 'employee_id', %s::text), 'running')",
        (EMP_B,),
    )
    db.commit()
    assert collect.maybe_queue_intake_collect(_settings())
    rows = db.execute(
        "SELECT payload->>'mode', state FROM cmap.job WHERE kind = 'intake_collect' "
        "ORDER BY payload->>'mode'"
    ).fetchall()
    assert ("delta", "queued") in rows
    # A running delta never blocks a new employee's backfill either.
    db.execute("TRUNCATE cmap.job")
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES "
        "('intake_collect', '{\"mode\": \"delta\"}'::jsonb, 'running')"
    )
    db.commit()
    assert collect.maybe_queue_intake_collect(_settings())
    backfills = db.execute(
        "SELECT payload->>'employee_id' FROM cmap.job WHERE kind = 'intake_collect' "
        "AND payload->>'mode' = 'backfill' AND state = 'queued'"
    ).fetchall()
    assert backfills == [(EMP_B,)]
    db.commit()


def test_partial_partition_failure_does_not_advance_shared_watermark(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["teams_chat"])
    _roster(db, EMP_B, ["teams_chat"])
    _cursor(db, "teams_chat", **{EMP_A: T0, EMP_B: T0})

    def fetch(conn: Any, person: Any, since: datetime) -> PartitionResult:
        assert since == T0 - timedelta(minutes=15)  # clock-skew overlap
        if person.employee_id == EMP_B:
            raise _http_error(503)
        return PartitionResult(threads_written=1)

    _fetchers(monkeypatch, teams_chat=fetch)
    report = collect.run_collect(_settings())
    st = _state(db, "teams_chat")
    assert report["partitions_ok"] == 1 and report["partitions_failed"] == 1
    assert datetime.fromisoformat(st["cursor"][EMP_A]) > T0
    assert datetime.fromisoformat(st["cursor"][EMP_B]) == T0
    assert (
        st["watermark_at"] == T0
    )  # the shared watermark waits for the failed partition
    assert st["status"] == "degraded" and st["error"] == "HTTP 503"


def test_retraction_lock_timeout_defers_one_partition_not_the_job(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #768 2026-12-08: a retraction waiting on the shared intake lock hit the
    # statement timeout and failed the whole delta job.
    _roster(db, EMP_A, ["teams_chat"])
    _roster(db, EMP_B, ["teams_chat"])
    _cursor(db, "teams_chat", **{EMP_A: T0, EMP_B: T0})

    def fetch(conn: Any, person: Any, since: datetime) -> PartitionResult:
        gone = ["gone"] if person.employee_id == EMP_A else []
        return PartitionResult(threads_written=1, deleted=gone)

    def retract(conn: Any, origin: str, ext: str) -> bool:
        # A real database error: the transaction is broken until rolled back.
        conn.execute("SET LOCAL statement_timeout = 50")
        conn.execute("SELECT pg_sleep(5)")
        raise AssertionError("the statement timeout did not fire")

    _fetchers(monkeypatch, teams_chat=fetch)
    monkeypatch.setattr(collect, "retract_intake_item", retract)
    report = collect.run_collect(_settings())
    st = _state(db, "teams_chat")
    assert report["retractions_deferred"] == 1 and report["partitions_ok"] == 1
    assert report["threads_written"] == 2
    assert datetime.fromisoformat(st["cursor"][EMP_A]) == T0  # retried next delta
    assert datetime.fromisoformat(st["cursor"][EMP_B]) > T0
    assert st["status"] == "healthy"


def test_auth_expired_pauses_without_advancing_watermark(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["clickup"])
    _cursor(db, "clickup", **{EMP_A: T0})
    calls = _fetchers(monkeypatch, clickup=_http_error(401))
    collect.run_collect(_settings())
    st = _state(db, "clickup")
    assert st["status"] == "auth_expired" and st["backoff_until"] is not None
    assert datetime.fromisoformat(st["cursor"][EMP_A]) == T0
    assert "@" not in (st["error"] or "")
    # Skipped and not queued for 30 min, then re-probed (#768 C3, 2026-12-15).
    report = collect.run_collect(_settings())
    assert calls["clickup"] == 1
    assert report["skipped_origins"] == {"clickup": "auth_expired"}
    assert not collect.maybe_queue_intake_collect(_settings())
    db.execute(
        "UPDATE cmap.connector_state SET backoff_until = now() - interval '1 second' "
        "WHERE origin = 'clickup'"
    )
    db.commit()
    assert collect.maybe_queue_intake_collect(_settings())
    collect.run_collect(_settings())
    assert calls["clickup"] == 2


def test_delta_skips_a_mailbox_under_history_reread(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 C3: a delta pass superseded every long history re-read's inventory."""
    _roster(db, EMP_A, ["email"])
    _cursor(db, "email", **{EMP_A: T0})
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, state) VALUES ('intake_collect', "
        "%s::jsonb, 'intake_backfill', 'running')",
        (f'{{"mode": "backfill", "employee_id": "{EMP_A}", "history_days": 270}}',),
    )
    db.commit()
    calls = _fetchers(monkeypatch)
    collect.run_collect(_settings())
    assert calls["email"] == 0
    assert datetime.fromisoformat(_state(db, "email")["cursor"][EMP_A]) == T0
    db.execute("UPDATE cmap.job SET state = 'done' WHERE kind = 'intake_collect'")
    db.commit()
    collect.run_collect(_settings())
    assert calls["email"] == 1


def _start_history_read(db: Any, emp: str) -> None:
    db.execute(
        "INSERT INTO cmap.job (kind, payload, lane, state) VALUES ('intake_collect', "
        "%s::jsonb, 'intake_backfill', 'running')",
        (f'{{"mode": "backfill", "employee_id": "{emp}", "history_days": 270}}',),
    )
    db.commit()


def test_delta_sees_a_history_read_that_starts_during_the_pass(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1811: the check runs before each mailbox, not once before all of them."""
    _roster(db, EMP_A, ["email"])
    _roster(db, EMP_B, ["email"])
    _cursor(db, "email", **{EMP_A: T0, EMP_B: T0})
    read: list[str] = []

    def fetch(conn: Any, person: Any, since: datetime) -> PartitionResult:
        read.append(person.employee_id)
        _start_history_read(db, EMP_B if person.employee_id == EMP_A else EMP_A)
        return PartitionResult()

    _fetchers(monkeypatch, email=fetch)
    collect.run_collect(_settings())
    assert len(read) == 1


def test_backfill_skipped_for_a_history_read_is_not_marked_done(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1811: mail that was never collected must stay due for its backfill."""
    _roster(db, EMP_A, ["email"], backfilled=False)
    _start_history_read(db, EMP_A)
    calls = _fetchers(monkeypatch)
    done = "SELECT backfill_done_at IS NOT NULL FROM cmap.intake_roster"
    collect.run_collect(_settings(), mode="backfill", employee_id=EMP_A)
    assert calls["email"] == 0 and db.execute(done).fetchone() == (False,)
    db.execute("UPDATE cmap.job SET state = 'done' WHERE kind = 'intake_collect'")
    db.commit()
    collect.run_collect(_settings(), mode="backfill", employee_id=EMP_A)
    assert calls["email"] == 1 and db.execute(done).fetchone() == (True,)
    db.commit()


@pytest.mark.parametrize("codes", [(404, 500), (500, 404)])
def test_missing_mailbox_cannot_clear_email_failure(
    db: Any, monkeypatch: pytest.MonkeyPatch, codes: tuple[int, int]
) -> None:
    """#1777: every mailbox that exists failed, so email is not healthy."""
    _roster(db, EMP_A, ["email"])
    _roster(db, EMP_B, ["email"])
    _cursor(db, "email", **{EMP_A: T0, EMP_B: T0})
    responses = iter(codes)

    def fetch(*_args: Any) -> PartitionResult:
        raise _http_error(next(responses))

    _fetchers(monkeypatch, email=fetch)
    report = collect.run_collect(_settings())
    assert report["partitions_no_account"] == report["partitions_failed"] == 1
    state = _state(db, "email")
    assert state["status"] == "degraded" and state["backoff_until"] is not None


def test_one_auth_expired_origin_does_not_block_healthy_origins(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["clickup", "teams_chat", "email"])
    for origin in collect.ORIGINS:
        _cursor(db, origin, **{EMP_A: T0})
    _fetchers(monkeypatch, clickup=_http_error(403))
    report = collect.run_collect(_settings())
    assert report["partitions_ok"] == 2
    assert _state(db, "clickup")["status"] == "auth_expired"
    for origin in ("teams_chat", "email"):
        st = _state(db, origin)
        assert st["status"] == "healthy"
        assert datetime.fromisoformat(st["cursor"][EMP_A]) > T0
    assert collect.maybe_queue_intake_collect(_settings())


def test_rate_limit_backoff_capped_at_30m(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["email"])
    _cursor(db, "email", **{EMP_A: T0})
    db.execute(
        "UPDATE cmap.connector_state SET consecutive_failures = 12 WHERE origin = 'email'"
    )
    db.commit()
    _fetchers(monkeypatch, email=_http_error(429))
    before = datetime.now(UTC)
    collect.run_collect(_settings())
    st = _state(db, "email")
    assert st["status"] == "rate_limited"
    assert st["backoff_until"] is not None
    assert st["backoff_until"] - before <= timedelta(seconds=1800 + 5)
    assert datetime.fromisoformat(st["cursor"][EMP_A]) == T0


def test_clickup_deleted_task_tombstoned(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["clickup"])
    _cursor(db, "clickup", **{EMP_A: T0})
    _item(db, "clickup", "gone:header", "gone", "task header", T0)
    _item(db, "clickup", "gone:c1", "gone", "a comment", T0)
    _item(db, "clickup", "kept:header", "kept", "other task", T0)
    _item(db, "clickup", "quiet:header", "quiet", "unchanged task", T0)
    probed: list[str] = []

    def probe(task_id: str) -> bool:
        probed.append(task_id)
        return task_id == "gone"

    monkeypatch.setattr(collect, "PROBES", {"clickup": probe})
    # A failed pass never tombstones anything.
    _fetchers(monkeypatch, clickup=_http_error(500))
    collect.run_collect(_settings())
    assert probed == []
    db.execute(
        "UPDATE cmap.connector_state SET status = 'healthy', backoff_until = NULL"
    )
    db.commit()
    # A clean full pass probes only missing tasks and retracts only the deleted one.
    _fetchers(monkeypatch, clickup=PartitionResult(seen={"kept"}))
    report = collect.run_collect(_settings())
    assert sorted(probed) == ["gone", "quiet"]
    assert report["retracted"] == 2
    rows = dict(
        db.execute(
            "SELECT external_id, retracted_at IS NOT NULL AND suppress_recollect "
            "FROM cmap.intake_item"
        ).fetchall()
    )
    assert rows == {
        "gone:header": True,
        "gone:c1": True,
        "kept:header": False,
        "quiet:header": False,
    }


def test_clickup_tombstone_count_excludes_rolled_back_items(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1131: the report counts only retractions that were committed."""
    _item(db, "clickup", "gone:header", "gone", "task header", T0)
    _item(db, "clickup", "gone:c1", "gone", "a comment", T0)
    monkeypatch.setattr(collect, "PROBES", {"clickup": lambda task_id: True})
    done: list[str] = []

    def retract(conn: Any, origin: str, ext: str) -> bool:
        if done:
            raise RuntimeError("second item failed")
        done.append(ext)
        return True

    monkeypatch.setattr(collect, "retract_intake_item", retract)
    report = {"retracted": 0}
    with pytest.raises(RuntimeError, match="second item failed"):
        collect._clickup_tombstones(db, set(), report)
    db.rollback()
    assert done and report["retracted"] == 0


def test_single_message_retraction_preserves_siblings_and_suppresses_recollect(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["teams_chat"])
    _cursor(db, "teams_chat", **{EMP_A: T0})
    key = "chat1:m1"
    _item(db, "teams_chat", "m1", key, "first launch plan", T0)
    _item(db, "teams_chat", "m2", key, "second sibling note", T0 + timedelta(minutes=1))
    outcome, _ = ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.commit()
    assert outcome == "created"
    first_source = db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
    ).fetchone()[0]

    _fetchers(monkeypatch, teams_chat=PartitionResult(deleted=["m1"]))
    report = collect.run_collect(_settings())
    assert report["retracted"] == 1
    items = {
        ext: (gone, suppressed)
        for ext, gone, suppressed in db.execute(
            "SELECT external_id, retracted_at IS NOT NULL, suppress_recollect "
            "FROM cmap.intake_item"
        ).fetchall()
    }
    assert items["m1"] == (True, True) and items["m2"] == (False, False)
    retracted = db.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s",
        (first_source,),
    ).fetchone()[0]
    assert retracted
    reassembly = db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'intake_ingest' AND state = 'queued'"
    ).fetchone()[0]
    assert reassembly == {"origin": "teams_chat", "thread_prefix": key}

    # Re-collection (a retry, or Graph returning the message again) never restores it.
    th = graph_chats.Thread(thread_key=key, title="t")
    th.items.append(graph_chats.Item("m1", key, None, T0, "first launch plan", {}, "h"))
    graph_chats.store(db, [th])
    still = db.execute(
        "SELECT retracted_at IS NOT NULL AND suppress_recollect FROM cmap.intake_item "
        "WHERE external_id = 'm1'"
    ).fetchone()[0]
    assert still

    # Clean re-assembly: a new version with only the surviving sibling.
    outcome, _ = ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.commit()
    assert outcome == "versioned"
    new_path = db.execute(
        "SELECT s.storage_path FROM cmap.intake_thread t JOIN cmap.source s "
        "ON s.id = t.source_id WHERE t.thread_key = %s",
        (key,),
    ).fetchone()[0]
    text = storage.download(new_path).decode()
    assert "second sibling note" in text and "first launch plan" not in text


def _seed_graph(db: Any) -> tuple[str, str]:
    src = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, "
        "bytes, read_state) VALUES ('transcript', 's', 's.json', 'cmap/s.json', "
        "md5(random()::text), 1, 'read') RETURNING id::text"
    ).fetchone()[0]
    vec = "[" + ",".join(["0.1"] * 1024) + "]"
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count, embedding) "
        "VALUES (%s, 0, '{}'::jsonb, 'retracted fact', 2, %s::vector) RETURNING id::text",
        (src, vec),
    ).fetchone()[0]
    ent = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, mention_count, "
        "source_count) VALUES ('Person', 'Forgotten', 'from the retracted message', 1, 1) "
        "RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "quote, entity_id) VALUES (%s, 'Person', 'Forgotten', 'forgotten', 'q', %s)",
        (chunk, ent),
    )
    db.commit()
    return src, ent


def test_retraction_suppresses_derived_answers_before_and_after_rebuild(
    db: Any,
) -> None:
    src, ent = _seed_graph(db)
    assert ent in {n["id"] for n in _load_entities(db)}
    edge = {
        "from": ent,
        "to": ent,
        "source_refs": [{"source_id": src, "chunk_id": "c", "quote": "q"}],
    }
    assert drop_retracted_refs([edge]) == [edge]
    # #1920: ids are compared as ids; a reference that is not one is not live.
    junk = {**edge, "source_refs": [{"source_id": "not-an-id"}]}
    assert drop_retracted_refs([junk, edge]) == [edge]
    # #1971: forms Python reads as an id but Postgres may not, beside a live one.
    odd = {**edge, "source_refs": [{"source_id": f"urn:uuid:{src}"}, {"source_id": f" {src} "}]}
    assert drop_retracted_refs([odd, edge]) == [edge]

    retract_or_delete_source_data(db, [src])
    db.commit()
    # Before the rebuild: retrieval, the stale projected graph and entity text are suppressed.
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.chunk WHERE source_id = %s AND embedding IS NOT NULL",
            (src,),
        ).fetchone()[0]
        == 0
    )
    assert drop_retracted_refs([edge]) == []
    assert (
        db.execute(
            "SELECT description FROM cmap.entity WHERE id = %s", (ent,)
        ).fetchone()[0]
        is None
    )
    # The rebuild was queued in the same transaction.
    payload = db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'project' AND state = 'queued'"
    ).fetchone()[0]
    assert payload["retracted_source_ids"] == [src]
    # After the rebuild: the projection's own inputs exclude the retracted source.
    assert ent not in {n["id"] for n in _load_entities(db)}
    assert all(e.get("source_id") != src for e in _load_edges(db))
    db.commit()


def test_stream_watermark_never_wipes_prior_history(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["teams_chat", "email"])
    for origin in ("teams_chat", "email"):
        _cursor(db, origin, **{EMP_A: T0})
    old = T0 - timedelta(days=30)
    _item(db, "teams_chat", "old-chat", "c:old", "older history", old)
    _item(db, "email", "old-mail", "conv-old", "older mail", old)
    _fetchers(monkeypatch)  # nothing new; nothing reported deleted
    report = collect.run_collect(_settings())
    assert report["retracted"] == 0
    n = db.execute(
        "SELECT count(*) FROM cmap.intake_item WHERE retracted_at IS NULL"
    ).fetchone()[0]
    assert n == 2
    db.commit()


# --- review-finding #795 regressions -------------------------------------------


def test_later_message_retraction_reassembles_earlier_siblings(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["teams_chat"])
    _cursor(db, "teams_chat", **{EMP_A: T0})
    key = "chat2:m1"
    _item(db, "teams_chat", "a1", key, "earlier surviving note", T0)
    outcome, _ = ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.commit()
    assert outcome == "created"
    s0 = db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
    ).fetchone()[0]
    _item(db, "teams_chat", "a2", key, "later deleted note", T0 + timedelta(minutes=1))
    outcome, _ = ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.commit()
    assert outcome == "versioned"
    s1 = db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
    ).fetchone()[0]

    _fetchers(monkeypatch, teams_chat=PartitionResult(deleted=["a2"]))
    collect.run_collect(_settings())
    outcome, _ = ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.commit()
    assert outcome == "versioned"
    path = db.execute(
        "SELECT s.storage_path FROM cmap.intake_thread t JOIN cmap.source s "
        "ON s.id = t.source_id WHERE t.thread_key = %s AND s.retracted_at IS NULL",
        (key,),
    ).fetchone()[0]
    turns = parse_turns(storage.download(path).decode())
    assert [turn.text for turn in turns] == ["earlier surviving note"]
    old_retracted, old_path = db.execute(
        "SELECT s.retracted_at IS NOT NULL, s.storage_path "
        "FROM cmap.source_version v JOIN cmap.source s ON s.id = v.supersedes_source_id "
        "WHERE v.source_id = %s AND v.supersedes_source_id = %s",
        (s1, s0),
    ).fetchone()
    assert old_retracted and old_path in storage.objects
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0) == ("unchanged", 0)


def test_admin_deleted_intake_source_stays_deleted(
    db: Any, client: Any, admin_headers: dict[str, str], storage: Any
) -> None:
    key = "chat-delete:m1"
    _item(db, "teams_chat", "m1", key, "deleted by admin", T0)
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    source_id, path = db.execute(
        "SELECT id, storage_path FROM cmap.source WHERE external_ref = %s", (key,)
    ).fetchone()
    db.commit()
    assert (
        client.delete(f"/sources/{source_id}", headers=admin_headers).status_code == 200
    )
    assert path not in storage.objects

    thread = graph_chats.Thread(thread_key=key, title="t")
    thread.items.append(
        graph_chats.Item("m1", key, None, T0, "deleted by admin", {}, "h")
    )
    graph_chats.store(db, [thread])
    assert ingest.run(_settings(), run_gate=False)["empty"] == 1
    assert db.execute("SELECT count(*) FROM cmap.source").fetchone()[0] == 0
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'read_source'"
        ).fetchone()[0]
        == 0
    )


def test_resume_collect_keeps_message_retracted(
    db: Any, client: Any, admin_headers: dict[str, str], monkeypatch: Any
) -> None:
    now = datetime.now(UTC)
    _roster(db, EMP_A, ["teams_chat"])
    _cursor(db, "teams_chat", **{EMP_A: now})
    key = "chat-resume:m1"
    _item(db, "teams_chat", "m1", key, "old message", now)
    assert (
        client.post(
            "/intake/connectors/teams_chat/pause", headers=admin_headers
        ).status_code
        == 200
    )
    assert retract_intake_item(db, "teams_chat", "m1")
    db.commit()

    def replay(conn: Any, person: Any, since: datetime) -> PartitionResult:
        assert since == now - collect.CLOCK_SKEW_OVERLAP
        thread = graph_chats.Thread(thread_key=key, title="t")
        thread.items.append(graph_chats.Item("m1", key, None, now, "replayed", {}, "h"))
        graph_chats.store(conn, [thread])
        return PartitionResult(threads_written=1)

    calls = _fetchers(monkeypatch, teams_chat=replay)
    assert collect.run_collect(_settings())["skipped_origins"] == {
        "teams_chat": "paused"
    }
    assert (
        client.post(
            "/intake/connectors/teams_chat/resume", headers=admin_headers
        ).status_code
        == 200
    )
    assert collect.run_collect(_settings())["partitions_ok"] == 1
    assert calls["teams_chat"] == 1
    assert db.execute(
        "SELECT body_text, retracted_at IS NOT NULL, suppress_recollect "
        "FROM cmap.intake_item WHERE external_id = 'm1'"
    ).fetchone() == ("old message", True, True)


def test_hard_deleted_source_refs_are_dropped(db: Any) -> None:
    src, ent = _seed_graph(db)
    edge = {"from": ent, "to": ent, "source_refs": [{"source_id": src}]}
    retract_or_delete_source_data(db, [src], hard_delete=True)
    db.commit()
    assert drop_retracted_refs([edge]) == []


def test_a_map_line_is_dated_by_its_newest_live_evidence(db: Any) -> None:
    older, ent = _seed_graph(db)
    newer, _ = _seed_graph(db)
    gone, _ = _seed_graph(db)
    for src, day in ((older, "2020-01-05"), (newer, "2022-05-20"), (gone, "2026-01-01")):
        db.execute("UPDATE cmap.source SET effective_date = %s WHERE id = %s", (day, src))
    retract_or_delete_source_data(db, [gone])
    db.commit()
    refs = [{"source_id": src} for src in (older, newer, gone)]
    (edge,) = drop_retracted_refs([{"from": ent, "to": ent, "source_refs": refs}])
    assert edge["evidence_date"].isoformat() == "2022-05-20"


def test_flow_backed_only_by_retracted_sources_is_forgotten(db: Any) -> None:
    src, ent = _seed_graph(db)
    other, _ = _seed_graph(db)
    only = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title, sources) "
        "VALUES (%s, 'only', ARRAY[%s::uuid]) RETURNING id::text",
        (ent, src),
    ).fetchone()[0]
    mixed = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, title, sources) "
        "VALUES (%s, 'mixed', ARRAY[%s::uuid, %s::uuid]) RETURNING id::text",
        (ent, src, other),
    ).fetchone()[0]
    retract_or_delete_source_data(db, [src])
    db.commit()
    left = {
        r[0]: r[1]
        for r in db.execute(
            "SELECT id::text, sources::text[] FROM cmap.process_flow WHERE id = ANY(%s::uuid[])",
            ([only, mixed],),
        ).fetchall()
    }
    assert only not in left and left[mixed] == [other]
    db.execute("DELETE FROM cmap.process_flow")
    db.commit()


def test_backfill_not_queued_when_every_origin_is_blocked(db: Any) -> None:
    _roster(db, EMP_B, ["email"], backfilled=False)
    db.execute(
        "UPDATE cmap.connector_state SET status = 'paused' WHERE origin = 'email'"
    )
    db.commit()
    collect.maybe_queue_intake_collect(_settings())
    n = db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'intake_collect' "
        "AND payload->>'mode' = 'backfill'"
    ).fetchone()[0]
    assert n == 0


def test_backoff_survives_very_long_outage(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["email"])
    _cursor(db, "email", **{EMP_A: T0})
    db.execute(
        "UPDATE cmap.connector_state SET consecutive_failures = 5000 WHERE origin = 'email'"
    )
    db.commit()
    _fetchers(monkeypatch, email=_http_error(503))
    collect.run_collect(_settings())
    st = _state(db, "email")
    assert st["failures"] == 5001 and st["backoff_until"] is not None


def test_delta_cadence_runs_start_to_start(db: Any) -> None:
    # #768 2026-12-09: timing from the last finish stretched 30 min to ~34,
    # below the 40-a-day bar. A long run must not push the next one back.
    _roster(db, EMP_A, ["email"])
    db.execute("TRUNCATE cmap.job")
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, created_at, finished_at) "
        "VALUES ('intake_collect', '{\"mode\": \"delta\"}'::jsonb, 'done', "
        "now() - interval '31 minutes', now() - interval '2 minutes')"
    )
    db.commit()
    assert collect.maybe_queue_intake_collect(_settings())
    db.execute("UPDATE cmap.job SET state = 'done' WHERE state = 'queued'")
    db.commit()
    # One created 29 minutes ago still holds the cadence.
    db.execute(
        "UPDATE cmap.job SET created_at = now() - interval '29 minutes' "
        "WHERE kind = 'intake_collect' AND created_at > now() - interval '1 minute'"
    )
    db.commit()
    assert not collect.maybe_queue_intake_collect(_settings())


def test_delta_and_backfill_run_on_their_own_lanes(db: Any) -> None:
    """A long backfill never occupies the main lane or the delta lane."""
    _roster(db, EMP_A, ["email"], backfilled=True)
    _roster(db, EMP_B, ["email"], backfilled=False)
    db.execute("TRUNCATE cmap.job")
    db.commit()
    collect.maybe_queue_intake_collect(_settings())
    lanes = dict(
        db.execute(
            "SELECT payload->>'mode', lane FROM cmap.job WHERE kind = 'intake_collect'"
        ).fetchall()
    )
    assert lanes == {"delta": "intake", "backfill": "intake_backfill"}


def test_body_backfill_requeues_on_the_backfill_lane(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("brain.graph_ms.graph_token", lambda: "t")
    monkeypatch.setattr(
        "brain.intake.mail_copies.backfill_bodies", lambda conn, fetch: {"done": 0}
    )
    db.execute("TRUNCATE cmap.job")
    db.commit()
    collect.run_mail_body_backfill(_settings())
    assert db.execute("SELECT lane FROM cmap.job").fetchall() == [("intake_backfill",)]


@pytest.mark.parametrize("outage", [True, False])
def test_body_backfill_stops_on_an_outage_only(
    db: Any, monkeypatch: pytest.MonkeyPatch, outage: bool
) -> None:
    """#1831: a sign-in outage never counts mail as unreadable and moves past it."""
    from brain import graph_ms

    def token() -> str:
        if outage:
            raise httpx.ConnectError("offline")
        return "t"

    monkeypatch.setattr(graph_ms, "graph_token", token)
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda self, req: httpx.Response(404)
    )
    monkeypatch.setattr(
        "brain.intake.mail_copies.backfill_bodies",
        lambda conn, fetch: {"done": 1, "read": fetch("a@test.invalid", "p1")},
    )
    if outage:
        with pytest.raises(httpx.ConnectError):
            collect.run_mail_body_backfill(_settings())
    else:
        assert collect.run_mail_body_backfill(_settings())["read"] is None


def test_departed_employee_is_not_collected(db: Any) -> None:
    """#768 B1: a directory departure (disabled_at) drops the person from collection."""
    gone = "00000000-0000-4000-8000-0000000000c1"
    db.execute(
        "INSERT INTO public.employees (id, email, name, role, disabled_at) "
        "VALUES (%s, 'gone@test.invalid', 'x', '', now()) "
        "ON CONFLICT (id) DO UPDATE SET disabled_at = now()",
        (gone,),
    )
    db.commit()
    try:
        _roster(db, gone, ["email"], backfilled=False)
        assert not collect.maybe_queue_intake_collect(_settings())
        _roster(db, EMP_B, ["email"])
        assert [p.employee_id for p in collect._roster(db)] == [EMP_B]
        active_mark = T0 + timedelta(hours=1)
        _cursor(db, "email", **{gone: T0, EMP_B: active_mark})
        collect._refresh_watermark(db, "email")
        assert _state(db, "email")["watermark_at"] == active_mark
        assert collect.maybe_queue_intake_collect(_settings())
        assert db.execute(
            "SELECT payload->>'mode' FROM cmap.job WHERE kind = 'intake_collect'"
        ).fetchall() == [("delta",)]
    finally:
        db.rollback()
        db.execute(
            "UPDATE public.employees SET disabled_at = NULL WHERE id = %s", (gone,)
        )
        db.commit()


def test_collected_mailbox_that_404s_keeps_its_watermark(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 B1: mail received during a mailbox outage is read when it returns."""
    tenant = "mailbox-404-test"
    monkeypatch.setenv("AZURE_TENANT_ID", tenant)
    _roster(db, EMP_A, ["email"])
    _cursor(db, "email", **{EMP_A: T0})
    _fetchers(monkeypatch, email=_http_error(404))
    report = collect.run_collect(_settings())
    assert report["partitions_no_account"] == 1
    assert _state(db, "email")["cursor"][EMP_A] == T0.isoformat()
    fresh = db.execute(
        "SELECT state, safe_reason FROM cmap.mailbox_freshness WHERE tenant_id = %s AND mailbox = %s",
        (tenant, f"{EMP_A[-2:]}@test.invalid"),
    ).fetchone()
    db.commit()
    assert fresh == ("denied", "grant_lost")


@pytest.mark.parametrize("history_days", [None, 180])
def test_known_mailbox_404_leaves_backfill_pending(
    db: Any, monkeypatch: pytest.MonkeyPatch, history_days: int | None
) -> None:
    _roster(db, EMP_A, ["email"], backfilled=False)
    _cursor(db, "email", **{EMP_A: T0})
    _fetchers(monkeypatch, email=_http_error(404))
    report = collect.run_collect(_settings(), "backfill", EMP_A, history_days)
    assert report["partitions_failed"] == 1
    assert _state(db, "email")["cursor"][EMP_A] == T0.isoformat()
    assert db.execute(
        "SELECT backfill_done_at FROM cmap.intake_roster WHERE employee_id = %s",
        (EMP_A,),
    ).fetchone() == (None,)


def test_first_mailbox_404_keeps_backfill_pending_without_degrading_origin(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _roster(db, EMP_A, ["teams_chat", "email"], backfilled=False)
    _roster(db, EMP_B, ["email"])
    _cursor(db, "email", **{EMP_B: T0})

    def mail(conn: Any, person: Any, since: datetime) -> PartitionResult:
        if person.employee_id == EMP_A:
            raise _http_error(404)  # no mailbox
        return PartitionResult(threads_written=1)

    _fetchers(monkeypatch, teams_chat=_http_error(404), email=mail)
    report = collect.run_collect(_settings(), mode="backfill", employee_id=EMP_A)
    assert report["partitions_no_account"] == 2 and report["partitions_failed"] == 0
    for origin in ("teams_chat", "email"):
        st = _state(db, origin)
        assert st["status"] == "healthy" and st["backoff_until"] is None
        # #768 B1: a mailbox 404 never advances the email watermark.
        assert (EMP_A in st["cursor"]) == (origin == "teams_chat")
    done = db.execute(
        "SELECT backfill_done_at FROM cmap.intake_roster WHERE employee_id = %s",
        (EMP_A,),
    ).fetchone()[0]
    db.commit()
    assert done is None
    # The other person's delta still runs in the same origin.
    report = collect.run_collect(_settings())
    assert report["partitions_ok"] >= 1


def test_history_backfill_reads_older_mail_without_widening_delta(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 C3: a history backfill reaches further back for email only, once."""
    _roster(db, EMP_A, ["teams_chat", "email"])
    _cursor(db, "email", **{EMP_A: T0})
    seen: list[tuple[str, int, datetime]] = []

    def mail(conn: Any, person: Any, since: datetime) -> PartitionResult:
        seen.append(("email", person.backfill_days, since))
        return PartitionResult()

    def chat(conn: Any, person: Any, since: datetime) -> PartitionResult:
        seen.append(("teams_chat", person.backfill_days, since))
        return PartitionResult()

    _fetchers(monkeypatch, teams_chat=chat, email=mail)
    # Another mailbox's failure put email in backoff; the history read still runs.
    db.execute(
        "UPDATE cmap.connector_state SET backoff_until = now() + interval '10 minutes' "
        "WHERE origin = 'email'"
    )
    db.commit()
    collect.run_collect(
        _settings(), mode="backfill", employee_id=EMP_A, history_days=270
    )
    assert [(o, d) for o, d, _ in seen] == [("email", 270)]
    db.execute("UPDATE cmap.connector_state SET backoff_until = NULL WHERE origin = 'email'")
    db.commit()
    assert seen[0][2] < datetime.now(UTC) - timedelta(days=269)
    seen.clear()
    collect.run_collect(_settings())
    assert {d for _, d, _ in seen} == {90}
    with pytest.raises(ValueError):
        collect.run_collect(_settings(), history_days=270)


def test_reclaimed_delta_resumes_instead_of_rereading_every_mailbox(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release restart re-claims the delta; finished mailboxes are not read again."""
    _roster(db, EMP_A, ["teams_chat"])
    _roster(db, EMP_B, ["teams_chat"])
    _cursor(db, "teams_chat", **{EMP_A: T0, EMP_B: T0})
    db.execute("DELETE FROM cmap.job WHERE kind = 'intake_collect'")
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, lane) VALUES ('intake_collect', "
        "'{\"mode\": \"delta\"}'::jsonb, 'intake') RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    job = {"id": job_id, "payload": {"mode": "delta"}}
    started = collect._pass_started(job)
    assert started is not None
    stored = db.execute(
        "SELECT payload FROM cmap.job WHERE id = %s", (job_id,)
    ).fetchone()[0]
    db.commit()
    assert stored["pass_started"]

    # Interrupt after A's watermark commits, before the pass queues ingest.
    def first(conn: Any, person: Any, since: datetime) -> PartitionResult:
        assert person.employee_id == EMP_A
        return PartitionResult(threads_written=1)

    advance = collect._advance_partition

    def interrupt_after_commit(
        conn: Any, origin: str, employee_id: str, ts: datetime
    ) -> None:
        advance(conn, origin, employee_id, ts)
        raise KeyboardInterrupt

    settings = _settings(brain_intake_enabled=True)
    _fetchers(monkeypatch, teams_chat=first)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(collect, "_advance_partition", interrupt_after_commit)
        with pytest.raises(KeyboardInterrupt):
            collect.run_collect(settings, resume_after=started)
    assert not db.execute(
        "SELECT 1 FROM cmap.job WHERE kind = 'intake_ingest'"
    ).fetchone()
    db.commit()

    # Re-claim: the stored start is reused; only B is read again.
    again = collect._pass_started({"id": job_id, "payload": stored})
    assert again == started
    read: list[str] = []

    def second(conn: Any, person: Any, since: datetime) -> PartitionResult:
        read.append(person.employee_id)
        return PartitionResult()

    _fetchers(monkeypatch, teams_chat=second)
    report = collect.run_collect(settings, resume_after=again)
    assert read == [EMP_B]
    assert report["partitions_resumed"] == 1 and report["partitions_ok"] == 2
    assert report["threads_written"] == 0
    assert _state(db, "teams_chat")["status"] == "healthy"
    assert db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'intake_ingest' AND state = 'queued'"
    ).fetchall() == [({},)]
    db.commit()


def test_history_job_fails_when_mail_is_in_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768 C3: a history re-read that skipped mail must retry, not finish done."""
    monkeypatch.setattr(
        collect,
        "run_collect",
        lambda *a, **k: {"skipped_origins": {"email": "backoff"}, "partitions_failed": 0},
    )
    job = {"id": "x", "payload": {"mode": "backfill", "employee_id": EMP_A, "history_days": 270}}
    with pytest.raises(RuntimeError, match="history re-read incomplete"):
        collect.handle_intake_collect(job)
    monkeypatch.setattr(
        collect,
        "run_collect",
        lambda *a, **k: {
            "skipped_origins": {},
            "partitions_failed": 1,
            "failure_reasons": ["email degraded GraphPagingError at graph_ms.py:80"],
        },
    )
    with pytest.raises(RuntimeError, match="GraphPagingError at graph_ms.py:80"):
        collect.handle_intake_collect(job)
    monkeypatch.setattr(
        collect, "run_collect", lambda *a, **k: {"skipped_origins": {}, "partitions_failed": 0}
    )
    collect.handle_intake_collect(job)


def test_long_mail_read_releases_intake_lock_in_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768 C3: a history read never holds the intake lock across all its writes."""
    from types import SimpleNamespace

    from brain.intake import graph_mail, retract

    log: list[str] = []

    class Conn:
        def execute(self, sql: str, *_a: Any) -> None:
            log.append("timeout" if "idle_in_transaction" in sql else "sql")

        def commit(self) -> None:
            log.append("commit")

    monkeypatch.setattr(retract, "lock_intake_source_changes", lambda c: log.append("lock"))
    monkeypatch.setattr(collect, "_mail_baseline", lambda c, m: ("b",))
    monkeypatch.setattr(collect, "_record_mail_copies", lambda *a, **k: ["x"] * 450)
    monkeypatch.setattr(graph_mail, "store", lambda *a, **k: None)
    monkeypatch.setattr(collect, "retract_intake_item", lambda *a: 1)
    threads = [object()] * 450
    out = collect._fetch_mail(
        Conn(),
        SimpleNamespace(email="a@x"),
        datetime.now(UTC),
        prefetched=(("b",), (threads, set(), graph_mail.Stats())),
    )
    assert out.retracted == 450
    assert log[0] == "timeout"
    # Store: one lock up front, then a fresh lock after each of 2 commits.
    # Retract: commit between every item (retract_intake_item takes its own lock).
    assert log.count("commit") == 2 + 449
    assert log.count("lock") == 3


def test_one_mailbox_500_never_degrades_the_email_connector(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 B1 2026-12-14: one mailbox's HTTP 500 backed off every mailbox."""
    _roster(db, EMP_A, ["email"])
    _roster(db, EMP_B, ["email"])
    _cursor(db, "email", **{EMP_A: T0, EMP_B: T0})

    def fetch(conn: Any, person: Any, since: datetime) -> PartitionResult:
        if person.employee_id == EMP_B:
            raise _http_error(500)
        return PartitionResult(threads_written=1)

    _fetchers(monkeypatch, email=fetch)
    report = collect.run_collect(_settings())
    st = _state(db, "email")
    assert report["partitions_ok"] == 1 and report["partitions_failed"] == 1
    assert datetime.fromisoformat(st["cursor"][EMP_B]) == T0  # retried next delta
    assert st["status"] == "healthy"
    # Every mailbox failing is the origin's failure.
    _fetchers(monkeypatch, email=lambda *_a: (_ for _ in ()).throw(_http_error(500)))
    collect.run_collect(_settings())
    assert _state(db, "email")["status"] == "degraded"


@pytest.mark.parametrize("case", ["delta", "backfill", "auth_expired"])
def test_mailbox_lock_timeout_records_stale_without_overwriting_connector_health(
    db: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    import psycopg

    from brain.intake import mail_copies

    _roster(db, EMP_A, ["email"])
    _roster(db, EMP_B, ["email"])
    _cursor(db, "email", **{EMP_A: T0, EMP_B: T0})
    monkeypatch.setenv("AZURE_TENANT_ID", "timeout-test")
    mail_copies.mark_verified(db, "timeout-test", "a1@test.invalid", datetime.now(UTC))
    db.commit()

    def blocked_lock(_conn: Any) -> None:
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    def fetch(conn: Any, person: Any, since: datetime) -> PartitionResult:
        if person.employee_id == EMP_A:
            blocked_lock(conn)
        if case == "auth_expired":
            raise _http_error(401)
        return PartitionResult(threads_written=1)

    monkeypatch.setattr(mail_copies, "lock_intake_source_changes", blocked_lock)
    _fetchers(monkeypatch, email=fetch)
    options = {"mode": "backfill", "employee_id": EMP_A} if case == "backfill" else {}
    report = collect.run_collect(_settings(), **options)
    assert report["partitions_failed"] == (2 if case == "auth_expired" else 1)
    assert mail_copies.freshness(db, "timeout-test", "a1@test.invalid")["state"] == "stale"
    state = _state(db, "email")
    assert state["status"] == ("auth_expired" if case == "auth_expired" else "healthy")
    assert (state["backoff_until"] is None) == (case != "auth_expired")


def test_watermark_write_failure_defers_one_partition_not_the_pass(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 B1: no single partition's bookkeeping can abort a whole pass."""
    _roster(db, EMP_A, ["email"])
    _roster(db, EMP_B, ["email"])
    _cursor(db, "email", **{EMP_A: T0, EMP_B: T0})
    _fetchers(monkeypatch, email=lambda *_a: PartitionResult(threads_written=1))
    real = collect._advance_partition

    def advance(conn: Any, origin: str, emp: str, at: Any) -> None:
        if emp == EMP_A:
            raise RuntimeError("canceling statement due to statement timeout")
        real(conn, origin, emp, at)

    monkeypatch.setattr(collect, "_advance_partition", advance)
    report = collect.run_collect(_settings())
    st = _state(db, "email")
    assert report["partitions_ok"] == 1
    assert datetime.fromisoformat(st["cursor"][EMP_A]) == T0
    assert datetime.fromisoformat(st["cursor"][EMP_B]) > T0


def test_mail_writes_release_intake_lock_after_hold_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768 C3: copy/removal loops commit once the lock was held past the limit."""
    from brain.intake import retract

    log: list[str] = []

    class Conn:
        def commit(self) -> None:
            log.append("commit")

    monkeypatch.setattr(retract, "lock_intake_source_changes", lambda c: log.append("lock"))
    monkeypatch.setattr(collect, "lock_intake_source_changes", lambda c: log.append("lock"))
    clock = iter([1.0, 100.0, 101.0])
    monkeypatch.setattr(collect.time, "monotonic", lambda: next(clock))
    assert collect._release_if_held(Conn(), 0.0) == 0.0  # held 1 s: keep going
    assert collect._release_if_held(Conn(), 0.0) == 101.0  # held 100 s: release
    assert log == ["commit", "lock"]


@pytest.mark.parametrize(
    ("status", "body", "deleted"),
    [(404, {}, True), (200, {"archived": True}, False), (200, {}, False)],
)
def test_only_a_deleted_clickup_task_is_gone(
    monkeypatch: pytest.MonkeyPatch, status: int, body: dict, deleted: bool
) -> None:
    """OPS-11: archived means done, not wrong."""
    client = httpx.Client
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    monkeypatch.setattr(
        collect.httpx, "Client", lambda **kw: client(transport=transport)
    )
    assert collect._probe_clickup_task("t1") is deleted


def _task(db: Any, key: str) -> str:
    """One ingested task with its activity evidence; returns the thread source."""
    _item(db, "clickup", f"task:{key}:header", key, f"{key} task header", T0)
    assert ingest.ingest_thread(db, "clickup", key, key, T0)[0] == "created"
    evidence = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref) VALUES ('text', 'a', '', md5(%s), 1, 'clickup_activity', %s) "
        "RETURNING id",
        (f"activity {key}", key),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.clickup_process_capture (task_id, source_id) VALUES (%s, %s)",
        (key, evidence),
    )
    db.commit()
    return db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
    ).fetchone()[0]


def _rebuilds(db: Any) -> list[list[str]]:
    """Task lists of the queued targeted rebuilds; no full pass may exist."""
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE payload->>'mode' = 'clickup_process'"
    ).fetchone() == (0,)
    return [
        r[0]
        for r in db.execute(
            "SELECT payload->'task_ids' FROM cmap.job "
            "WHERE payload->>'mode' = 'clickup_process_tasks' ORDER BY created_at, id"
        ).fetchall()
    ]


def _withdrawn(db: Any, keys: tuple[str, ...]) -> None:
    for key in keys:
        _task(db, key)
        retract_intake_item(db, "clickup", f"task:{key}:header")
        db.commit()
    db.execute("DELETE FROM cmap.job")
    db.commit()


def test_a_stopped_restore_run_keeps_one_rebuild_for_what_it_restored(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clickup_restore, "PAUSE_SECONDS", 0)
    _withdrawn(db, ("a", "b", "c", "d"))

    def clickup(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500 if request.url.path.endswith("/d") else 200, json={})

    client = httpx.Client(transport=httpx.MockTransport(clickup))
    with pytest.raises(httpx.HTTPStatusError):
        clickup_restore.run(_settings(clickup_api_token="t"), 10, client=client)

    assert _rebuilds(db) == [["a", "b", "c"]]
    # It waits for the run to go quiet, never longer than the cap.
    assert db.execute(
        "SELECT run_after > now(), run_after <= created_at + interval '30 minutes' "
        "FROM cmap.job WHERE payload->>'mode' = 'clickup_process_tasks'"
    ).fetchone() == (True, True)


def test_a_claimed_rebuild_is_left_alone(db: Any, storage: Any) -> None:
    _withdrawn(db, ("a", "b"))
    clickup_restore.restore_task(db, "a")
    db.execute(
        "UPDATE cmap.job SET state = 'running' "
        "WHERE payload->>'mode' = 'clickup_process_tasks'"
    )
    clickup_restore.restore_task(db, "b")
    db.commit()
    assert sorted(_rebuilds(db)) == [["a"], ["b"]]


def test_a_targeted_rebuild_projects_only_its_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages: list[list[str]] = []

    def page(*_: Any, only: list[str], **__: Any) -> dict:
        pages.append(only)
        return {"next_after": None, "counts": {"tasks": len(only)}}

    monkeypatch.setattr(clickup_projection, "BATCH_SIZE", 2)
    monkeypatch.setattr(clickup_projection, "load_catalog", lambda _: None)
    monkeypatch.setattr(clickup_projection, "project_batch", page)
    monkeypatch.setattr(
        clickup_projection,
        "refresh_snapshots",
        lambda *_: {"next_after": None, "counts": {"slices": 1}},
    )
    assert clickup_projection.run(None, ["c", "a", "b", "a"]) == {
        "tasks": 3,
        "slices": 1,
    }
    assert pages == [["a", "b"], ["c"]]
    pages.clear()
    collect.handle_intake_collect(
        {"payload": {"mode": "clickup_process_tasks", "task_ids": ["z"]}}
    )
    assert pages == [["z"]]


def test_restore_brings_back_an_existing_task_but_not_a_deleted_one(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clickup_restore, "PAUSE_SECONDS", 0)
    # "erased": an admin hard-deleted an older version; the current one stays.
    for key in ("kept", "gone", "erased"):
        current = _task(db, key)
        if key == "erased":
            older = db.execute(
                "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
                "origin, external_ref) VALUES ('text', 'o', '', md5('old'), 1, "
                "'clickup', %s) RETURNING id::text",
                (key,),
            ).fetchone()[0]
            retract_or_delete_source_data(db, [older], hard_delete=True)
            db.commit()
            assert current
            continue
        retract_intake_item(db, "clickup", f"task:{key}:header")
        db.commit()
    db.execute("DELETE FROM cmap.job")
    db.commit()
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(404 if r.url.path.endswith("gone") else 200, json={})
        )
    )
    report = clickup_restore.run(
        _settings(clickup_api_token="t"), 10, client=client
    )
    assert report == {"tasks": 1, "items": 1, "deleted_in_clickup": 1, "left": 0}
    assert dict(
        db.execute(
            "SELECT thread_key, retracted_at IS NULL FROM cmap.intake_item"
        ).fetchall()
    ) == {"kept": True, "gone": False, "erased": False}
    assert {
        r[0]
        for r in db.execute(
            "SELECT payload->>'thread_prefix' FROM cmap.job WHERE kind = 'intake_ingest'"
        ).fetchall()
    } == {"kept"}
    assert _rebuilds(db) == [["kept"]]
    assert db.execute(
        "SELECT retracted_at IS NULL FROM cmap.source "
        "WHERE origin = 'clickup_activity' AND external_ref = 'kept'"
    ).fetchone() == (True,)
    # Re-assembly builds a fresh source over the retracted one.
    assert ingest.ingest_thread(db, "clickup", "kept", "kept", T0)[0] == "versioned"
    assert db.execute(
        "SELECT count(*) FROM cmap.source WHERE external_ref = 'kept' AND origin = 'clickup' "
        "AND retracted_at IS NULL"
    ).fetchone() == (1,)
