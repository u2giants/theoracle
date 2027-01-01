"""Operational answers on disposable PostgreSQL, including the privacy boundary."""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from test_ops_bitemporal_beliefs import insert_id, node
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.answer import retrieve
from ops.answer.rerank import Purpose, Selection
from ops.answer.router import (
    AnswerRequest,
    AnswerResponse,
    Seat,
    answer,
    classify,
    respond,
)
from ops.answer.verify import PrivateReference, Recorded, Said, Verified, WorkedOut
from ops.events_sync import RecordedEvent, sync_events
from ops.graph_store import Citation, SupportRef, record_edge
from ops.intake_adapter import Message, ingest_message
from ops.privacy import (
    EvidenceWithheld,
    Json,
    current_ops_rights_version,
    redact_ops_payload,
)
from ops.spine import MasterRecord
from ops.spine.sync_directory_and_rules import RoleAssignment, sync_directory

AT = datetime(2026, 12, 30, 18, tzinfo=UTC)


def evidence(
    db: retrieve.DB, origin: str, content: str, *, external_id: str | None = None, allowed: UUID | None = None,
) -> int:
    return ingest_message(db, Message(
        origin, external_id or str(uuid4()), content, "test-channel", str(uuid4()),
        sent_at=AT, allowed_employee_ids=(allowed,) if allowed else None,
    ))


def one_span(db: retrieve.DB, item: int) -> int:
    row = db.execute("SELECT id FROM ops.evidence_span WHERE evidence_id = %s", (item,)).fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize(("question", "shape"), [
    ("Trace Production PO ABC-123", "trace_work"),
    ("What is overdue?", "open_obligations"),
    ("Show stage variance", "stage_variance"),
    ("What breaks if ABC-123 slips 10 days?", "blast_radius"),
    ("Who decides on PPS approval?", "owner_or_decider"),
    ("What is the policy?", "rule_vs_practice"),
    ("What changed on ABC-123?", "what_changed"),
    ("Find a precedent", "find_precedent"),
])
def test_classification(question: str, shape: str) -> None:
    assert classify(question) == shape


def test_acl_rrf_zh_private_and_rule_status(ops_db: retrieve.DB) -> None:
    employee, other = uuid4(), uuid4()
    # OPS-12 and OPS-13 allow use of private communications with non-raw references.
    # Restricted ClickUp Docs are excluded unless the employee can see them.
    private = evidence(ops_db, "clickup_private_task", "包装样品 延误 Never copy this private title.")
    hidden = evidence(ops_db, "clickup_doc_restricted", "包装样品 延误 restricted.", allowed=other)
    rule = evidence(ops_db, "business_rule", "包装样品 must retain its approved packaging.", external_id="rules#settled")
    draft = evidence(ops_db, "business_rule", "包装样品 proposed process.", external_id="rules#draft")
    ops_db.execute("""
        INSERT INTO ops.expectation_version (expectation_kind, scope_key, source_ref, rule_payload_json)
        VALUES ('business_rule', 'settled', 'rules#settled', '{"status":"settled"}'),
               ('business_rule', 'draft', 'rules#draft', '{"status":"proposed"}')
    """)
    hits = retrieve.hybrid(ops_db, employee, "包装样品", None)
    by_id = {result.evidence_ids[0]: result.sentence for result in hits}
    assert set(by_id) == {private, rule, draft}
    assert isinstance(by_id[private].citations[0], PrivateReference)
    assert "Never copy" not in by_id[private].model_dump_json()
    assert by_id[rule].badge == "Certified Business Rule"
    assert isinstance(by_id[rule].citations[0], Said)
    assert by_id[draft].badge == "Observed Practice"
    assert hidden in {result.evidence_ids[0] for result in retrieve.hybrid(ops_db, other, "包装样品", None)}

    vector = [1.0, *([0.0] * 1023)]
    ops_db.execute(
        "UPDATE ops.evidence_span SET embedding = %s::public.halfvec WHERE evidence_id = ANY(%s)",
        (str(vector), [hidden, private]),
    )
    semantic = retrieve.hybrid(ops_db, employee, "zzyyxx", vector)
    assert [row.evidence_ids for row in semantic] == [(private,)]


