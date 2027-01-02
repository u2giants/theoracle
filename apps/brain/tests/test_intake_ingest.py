"""Step 1.6 gate: kept thread becomes one dated, packed transcript source.

Synthetic data only. Pure tests at the top; database tests use the shared
fixtures (CI has Postgres).
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import fake_embeddings
from psycopg.errors import DeadlockDetected

from brain.config import get_settings
from brain.intake import collect, ingest
from brain.read.pipeline import handle_read_source
from brain.read.transcript import parse_turns, read_message_thread

NOW = datetime(2026, 11, 19, 12, tzinfo=UTC)


def row(text: str, minutes: int, who: str = "Pat Example", **kw: Any) -> dict[str, Any]:
    r = {
        "author_ref": "u1",
        "sent_at": NOW - timedelta(hours=1) + timedelta(minutes=minutes),
        "body_text": text,
        "raw": {"from": {"user": {"displayName": who}}},
        "drop_reason": None,
        "collected_at": NOW,
    }
    r.update(kw)
    return r


def test_rendered_thread_round_trips_parse_turns() -> None:
    rows = [
        row(
            "Ship Friday: confirmed", 0, who="Dr. Pat Q. Example-Long Name The Third Jr"
        ),
        row("Ok 10:30 works", 1, who="Lee: Ops"),
    ]
    turns = parse_turns(json.dumps(ingest._turns(rows, "teams_chat", NOW), ensure_ascii=False))
    assert [t.speaker for t in turns] == [
        "Dr. Pat Q. Example-Long Name The Third Jr",
        "Lee: Ops",
    ]
    assert [t.text for t in turns] == ["Ship Friday: confirmed", "Ok 10:30 works"]
    assert turns[0].t0 == rows[0]["sent_at"].isoformat()


def test_short_messages_packed_into_full_passages() -> None:
    rows = [
        row(f"short note number {i} about the order", i % 50, who="AB"[i % 2])
        for i in range(400)
    ]
    rendered = json.dumps(ingest._turns(rows, "teams_chat", NOW), ensure_ascii=False)
    chunks, _ = read_message_thread(rendered)
    tokens = sum(c.token_count for c in chunks)
    assert len(chunks) <= tokens // 400 + 2
    assert all(c.token_count <= 400 for c in chunks)
    # Every message is whole in exactly one passage.
    body = "\n".join(c.text for c in chunks)
    for i in range(400):
        assert body.count(f"short note number {i} about") == 1


def test_bad_timestamp_falls_back_to_collected_at_never_future() -> None:
    future = NOW + timedelta(days=400)
    assert ingest.safe_time(None, NOW - timedelta(days=1), NOW) == NOW - timedelta(
        days=1
    )
    assert ingest.safe_time(future, NOW, NOW) == NOW


def test_secret_message_is_a_marker_turn() -> None:
    rows = [row("first", 0), row("", 1, drop_reason="secret")]
    turns = ingest._turns(rows, "teams_chat", NOW)
    assert (
        turns[1]["text"] == ingest.REMOVED_MARKER
        and turns[1]["speaker"] == "Pat Example"
    )


def test_email_quote_survives_when_legacy_original_is_hidden() -> None:
    approval = "Approved to ship on Friday."
    reply = f"Thanks.\n\nFrom: Buyer\nSent: Monday\nTo: Ops\nSubject: PO\n{approval}"
    rows = [
        row(approval, 0, raw={"headers": {"authorization": "synthetic"}}),
        row("Thanks.", 1, raw={"body": {"content": reply}}),
    ]

    turns = ingest._turns(rows, "email", NOW)

    assert turns[0]["text"] == ingest.REMOVED_MARKER
    assert approval in turns[1]["text"]
    assert turns[1]["derived"]["spans"][0]["reason"] == "no_accessible_original"
    assert rows[0]["drop_reason"] is None


def test_suppressed_quote_keeps_audit_record() -> None:
    approval = "Approved to ship on Friday."
    full = f"Thanks.\nFrom: Buyer\nSent: Monday\n{approval}"
    rows = [row(approval, 0), row("Thanks.", 1, raw={"body": {"content": full}})]
    turn = ingest._turns(rows, "email", NOW)[1]
    assert turn["text"] == "Thanks."
    assert turn["derived"]["original_sha256"] == hashlib.sha256(full.encode()).hexdigest()
    span, = turn["derived"]["spans"]
    assert span["reason"] == "accessible_original"
    assert full[span["start"] : span["end"]].strip() == full.split("\n", 1)[1]


def test_ingest_rejects_a_retracted_hash_without_item_retraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ingest, "applies", lambda *_: False)
    monkeypatch.setattr(ingest, "_must_check", lambda *_: False)
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [
        ("kept", None),
        (False,),  # no erased email in the conversation
        ("old-source", "full", True, "read", NOW),
        (False,),
        (False,),
    ]
    monkeypatch.setattr(ingest, "email_visibility", lambda _c, _k, *v: v)
    monkeypatch.setattr(ingest, "_items", lambda *_: [row("withdrawn source", 0)])
    get_storage = Mock()
    monkeypatch.setattr(ingest.storage_mod, "get_storage", get_storage)

    assert ingest.ingest_thread(conn, "email", "thread", None, NOW) == ("retracted", 0)
    get_storage.assert_not_called()


def test_ingest_reassembles_without_deleting_the_retracted_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ingest, "applies", lambda *_: False)
    monkeypatch.setattr(ingest, "_must_check", lambda *_: False)
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [
        ("kept", "latest-source"),
        (False,),  # no erased email in the conversation
        ("earlier-source", "full", True, "read", NOW),
        (True,),
        None,
        ("cmap.held_report",),  # legacy held_report table check before arrived()
    ]
    # No report waits on the version before this one.
    conn.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(ingest, "email_visibility", lambda _c, _k, *v: v)
    monkeypatch.setattr(ingest, "_items", lambda *_: [row("surviving note", 0)])
    monkeypatch.setattr(ingest, "thread_source_ids", lambda *_: ["earlier-source"])
    storage = Mock()
    monkeypatch.setattr(ingest.storage_mod, "get_storage", lambda: storage)

    assert ingest.ingest_thread(conn, "email", "thread", None, NOW) == ("versioned", 1)
    _, data, _ = storage.upload.call_args.args
    assert [turn.text for turn in parse_turns(data.decode())] == ["surviving note"]
    storage.delete.assert_not_called()
    assert all("DELETE " not in call.args[0] for call in conn.execute.call_args_list)


def test_speakers_per_origin() -> None:
    assert (
        ingest.speaker_of("email", None, {"from": {"emailAddress": {"name": "Pat  E"}}})
        == "Pat E"
    )
    assert ingest.speaker_of("clickup", "ClickUp", {}) == "ClickUp"
    assert ingest.speaker_of("clickup", "9", {"user": {"username": "lee"}}) == "lee"
    assert ingest.speaker_of("teams_chat", None, {}) == "Unknown"


def test_handle_intake_ingest_forwards_thread_prefix_and_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    fake_settings = object()
    monkeypatch.setattr(ingest, "get_settings", lambda: fake_settings)

    def _fake_run(
        settings: Any,
        origin: str | None = None,
        limit: int | None = None,
        *,
        thread_prefix: str | None = None,
        days: int | None = None,
        max_seconds: float | None = None,
    ) -> dict[str, Any]:
        calls.append((settings, origin, limit, thread_prefix, days, max_seconds))
        return {"created": 1}

    monkeypatch.setattr(ingest, "run", _fake_run)
    ingest.handle_intake_ingest(
        {
            "payload": {
                "origin": "email",
                "limit": "25",
                "days": "14",
                "thread_prefix": "pilot-",
            }
        }
    )
    assert calls == [(fake_settings, "email", 25, "pilot-", 14, None)]


@pytest.mark.parametrize("bad_days", ["abc", True, False, 0, -3, 1.5])
def test_handle_intake_ingest_rejects_malformed_days(
    bad_days: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "run", lambda *a, **k: pytest.fail("run must not be called"))
    with pytest.raises(ValueError, match="days must be a positive integer"):
        ingest.handle_intake_ingest({"payload": {"days": bad_days}})


@pytest.mark.parametrize("bad_limit", ["xyz", True, False, 0, -1, 2.5])
def test_handle_intake_ingest_rejects_malformed_limit(
    bad_limit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "run", lambda *a, **k: pytest.fail("run must not be called"))
    with pytest.raises(ValueError, match="limit must be a positive integer"):
        ingest.handle_intake_ingest({"payload": {"limit": bad_limit}})


# --- database ------------------------------------------------------------


def _seed(
    db: Any, key: str, texts: list[str], *, verdict: str = "kept", tier: str | None = "knowledge"
) -> None:
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, started_at, verdict, tier) "
        "VALUES ('teams_chat', %s, 'synthetic chat', now(), %s, %s) ON CONFLICT DO NOTHING",
        (key, verdict, tier),
    )
    for i, t in enumerate(texts):
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, "
            "body_text, raw, content_hash) VALUES ('teams_chat', %s, %s, 'u1', "
            "'2026-11-10T14:00:00Z'::timestamptz + make_interval(mins => %s), %s, "
            '\'{"from": {"user": {"displayName": "Pat Example"}}}\'::jsonb, \'h\') '
            "ON CONFLICT DO NOTHING",
            (f"{key}-{i}", key, i, t),
        )
    db.commit()


@pytest.fixture(autouse=True)
def _fresh_intake(request: pytest.FixtureRequest) -> None:
    """DB tests start with empty intake staging (TRUNCATE of sources may not reach it)."""
    if "db" not in request.fixturenames:
        return
    db = request.getfixturevalue("db")
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    db.commit()


@pytest.fixture()
def capped(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


def test_thread_becomes_one_dated_source_and_reingest_versions(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.read import dates

    called: list[int] = []
    monkeypatch.setattr(dates, "document_text_date", lambda *a, **k: called.append(1))
    _seed(
        db,
        "syn-chat-1",
        ["The art proof goes to the licensor first.", "Then the factory."],
    )
    out = ingest.run(capped)
    assert out["created"] == 1
    src = db.execute(
        "SELECT id, kind, origin, external_ref, effective_date, date_origin FROM cmap.source"
    ).fetchall()
    assert len(src) == 1
    sid, kind, origin, ref, eff, dorigin = src[0]
    assert (kind, origin, ref, dorigin) == (
        "transcript",
        "teams_chat",
        "syn-chat-1",
        "message_record",
    )
    assert str(eff) == "2026-11-10"
    # Unchanged thread: no second source.
    assert ingest.run(capped).get("unchanged") == 1
    # Thread gained a message: a new source that supersedes the old one.
    _seed(
        db,
        "syn-chat-1",
        ["The art proof goes to the licensor first.", "Then the factory.", "Then QA."],
    )
    assert ingest.run(capped).get("versioned") == 1
    n, versions = db.execute(
        "SELECT (SELECT count(*) FROM cmap.source), "
        "(SELECT count(*) FROM cmap.source_version WHERE supersedes_source_id = %s "
        "AND origin = 'intake_update')",
        (sid,),
    ).fetchone()
    assert (n, versions) == (2, 1)
    # The date is resolved without a date-model call.
    row_ = db.execute(
        "SELECT id, kind, original_filename, storage_path, effective_date, date_origin, created_at "
        "FROM cmap.source WHERE id = %s",
        (sid,),
    ).fetchone()
    eff2, origin2 = dates.resolve_and_store(db, row_, data=None, settings=capped)
    assert (str(eff2), origin2) == ("2026-11-10", "message_record") and not called


def _shown(db: Any) -> dict[str, bool]:
    """Whether search and reports show the text each conversation uses now."""
    from brain.answer.answer import _retrieval_filters
    from brain.db import LIVE_SOURCE_SQL
    from brain.intake.retract import SHARED_SOURCE_SQL

    replaced, _where, _params = _retrieval_filters(False, None)
    rows = db.execute(
        f"SELECT t.thread_key, NOT {replaced.replace('c.source_id', 's.id')}, {LIVE_SOURCE_SQL}, "
        f"{SHARED_SOURCE_SQL} FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id"
    ).fetchall()
    db.commit()
    return {key: searched and live and shared for key, searched, live, shared in rows}


def test_a_text_two_conversations_share_stays_shown_until_both_moved_on(
    db: Any, storage: Any, capped: Any
) -> None:
    """96 live conversations were hidden: another one had replaced their text (#3209)."""
    from brain.chain import run_ensure_chain

    said = ["The art proof goes to the licensor first.", "Then the factory."]
    _seed(db, "first", said)
    _seed(db, "twin", said)
    ingest.run(capped)
    old = db.execute("SELECT DISTINCT source_id FROM cmap.intake_thread").fetchall()
    assert len(old) == 1
    _seed(db, "first", [*said, "Then QA."])
    assert ingest.run(capped).get("versioned") == 1
    assert _shown(db) == {"first": True, "twin": True}
    # A link from before this rule, and what was already read stays read.
    db.execute("UPDATE cmap.source_version SET decided_at = now()")
    db.execute("UPDATE cmap.source SET read_state = 'read'")
    db.commit()
    assert _shown(db) == {"first": True, "twin": False}
    run_ensure_chain()
    assert _shown(db) == {"first": True, "twin": True}
    assert db.execute("SELECT DISTINCT read_state FROM cmap.source").fetchall() == [("read",)]
    # Closed or withdrawn, it is hidden whatever its link says.
    for column in ("visibility_scope = 'restricted', map_eligible = false", "retracted_at = now()"):
        db.execute(f"UPDATE cmap.source SET {column} WHERE id = %s", old[0])
        run_ensure_chain()
        assert _shown(db) == {"first": True, "twin": False}
        db.execute(
            "UPDATE cmap.source SET visibility_scope = 'workspace', map_eligible = true, "
            "retracted_at = NULL WHERE id = %s", old[0],
        )
        db.commit()
    _seed(db, "twin", [*said, "Then shipping."])
    assert ingest.run(capped).get("versioned") == 1
    gone = db.execute(
        "SELECT bool_and(decided_at IS NOT NULL) FROM cmap.source_version "
        "WHERE supersedes_source_id = %s", old[0],
    ).fetchone()
    assert gone == (True,)
    assert _shown(db) == {"first": True, "twin": True}
    # A new conversation with that text shows it again at once, not an hour later.
    _seed(db, "third", said)
    ingest.run(capped)
    assert _shown(db) == {"first": True, "twin": True, "third": True}


def test_a_shared_text_with_private_lines_is_not_shown_again(
    db: Any, storage: Any, capped: Any
) -> None:
    said = ["The art proof goes to the licensor first.", "Then the factory."]
    _seed(db, "first", said)
    _seed(db, "twin", said)
    ingest.run(capped)
    _seed(db, "first", [*said, "Then QA."])
    ingest.run(capped)
    new = db.execute("SELECT source_id FROM cmap.intake_thread WHERE thread_key = 'first'").fetchone()
    assert _shown(db)["twin"]
    db.execute("UPDATE cmap.source SET private_cut = true WHERE id = %s", new)
    ingest.settle_replaced(db)
    assert not _shown(db)["twin"]
    # An earlier version that was cut itself holds no private lines: it stays.
    db.execute("UPDATE cmap.source SET private_cut = true")
    ingest.settle_replaced(db)
    assert _shown(db)["twin"]


def test_interrupted_run_keeps_the_finished_thread_and_its_read_job(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1201: each thread commits its source together with its read job."""
    _seed(db, "syn-one", ["The art proof goes to the licensor first."])
    _seed(db, "syn-two", ["The factory creates the final proof."])
    real, seen = ingest.ingest_thread, []

    def second_fails(*args: Any, **kwargs: Any) -> Any:
        seen.append(1)
        if len(seen) == 2:
            raise RuntimeError("interrupted")
        return real(*args, **kwargs)

    monkeypatch.setattr(ingest, "ingest_thread", second_fails)
    with pytest.raises(RuntimeError, match="interrupted"):
        ingest.run(capped)
    assert db.execute(
        "SELECT count(*), count(j.id) FROM cmap.source s LEFT JOIN cmap.job j "
        "ON j.kind = 'read_source' AND j.payload->>'source_id' = s.id::text"
    ).fetchone() == (1, 1)


def test_general_run_resumes_and_takes_changed_threads_first(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2030: a run that stops at its time limit is carried on by the next one."""
    for k in ("a", "b", "c"):
        _seed(db, k, [f"The vendor needs the final artwork approved first ({k})."])
    ingest.run(capped)
    db.execute(
        "UPDATE cmap.intake_thread SET updated_at = now() - interval '9 hours', "
        "ingested_at = now() - CASE thread_key WHEN 'a' THEN interval '3 hours' "
        "WHEN 'b' THEN interval '2 hours' ELSE interval '1 hour' END"
    )
    db.execute("UPDATE cmap.intake_thread SET updated_at = now() WHERE thread_key = 'c'")
    db.commit()
    _seed(db, "new", ["The factory creates the final proof."])
    clock = [0.0]
    gate_limits: list[Any] = []
    monkeypatch.setattr(
        ingest,
        "gate_pending_threads",
        lambda *a, **k: gate_limits.append(k["limit"]) or {"judged": 0, "errors": 0},
    )
    real, seen = ingest.ingest_thread, []

    def one_per_run(conn: Any, origin: str, key: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(key)
        clock[0] += ingest.GENERAL_RUN_SECONDS
        if key in ("new", "a"):
            raise RuntimeError("this thread always fails")
        return real(conn, origin, key, *args, **kwargs)

    monkeypatch.setattr(ingest, "ingest_thread", one_per_run)
    monkeypatch.setattr(ingest.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ingest, "get_settings", lambda: capped)
    for fails in (True, False, True, False):
        if fails:
            with pytest.raises(RuntimeError, match="always fails"):
                ingest.handle_intake_ingest({"payload": {}})
        else:
            ingest.handle_intake_ingest({"payload": {}})
    # A new thread that always fails is tried first once, then waits its turn.
    assert seen == ["new", "c", "a", "b"]
    assert gate_limits == [ingest.GENERAL_RUN_GATE_THREADS] * 4


def test_a_clash_with_another_job_keeps_the_threads_turn(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2596: after a deadlock a changed thread went behind every other thread."""
    _seed(db, "changed", ["The vendor needs the final artwork approved first."])
    before = db.execute("SELECT ingested_at FROM cmap.intake_thread").fetchone()
    db.commit()

    def clash(*args: Any, **kwargs: Any) -> Any:
        raise DeadlockDetected("deadlock detected")

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "ingest_thread", clash)
        with pytest.raises(DeadlockDetected):
            ingest.run(capped)
    assert db.execute("SELECT ingested_at FROM cmap.intake_thread").fetchone() == before
    db.commit()
    assert ingest.run(capped)["created"] == 1


def test_cli_scope_ignores_threads_outside_literal_prefix(
    db: Any, storage: Any, capped: Any
) -> None:
    _seed(db, "pilot%_one", ["Approval goes to the supplier."])
    _seed(db, "pilotxyone", ["Use the vendor’s size chart."])
    _seed(db, "other-pilot", ["The factory creates the final proof."])

    ingest.main(["--thread-prefix", "pilot%_"])

    assert db.execute("SELECT external_ref FROM cmap.source").fetchall() == [
        ("pilot%_one",)
    ]
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'read_source'"
    ).fetchone() == (1,)


def test_spend_cap_stops_queueing(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "0.0015")
    get_settings.cache_clear()
    for k in ("cap-a", "cap-b", "cap-c"):
        _seed(db, k, [f"The vendor needs the final artwork approved first ({k})."])
    out = ingest.run(get_settings())
    get_settings.cache_clear()
    assert out["created"] == 1 and out.get("stopped_at_cap")
    assert db.execute("SELECT count(*) FROM cmap.source").fetchone()[0] == 1


def test_sorting_spend_counts_against_the_same_run_cap(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#768 task 5: the cap is the whole run; sorting spend leaves less for extraction."""
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    for k in ("run-a", "run-b"):
        _seed(db, k, [f"The vendor needs the final artwork approved first ({k})."])

    def _gate_spends_almost_all(
        conn: Any, settings: Any, **kwargs: Any
    ) -> dict[str, Any]:
        assert kwargs["budget"].try_charge(4.9995)
        return {"judged": 0, "errors": 0}

    monkeypatch.setattr(ingest, "gate_pending_threads", _gate_spends_almost_all)
    out = ingest.run(get_settings())
    get_settings.cache_clear()
    assert out["gate_usd"] == pytest.approx(4.9995)
    assert out.get("created", 0) == 0 and out.get("stopped_at_cap") is True
    assert db.execute("SELECT count(*) FROM cmap.source").fetchone()[0] == 0


def test_no_cap_no_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAIN_INTAKE_MAX_USD", raising=False)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError):
        ingest.run(get_settings())
    get_settings.cache_clear()


def test_only_hourly_sweeps_record_costs(monkeypatch: pytest.MonkeyPatch) -> None:
    costs = {"gate_usd": 0.03, "estimated_usd": 0.07}
    monkeypatch.setattr(ingest, "run", Mock(return_value=costs))
    monkeypatch.setattr(ingest, "_recent_cost_logs", deque(maxlen=100))

    ingest.handle_intake_ingest({"payload": {"hourly_sweep": True}})
    records = ingest.recent_intake_cost_logs()
    assert len(records) == 1
    assert {field: records[0][field] for field in costs} == costs

    # Delta and ClickUp collectors enqueue ingest with an empty payload.
    ingest.handle_intake_ingest({"payload": {}})
    assert ingest.recent_intake_cost_logs() == records


def test_sweep_disabled_by_default() -> None:
    assert ingest.maybe_queue_intake() is False


def test_hourly_sweep_reuses_pending_unscoped_collection(db: Any) -> None:
    settings = get_settings().model_copy(
        update={"brain_intake_enabled": True, "brain_intake_max_usd": 5.0}
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, finished_at) VALUES "
        "('intake_ingest', '{}'::jsonb, 'done', now())"
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES "
        "('intake_ingest', jsonb_build_object('origin', 'email'))"
    )
    global_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('intake_ingest', '{}'::jsonb) RETURNING id"
    ).fetchone()[0]
    db.commit()

    assert ingest.maybe_queue_intake(settings) is True
    assert ingest.maybe_queue_intake(settings) is False
    collect._queue_unscoped_ingest(db)
    assert db.execute(
        "SELECT id, payload FROM cmap.job WHERE kind = 'intake_ingest' AND state = 'queued' "
        "AND payload->>'origin' IS NULL"
    ).fetchall() == [(global_id, {"hourly_sweep": True})]
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE payload = jsonb_build_object('origin', 'email')"
    ).fetchone()[0] == 1
    db.commit()


def test_pending_scoped_job_does_not_suppress_hourly_sweep(db: Any) -> None:
    """#1294: a queued single-thread job is no reason to skip the hourly check."""
    settings = get_settings().model_copy(
        update={"brain_intake_enabled": True, "brain_intake_max_usd": 5.0}
    )
    scoped_payload = {"origin": "teams_chat", "thread_prefix": "thread-123"}
    scoped_id = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('intake_ingest', %s::jsonb) RETURNING id",
        (json.dumps(scoped_payload),),
    ).fetchone()[0]
    db.commit()

    assert ingest.maybe_queue_intake(settings) is True
    assert ingest.maybe_queue_intake(settings) is False
    assert db.execute(
        "SELECT state, payload FROM cmap.job WHERE id = %s", (scoped_id,)
    ).fetchone() == ("queued", scoped_payload)
    assert db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'intake_ingest' AND state = 'queued' "
        "AND id <> %s",
        (scoped_id,),
    ).fetchall() == [({"hourly_sweep": True},)]


