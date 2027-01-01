"""Regression coverage for the Stage 8.2 live acceptance findings."""

from collections.abc import Sequence
from contextlib import nullcontext
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest
from psycopg.types.json import Jsonb
from test_ops_answer import AT, evidence, one_span
from test_ops_bitemporal_beliefs import insert_id, node
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain import main
from brain.config import Settings
from ops.answer import retrieve
from ops.answer.rerank import Purpose, Selection
from ops.answer.router import AnswerRequest, Seat, Shape, answer
from ops.answer.verify import PrivateReference, Recorded, Said, Verified, WorkedOut
from ops.beliefs import SupportSet, correct_claim_version, record_claim_version
from ops.events_sync import RecordedEvent, StageTransition, sync_events
from ops.graph_store import Citation, SupportRef, record_edge
from ops.spine import MasterRecord, sync_nodes
from ops.spine.project_edges import sync_recorded_edges


def configured_seat(monkeypatch: pytest.MonkeyPatch, stage: str, model: str, backup: str | None = None) -> Seat:
    monkeypatch.setattr(main, "read_runtime_config", lambda _: {"assignments": [
        {"feature_key": stage, "primary_model": model, "fallback_model": backup},
    ]})
    monkeypatch.setattr(main.embed, "openrouter_api_key", lambda _: "test-key")
    monkeypatch.setattr(main, "question_connections", nullcontext)
    return main._live_ops_seat(Settings(shared_ai_database_url="postgresql://fixture.invalid/fixture"))


def test_rerank_uses_safe_receipts_and_filters_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    seat = configured_seat(monkeypatch, "ops_rerank", "fixture-Rerank")
    rows = [
        retrieve.verified("A finding", Said(
            kind="said", evidence_span_id="1", origin="workspace_doc", said_at=AT, quote="A safe quote",
        ), 1),
        retrieve.verified("An event", Recorded(
            kind="recorded", ops_evidence_id="2", system="DesignFlow", record_key="PO-502", occurred_at=AT,
        ), 2),
        retrieve.verified("A private reference", PrivateReference(
            raw_withheld=True, evidence_id=3, origin="mail", said_at=AT,
        ), 3),
    ]

    def post(url: str, *, json: dict[str, Any], headers: dict[str, str], timeout: float) -> httpx.Response:
        assert url == f"{main.embed.OPENROUTER_BASE_URL}/rerank"
        assert headers == {"Authorization": "Bearer test-key"}
        assert timeout == 4.0
        assert json == {
            "model": "fixture-Rerank", "query": "Which record?",
            "documents": ["A finding\nA safe quote", "An event\nPO-502", "A private reference"],
            "top_n": 3, "provider": {"data_collection": "deny"},
        }
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "results": [{"index": 0, "relevance_score": 0.25}, {"index": 2, "relevance_score": 0.24},
                        {"index": 1, "relevance_score": 0.8}],
            "usage": {"cost": "0.007"},
        })

    monkeypatch.setattr(main.httpx, "post", post)
    assert seat.rerank is not None
    selection = seat.rerank("Which record?", Purpose("find_precedent", (), ()), rows)
    assert selection.indices == [1, 0]
    assert selection.cost_usd == Decimal("0.007")


@pytest.mark.parametrize("backup", ["fixture-backup-rerank", "fixture-backup-chat"])
def test_rerank_retries_once_with_configured_backup(
    monkeypatch: pytest.MonkeyPatch, backup: str,
) -> None:
    seat = configured_seat(monkeypatch, "ops_rerank", "fixture-primary-rerank", backup)
    calls: list[tuple[str, str]] = []

    def post(url: str, *, json: dict[str, Any], **_: Any) -> httpx.Response:
        calls.append(("rerank", json["model"]))
        return httpx.Response(
            503 if json["model"] != backup else 200, request=httpx.Request("POST", url),
            json={"results": [{"index": 0, "relevance_score": 0.1}], "usage": {"cost": "NaN"}},
        )

    def chat(stage: str, *_: Any, model: str, backup: str | None, **__: Any) -> dict[str, Any]:
        assert stage == "ops_rerank"
        assert backup is None
        calls.append(("chat", model))
        return {"choices": [{"message": {"content": "[]"}}], "usage": {"cost": -1}}

    monkeypatch.setattr(main.httpx, "post", post)
    monkeypatch.setattr(main.stage_chat, "ops_chat", chat)
    assert seat.rerank is not None
    row = retrieve.verified("An event", Recorded(
        kind="recorded", ops_evidence_id="1", system="DesignFlow", record_key="PO-502", occurred_at=AT,
    ), 1)
    selection = seat.rerank("Which record?", Purpose("find_precedent", (), ()), [row])
    assert selection.indices == []
    assert selection.cost_usd == 0
    assert calls == [("rerank", "fixture-primary-rerank"), ("rerank" if "rerank" in backup else "chat", backup)]


