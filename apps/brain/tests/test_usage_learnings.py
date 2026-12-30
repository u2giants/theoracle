"""Bounded usage-learning tie-breakers (#768 Step 8.2). Synthetic fixtures only."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any
from unittest.mock import MagicMock

import pytest

from brain import learnings as lm
from brain.config import get_settings
from brain.scoring import AUTHORITATIVE_MULTIPLIER, STANDARD_MULTIPLIER


@pytest.fixture()
def on(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("BRAIN_USAGE_LEARNING_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def db(db: Any) -> Any:
    db.execute("DELETE FROM cmap.usage_learning")
    db.execute("DELETE FROM cmap.correction_note")
    db.execute("DELETE FROM cmap.business_term")
    db.commit()
    return db


def _function(db: Any, key: str) -> str:
    row = db.execute(
        "INSERT INTO cmap.function (key, name, description) VALUES (%s, %s, '') "
        "ON CONFLICT (key) DO UPDATE SET name = EXCLUDED.name RETURNING id::text",
        (key, key.title()),
    ).fetchone()
    db.commit()
    return str(row[0])


def _source(db: Any, title: str) -> str:
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state) "
        "VALUES ('text', %s, %s, %s, 10, 'read') RETURNING id::text",
        (title, f"cmap/test/{title}", f"sha-{uuid.uuid4()}"),
    ).fetchone()
    db.commit()
    return str(row[0])


def _chunk(db: Any, source_id: str, text: str, function_id: str) -> str:
    row = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 10) RETURNING id::text",
        (source_id, text),
    ).fetchone()
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.9, 'auto')",
        (row[0], function_id),
    )
    db.commit()
    return str(row[0])


def _learning(
    db: Any, term: str, target: str, source: str | None, kind: str = "function"
) -> str:
    row = db.execute(
        "INSERT INTO cmap.usage_learning (trigger_term, normalized_term, target_kind, "
        "target_id, boost, origin, source_ids) "
        "VALUES (%s, %s, %s, %s, 0.15, 'admin', %s::uuid[]) RETURNING id::text",
        (term, lm.normalize_term(term), kind, target, [source] if source else []),
    ).fetchone()
    db.commit()
    return str(row[0])


def _cand(cid: str, score: float, tier: str = "standard") -> dict[str, Any]:
    return {"id": cid, "score": score, "authority_tier": tier, "text": ""}


def test_learning_disabled_by_default(db: Any) -> None:
    """Shipped off: no curate run, no queued job, no reordering."""
    assert get_settings().brain_usage_learning_enabled is False
    assert lm.curate_learnings() is None
    assert lm.maybe_queue_curate_learnings() is False
    fid = _function(db, "licensing")
    sid = _source(db, "off.txt")
    weak = _chunk(db, sid, "weaker passage", fid)
    _learning(db, "artwork log", fid, sid)
    cands = [_cand("other", 1.0), _cand(weak, 0.99)]
    out = lm.apply_learning_tiebreaker("where is the artwork log kept", cands)
    assert [c["id"] for c in out] == ["other", weak]


def test_learning_is_tiebreaker_not_veto(on: Any, db: Any) -> None:
    """A max +0.15 boost reorders close standard passages but never ranks a
    standard passage above an authoritative (8.0x) one."""
    assert lm.MAX_BOOST == 0.15
    fid = _function(db, "licensing")
    sid = _source(db, "tie.txt")
    boosted = _chunk(db, sid, "boosted standard passage", fid)
    _learning(db, "artwork log", fid, sid)
    authoritative = _cand("auth", 1.0 * AUTHORITATIVE_MULTIPLIER, "authoritative")
    # Even an absurd boost cannot cross tiers: groups keep their positions.
    standard_top = _cand("std-top", 1.0 * STANDARD_MULTIPLIER)
    standard_boosted = _cand(boosted, 0.95 * STANDARD_MULTIPLIER)
    out = lm.apply_learning_tiebreaker(
        "Where is the Artwork Log?", [authoritative, standard_top, standard_boosted]
    )
    assert [c["id"] for c in out] == ["auth", boosted, "std-top"]
    assert out[1]["learning_boost"] <= 0.15
    # A big gap is never closed by the bounded boost (influence, not veto).
    far = _cand(boosted, 0.1)
    out = lm.apply_learning_tiebreaker("artwork log", [_cand("std-top", 1.0), far])
    assert [c["id"] for c in out] == ["std-top", boosted]
    # Pure rerank: a boost above the cap is clamped to 0.15.
    out = lm.rerank(
        [_cand("auth", 8.0, "authoritative"), _cand("s1", 1.0), _cand("s2", 0.1)],
        {"s2": 99.0},
    )
    assert [c["id"] for c in out] == ["auth", "s1", "s2"]
    # Nothing is added: only candidates already retrieved come back.
    assert {c["id"] for c in out} == {"auth", "s1", "s2"}


def test_rejected_learning_never_boosts(
    on: Any, db: Any, client: Any, admin_headers: Any, user_headers: Any
) -> None:
    fid = _function(db, "licensing")
    sid = _source(db, "rej.txt")
    boosted = _chunk(db, sid, "close passage", fid)
    lid = _learning(db, "artwork log", fid, sid)
    cands = [_cand("top", 1.0), _cand(boosted, 0.99)]
    assert (
        lm.apply_learning_tiebreaker("artwork log", [dict(c) for c in cands])[0]["id"]
        == boosted
    )
    assert (
        client.patch(
            f"/learnings/{lid}", json={"status": "rejected"}, headers=user_headers
        ).status_code
        == 403
    )
    resp = client.patch(
        f"/learnings/{lid}", json={"status": "rejected"}, headers=admin_headers
    )
    assert resp.status_code == 200 and resp.json()["status"] == "rejected"
    listed = client.get("/learnings", headers=admin_headers).json()
    assert [item["status"] for item in listed["learnings"]] == ["rejected"]
    out = lm.apply_learning_tiebreaker("artwork log", [dict(c) for c in cands])
    assert [c["id"] for c in out] == ["top", boosted]
    # A later curate run never revives a rejected learning.
    _canonical(db, "Artwork Log")
    _note(db, fid, "the artwork log owner is wrong", "applied", sid)
    lm.curate_learnings()
    status = db.execute(
        "SELECT status FROM cmap.usage_learning WHERE id = %s", (lid,)
    ).fetchone()
    assert status[0] == "rejected"
    out = lm.apply_learning_tiebreaker("artwork log", [dict(c) for c in cands])
    assert [c["id"] for c in out] == ["top", boosted]


def _canonical(db: Any, term: str) -> str:
    row = db.execute(
        "INSERT INTO cmap.business_term (term, normalized_term, definition, status) "
        "VALUES (%s, %s, 'synthetic', 'canonical') RETURNING id::text",
        (term, lm.normalize_term(term)),
    ).fetchone()
    db.commit()
    return str(row[0])


def _note(db: Any, fid: str, text: str, status: str, source_id: str | None) -> None:
    db.execute(
        "INSERT INTO cmap.correction_note (employee_id, function_id, what_is_wrong, "
        "correction_text, status, source_id) VALUES (%s, %s, %s, 'fixed', %s, %s)",
        (str(uuid.uuid4()), fid, text, status, source_id),
    )
    db.commit()


def test_curate_prunes_contradictory_and_retracted_learnings(on: Any, db: Any) -> None:
    licensing = _function(db, "licensing")
    sourcing = _function(db, "sourcing")
    _canonical(db, "Artwork Log")
    _canonical(db, "Ship Window")
    live = _source(db, "live.txt")
    gone = _source(db, "gone.txt")
    # "artwork log": two applied notes point at licensing, one at sourcing
    # -> contradictory; the weaker (sourcing) side is superseded.
    _note(db, licensing, "artwork log entry missing", "applied", live)
    _note(db, licensing, "the Artwork Log owner", "applied", live)
    _note(db, sourcing, "artwork log in sourcing", "applied", live)
    # "ship window": backed only by a source that is then retracted.
    _note(db, sourcing, "ship window date wrong", "applied", gone)
    # open / dismissed notes are never mined
    _note(db, licensing, "ship window draft", "open", live)
    summary = lm.curate_learnings()
    assert summary is not None and summary["correction_note"] == 3
    rows = {
        (r[0], r[1]): (r[2], float(r[3]), r[4])
        for r in db.execute(
            "SELECT normalized_term, target_id::text, status, boost, evidence_count "
            "FROM cmap.usage_learning"
        ).fetchall()
    }
    assert rows[("artwork log", licensing)] == ("active", 0.1, 2)
    assert rows[("artwork log", sourcing)][0] == "superseded"
    assert rows[("ship window", sourcing)][0] == "active"
    assert all(boost <= 0.15 for _, boost, _ in rows.values())
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    db.commit()
    lm.curate_learnings()
    status = db.execute(
        "SELECT status FROM cmap.usage_learning WHERE normalized_term = 'ship window'"
    ).fetchone()
    assert status[0] == "superseded"


def test_offline_trigger_specificity() -> None:
    phrases = lm._trigger_phrases("Find the Artwork-Log and PO123")
    assert {"artwork log", "po123"} <= phrases
    assert phrases.isdisjoint({"artwork", "log", "art work", "the", "po12"})


def test_offline_batch_boosts() -> None:
    conn = MagicMock()
    chunk = str(uuid.uuid4())
    candidates = [
        {"id": chunk, "text": "ship dates"},
        {"id": "alias", "text": "See SHIP-date."},
        {"id": "other", "text": "annual deadlines"},
    ]
    targets = {"entity": {"e1": 0.05, "e2": 0.1}, "term": {"t": 0.15}}
    conn.execute.return_value.fetchall.side_effect = [
        [("e1", chunk), ("e2", chunk)],
        [("t", "Deadline", ["ship date"])],
    ]
    assert lm._chunk_boosts(conn, targets, candidates) == {chunk: 0.1, "alias": 0.15}
    assert conn.execute.call_count == 2


def test_offline_fail_open(on: Any, caplog: pytest.LogCaptureFixture) -> None:
    conn = MagicMock()
    conn.execute.side_effect = RuntimeError("lookup failed")
    candidates = [_cand("candidate", 1.0)]
    assert lm.apply_learning_tiebreaker("artwork log", candidates, conn) is candidates
    assert ("brain.learnings", logging.ERROR, "usage learning skipped") in caplog.record_tuples
    assert "RuntimeError: lookup failed" in caplog.text


def test_curation_requires_sources_and_counts_only_backed_evidence(
    on: Any, db: Any
) -> None:
    fid = _function(db, "licensing")
    sid = _source(db, "backed.txt")
    term = _canonical(db, "Artwork Log")
    _canonical(db, "Ship Window")
    _note(db, fid, "artwork log and ship window", "applied", None)
    _learning(db, "legacy trigger", fid, None)
    results = [
        {"question": q, "budget_survival_recall": 0, "expected_sources": [title]}
        for q, title in [
            ("artwork log", "backed.txt"),
            ("artwork log and ship window", "absent"),
        ]
    ]
    db.execute(
        "INSERT INTO cmap.eval_run (graph_version, prompt_hashes, results, mean_score) "
        "VALUES (1, '{}', %s::jsonb, 0)",
        (json.dumps(results),),
    )
    db.commit()
    summary = lm.curate_learnings()
    assert summary and (summary["eval_miss"], summary["correction_note"]) == (1, 0)
    assert db.execute(
        "SELECT target_id::text, evidence_count, source_ids::text[] FROM cmap.usage_learning "
        "WHERE status = 'active'"
    ).fetchall() == [(term, 1, [sid])]
    assert summary["superseded"] == 1


def test_conflicting_entity_and_term_targets(db: Any) -> None:
    sid = _source(db, "conflicts.txt")
    for kind in ("entity", "term"):
        winner = _learning(db, "ship window", str(uuid.uuid4()), sid, kind)
        _learning(db, "ship window", str(uuid.uuid4()), sid, kind)
        db.execute(
            "UPDATE cmap.usage_learning SET evidence_count = 3 WHERE id = %s", (winner,)
        )
    assert lm._prune(db) == 2
    assert db.execute(
        "SELECT target_kind, evidence_count FROM cmap.usage_learning "
        "WHERE status = 'active' ORDER BY target_kind"
    ).fetchall() == [("entity", 3), ("term", 3)]


def test_weekly_queue_interval(on: Any, db: Any) -> None:
    assert lm.maybe_queue_curate_learnings()
    assert not lm.maybe_queue_curate_learnings()
    db.execute("UPDATE cmap.job SET state = 'done' WHERE kind = 'curate_learnings'")
    db.commit()
    assert not lm.maybe_queue_curate_learnings()
    db.execute(
        "UPDATE cmap.job SET created_at = now() - interval '8 days' WHERE kind = 'curate_learnings'"
    )
    db.commit()
    assert lm.maybe_queue_curate_learnings()


def test_mine_eval_misses_batches_source_title_lookup(on: Any, db: Any) -> None:
    """#2666: 10 missed eval items issue exactly one cmap.source title query."""
    term_id = _canonical(db, "Artwork Log")
    sids = [_source(db, f"miss-{i}.txt") for i in range(10)]
    dup_sid = _source(db, "miss-0.txt")
    results = [
        {
            "question": f"artwork log question {i}",
            "budget_survival_recall": 0.0,
            "expected_sources": [f"miss-{i}.txt"],
        }
        for i in range(10)
    ]
    results.append(
        {
            "question": "artwork log skipped",
            "budget_survival_recall": 1.0,
            "expected_sources": ["miss-ignore.txt"],
        }
    )
    db.execute(
        "INSERT INTO cmap.eval_run (graph_version, prompt_hashes, results, mean_score) "
        "VALUES (1, '{}', %s::jsonb, 0)",
        (json.dumps(results),),
    )
    db.commit()

    class _CountingConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.source_queries = 0

        def execute(self, sql: str, params: Any = None) -> Any:
            if "FROM cmap.source" in sql:
                self.source_queries += 1
            return self._inner.execute(sql, params)

    spy = _CountingConn(db)
    terms = lm._canonical_terms(db)
    assert lm._mine_eval_misses(spy, terms) == 1
    assert spy.source_queries == 1
    row = db.execute(
        "SELECT target_id::text, evidence_count, source_ids::text[] "
        "FROM cmap.usage_learning WHERE origin = 'eval_miss'"
    ).fetchone()
    assert row is not None
    assert row[0] == term_id
    assert row[1] == 10
    assert set(row[2]) == set(sids) | {dup_sid}