def test_recent_collector_completion_does_not_suppress_hourly_sweep(db: Any) -> None:
    settings = get_settings().model_copy(
        update={"brain_intake_enabled": True, "brain_intake_max_usd": 5.0}
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, finished_at) VALUES "
        "('intake_ingest', '{}'::jsonb, 'done', now())"
    )
    db.commit()
    assert ingest.maybe_queue_intake(settings) is True
    db.execute("UPDATE cmap.job SET state = 'done', finished_at = now() WHERE state = 'queued'")
    db.commit()
    assert ingest.maybe_queue_intake(settings) is False


def test_days_window(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--days filters staged threads by recency so the 14-day pilot never drains
    older staged backlog."""
    del storage
    _seed(db, "old-thread", ["Old factory tooling note."])
    db.execute(
        "UPDATE cmap.intake_thread SET started_at = now() - interval '45 days', "
        "ended_at = now() - interval '45 days', updated_at = now() - interval '45 days' "
        "WHERE thread_key = 'old-thread'"
    )
    _seed(db, "recent-thread", ["Recent sample room approval note."])
    db.execute(
        "UPDATE cmap.intake_thread SET started_at = now() - interval '5 days', "
        "ended_at = now() - interval '3 days' WHERE thread_key = 'recent-thread'"
    )
    db.commit()

    out = ingest.run(capped, days=14)
    assert out["created"] == 1
    assert db.execute("SELECT external_ref FROM cmap.source").fetchall() == [
        ("recent-thread",)
    ]


def test_3pass_cost_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("brain.seats._effective_seats", lambda _: {})
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("BRAIN_RELATIONS_BATCH_ENABLED", "true")
    monkeypatch.delenv("BRAIN_OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-batch")
    get_settings.cache_clear()
    s_batch = get_settings()
    monkeypatch.setattr("brain.seats.shared_model_routes", lambda _: {})
    assert ingest.estimated_usd_per_passage(s_batch) == pytest.approx(0.0018)

    monkeypatch.setattr(
        "brain.seats.shared_model_routes", lambda _: {"gpt-6-luna": "openai-direct"}
    )
    assert ingest.estimated_usd_per_passage(s_batch) == pytest.approx(0.0018)

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()
    s_sync = get_settings()
    assert ingest.estimated_usd_per_passage(s_sync) == pytest.approx(0.0032)
    get_settings.cache_clear()


def test_spend_cap_never_uploads_orphan_objects(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploads: list[str] = []
    real_upload = storage.upload

    def _spy_upload(key: str, data: bytes, content_type: str) -> None:
        uploads.append(key)
        real_upload(key, data, content_type)

    monkeypatch.setattr(storage, "upload", _spy_upload)
    for k in ("orphan-a", "orphan-b", "orphan-c"):
        _seed(db, k, [f"The vendor needs final artwork approved first ({k})."])

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "0.0015")
    get_settings.cache_clear()
    out = ingest.run(get_settings())
    get_settings.cache_clear()

    assert out["created"] == 1 and out.get("stopped_at_cap") is True
    db_paths = [
        r[0]
        for r in db.execute(
            "SELECT storage_path FROM cmap.source ORDER BY storage_path"
        ).fetchall()
    ]
    assert len(uploads) == 1
    assert storage.list() == sorted(db_paths)

    # A second run whose cap cannot afford the next pending thread must stop
    # cleanly without uploading. Never-ingested threads come first (#768), so
    # it stops at the cap before re-walking the already-ingested one.
    uploads.clear()
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "0.0005")
    get_settings.cache_clear()
    out2 = ingest.run(get_settings())
    get_settings.cache_clear()

    assert out2.get("unchanged", 0) == 0
    assert out2.get("stopped_at_cap") is True
    assert out2.get("created", 0) == 0
    assert uploads == []
    assert storage.list() == sorted(db_paths)


def test_handle_read_source_packs_message_threads_vs_speaker_run_transcripts(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_embeddings(monkeypatch)
    turns_json = json.dumps(
        [
            {
                "speaker": "Alice",
                "text": "Need approval on the proof.",
                "timestamp": "2026-11-10T14:00:00+00:00",
            },
            {
                "speaker": "Bob",
                "text": "Sent it to the licensor.",
                "timestamp": "2026-11-10T14:01:00+00:00",
            },
            {
                "speaker": "Alice",
                "text": "Great, tell the factory next.",
                "timestamp": "2026-11-10T14:02:00+00:00",
            },
            {
                "speaker": "Bob",
                "text": "Confirmed with factory QA.",
                "timestamp": "2026-11-10T14:03:00+00:00",
            },
        ]
    ).encode("utf-8")

    storage.upload("test/msg-thread.json", turns_json, "application/json")
    storage.upload("test/transcript.json", turns_json, "application/json")

    msg_sid = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, original_filename, storage_path, "
            "sha256, bytes, effective_date, date_origin, origin, external_ref) "
            "VALUES ('transcript', 'msg', 'thread.json', 'test/msg-thread.json', "
            "'msg-sha', %s, '2026-11-10', 'message_record', 'teams_chat', 'th-1') "
            "RETURNING id",
            (len(turns_json),),
        ).fetchone()[0]
    )
    tr_sid = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, original_filename, storage_path, "
            "sha256, bytes, effective_date, date_origin, origin, external_ref) "
            "VALUES ('transcript', 'tr', 'transcript.json', 'test/transcript.json', "
            "'tr-sha', %s, '2026-11-10', 'admin', NULL, NULL) "
            "RETURNING id",
            (len(turns_json),),
        ).fetchone()[0]
    )
    db.commit()

    handle_read_source({"id": None, "payload": {"source_id": msg_sid}})
    handle_read_source({"id": None, "payload": {"source_id": tr_sid}})

    msg_chunks = [
        r[0]
        for r in db.execute(
            "SELECT text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
            (msg_sid,),
        ).fetchall()
    ]
    tr_chunks = [
        r[0]
        for r in db.execute(
            "SELECT text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
            (tr_sid,),
        ).fetchall()
    ]

    assert len(msg_chunks) == 1
    assert "Alice: Need approval on the proof." in msg_chunks[0]
    assert "Bob: Confirmed with factory QA." in msg_chunks[0]

    assert tr_chunks == [
        "Alice: Need approval on the proof.",
        "Bob: Sent it to the licensor.",
        "Alice: Great, tell the factory next.",
        "Bob: Confirmed with factory QA.",
    ]


def test_ingest_gates_pending_threads_and_routes_rag_only(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "brain_legacy_graphrag_frozen", False)
    fake_embeddings(monkeypatch)
    _seed(
        db,
        "pending-know",
        ["Production Director confirmed final licensor sign-off rule."],
        verdict="pending",
        tier=None,
    )
    _seed(
        db,
        "pending-rag",
        ["Can you send the unsold leaner deck for ROSS?"],
        verdict="pending",
        tier=None,
    )
    _seed(
        db,
        "pending-drop",
        ["Linesheet"],
        verdict="pending",
        tier=None,
    )

    def _fake_gate(conn: Any, settings: Any, **kwargs: Any) -> dict[str, int]:
        conn.execute(
            "UPDATE cmap.intake_thread SET verdict = 'kept', tier = 'knowledge' "
            "WHERE thread_key = 'pending-know'"
        )
        conn.execute(
            "UPDATE cmap.intake_thread SET verdict = 'kept', tier = 'transactional_routine' "
            "WHERE thread_key = 'pending-rag'"
        )
        conn.execute(
            "UPDATE cmap.intake_thread SET verdict = 'dropped', tier = 'drop_irrelevant_internal' "
            "WHERE thread_key = 'pending-drop'"
        )
        conn.commit()
        return {"judged": 3, "kept": 2, "dropped": 1, "errors": 0}

    monkeypatch.setattr(ingest, "gate_pending_threads", _fake_gate)
    out = ingest.run(capped)
    assert out["created"] == 2
    assert out["gate"]["judged"] == 3

    sources = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT external_ref, id::text, ingest_tier, map_eligible "
            "FROM cmap.source WHERE origin = 'teams_chat'"
        ).fetchall()
    }
    assert set(sources) == {"pending-know", "pending-rag"}
    know_id, know_tier, know_map = sources["pending-know"]
    rag_id, rag_tier, rag_map = sources["pending-rag"]
    assert (know_tier, know_map) == ("full", True)
    assert (rag_tier, rag_map) == ("rag_only", False)

    # Clear queued jobs to test handle_read_source branching per tier.
    db.execute("DELETE FROM cmap.job")
    db.commit()
    handle_read_source({"id": None, "payload": {"source_id": rag_id}})
    handle_read_source({"id": None, "payload": {"source_id": know_id}})

    rag_state = db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (rag_id,)
    ).fetchone()[0]
    know_state = db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (know_id,)
    ).fetchone()[0]
    assert rag_state == "read"
    assert know_state == "extracting"

    jobs = db.execute(
        "SELECT kind, payload->>'source_id' FROM cmap.job WHERE state = 'queued' ORDER BY id"
    ).fetchall()
    assert ("function_assign", None) in [(k, s) for k, s in jobs]
    assert ("classify_extract", know_id) in [(k, s) for k, s in jobs]
    assert ("classify_extract", rag_id) not in [(k, s) for k, s in jobs]


def test_rag_only_upgrade_to_full_on_unchanged_content_queues_classify_extract(
    db: Any, storage: Any, capped: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#700 finding 2: promoting an ingested rag_only thread to full queues extraction."""
    monkeypatch.setattr(get_settings(), "brain_legacy_graphrag_frozen", False)
    fake_embeddings(monkeypatch)
    _seed(
        db,
        "promote-rag",
        ["Production Director confirmed final licensor sign-off rule."],
        verdict="kept",
        tier="transactional_routine",
    )
    out = ingest.run(capped, run_gate=False)
    assert out["created"] == 1

    rag_id = db.execute(
        "SELECT id::text FROM cmap.source WHERE external_ref = 'promote-rag'"
    ).fetchone()[0]
    db.execute("DELETE FROM cmap.job")
    db.commit()
    handle_read_source({"id": None, "payload": {"source_id": rag_id}})
    assert (
        db.execute(
            "SELECT read_state FROM cmap.source WHERE id = %s", (rag_id,)
        ).fetchone()[0]
        == "read"
    )

    # Re-gate to knowledge without adding new messages.
    db.execute("DELETE FROM cmap.job")
    db.execute(
        "UPDATE cmap.intake_thread SET tier = 'knowledge' WHERE thread_key = 'promote-rag'"
    )
    db.commit()

    # Cap too tight to afford full extraction must stop cleanly before promoting.
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "0.0005")
    get_settings.cache_clear()
    try:
        capped_out = ingest.run(get_settings(), run_gate=False)
    finally:
        get_settings.cache_clear()
    assert capped_out.get("stopped_at_cap") is True
    assert db.execute(
        "SELECT ingest_tier, map_eligible, read_state FROM cmap.source WHERE id = %s",
        (rag_id,),
    ).fetchone() == ("rag_only", False, "read")

    # With budget available, source is promoted and classify_extract (not read_source) is queued.
    promoted_out = ingest.run(capped, run_gate=False)
    assert promoted_out["unchanged"] == 1
    assert promoted_out.get("created", 0) == 0
    assert promoted_out["estimated_usd"] > 0
    assert db.execute(
        "SELECT ingest_tier, map_eligible, read_state FROM cmap.source WHERE id = %s",
        (rag_id,),
    ).fetchone() == ("full", True, "extracting")
    queued_jobs = db.execute(
        "SELECT kind, payload->>'source_id' FROM cmap.job WHERE state = 'queued' ORDER BY id"
    ).fetchall()
    assert queued_jobs == [("classify_extract", rag_id)]

    # Re-running does not duplicate classify_extract.
    out_repeat = ingest.run(capped, run_gate=False)
    assert out_repeat["unchanged"] == 1
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'classify_extract' AND state = 'queued'"
    ).fetchone()[0] == 1