def test_answer_honors_fenced_empty_selection(ops_db: retrieve.DB, monkeypatch: pytest.MonkeyPatch) -> None:
    seat = configured_seat(monkeypatch, "ops_answer", "fixture-chat")
    evidence(ops_db, "workspace_doc", "Show turnaround against budget")

    def chat(stage: str, messages: list[dict[str, str]], *_: Any, timeout: float, **__: Any) -> dict[str, Any]:
        assert stage == "ops_answer"
        assert timeout == 5
        assert "never keep unrelated passages" in messages[0]["content"]
        return {"choices": [{"message": {"content": "  ```json\n[]\n```  "}}], "usage": {"cost": "0.002"}}

    monkeypatch.setattr(main.stage_chat, "ops_chat", chat)
    costs: list[Decimal] = []
    result = answer(ops_db, uuid4(), AnswerRequest(question="Show turnaround against budget"), seat,
                    record_cost=costs.append)
    assert result.shape == "stage_variance"
    assert result.sentences == []
    assert result.abstention == "not_recorded"
    assert costs == [Decimal("0.002")]


def test_hybrid_drops_stop_word_and_distant_vector_matches(ops_db: retrieve.DB) -> None:
    relevant = evidence(ops_db, "workspace_doc", "请查看包装样品的进度")
    unrelated = evidence(ops_db, "workspace_doc", "The kitchen window is open today.")
    vector = [1.0, *([0.0] * 1023)]
    distant = [0.0, 1.0, *([0.0] * 1022)]
    for item_id, embedding in ((relevant, vector), (unrelated, distant)):
        ops_db.execute("UPDATE ops.evidence_span SET embedding = %s::public.halfvec WHERE evidence_id = %s",
                       (str(embedding), item_id))
    employee = uuid4()
    hits = retrieve.hybrid(ops_db, employee, "Where is the production factory?", vector)
    assert [row.evidence_ids for row in hits] == [(relevant,)]
    hits = retrieve.hybrid(ops_db, employee, "包装样品", None)
    assert [row.evidence_ids for row in hits] == [(relevant,)]


def test_private_search_reaches_reranking_when_public_search_is_full(ops_db: retrieve.DB) -> None:
    question = "Fixture dispatch marker"
    employee = uuid4()
    for index in range(60):
        evidence(ops_db, "workspace_doc", f"{question}: public passage {index}.")
    private = evidence(ops_db, "teams_chat", f"{question}: withheld passage.")

    def pick_private(_question: str, _purpose: Purpose, rows: Sequence[Verified]) -> Selection:
        assert len(rows) == 61
        index, = [i for i, row in enumerate(rows) if row.evidence_ids == (private,)]
        row = retrieve.Sentence.model_validate(rows[index].sentence, from_attributes=True)
        assert isinstance(row.citations[0], PrivateReference)
        assert "withheld passage" not in row.model_dump_json()
        return Selection([index])

    with ops_db.transaction(force_rollback=True):
        ops_db.execute("SET LOCAL ROLE oracle_ops")
        assert len(retrieve.hybrid(ops_db, employee, question, None)) == 60
        result = answer(ops_db, employee, AnswerRequest(question=question), Seat("fixture", rerank=pick_private))

    sentence, = result.sentences
    assert isinstance(sentence.citations[0], PrivateReference)
    assert "withheld passage" not in result.model_dump_json()


