"""Tests for deduplicated, budget-capped ops.evidence_span embedding backfill."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain import embed
from brain.config import Settings
from ops.embed_backfill import (
    _extract_cost,
    _is_transient_provider_error,
    _pack_batches,
    make_openrouter_embedder,
    run_embed_backfill,
)
from ops.intake_adapter import Message, ingest_message


def test_transient_400_timeout_detection() -> None:
    body = '{"error":{"message":"HTTP 400: failed to read response body: context deadline exceeded (Client.Timeout)","code":400}}'
    assert _is_transient_provider_error(400, body) is True
    assert _is_transient_provider_error(400, '{"error":{"message":"invalid model"}}') is False
    assert _is_transient_provider_error(401, body) is False


def test_openrouter_embedder_retries_and_splits_on_400_timeout() -> None:
    settings = Settings(openrouter_api_key="test-key", database_url="postgresql://x/y")
    embed_fn = make_openrouter_embedder(settings, "perplexity/pplx-embed-v2-context-9b")
    timeout_resp = MagicMock(
        status_code=400,
        text='{"error":{"message":"context deadline exceeded (Client.Timeout)"}}',
        headers={},
    )
    ok_calls: list[list[str]] = []

    def fake_post(url: str, *, headers: Any, json: dict[str, Any], timeout: float) -> Any:
        inp = list(json["input"])
        if len(inp) > 1:
            return timeout_resp
        ok_calls.append(inp)
        resp = MagicMock(status_code=200, text="{}", headers={})
        resp.json.return_value = {
            "data": [{"embedding": [0.1] * 1024}],
            "usage": {"cost": "0.001"},
        }
        return resp

    with (
        patch("ops.embed_backfill.httpx.post", side_effect=fake_post),
        patch("ops.embed_backfill.time.sleep"),
        patch("ops.embed_backfill.log_openrouter_call"),
        patch("ops.embed_backfill.embed._embeddings_payload", side_effect=lambda texts, *a, **kw: {"input": texts}),
    ):
        vecs, usd = embed_fn(["alpha", "beta"])
    assert len(vecs) == 2
    assert usd == Decimal("0.002")
    assert ok_calls == [["alpha"], ["beta"]]


def test_openrouter_embedder_raises_immediately_on_real_400() -> None:
    settings = Settings(openrouter_api_key="test-key", database_url="postgresql://x/y")
    embed_fn = make_openrouter_embedder(settings, "perplexity/pplx-embed-v2-context-9b")
    bad_resp = MagicMock(status_code=400, text='{"error":{"message":"invalid parameter"}}', headers={})

    with (
        patch("ops.embed_backfill.httpx.post", return_value=bad_resp) as post_mock,
        patch("ops.embed_backfill.log_openrouter_call"),
        patch("ops.embed_backfill.embed._embeddings_payload", side_effect=lambda texts, *a, **kw: {"input": texts}),
        pytest.raises(embed.EmbedError),
    ):
        embed_fn(["alpha"])
    assert post_mock.call_count == 1


def test_pack_batches_respects_text_and_char_caps() -> None:
    groups = [("a" * 50, [1]), ("b" * 50, [2]), ("c" * 50, [3])]
    batches = _pack_batches(groups, max_texts=2, max_chars=80)
    assert [len(b) for b in batches] == [1, 1, 1]
    batches2 = _pack_batches(groups, max_texts=2, max_chars=200)
    assert [len(b) for b in batches2] == [2, 1]


def test_embed_backfill_deduplicates_skips_withheld_and_caps_budget(ops_db: Any) -> None:
    shared_text = f"Duplicate operational clause {uuid4().hex}"
    unique_text = f"Unique operational clause {uuid4().hex}"
    meeting_text = f"Withheld meeting clause {uuid4().hex}"

    # Mirror the revision provenance written by history_bridge (Q49/Q51).
    mail = {"bridged_from": "cmap.intake_item"}
    doc = {"bridged_from": "cmap.source"}
    ids = [
        ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box1", "p1", raw_meta=mail)),
        ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box2", "p2", raw_meta=mail)),
        ingest_message(ops_db, Message("workspace_doc", uuid4().hex, unique_text, "doc", "d1", raw_meta=doc)),
        ingest_message(ops_db, Message("teams_meeting", uuid4().hex, meeting_text, "mtg", "m1", raw_meta=mail)),
    ]

    live_text = f"Unreviewed incoming message {uuid4().hex}"
    live_id = ingest_message(ops_db, Message("mail", uuid4().hex, live_text, "box", "new"))
    calls: list[list[str]] = []

    def fake_embed(texts: list[str]) -> tuple[list[list[float]], Decimal]:
        calls.append(list(texts))
        vec = [0.01] * 1024
        return [vec for _ in texts], Decimal("0.05")

    res = run_embed_backfill(
        ops_db,
        embed_fn=fake_embed,
        dims=1024,
        max_usd=Decimal("1.00"),
        concurrency=1,
    )
    assert res.stopped_reason == "done"
    # Shared text embedded only once despite 2 spans; meeting excluded
    seen_texts = [t for batch in calls for t in batch]
    assert seen_texts.count(shared_text) == 1
    assert seen_texts.count(unique_text) == 1
    assert meeting_text not in seen_texts
    assert live_text not in seen_texts
    assert ops_db.execute(
        "SELECT embedding IS NULL FROM ops.evidence_span WHERE evidence_id = %s", (live_id,)
    ).fetchone() == (True,)

    for eid in ids[:3]:
        assert ops_db.execute(
            "SELECT embedding IS NOT NULL FROM ops.evidence_span WHERE evidence_id = %s",
            (eid,),
        ).fetchone() == (True,)
    assert ops_db.execute(
        "SELECT embedding IS NULL FROM ops.evidence_span WHERE evidence_id = %s",
        (ids[3],),
    ).fetchone() == (True,)

    # Second run is a complete no-op (zero API calls)
    duplicate = ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box", "new2"))
    calls.clear()
    res2 = run_embed_backfill(ops_db, embed_fn=fake_embed, dims=1024, max_usd=Decimal("1.00"), concurrency=1)
    assert res2.spans_updated == 0 and not calls
    assert ops_db.execute(
        "SELECT embedding IS NULL FROM ops.evidence_span WHERE evidence_id = %s", (duplicate,)
    ).fetchone() == (True,)


@pytest.mark.parametrize("cost", [None, "bad", "-1", "NaN", "Infinity"])
def test_unknown_charge_is_not_free(cost: Any) -> None:
    assert _extract_cost({"usage": {"cost": cost}}) is None
    assert _extract_cost({"usage": {"cost": 0}}) == Decimal("0")


@pytest.mark.parametrize(
    ("reply", "reason", "written"),
    [
        (([[1.0]], None), "unknown_cost", 1),
        (([[1.0, 2.0]], Decimal("1")), "failed:EmbedError", 0),
        (RuntimeError("retries exhausted"), "failed:RuntimeError", 0),
    ],
)
def test_incomplete_batches_stop_dispatch(reply: Any, reason: str, written: int) -> None:
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.rowcount = 1
    fn = MagicMock(side_effect=[reply])
    with (
        patch("ops.embed_backfill._copy_matching_existing_vectors", return_value=0),
        patch("ops.embed_backfill._collect_dedup_groups", return_value=[("a", [1]), ("b", [2])]),
    ):
        result = run_embed_backfill(conn, embed_fn=fn, dims=1, batch_texts=1, concurrency=1)
    assert result.stopped_reason == reason
    assert result.spans_updated == result.unique_embedded == written
    assert fn.call_count == 1
    if reason == "failed:EmbedError":
        assert result.total_usd == 1


def test_drain_paid_work_after_failure() -> None:
    def embed_one(texts: list[str]) -> tuple[list[list[float]], Decimal]:
        if texts == ["a"]:
            raise RuntimeError("failed")
        return [[1.0]], Decimal("0.01")

    with (
        patch("ops.embed_backfill._copy_matching_existing_vectors", return_value=0),
        patch("ops.embed_backfill._collect_dedup_groups", return_value=[("a", [1]), ("b", [2])]),
        patch("ops.embed_backfill.usd_per_token", return_value=(0.002, 0)),
        patch("ops.embed_backfill._write_vectors", return_value=1) as write,
    ):
        result = run_embed_backfill(MagicMock(), embed_fn=embed_one, model="seat", batch_texts=1, concurrency=2)
    assert result.stopped_reason == "failed:RuntimeError"
    assert result.total_usd == Decimal("0.01")
    assert result.spans_updated == write.call_count == 1


def test_default_budget_reserves_pending_charges() -> None:
    # Two quoted batches fit the Q51 budget. A third would exceed it.
    fn = MagicMock(return_value=([[1.0]], Decimal("7.50")))
    with (
        patch("ops.embed_backfill._copy_matching_existing_vectors", return_value=0),
        patch("ops.embed_backfill._collect_dedup_groups", return_value=[("aa", [1]), ("bb", [2]), ("cc", [3])]),
        patch("ops.embed_backfill.usd_per_token", return_value=(0.75, 0)),
        patch("ops.embed_backfill._write_vectors", return_value=1),
    ):
        result = run_embed_backfill(MagicMock(), embed_fn=fn, model="seat", batch_texts=1)
    assert result.stopped_reason == "budget_cap"
    assert result.total_usd == Decimal("15")
    assert result.spans_updated == fn.call_count == 2