def test_never_ingested_kept_threads_come_first(db: Any) -> None:
    """#768: a whole-corpus run reaches new kept threads before re-walking old ones."""

    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    sid = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'old', 'cmap/x/old.txt', 'sha-new-first', 1) RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, source_id, started_at) "
        "VALUES ('email', 'th-old-ingested', 'kept', %s, now() - interval '9 days'), "
        "('email', 'th-new', 'kept', NULL, now() - interval '1 day')",
        (sid,),
    )
    db.commit()

    keys = [r[1] for r in ingest._threads(db, None, None)]
    assert keys == ["th-new", "th-old-ingested"]


def test_forwarded_history_counts_toward_spend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "applies", lambda *_: False)
    monkeypatch.setattr(ingest, "_must_check", lambda *_: False)
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [("kept", None), (False,), None]
    raw = {"body": {"content": "FYI\nFrom: Buyer\nSent: Monday\n" + "approved " * 900}}
    monkeypatch.setattr(ingest, "_items", lambda *_: [row("FYI", 0, raw=raw)])
    monkeypatch.setattr(ingest, "email_visibility", lambda _c, _k, *v: v)
    outcome, passages = ingest.ingest_thread(
        conn, "email", "thread", None, NOW, can_afford=lambda n: n <= 1
    )
    assert outcome == "capped" and passages > 1


@pytest.mark.parametrize("tier", ["indexed_unextracted", "rag_only"])
def test_repeat_intake_defers_extraction_during_freeze(
    monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    monkeypatch.setattr(get_settings(), "brain_legacy_graphrag_frozen", True)
    monkeypatch.setattr(ingest, "_lost_its_text", lambda *_: False)
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (
        "source", tier, tier != "rag_only", "read", None
    )
    result = ingest._write_ingested(
        conn, "teams_chat", "thread", None, NOW, old_source="source", rows=[],
        turns=[{"text": "Check the sample."}], check_private=False, checked=[],
        cut_lines=0, tier="knowledge", can_afford=None, visibility_scope="workspace",
        allowed_employee_ids=[], quarantine_reason=None,
    )
    assert result == ("unchanged", 0)
    writes = [call.args for call in conn.execute.call_args_list]
    assert not any("INSERT INTO cmap.job" in sql for sql, _ in writes)
    assert next(args[:2] for sql, args in writes if sql.startswith("UPDATE cmap.source ")) == (
        "indexed_unextracted", True
    )
