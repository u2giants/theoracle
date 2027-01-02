"""Tests for deduplicated, budget-capped ops.evidence_span embedding backfill."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain import embed
from brain.config import Settings
from ops.embed_backfill import (
    RETRY_ATTEMPTS,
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


@pytest.mark.parametrize("fatal", [False, True])
def test_split_failure_saves_paid_prefix_and_stops_new_work(fatal: bool) -> None:
    settings = Settings(openrouter_api_key="test-key", database_url="postgresql://x/y")
    embed_fn = make_openrouter_embedder(settings, "test-model")
    groups = [("a", [1, 2]), ("b", [3]), ("c", [4]), ("d", [5]), ("pending", [6])]
    timeout = httpx.Response(400, text="context deadline exceeded")
    left = httpx.Response(200, json={
        "data": [{"embedding": [0.1]}, {"embedding": [0.2]}], "usage": {"cost": "0.02"},
    })
    third = httpx.Response(200, json={"data": [{"embedding": [0.3]}], "usage": {"cost": "0.01"}})
    failures = [httpx.Response(400, text="invalid parameter")] if fatal else [
        httpx.Response(503) for _ in range(RETRY_ATTEMPTS)
    ]
    responses = [timeout, timeout, left, httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), third, *failures]
    conn = MagicMock()
    with (
        patch("ops.embed_backfill._copy_matching_existing_vectors", return_value=0),
        patch("ops.embed_backfill._collect_dedup_groups", return_value=groups),
        patch("ops.embed_backfill._write_vectors", return_value=4) as write,
        patch("ops.embed_backfill.httpx.post", side_effect=responses) as post,
        patch("ops.embed_backfill.time.sleep"),
        patch("ops.embed_backfill.log_openrouter_call"),
        patch("ops.embed_backfill.embed._embeddings_payload", side_effect=lambda texts, *a, **kw: {"input": texts}),
    ):
        result = run_embed_backfill(
            conn, embed_fn=embed_fn, dims=1, batch_texts=4, concurrency=1, max_usd=Decimal("0.03"),
        )
    write.assert_called_once_with(conn, groups[:3], [[0.1], [0.2], [0.3]], 1)
    assert result.total_usd == Decimal("0.03")
    assert result.unique_embedded == 3
    assert result.spans_updated == 4
    assert result.stopped_reason == ("fatal:EmbedError" if fatal else "budget_cap")
    assert post.call_count == len(responses)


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

    ids = [
        ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box1", "p1")),
        ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box2", "p2")),
        ingest_message(ops_db, Message("workspace_doc", uuid4().hex, unique_text, "doc", "d1")),
        ingest_message(ops_db, Message("teams_meeting", uuid4().hex, meeting_text, "mtg", "m1")),
    ]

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
    calls.clear()
    res2 = run_embed_backfill(ops_db, embed_fn=fake_embed, dims=1024, max_usd=Decimal("1.00"), concurrency=1)
    assert res2.spans_updated == 0 and not calls
