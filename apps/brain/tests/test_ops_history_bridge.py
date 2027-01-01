"""Tests for the zero-AI-cost 6-month history bridge and forward-only obligation queue."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain import __main__ as entry
from brain import embed
from brain.config import Settings
from brain.mail_privacy import redact_mail
from ops import intake_bridge
from ops.answer import retrieve
from ops.history_bridge import (
    bridge_business_rules,
    bridge_messages,
    bridge_sources,
)
from ops.intake_adapter import Message
from ops.privacy import EvidenceWithheld
from ops.queue import Queue
from ops.triage import ModelProvenance, TriageDecision


def test_embeddings_payload_sets_provider_input_type() -> None:
    cfg = Settings()
    pplx_doc = embed.with_input_type(
        embed._embeddings_payload(["hello"], cfg, "perplexity/pplx-embed-v2-context-9b"),
        "perplexity/pplx-embed-v2-context-9b",
        "document",
    )
    assert pplx_doc["input_type"] == "document"
    pplx_q = embed.with_input_type(
        embed._embeddings_payload(["hello"], cfg, "perplexity/pplx-embed-v2-context-9b"),
        "perplexity/pplx-embed-v2-context-9b",
        "query",
    )
    assert pplx_q["input_type"] == "query"
    cohere_q = embed.with_input_type(
        embed._embeddings_payload(["hello"], cfg, "cohere/embed-5-pro"),
        "cohere/embed-5-pro",
        "query",
    )
    assert cohere_q["input_type"] == "search_query"
    cohere_doc = embed.with_input_type(
        embed._embeddings_payload(["hello"], cfg, "cohere/embed-5-pro"),
        "cohere/embed-5-pro",
        "document",
    )
    assert cohere_doc["input_type"] == "search_document"
    openai_doc = embed.with_input_type(
        embed._embeddings_payload(["hello"], cfg, "openai/text-embedding-3-large"),
        "openai/text-embedding-3-large",
        "document",
    )
    assert "input_type" not in openai_doc


def test_live_triage_screens_all_windows_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_window(_settings: Settings, _model: str, _backup: str | None, window: str) -> tuple[TriageDecision, ModelProvenance]:
        seen.append(window)
        verdict = "yes" if "PRIVATE_MARKER" in window else "no"
        return (
            TriageDecision(
                private_talk_verdict=verdict,  # type: ignore[arg-type]
                is_operations=True,
                business_domain="production",
                is_automated_alert=False,
            ),
            ModelProvenance("test/ops_triage", "openrouter"),
        )

    monkeypatch.setattr(entry, "_triage_one_window", fake_window)
    long_body = ("business line " * 800) + " PRIVATE_MARKER"
    decision, _ = entry._run_live_triage(Settings(), "test/ops_triage", None, long_body)
    assert len(seen) >= 2
    assert decision.private_talk_verdict == "yes"


def test_history_bridge_rules_sources_privacy_and_idempotency(ops_db: Any) -> None:
    allowed_emp = uuid4()
    other_emp = uuid4()
    rule_sid = str(uuid4())
    doc_sid = str(uuid4())
    restricted_sid = str(uuid4())
    email_ok_sid = str(uuid4())
    email_no_sid = str(uuid4())
    quarantined_sid = str(uuid4())
    parent_ext = f"msg-{uuid4().hex}"
    canonical_ref = (
        "https://github.com/popcre/shared-db/blob/aaaa1111/docs/business-rules/"
        "company-operations-and-systems-of-record.md#ops-99-synthetic-rule"
    )

    ops_db.execute(
        "INSERT INTO ops.expectation_version "
        "(expectation_kind, scope_key, source_ref, rule_payload_json, valid_from) "
        "VALUES ('business_rule', %s, %s, '{\"status\": \"settled\"}'::jsonb, '-infinity')",
        (f"rule-{uuid4().hex}", canonical_ref),
    )
    ops_db.execute(
        "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, origin, read_state, visibility_scope) "
        "VALUES (%s, 'text', 'Synthetic Policy', 'rules/test.md', %s, 50, 'business_rules', 'read', 'workspace')",
        (rule_sid, rule_sid),
    )
    ops_db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, %s::jsonb, 'OPS-99 synthetic rule requires matching sample label.', 10)",
        (
            rule_sid,
            '{"permalink": "https://github.com/popcre/shared-db/blob/bbbb2222/docs/business-rules/'
            'company-operations-and-systems-of-record.md#ops-99-synthetic-rule", '
            '"topic": "docs/business-rules/company-operations-and-systems-of-record.md", '
            '"rule_status": "Settled"}',
        ),
    )

    # Uploaded workspace document (origin IS NULL)
    ops_db.execute(
        "INSERT INTO cmap.source (id, kind, title, original_filename, storage_path, sha256, bytes, origin, read_state, visibility_scope) "
        "VALUES (%s, 'transcript', 'Q4 Sample Guide', 'q4-guide.txt', 'docs/q4.txt', %s, 40, NULL, 'read', 'workspace')",
        (doc_sid, doc_sid),
    )
    ops_db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', 'Zebra-8821 packaging checklist requires drop test.', 9)",
        (doc_sid,),
    )

    # Restricted ClickUp doc
    ops_db.execute(
        "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, origin, read_state, "
        "visibility_scope, allowed_employee_ids, provider_item_type) "
        "VALUES (%s, 'text', 'Restricted Doc', 'cu/r.txt', %s, 30, 'clickup', 'read', 'restricted', %s, 'doc_page')",
        (restricted_sid, restricted_sid, [allowed_emp]),
    )
    ops_db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', 'Restricted blueprint note 9912.', 5)",
        (restricted_sid,),
    )

    # Email attachment passing OPS-14 vs failing OPS-14
    parent_id = ops_db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, body_text, content_hash) "
        "VALUES ('email', %s, %s, 'See attached spec', %s) RETURNING id",
        (parent_ext, parent_ext, parent_ext),
    ).fetchone()[0]
    ops_db.execute(
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id) "
        "VALUES ('t1', 'box1', %s, %s)",
        (f"prov-{uuid4().hex}", parent_id),
    )
    for sid, verdict in ((email_ok_sid, "explains_operations"), (email_no_sid, "does_not_explain")):
        ops_db.execute(
            "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, origin, read_state, visibility_scope, provider_item_type) "
            "VALUES (%s, 'pdf', 'Spec', %s, %s, 20, 'email', 'read', 'workspace', 'attachment')",
            (sid, f"mail/{sid}.pdf", sid),
        )
        ops_db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}', 'Email PDF attachment content password: secret-token-123', 8)",
            (sid,),
        )
        ops_db.execute(
            "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, parent_type, parent_id, surface, locator) "
            "VALUES (%s, 'email', 'ws', 'message', %s, 'attachment', jsonb_build_object('email_file_text', %s::text))",
            (sid, parent_ext, verdict),
        )

    # Quarantined source must be excluded
    ops_db.execute(
        "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, origin, read_state, visibility_scope, quarantine_reason) "
        "VALUES (%s, 'text', 'Quarantined', 'q.txt', %s, 10, NULL, 'read', 'workspace', 'private_talk')",
        (quarantined_sid, quarantined_sid),
    )
    ops_db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', 'Should never enter ops.', 4)",
        (quarantined_sid,),
    )

    r_items, r_spans = bridge_business_rules(ops_db)
    assert r_items >= 1 and r_spans >= 1
    assert bridge_business_rules(ops_db) == (0, 0)

    s_items, s_spans, _ = bridge_sources(ops_db)
    assert s_items >= 3 and s_spans >= 3

    # Certified business rule matches via hybrid search
    rule_hits = retrieve.hybrid(ops_db, allowed_emp, "OPS-99 synthetic rule", None)
    assert any(hit.sentence.badge == "Certified Business Rule" for hit in rule_hits)

    # Uploaded workspace doc is searchable and raw-displayable
    doc_hits = retrieve.hybrid(ops_db, allowed_emp, "Zebra-8821 packaging checklist", None)
    assert len(doc_hits) == 1

    # Restricted doc obeys allowed_employee_ids strictly
    restricted_item = ops_db.execute(
        "SELECT id FROM ops.evidence_item WHERE external_id = %s",
        (f"source:{restricted_sid}",),
    ).fetchone()[0]
    payload = {"ops_evidence": {"evidence_id": restricted_item, "quote": "Restricted blueprint note 9912."}}
    assert redact_mail(ops_db, payload, employee_id=allowed_emp) == payload
    with pytest.raises(EvidenceWithheld):
        redact_mail(ops_db, payload, employee_id=other_emp)

    # Narrowing permissions on source updates existing ops item on replay
    ops_db.execute(
        "UPDATE cmap.source SET allowed_employee_ids = %s WHERE id = %s",
        ([other_emp], restricted_sid),
    )
    bridge_sources(ops_db)
    with pytest.raises(EvidenceWithheld):
        redact_mail(ops_db, payload, employee_id=allowed_emp)
    assert redact_mail(ops_db, payload, employee_id=other_emp) == payload

    # OPS-14: ok attachment is bridged as mail (raw_display_allowed=False, credentials redacted); rejected & quarantined excluded
    ok_row = ops_db.execute(
        "SELECT i.id, i.origin, s.span_text, s.embedding FROM ops.evidence_item i "
        "JOIN ops.evidence_span s ON s.evidence_id = i.id WHERE i.external_id = %s",
        (f"source:{email_ok_sid}",),
    ).fetchone()
    assert ok_row is not None
    assert ok_row[1] == "mail"
    assert "secret-token-123" not in ok_row[2]
    assert ok_row[3] is None
    assert ops_db.execute(
        "SELECT usable_for_reasoning, raw_display_allowed FROM ops.evidence_access(%s, %s)",
        (ok_row[0], allowed_emp),
    ).fetchone() == (True, False)
    assert ops_db.execute(
        "SELECT 1 FROM ops.evidence_item WHERE external_id IN (%s, %s)",
        (f"source:{email_no_sid}", f"source:{quarantined_sid}"),
    ).fetchone() is None


def test_history_bridge_messages_preserve_multicopy_revocation_and_zero_jobs(ops_db: Any) -> None:
    mail_ext = f"<bridge-{uuid4().hex}@example.invalid>"
    chat_ext = f"chat-{uuid4().hex}"
    cu_ext = f"task:{uuid4().hex}:header"
    secret_ext = f"<secret-{uuid4().hex}@example.invalid>"
    now = datetime.now(UTC) - timedelta(days=30)

    mail_id = ops_db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, body_text, raw, content_hash) "
        "VALUES ('email', %s, 'th-1', 'Sender', %s, 'Ship sample batch B-4410 password: leaked-pw', '{}'::jsonb, %s) RETURNING id",
        (mail_ext, now, mail_ext),
    ).fetchone()[0]
    ops_db.execute(
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id) VALUES "
        "('t1', 'box-a', 'copy-1', %s), ('t1', 'box-b', 'copy-2', %s)",
        (mail_id, mail_id),
    )
    ops_db.execute(
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id, removed_at) "
        "VALUES ('t1', 'box-c', 'copy-3', %s, now())",
        (mail_id,),
    )
    ops_db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, body_text, raw, content_hash, drop_reason) "
        "VALUES ('email', %s, 'th-2', 'Sender', %s, 'dropped secret', '{}'::jsonb, %s, 'secret')",
        (secret_ext, now, secret_ext),
    )
    ops_db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, body_text, raw, content_hash) "
        "VALUES ('teams_chat', %s, 'chat-room:1', 'Colleague', %s, 'Teams confirmation on carton label.', '{}'::jsonb, %s)",
        (chat_ext, now, chat_ext),
    )
    ops_db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, body_text, raw, content_hash) "
        "VALUES ('clickup', %s, 'cu-task-1', 'PM', %s, 'ClickUp task for PPS approval.', '{\"team_id\": \"team-1\"}'::jsonb, %s)",
        (cu_ext, now, cu_ext),
    )

    jobs_before = ops_db.execute("SELECT count(*) FROM ops.job").fetchone()[0]
    added_items, added_spans, added_occ, _ = bridge_messages(ops_db)
    assert added_items >= 3 and added_spans >= 3 and added_occ >= 4
    # Zero historical LLM jobs enqueued
    assert ops_db.execute("SELECT count(*) FROM ops.job").fetchone()[0] == jobs_before

    # Secret item excluded
    assert ops_db.execute(
        "SELECT 1 FROM ops.evidence_item WHERE external_id = %s", (secret_ext,)
    ).fetchone() is None

    # Bridged email: redacted, raw hidden, 2 active copies, last-copy revocation works immediately
    ev_id = ops_db.execute(
        "SELECT id FROM ops.evidence_item WHERE origin = 'mail' AND external_id = %s",
        (mail_ext,),
    ).fetchone()[0]
    span_text = ops_db.execute(
        "SELECT span_text FROM ops.evidence_span WHERE evidence_id = %s", (ev_id,)
    ).fetchone()[0]
    assert "leaked-pw" not in span_text
    assert ops_db.execute(
        "SELECT count(*) FROM ops.evidence_occurrence WHERE evidence_id = %s AND usable",
        (ev_id,),
    ).fetchone() == (2,)
    assert ops_db.execute(
        "SELECT usable_for_reasoning, raw_display_allowed FROM ops.evidence_access(%s, NULL)",
        (ev_id,),
    ).fetchone() == (True, False)

    # Revoke first copy: still usable
    intake_bridge.withdraw(ops_db, "mail", mail_ext, "t1:box-a", "copy-1")
    assert ops_db.execute(
        "SELECT usable_for_reasoning FROM ops.evidence_access(%s, NULL)", (ev_id,)
    ).fetchone() == (True,)

    # Revoke last remaining copy: immediately unusable
    intake_bridge.withdraw(ops_db, "mail", mail_ext, "t1:box-b", "copy-2")
    assert ops_db.execute(
        "SELECT usable_for_reasoning FROM ops.evidence_access(%s, NULL)", (ev_id,)
    ).fetchone() == (False,)


def test_forward_only_obligation_enqueue_and_triage_gating(
    ops_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ops.db import connect

    recent_ext = f"live-{uuid4().hex}"
    old_ext = f"old-{uuid4().hex}"
    now = datetime.now(UTC)
    created_ids: list[int] = []
    try:
        with connect(ops_dsn) as conn:
            old_id = intake_bridge.publish(
                conn,
                Message(
                    "mail",
                    old_ext,
                    "Historical email should never enqueue.",
                    "t1:box",
                    "p-old",
                    sent_at=now - timedelta(days=10),
                ),
                track_obligations=True,
            )
            created_ids.append(old_id)
            assert conn.execute(
                "SELECT count(*) FROM ops.job WHERE work_piece_key = %s",
                (f"mail:{old_id}",),
            ).fetchone() == (0,)

            recent_id = intake_bridge.publish(
                conn,
                Message(
                    "mail",
                    recent_ext,
                    "Automated alert: build succeeded.",
                    "t1:box",
                    "p-new-1",
                    sent_at=now,
                ),
                track_obligations=True,
            )
            created_ids.append(recent_id)
            # Second mailbox copy of same message must not enqueue a duplicate job
            intake_bridge.publish(
                conn,
                Message(
                    "mail",
                    recent_ext,
                    "Automated alert: build succeeded.",
                    "t1:box2",
                    "p-new-2",
                    sent_at=now,
                ),
                track_obligations=True,
            )
            assert conn.execute(
                "SELECT count(*) FROM ops.job WHERE work_piece_key = %s",
                (f"mail:{recent_id}",),
            ).fetchone() == (1,)

        queue = Queue(ops_dsn)
        lease = queue.claim(fresh_only=True, stages=("observations",))
        assert lease is not None and lease.work_piece_key == f"mail:{recent_id}"

        extract_calls = 0

        def fake_seat(_settings: Settings, seat: str) -> tuple[str | None, str | None]:
            return (f"test/{seat}", None)

        def fake_triage(
            _settings: Settings, _model: str, _backup: str | None, _text: str
        ) -> tuple[TriageDecision, ModelProvenance]:
            return (
                TriageDecision(
                    private_talk_verdict="no",
                    is_operations=True,
                    business_domain="general",
                    is_automated_alert=True,
                ),
                ModelProvenance("test/ops_triage", "openrouter"),
            )

        def fail_if_extracted(*args: Any, **kwargs: Any) -> bool:
            nonlocal extract_calls
            extract_calls += 1
            return True

        monkeypatch.setattr(entry, "ops_seat", fake_seat)
        monkeypatch.setattr(entry, "_run_live_triage", fake_triage)
        monkeypatch.setattr(entry, "_embed_ops_span_rows", lambda *a, **k: 0)
        monkeypatch.setattr(entry, "_read_item", fail_if_extracted)

        import threading

        assert entry._read_job(queue, Settings(), lease, threading.Event(), lambda: None) is True
        queue.complete(lease, lambda _conn: None)
        assert extract_calls == 0
        with connect(ops_dsn) as conn:
            assert conn.execute(
                "SELECT reading_tier FROM ops.triage_result WHERE evidence_id = %s",
                (recent_id,),
            ).fetchone() == ("light_index",)
    finally:
        with connect(ops_dsn) as conn:
            for eid in created_ids:
                conn.execute(
                    "DELETE FROM ops.job_completion_receipt WHERE work_piece_key = %s",
                    (f"mail:{eid}",),
                )
                conn.execute("DELETE FROM ops.job WHERE work_piece_key = %s", (f"mail:{eid}",))
                conn.execute("DELETE FROM ops.evidence_item WHERE id = %s", (eid,))