def test_graph_hops_and_computation_survive_output_privacy_check(ops_db: retrieve.DB) -> None:
    employee, other = uuid4(), uuid4()
    production, order, shipment = [node(ops_db, kind) for kind in ("production_po", "sales_order", "shipment")]
    event_id, = sync_events(ops_db, "designflow", [RecordedEvent("TEST-101", "Sample started", AT, production)])
    production_span = evidence(ops_db, "clickup_doc_restricted", "Synthetic schedule constraint.", allowed=employee)
    public_support = SupportRef("test-event", Citation(event_id=event_id))
    record_edge(ops_db, production, "LINKED_BY_CUSTOMER_PO", order, slack_days=2, deadline_known=True,
                supports=[public_support])
    key = ops_db.execute(
        "SELECT independence_key FROM ops.evidence_occurrence WHERE evidence_id = %s",
        (production_span,),
    ).fetchone()
    assert key is not None
    private_support = SupportRef(key[0], Citation(evidence_span_id=one_span(ops_db, production_span)))
    record_edge(ops_db, shipment, "FULFILLS", order, slack_days=1, deadline_known=True, supports=[private_support])
    assert len(retrieve.dependencies(ops_db, other, (production,), Decimal(10))) == 1
    first, second = retrieve.dependencies(ops_db, employee, (production,), Decimal(10))
    assert "8.00 days" in first.sentence.finding and "7.00 days" in second.sentence.finding
    assert [type(c) for c in second.sentence.citations] == [Recorded, Said]

    run = insert_id(ops_db, """
        INSERT INTO ops.calc_run (calc_kind, sql_version, cutoff_at, input_id_digest)
        VALUES ('stage_conformance', 'test', %s, 'test') RETURNING id
    """, AT)
    ops_db.execute("""
        INSERT INTO ops.finding (calc_run_id, finding_kind, stage_name, sample_size, budget_days,
                                 median_actual_days, total_days_lost, summary, detail_json)
        VALUES (%s, 'stage_overrun_cohort', 'Sample', 1, 5, 7, 2, 'Sample overrun', %s)
    """, (run, Jsonb({"start_event_ids": [event_id], "coverage": {
        "start": AT.isoformat(), "end": AT.isoformat(), "complete": True,
    }})))
    finding, = retrieve.stage_findings(ops_db, employee, "stage_overrun_cohort")
    assert isinstance(finding.verified.sentence.citations[0], WorkedOut)
    assert retrieve.stage_findings(ops_db, employee, "stage_overrun_cohort", (production,)) == [finding]
    assert not retrieve.stage_findings(ops_db, employee, "stage_overrun_cohort", (order,))

    mail = evidence(ops_db, "mail", "Synthetic project EVIDENCE-321 with a private body.")
    reference, = retrieve.hybrid(ops_db, employee, "EVIDENCE-321", None)
    response = respond("trace_work", [first, second, finding.verified, reference], None)
    payload = cast(Json, response.model_dump(mode="json"))
    rights = current_ops_rights_version(ops_db)
    assert AnswerResponse.model_validate(redact_ops_payload(ops_db, payload, employee, rights)) == response
    ops_db.execute("UPDATE ops.evidence_occurrence SET usable = false WHERE evidence_id = %s", (mail,))
    with pytest.raises(EvidenceWithheld):
        redact_ops_payload(ops_db, payload, employee, rights)


def test_four_abstention_states_and_text_free_trace(ops_db: retrieve.DB) -> None:
    employee, other = uuid4(), uuid4()
    question = "unique-q999-absent"
    before = answer(ops_db, employee, AnswerRequest(question=question))
    evidence(ops_db, "clickup_doc_restricted", question, allowed=other)
    after = answer(ops_db, employee, AnswerRequest(question=question))
    assert before == after == respond("find_precedent", [], "withheld_no_existence_leak")
    assert answer(ops_db, employee, AnswerRequest(
        question=question, shape="trace_work",
    )).abstention == "not_collected_in_coverage"

    def timeout(_: str) -> list[float]:
        raise TimeoutError

    assert answer(ops_db, employee, AnswerRequest(question=question), Seat("test_seat", embed=timeout)
                  ).abstention == "search_timed_out"

    rows = ops_db.execute("SELECT to_jsonb(t) FROM ops.query_trace t WHERE employee_id = %s", (employee,)).fetchall()
    assert len(rows) == 4
    assert {row[0]["abstention_code"] for row in rows} == {
        "not_recorded", "not_collected_in_coverage", "search_timed_out",
    }
    assert set(rows[0][0]) == {
        "id", "employee_id", "evidence_ids", "retrieval_ms", "total_ms", "model_seat",
        "token_cost_usd", "rights_version", "abstention_code",
    }