@pytest.mark.parametrize("shape", ["open_obligations", "stage_variance"])
@pytest.mark.parametrize("code", ["UNKNOWN-99999", None])
def test_unknown_work_code_preserves_subject_scope(
    ops_db: retrieve.DB, monkeypatch: pytest.MonkeyPatch, shape: Shape, code: str | None,
) -> None:
    employee = uuid4()
    question = "Show fixture records" if code else "Show fixture records for UNKNOWN-99999"
    item = evidence(ops_db, "workspace_doc", "Unrelated fixture evidence.")
    work = node(ops_db, "item")
    occurrence = ops_db.execute(
        "SELECT independence_key FROM ops.evidence_occurrence WHERE evidence_id = %s", (item,),
    ).fetchone()
    assert occurrence is not None
    support = SupportRef(occurrence[0], Citation(evidence_span_id=one_span(ops_db, item)))
    claim = record_claim_version(
        ops_db, "fixture-scope", claim_kind="practice", statement=question, valid_from=AT,
        known_from=AT, subject_node_id=work, support_sets=[SupportSet("fixture support", (support,))],
    )
    correct_claim_version(ops_db, claim, new_statement="Unrelated correction.", reason="Fixture.", employee_id=employee)
    (_, correction), = retrieve.visible_beliefs(ops_db, employee, question=question)
    assert correction.corrected
    monkeypatch.setattr(retrieve, "obligations", lambda *_args: [correction])
    monkeypatch.setattr(retrieve, "stage_findings", lambda *_args, **_kwargs: [
        retrieve.StageFinding(correction, work, Decimal(1)),
    ])
    unrelated = evidence(ops_db, "workspace_doc", "Show fixture records for UNKNOWN-999990.")
    assert any(row.evidence_ids == (unrelated,) for row in retrieve.hybrid(ops_db, employee, question, None))

    result = answer(ops_db, employee, AnswerRequest(question=question, shape=shape, code=code))
    assert result.sentences == []


def test_explicit_unknown_work_code_abstains_despite_matching_passage(ops_db: retrieve.DB) -> None:
    employee = uuid4()
    question = "What happened to the fixture shipment?"
    evidence(ops_db, "workspace_doc", "The fixture shipment was delayed.")
    assert retrieve.hybrid(ops_db, employee, question, None)

    result = answer(ops_db, employee, AnswerRequest(question=question, code="UNKNOWN-99999"))
    assert result.sentences == []
    assert result.abstention == "not_recorded"


@pytest.mark.parametrize(("question", "keys"), [
    ("Show the top 10 overdue obligations", []),
    ("对比15天预算", []),
    ("Show 3 samples from 2026 for PO-123 SO1234 ITEM-242 UNKNOWN-99999 SKU001 order 10042 #001234",
     ["PO-123", "SO1234", "ITEM-242", "UNKNOWN-99999", "SKU001", "10042", "001234"]),
    ("追踪PO-502的状态", ["PO-502"]),
])
def test_question_keys_distinguish_codes_from_counts_and_durations(question: str, keys: list[str]) -> None:
    assert retrieve.question_keys(question) == keys


@pytest.mark.parametrize("question", [
    "Show median actual against a 15-day budget", "对比 15天 预算", "对比15天预算",
    "Show stage variance for 3D sampling over 10 days",
])
def test_duration_does_not_block_stage_findings(
    ops_db: retrieve.DB, monkeypatch: pytest.MonkeyPatch, question: str,
) -> None:
    item_id = evidence(ops_db, "workspace_doc", "3D sampling took 21 days.")
    finding = retrieve.verified("3D sampling took 21 days.", Said(
        kind="said", evidence_span_id="1", origin="workspace_doc", said_at=AT, quote="3D sampling took 21 days.",
    ), item_id)
    monkeypatch.setattr(retrieve, "stage_findings", lambda *_args, **_kwargs: [
        retrieve.StageFinding(finding, None, Decimal(6)),
    ])

    def unexpected(*_args: Any) -> None:
        pytest.fail("verified structured answers should skip search and reranking")

    result = answer(ops_db, uuid4(), AnswerRequest(question=question), Seat("ops_answer", embed=unexpected))
    assert result.shape == "stage_variance"
    assert [sentence.finding for sentence in result.sentences] == ["3D sampling took 21 days."]


