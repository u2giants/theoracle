"""Tests for deduplicated, budget-capped ops.evidence_span embedding backfill."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.embed_backfill import _extract_cost, _pack_batches, run_embed_backfill
from ops.intake_adapter import Message, ingest_message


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

    mail = {"bridged_from": "cmap.intake_item"}
    source = {"bridged_from": "cmap.source"}
    live_text = f"Unchecked incoming mail {uuid4().hex}"
    ingest_message(ops_db, Message("mail", uuid4().hex, live_text, "box3", "p3"))
    ids = [
        ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box1", "p1", raw_meta=mail)),
        ingest_message(ops_db, Message("mail", uuid4().hex, shared_text, "box2", "p2", raw_meta=mail)),
        ingest_message(ops_db, Message("workspace_doc", uuid4().hex, unique_text, "doc", "d1", raw_meta=source)),
        ingest_message(ops_db, Message("teams_meeting", uuid4().hex, meeting_text, "mtg", "m1", raw_meta=source)),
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
    assert live_text not in seen_texts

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


@pytest.mark.parametrize("cost", [None, "bad", "-1", "NaN", "Infinity"])
def test_invalid_cost_is_unknown(cost: Any) -> None:
    assert _extract_cost({"usage": {"cost": cost}}) is None
    assert _extract_cost({"usage": {"cost": 0}}) == 0


@pytest.mark.parametrize("failure", ["unknown_cost", "bad_size", "exception", "budget_cap"])
def test_stop_drains_paid_batches(failure: str) -> None:
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.rowcount = 1
    groups = [("a", [1]), ("b", [2]), ("c", [3])]
    calls = []

    def send(texts: list[str]) -> tuple[list[list[float]], Decimal | None]:
        calls.extend(texts)
        if texts == ["a"]:
            if failure == "unknown_cost":
                return [[1.0]], None
            if failure == "bad_size":
                return [[1.0, 2.0]], Decimal("0.09")
            if failure == "exception":
                raise RuntimeError("failed batch")
        return [[1.0]], Decimal("0.09")

    with (
        patch("ops.embed_backfill._copy_matching_existing_vectors", return_value=0),
        patch("ops.embed_backfill._collect_dedup_groups", return_value=groups),
    ):
        result = run_embed_backfill(
            conn, embed_fn=send, dims=1, max_usd=Decimal("0.18"),
            input_usd_per_token=Decimal("0.01"), concurrency=2, batch_texts=1,
        )
    assert sorted(calls) == ["a", "b"]
    assert result.batches_sent == 2
    assert result.stopped_reason.startswith(
        "failed:" if failure in {"exception", "bad_size"} else failure
    )
    assert result.spans_updated == result.unique_embedded == (
        1 if failure in {"exception", "bad_size"} else 2
    )
    assert result.total_usd == (
        Decimal("0.09") if failure in {"unknown_cost", "exception"} else Decimal("0.18")
    )