def test_seated_selectors_receive_purpose_and_cannot_write_unverified_sentences(ops_db: retrieve.DB) -> None:
    employee = uuid4()
    sync_directory(ops_db, [
        MasterRecord("employee", str(employee), "Test employee"),
        MasterRecord("role", "test-role", "Sourcing personnel"),
        MasterRecord("department", "test-dept", "Sourcing"),
    ], [RoleAssignment(str(employee), "test-role", "test-directory", "test-dept")])
    match = evidence(ops_db, "workspace_doc", "SEAT-100 packaging precedent.")
    for value in range(14):
        evidence(ops_db, "workspace_doc", f"SEAT-100 example {value}.")

    def rerank(_: str, purpose: Purpose, candidates: Sequence[Verified]) -> Selection:
        assert purpose.roles == (("Sourcing personnel", "Sourcing"),)
        assert purpose.shape == "find_precedent"
        assert len(candidates) == 15
        index = next(i for i, value in enumerate(candidates) if value.evidence_ids == (match,))
        return Selection([index, *range(len(candidates))], Decimal("0.01"))

    def synthesize(_: str, purpose: Purpose, candidates: Sequence[Verified]) -> Selection:
        assert purpose.shape == "find_precedent" and len(candidates) == 12
        return Selection([0], Decimal("0.02"))

    result = answer(ops_db, employee, AnswerRequest(question="SEAT-100"),
                    Seat("test_seat", rerank=rerank, synthesize=synthesize))
    assert len(result.sentences) == 1
    assert result.sentences[0].citations[0] == retrieve.hybrid(ops_db, employee, "SEAT-100", None)[0].sentence.citations[0]
    assert ops_db.execute("SELECT model_seat, token_cost_usd FROM ops.query_trace WHERE employee_id = %s",
                          (employee,)).fetchone() == ("test_seat", Decimal("0.03"))