def test_stage_variance_includes_sample_when_concept_approval_has_no_findings(ops_db: retrieve.DB) -> None:
    run = insert_id(ops_db, """
        INSERT INTO ops.calc_run (calc_kind, sql_version, cutoff_at, input_id_digest)
        VALUES ('stage_conformance', 'test', %s, 'test') RETURNING id
    """, AT)
    item = sync_nodes(ops_db, "designflow", [MasterRecord("item", "ITEM-242", "Item 242")])["item", "ITEM-242"]
    for stage, days_lost in (("Sample", 2), ("PPS approval", 4)):
        event, = sync_events(ops_db, "designflow", [
            RecordedEvent(stage, "", AT, item, stage=StageTransition(stage, stage, "started", "all")),
        ])
        ops_db.execute("""
            INSERT INTO ops.finding (calc_run_id, finding_kind, stage_name, sample_size, budget_days,
                                     median_actual_days, total_days_lost, summary, detail_json)
            VALUES (%s, 'stage_overrun_cohort', %s, 1, 5, %s, %s, 'Stage overrun', %s)
        """, (run, stage, 5 + days_lost, days_lost, Jsonb({
            "start_event_ids": [event],
            "coverage": {"start": AT.isoformat(), "end": AT.isoformat(), "complete": True},
        })))

    result = answer(ops_db, uuid4(), AnswerRequest(
        question="Are concept approval or Sample stages exceeding planned stage duration budgets?",
    ))
    assert result.shape == "stage_variance"
    assert result.abstention is None
    sentence, = result.sentences
    assert sentence.finding == "Sample: median 7.00 days against a 5.00-day budget, 2.00 days lost."
    assert isinstance(sentence.citations[0], WorkedOut)


def test_blast_radius_preserves_sales_order_after_repeated_order_lines(ops_db: retrieve.DB) -> None:
    sku = "ITEM-242"
    line_codes = [f"line-{index}" for index in range(61)]
    nodes = sync_nodes(ops_db, "coldlion", [
        MasterRecord("item", sku, sku),
        *(MasterRecord("order_line", code, sku) for code in line_codes),
        MasterRecord("sales_order", "sales-1", "Sales Order 1"),
    ])
    item = nodes["item", sku]
    order = nodes["sales_order", "sales-1"]
    events = sync_events(ops_db, "coldlion", [
        *(RecordedEvent(code, "Order line recorded", AT, nodes["order_line", code]) for code in line_codes),
        RecordedEvent("sales-1", "Sales Order recorded", AT, order),
    ])
    for code, event in zip(line_codes, events[:-1], strict=True):
        record_edge(ops_db, item, "BLOCKS", nodes["order_line", code], deadline_known=False,
                    supports=[SupportRef(code, Citation(event_id=event))])
    # The Sales Order must inherit the receipt from the last, duplicate order line.
    record_edge(ops_db, nodes["order_line", line_codes[-1]], "FULFILLS", order, deadline_known=False,
                supports=[SupportRef("sales-1", Citation(event_id=events[-1]))])
    synthesis_calls: list[str] = []

    def synthesize(question: str, _purpose: Purpose, _candidates: Sequence[Verified]) -> Selection:
        synthesis_calls.append(question)
        return Selection([])

    result = answer(ops_db, uuid4(), AnswerRequest(question=f"What breaks if {sku} slips 3 days?"),
                    Seat("ops_answer", synthesize=synthesize))
    assert result.shape == "blast_radius"
    assert result.abstention is None
    assert [sentence.finding for sentence in result.sentences] == [
        f"{sku} at step 1: deadline not known.",
        "Sales Order 1 at step 2: deadline not known.",
    ]
    assert result.sentences[1].citations[0] != result.sentences[0].citations[0]
    assert [
        (receipt.system, receipt.record_key)
        for receipt in result.sentences[1].citations if isinstance(receipt, Recorded)
    ] == [("ColdLion", line_codes[-1]), ("ColdLion", "sales-1")]
    assert synthesis_calls == []


