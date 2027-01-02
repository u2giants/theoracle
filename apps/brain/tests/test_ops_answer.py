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


def test_private_typo_without_embedding_keeps_text_and_revoked_copies_hidden(ops_db: retrieve.DB) -> None:
    item = evidence(ops_db, "teams_chat", "Packaging details withheld.")
    revoked = evidence(ops_db, "mail", "Packaging details withdrawn.")
    ops_db.execute("UPDATE ops.evidence_occurrence SET usable = false WHERE evidence_id = %s", (revoked,))
    ops_db.execute("SET LOCAL pg_trgm.word_similarity_threshold = 0.9")
    ops_db.execute("SET LOCAL ROLE oracle_ops")
    hit, = retrieve.private_matches(ops_db, uuid4(), "packagng", None)
    assert hit.evidence_ids == (item,)
    assert isinstance(hit.sentence.citations[0], PrivateReference)
    assert "Packaging" not in hit.sentence.model_dump_json()
    assert ops_db.execute("SHOW pg_trgm.word_similarity_threshold").fetchone() == ("0.9",)


def test_private_rank_precedes_candidate_limit(ops_db: retrieve.DB) -> None:
    weak = evidence(ops_db, "teams_chat", "dispatch tracking")
    ops_db.execute("""
        INSERT INTO ops.evidence_span (evidence_id, revision_id, span_index, byte_start, byte_end, span_text)
        SELECT evidence_id, revision_id, n, byte_start, byte_end, span_text
        FROM ops.evidence_span CROSS JOIN generate_series(1, 310) n WHERE evidence_id = %s
    """, (weak,))
    strong = evidence(ops_db, "mail", "dispatch tracking dispatch tracking dispatch tracking packaging")
    hits = retrieve.private_matches(ops_db, uuid4(), "dispatch tracking", None)
    assert hits[0].evidence_ids == (strong,)
    keyed = retrieve.private_matches(ops_db, uuid4(), "dispatch tracking packagng", None, work_keys=["dispatch"])
    assert keyed[0].evidence_ids == (strong,)


def test_restricted_timeline_only_shows_visible_active_events(ops_db: retrieve.DB) -> None:
    employee, other = uuid4(), uuid4()
    work = node(ops_db, "item")
    visible = evidence(ops_db, "workspace_doc", "Fixture visible activity.")
    hidden = evidence(ops_db, "clickup_doc_restricted", "Fixture restricted activity.", allowed=other)
    superseded = evidence(ops_db, "workspace_doc", "Fixture superseded activity.")
    for item_id, active in ((visible, None), (hidden, True), (superseded, False)):
        event_id = insert_id(ops_db, """
            INSERT INTO ops.event (activity, basis, occurred_at, evidence_span_id, record_ref_json)
            VALUES ('Fixture activity', 'said', %s, %s, %s) RETURNING id
        """, AT, one_span(ops_db, item_id), Jsonb({"active": active}) if active is not None else None)
        ops_db.execute("INSERT INTO ops.event_subject (event_id, node_id) VALUES (%s, %s)", (event_id, work))

    with ops_db.transaction(force_rollback=True):
        ops_db.execute("SET LOCAL ROLE oracle_ops")
        result, = retrieve.timeline(ops_db, employee, (work,))
        assert result.evidence_ids == (visible,)
        receipt, = result.sentence.citations
        assert isinstance(receipt, Said)
        assert receipt.quote == "Fixture visible activity."
        assert retrieve.is_restricted(ops_db)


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
        "token_cost_usd", "rights_version", "abstention_code", "recorded_at",
    }
    assert all(row[0]["recorded_at"] for row in rows)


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