def test_employee_routes_screen_responses_and_correct_current_belief(
    ops_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from brain import db as brain_db
    from brain.api import deps
    from brain.intake import mail_copies
    from brain.mail_privacy import MailPrivacyMiddleware
    from ops.api.routes import router
    from ops.beliefs import SupportSet, record_claim_version
    from ops.db import connect

    employee, auth_id = uuid4(), uuid4()
    monkeypatch.setenv("DATABASE_URL", ops_dsn)
    monkeypatch.setattr(brain_db, "get_pool", lambda: SimpleNamespace(connection=lambda: connect(ops_dsn)))
    monkeypatch.setattr(deps, "get_pool", brain_db.get_pool)
    monkeypatch.setattr(deps, "get_settings", lambda: SimpleNamespace(brain_shared_token="fixture-token"))
    # The disposable ops schema may run without the legacy identity and rights tables.
    monkeypatch.setattr(deps, "EMPLOYEE_LOOKUP_SQL",
                        f"SELECT '{employee}'::text, false WHERE %s::uuid = '{auth_id}'::uuid")
    monkeypatch.setattr(mail_copies, "current_rights_version", lambda conn: 0)

    code = f"TEST-{uuid4().hex}"
    with connect(ops_dsn) as conn:
        item = evidence(conn, "teams_chat", f"{code} Synthetic private Teams text.")
        source = evidence(conn, "workspace_doc", "Synthetic workspace record.")
        occurrence = conn.execute(
            "SELECT independence_key FROM ops.evidence_occurrence WHERE evidence_id = %s", (source,),
        ).fetchone()
        assert occurrence is not None
        support = SupportRef(occurrence[0], Citation(evidence_span_id=one_span(conn, source)))
        version = record_claim_version(
            conn, code, claim_kind="practice", statement="The Sample is open.", valid_from=AT,
            support_sets=[SupportSet("workspace record", (support,))],
        )

    application = FastAPI()
    application.add_middleware(MailPrivacyMiddleware)
    application.include_router(router)
    headers = {"x-brain-token": "fixture-token", "x-user-id": str(auth_id)}
    try:
        with TestClient(application) as client:
            assert client.post("/ops/answer", json={"question": code}).status_code == 401
            assert client.post("/ops/answer", json={"question": code},
                               headers={**headers, "x-user-id": str(uuid4())}).status_code == 403
            response = client.post("/ops/answer", json={"question": code}, headers=headers)
            assert response.status_code == 200, response.text
            parsed = AnswerResponse.model_validate(response.json())
            reference = parsed.sentences[0].citations[0]
            assert isinstance(reference, PrivateReference) and reference.origin == "teams_chat"
            assert "Synthetic private Teams text" not in response.text

            assert client.get("/ops/needs-attention", headers=headers).status_code == 200
            assert client.get(f"/ops/work/{code}", headers=headers).json() == {"timeline": [], "dependencies": []}
            patterns = client.get("/ops/patterns", headers=headers)
            assert patterns.status_code == 200
            assert any(row["claim_version_id"] == str(version) for row in patterns.json()["beliefs"])

            correction = {"statement": "The Sample is complete.", "reason": "Completion was recorded."}
            path = f"/ops/beliefs/{version}/correct"
            assert client.post(path, json=correction, headers={**headers, "x-viewing-as": "1"}).status_code == 403
            accepted = client.post(path, json=correction, headers=headers)
            assert accepted.status_code == 200, accepted.text
            beliefs = client.get("/ops/patterns", headers=headers).json()["beliefs"]
            replacement = accepted.json()["claim_version_id"]
            assert any(row["claim_version_id"] == replacement and correction["statement"] in row["evidence"]["finding"]
                       for row in beliefs)
            assert not any(row["claim_version_id"] == str(version) for row in beliefs)
            assert client.post(path, json=correction, headers=headers).status_code == 404
            with connect(ops_dsn) as conn:
                assert conn.execute(
                    "SELECT statement, correction_reason, corrected_by_employee_id "
                    "FROM ops.claim_version WHERE id = %s", (int(accepted.json()["claim_version_id"]),),
                ).fetchone() == (correction["statement"], correction["reason"], employee)
    finally:
        with connect(ops_dsn) as conn:
            conn.execute("DELETE FROM ops.query_trace WHERE employee_id = %s", (employee,))
            conn.execute("DELETE FROM ops.claim WHERE claim_key = %s", (code,))
            conn.execute("DELETE FROM ops.evidence_item WHERE id = ANY(%s)", ([item, source],))



def test_obligation_scope_and_due_filter() -> None:
    from unittest.mock import MagicMock

    from ops.answer.router import _structured

    conn = MagicMock()
    employee = uuid4()
    owner = AnswerRequest(question="Who decides on PPS approval?")
    assert not _structured(conn, employee, owner, "owner_or_decider", ())
    assert not _structured(conn, employee, owner, "owner_or_decider", (11,))
    conn.execute.assert_not_called()
    owner = AnswerRequest(question="Who owns overdue work on ABC-123?")
    _structured(conn, employee, owner, classify(owner.question), (11,))
    args = conn.execute.call_args.args[1]
    assert args["owned"] and args["overdue"] and args["nodes"] == [11]
    for question, overdue in [("What is overdue?", True), ("逾期", True), ("Open obligations", False)]:
        _structured(conn, employee, AnswerRequest(question=question), classify(question), ())
        assert conn.execute.call_args.args[1]["overdue"] is overdue


def test_coverage_periods() -> None:
    from datetime import timedelta

    from ops.answer.router import _period

    assert _period("Changes since 2026-12-20", AT) == (datetime(2026, 12, 20, tzinfo=UTC), AT)
    assert _period("Trace the last 7 days", AT) == (AT - timedelta(days=7), AT)
    assert _period("What changed last month?", AT) is None
    assert _period("What changed on 2026-13-01?", AT) is None


def test_coverage_requires_continuous_matching_windows(ops_db: retrieve.DB) -> None:
    from ops.answer.router import _uncovered

    question = "What changed on 2025-01-02?"
    for day, expected in [(1, True), (2, False)]:
        ops_db.execute("""
            INSERT INTO ops.coverage_window
              (connector, scope_key, window_start, window_end, upstream_count, held_count)
            VALUES ('designflow', 'stage_transitions', %s, %s, 5, 5)
        """, (datetime(2025, 1, day, 5, tzinfo=UTC), datetime(2025, 1, day + 1, 5, tzinfo=UTC)))
        assert _uncovered(ops_db, "what_changed", question) is expected


def test_configured_answer_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from ops.answer import models

    monkeypatch.setattr(models, "screen_only", lambda _: True)
    monkeypatch.setattr(models, "seat_model", lambda _, stage: f"configured-{stage}")
    monkeypatch.setattr(models, "embed_texts", lambda texts, settings: [[1.0] * 1024])
    chat = MagicMock(return_value={"choices": [{"message": {"content": '{"indices":[0]}'}}]})
    monkeypatch.setattr(models, "post_chat_with_rescue", chat)
    seat = models.configured_seat()
    assert seat and seat.embed and seat.rerank and seat.synthesize
    vector = seat.embed("work")
    assert vector and len(vector) == 1024
    purpose = Purpose("trace_work", (("Sourcing", None),), (11,))
    candidates = [MagicMock()]
    candidates[0].sentence.model_dump.return_value = {"finding": "Sample started."}
    for hook in (seat.rerank, seat.synthesize):
        assert hook("work", purpose, candidates).indices == [0]
        payload = chat.call_args.args[0]
        assert payload["model"] == "configured-answer"
        assert "Sourcing" in payload["messages"][1]["content"]
    assert chat.call_count == 2
    chat.return_value = {"choices": [{"message": {"content": '{"indices":[88]}'}}]}
    assert list(seat.synthesize("work", purpose, candidates).indices) == [0]