def test_project_recorded_edges_and_follow_the_work(ops_db: retrieve.DB) -> None:
    # ColdLion order history combines several documents. Link an active recorded line's
    # exact, unique Item code and recorded Sales Order only. A name collision proves no link.
    ids = sync_nodes(ops_db, "designflow", [
        MasterRecord("item", "item-242", "Item 242"),
        MasterRecord("item", "ambiguous-24", "Item A"),
        MasterRecord("production_po", "PO-502", "PO-502"),
        MasterRecord("vendor_factory", "factory-1", "Factory 1"),
        MasterRecord("stage_definition", "sampling", "3D sampling"),
    ])
    sync_nodes(ops_db, "coldlion", [MasterRecord("item", "ambiguous-24", "Item B")])
    orders = sync_nodes(ops_db, "coldlion", [
        MasterRecord("order_line", "line-1", "ITEM-SKU-242"),
        MasterRecord("order_line", "line-2", "AMBIGUOUS-24"),
        MasterRecord("order_line", "line-3", "ITEM-242", active=False),
        MasterRecord("sales_order", "sales-1", "Sales Order 1"),
    ])
    item, po, factory, stage = (
        ids["item", "item-242"], ids["production_po", "PO-502"], ids["vendor_factory", "factory-1"],
        ids["stage_definition", "sampling"],
    )
    line = orders["order_line", "line-1"]
    ambiguous = orders["order_line", "line-2"]
    order = orders["sales_order", "sales-1"]
    po_event, stage_event = sync_events(ops_db, "designflow", [
        RecordedEvent("PO-502", "Production PO recorded", AT, po, related_subjects=((factory, "factory"),)),
        RecordedEvent("s-1", "", AT, item, stage=StageTransition("3D sampling", "a-1", "started", "all")),
    ])
    line_event, ambiguous_event, _ = sync_events(ops_db, "coldlion", [
        RecordedEvent(code, "Sales order receipt", AT, orders["order_line", code],
                      related_subjects=((order, "sales_order"),))
        for code in ("line-1", "line-2", "line-3")
    ])
    ops_db.execute("""
        INSERT INTO ops.identifier (namespace, raw_code, normalized_code, node_id, valid_from)
        VALUES ('fixture.sku', 'ITEM-SKU-242', 'item-sku-242', %s, clock_timestamp())
        """, (item,))
    assert sync_recorded_edges(ops_db) == 7
    assert sync_recorded_edges(ops_db) == 7
    assert ops_db.execute("SELECT count(*) FROM ops.edge").fetchone() == (7,)
    assert set(ops_db.execute("""
        SELECT from_node_id, rel_type, to_node_id, event_id
        FROM ops.edge JOIN ops.edge_support ON edge_id = ops.edge.id
        WHERE status = 'current' AND stance = 'practice' AND NOT deadline_known AND slack_days IS NULL
        """).fetchall()) == {
        (factory, "SUPPLIES", po, po_event), (item, "REQUIRES_STAGE", stage, stage_event),
        (item, "BLOCKS", line, line_event), (line, "FULFILLS", order, line_event),
        (line, "BLOCKS", order, line_event), (ambiguous, "FULFILLS", order, ambiguous_event),
        (ambiguous, "BLOCKS", order, ambiguous_event),
    }
    employee = uuid4()
    traced = answer(ops_db, employee, AnswerRequest(question="追踪 PO-502"))
    assert traced.shape == "trace_work"
    assert [sentence.finding for sentence in traced.sentences] == ["Production PO recorded."]
    impact = answer(ops_db, employee, AnswerRequest(question="What breaks if ITEM-242 slips 3 days?"))
    assert any("Sales Order 1" in sentence.finding for sentence in impact.sentences)

    ops_db.execute("UPDATE ops.event SET record_ref_json = record_ref_json || '{\"active\":false}' WHERE id = %s",
                   (line_event,))
    assert sync_recorded_edges(ops_db) == 4
    assert ops_db.execute("SELECT count(*) FROM ops.edge WHERE status = 'superseded'").fetchone() == (3,)
