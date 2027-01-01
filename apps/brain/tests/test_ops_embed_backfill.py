"""Tests for deduplicated, budget-capped ops.evidence_span embedding backfill."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import uuid4

from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.embed_backfill import _pack_batches, run_embed_backfill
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
