"""Atomic evidence, replay and coverage on disposable PostgreSQL."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.intake_adapter import Message, ingest_message, record_coverage_window


def test_forwarded_quote_attribution_and_single_witness(ops_db: Any) -> None:
    body = (
        "Relaying café notes.\r\n"
        "----- Forwarded message -----\r\n"
        "From: Person A\r\nSent: Wed, 05 Nov 2025 13:00:00 +0000\r\n\r\n"
        "Concept approved on condition of matte box. [private removed]\r\n"
        "2025-11-06 - Person C: Dated running note\r\n"
    )
    teams_key = uuid4().hex
    email = ingest_message(
        ops_db,
        Message(
            "mail",
            uuid4().hex,
            body,
            "mail scope",
            "notice",
            author="Person B",
            teams_message_key=teams_key,
        ),
    )
    chat = ingest_message(
        ops_db, Message("teams_chat", teams_key, "Synthetic chat", "channel", "chat")
    )
    spans = ops_db.execute(
        "SELECT byte_start, byte_end, span_text, said_by, relayed_by, said_at, has_private_cut "
        "FROM ops.evidence_span WHERE evidence_id = %s ORDER BY span_index",
        (email,),
    ).fetchall()
    assert len(spans) == 3
    for start, end, text, *_ in spans:
        assert body.encode()[start:end].decode() == text
    assert spans[1][3:] == (
        "Person A",
        "Person B",
        datetime(2025, 11, 5, 13, tzinfo=UTC),
        True,
    )
    assert spans[2][3:] == (
        "Person C",
        "Person B",
        datetime(2025, 11, 6, tzinfo=UTC),
        False,
    )
    assert ops_db.execute(
        "SELECT count(*), count(DISTINCT independence_key) FROM ops.evidence_occurrence "
        "WHERE evidence_id IN (%s, %s)",
        (email, chat),
    ).fetchone() == (2, 1)


def test_reply_16_only_splits_new_message_and_retries_are_atomic(
    ops_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ops import intake_adapter

    conversation = uuid4().hex
    first = Message("mail", "", "", "copy scope", "copy", conversation_key=conversation)
    calls = []
    split = intake_adapter.split_reply

    def observed(text: str, **kwargs: Any) -> Any:
        calls.append(text)
        return split(text, **kwargs)

    monkeypatch.setattr(intake_adapter, "split_reply", observed)
    for index in range(1, 16):
        ingest_message(
            ops_db,
            replace(
                first, external_id=f"{conversation}-{index}", body_text=f"Reply {index}"
            ),
        )
    calls.clear()
    latest = replace(first, external_id=f"{conversation}-16", body_text="Reply 16")
    item = ingest_message(ops_db, latest)
    assert ingest_message(ops_db, latest) == item
    assert calls == ["Reply 16"]
    assert ops_db.execute(
        "SELECT count(*) FROM ops.evidence_item WHERE conversation_key = %s",
        (conversation,),
    ).fetchone() == (16,)
    with pytest.raises(psycopg.errors.NumericValueOutOfRange):
        invalid = replace(latest, body_text="Changed")
        monkeypatch.setattr(
            intake_adapter,
            "split_reply",
            lambda *args, **kwargs: [replace(split("Changed")[0], byte_end=2**35)],
        )
        ingest_message(ops_db, invalid)
    assert ops_db.execute(
        "SELECT count(*) FROM ops.evidence_revision WHERE evidence_id = %s",
        (item,),
    ).fetchone() == (1,)


def test_coverage_watermark_distinguishes_zero_and_unknown(ops_db: Any) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    scope = uuid4().hex
    for upstream, held in [(None, 0), (84, 82), (0, 0)]:
        record_coverage_window(
            ops_db,
            connector="mail",
            scope_key=scope,
            window_start=start,
            window_end=end,
            upstream_count=upstream,
            held_count=held,
        )
        assert ops_db.execute(
            "SELECT upstream_count, held_count FROM ops.coverage_window WHERE scope_key = %s",
            (scope,),
        ).fetchall() == [(upstream, held)]
