"""Hybrid retrieval regressions with no database or model calls."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from psycopg.errors import QueryCanceled, UndefinedColumn

from brain.answer import answer, lexical
from brain.config import Settings


def test_english_query_keeps_content_verbs() -> None:
    assert (
        lexical.english_query("Who gives the final sign-off?") == "gives | final | sign"
    )
    assert lexical.english_query("Show me who can make & give | approvals") == (
        "show | make | give | approvals"
    )
    assert lexical.english_query("& |") is None


def test_lexical_database_failure_preserves_other_arm(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = (
        1.0,
        "chunk",
        "source",
        "title",
        None,
        "text",
        False,
        None,
        None,
        None,
        "full",
        None,
        "text",
        0,
    )
    conn = Mock()
    conn.execute.side_effect = [
        Mock(),  # SET LOCAL statement_timeout
        UndefinedColumn("private query detail"),
        Mock(),
        Mock(**{"fetchall.return_value": [row]}),
        Mock(),  # statement_timeout reset
    ]

    conn.transaction.return_value = nullcontext()

    hits, fired = answer._lexical_arms(
        conn, "Show PO-123", "false", "", [], vec="[1.0]"
    )

    assert [hit["id"] for hit in hits] == ["chunk"]
    assert fired == ["lexical_simple"]
    assert conn.transaction.call_count == 2
    assert "lexical_en failed (UndefinedColumn, SQLSTATE 42703)" in caplog.text
    assert "private query detail" not in caplog.text


def test_hybrid_budget_caps_shown_records_and_binds_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def chunk(chunk_id: str, text: str, **labels: object) -> dict:
        return {
            "id": chunk_id,
            "source_id": chunk_id,
            "title": chunk_id,
            "locator": None,
            "text": text,
            "rag_only": True,
            **labels,
        }

    oversized = chunk("large", "oversized " * 300)
    records = [chunk(f"r{i}", f"Shipment record number {i} was dispatched today.") for i in range(5)]
    neighbour = chunk("adjacent", "A neighboring approval.", neighbor_of="r0")
    raw_citations = [
        {"chunk_id": item["id"], "quote": item["text"]}
        for item in [*records, neighbour]
    ] + [{"chunk_id": "r0", "quote": answer._passage_text(records[0])}]
    ask = Mock(
        return_value={
            "answer_md": " ".join(f"Claim [{i}]." for i in range(1, 8)),
            "citations": raw_citations,
        }
    )
    select_chunks = Mock(return_value=[oversized, *records])
    stubs = {
        "get_pool": lambda: SimpleNamespace(connection=lambda: nullcontext(None)),
        "embed_texts": lambda *_: [[1.0]],
        "_select_entities": lambda *_: [],
        "_select_chunks": select_chunks,
        "_expand_parent_threads": lambda *_: [neighbour],
        "_quotes_for": lambda *_: [],
        "disagreement_lines": lambda *_, **__: [],
        "_function_report_items": lambda *_, **__: ([], [], []),
        "_flow_items": lambda *_: [],
        "_select_decisions": lambda *_: ([], []),
        "_tokens": lambda text: len(text.split()),
        "_ask": ask,
        "_mark_disputed": lambda *_: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(answer, name, stub)

    result = answer._local_answer(
        "What happened?",
        [],
        SimpleNamespace(brain_answer_context_tokens=150),
        {},
        mode_used="hybrid",
        with_company_report=True,
    )

    prompt = ask.call_args.args[0]
    assert select_chunks.call_args.kwargs["nodes"] == []
    assert result["context_tokens"] <= 150
    assert prompt.count(answer.OPERATIONAL_PREFIX) == 5
    assert "oversized" not in prompt
    assert "A neighboring approval." not in prompt
    assert [cite["quote"] for cite in result["citations"]] == [
        item["text"] for item in records
    ]


def test_the_passage_search_starts_before_the_entity_step_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1920: the searches that need only the question do not wait for entities."""
    searching = threading.Event()
    seen: list[bool] = []

    def beside(graph: Any, *_: Any) -> list[Any]:
        searching.set()
        graph.result(timeout=10)
        return []

    def entities(*_: Any) -> list[Any]:
        seen.append(searching.wait(timeout=5))
        return []

    stubs = {
        "get_pool": lambda: SimpleNamespace(connection=lambda: nullcontext(None)),
        "embed_texts": lambda *_: [[1.0]],
        "_second_connection_free": lambda: True,
        "_search_beside": beside,
        "_select_entities": entities,
        "_expand_parent_threads": lambda *_: [],
        "_quotes_for": lambda *_: [],
        "disagreement_lines": lambda *_, **__: [],
        "_function_report_items": lambda *_, **__: ([], [], []),
        "_flow_items": lambda *_: [],
        "_select_decisions": lambda *_: ([], []),
        "_ask": lambda *_, **__: {"answer_md": "", "citations": []},
        "_mark_disputed": lambda *_: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(answer, name, stub)

    answer._local_answer(
        "What happened?",
        [],
        SimpleNamespace(brain_answer_context_tokens=150),
        {},
    )

    assert seen == [True]


def test_exact_code_operational_record_leads() -> None:
    """#768: an operational record titled with the question's exact code leads."""
    items = [{"id": f"p{i}", "title": "Process walkthrough"} for i in range(20)]
    items += [
        {"id": "other", "title": "ABC12XY02 Other mat", "rag_only": True},
        {"id": "hit", "title": "ABC12XY05 Synthetic mat 18x30", "rag_only": True},
    ]
    out = answer._promote_exact_code_records("Sample field on ABC12XY05?", items)
    assert [i["id"] for i in out] == ["hit"] + [
        i["id"] for i in items if i["id"] != "hit"
    ]
    # No code, no title match, or only a substring: order is unchanged.
    for question in ("How do samples work?", "Status of ZZZ999?", "ABC12XY0?"):
        assert answer._promote_exact_code_records(question, items) == items
    # At most OPERATIONAL_CAP records move ahead of the process sources.
    many = [{"id": "p", "title": "Process"}] + [
        {"id": f"r{i}", "title": f"Q1Z{i} mat", "rag_only": True} for i in range(9)
    ]
    question = " ".join(f"Q1Z{i}" for i in range(9))
    out = answer._promote_exact_code_records(question, many)
    assert out[answer.OPERATIONAL_CAP]["id"] == "p"


def test_promotion_compares_complete_codes() -> None:
    process = {"id": "policy", "title": "Purchase order policy"}
    revisions = [
        {"id": suffix, "title": f"PO-123{suffix}", "rag_only": True}
        for suffix in ("-REV2", "_REV3", "/REV4", ".REV5", "#REV6")
    ]
    exact = {"id": "exact", "title": "Order (po-123).", "rag_only": True}

    assert answer._promote_exact_code_records(
        "What shipped on PO-123?", [process, *revisions, exact]
    ) == [exact, process, *revisions]


@pytest.mark.parametrize("qualifier", ["2026", "12.5", "2026-01-15"])
def test_numeric_terms_do_not_promote_operational_records(qualifier: str) -> None:
    items = [
        {"id": "policy", "title": "Sample approval policy"},
        {"id": "record", "title": f"Sample log {qualifier}", "rag_only": True},
    ]
    question = f"What was the sample approval policy in {qualifier}?"
    assert answer._promote_exact_code_records(question, items) == items


def test_targeted_exact_code_reaches_prompt_under_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = {
        "id": "policy",
        "source_id": "policy",
        "title": "Purchase order policy",
        "text": "Process evidence explains standard purchasing procedures.",
    }
    record = {
        "id": "order",
        "source_id": "order",
        "title": "Order PO-123",
        "text": "Exact order shipped.",
        "rag_only": True,
        "operational": True,
    }
    other_process = {**process, "id": "other-policy", "source_id": "other-policy"}
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = []
    ask = Mock(return_value={})
    targeted_lookup = Mock(return_value=([], [record]))
    stubs = {
        "get_pool": lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
        "embed_texts": lambda *_: [[1.0]],
        "_select_entities": lambda *_: [],
        "_lexical_arms": lambda *_, **__: ([process, other_process], ["lexical_en"]),
        "_named_document_hits": lambda *_, **__: [],
        "_matching_rules": lambda *_: [],
        "_select_operational": targeted_lookup,
        "apply_learning_tiebreaker": lambda _, hits, **__: hits,
        "_expand_parent_threads": lambda *_: [],
        "_quotes_for": lambda *_: [],
        "disagreement_lines": lambda *_, **__: [],
        "_function_report_items": lambda *_, **__: ([], [], []),
        "item_trace_items": lambda *_: ([], []),
        "_flow_items": lambda *_: [],
        "_select_decisions": lambda *_: ([], []),
        "_tokens": lambda text: len(text.split()),
        "_ask": ask,
        "_mark_disputed": lambda *_: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(answer, name, stub)

    # Two graph headers and one passage each carry three tokens of overhead.
    ceiling = 9 + answer._tokens(answer._render_graph([], [])) + max(
        answer._tokens(answer._passage_text(chunk)) for chunk in (process, record)
    )
    result = answer._local_answer(
        "What shipped on PO-123?",
        [],
        SimpleNamespace(brain_answer_context_tokens=ceiling),
        {},
    )

    targeted_lookup.assert_called_once()
    assert result["context_tokens"] <= ceiling
    prompt = ask.call_args.args[0]
    assert record["text"] in prompt
    assert process["text"] not in prompt


def test_targeted_sales_order_record_outranks_primary_emails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emails = [f"email-{index}" for index in range(10)]
    rule = {
        "scope_kind": "concept",
        "scope_key": "sales order",
        "authoritative_origin": "order_history",
        "weight_multiplier": 8.0,
    }

    def row(chunk_id: str, origin: str, tier: str) -> tuple:
        return (
            chunk_id, chunk_id, chunk_id, None, "shipped", False,
            None, None, None, tier, origin, "text", 0,
        )

    order = row("erp", "order_history", "rag_only")
    competitors = [row(f"chat-{i}", "teams_chat", "rag_only") for i in range(10)]
    process = [row(email, "email", "full") for email in emails]

    def execute(sql: str, params: list | None = None) -> Mock:
        if "c.embedding <=>" in sql and "ts_rank_cd" not in sql:
            # #1920: rules are read by their sources and compared one by one.
            by_key = "s.origin = 'business_rules'" in sql
            order_by = "distance" if by_key else "c.embedding <=> %s::vector"
            assert f"ORDER BY {order_by} LIMIT %s" in sql
            assert sql.count("%s") == len(params)
            # The order is already present in the primary vector arm.
            rows = [(*order, 0.0)] if "s.ingest_tier = 'rag_only'" not in sql else []
            if "lower(btrim(s.origin)) = %s" in sql:
                assert "order_history" in params
                rows = [(*order, 0.0)]
            elif "s.ingest_tier = 'rag_only'" in sql:
                rows = [(*hit, 0.0) for hit in competitors[:params[-1]]]
        elif "ts_rank_cd" in sql:
            assert sql.count("%s") == len(params)
            if "lower(btrim(s.origin)) = %s" in sql:
                assert "order_history" in params
                candidates = [order]
            elif "s.ingest_tier = 'rag_only'" in sql:
                candidates = [*competitors, order]
                assert params[-1] == lexical.LEXICAL_TOP_N
            else:
                candidates = process
            rows = [(1.0, *hit) for hit in candidates[:params[-1]]]
        else:
            rows = []
        return Mock(**{"fetchall.return_value": rows})

    conn = SimpleNamespace(execute=execute, transaction=nullcontext)
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(answer, "_named_document_hits", lambda *_, **__: [])
    monkeypatch.setattr(answer, "_matching_rules", lambda *_: [rule])
    monkeypatch.setattr(answer, "apply_learning_tiebreaker", lambda _, hits, **kw: hits)

    strategies: list[str] = []
    hits = answer._select_chunks(
        [1.0],
        [],
        question="What shipped on sales order SO-9001?",
        strategies=strategies,
    )

    assert hits[0]["id"] == "erp"
    assert hits[0]["rule_backed"]
    assert hits[0]["operational"]
    assert hits[0]["arms"] == ["vector", "lexical"]
    assert [hit["id"] for hit in hits[1:] if not hit["rag_only"]] == emails
    assert {"chat-5", "chat-9"} <= {hit["id"] for hit in hits}
    assert "rag_only_lookup" in strategies

    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    rendered, _, _ = answer._assemble_context(
        [("passages", [hit["id"] for hit in hits], "\n\n".join)], ceiling=4
    )
    assert rendered["passages"] == "erp"


def test_lexical_arms_defaults_to_non_rag_only_and_length_normalized() -> None:
    """#768: primary lexical queries exclude rag_only and normalize by chunk length."""
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = []


    answer._lexical_arms(conn, "approval workflow", "false", "", [], vec="[1.0]")
    default_sql = conn.execute.call_args_list[-2].args[0]
    assert "s.ingest_tier != 'rag_only'" in default_sql
    assert "ts_rank_cd(c.fts_en, q.query, 1)" in default_sql

    conn.execute.reset_mock()
    answer._lexical_arms(
        conn,
        "approval workflow",
        "false",
        "",
        [],
        extra_where=" AND s.ingest_tier = 'rag_only'",
        vec="[1.0]",
    )
    op_sql = conn.execute.call_args_list[-2].args[0]
    assert "s.ingest_tier = 'rag_only'" in op_sql
    assert "!= 'rag_only'" not in op_sql


@pytest.mark.parametrize(
    "with_rule", [True, False], ids=["authority-rule", "thread-neighbor"]
)
def test_operational_evidence_reaches_prompt_without_code(
    monkeypatch: pytest.MonkeyPatch,
    with_rule: bool,
) -> None:
    process_hits = [
        {
            "id": f"email-{index}",
            "source_id": f"email-{index}",
            "title": "Shipping policy thread",
            "origin": "email",
            "text": "Process evidence describes the shipping policy.",
        }
        for index in range(2 if with_rule else 1)
    ]
    neighbours = []
    if not with_rule:
        neighbours.append({
            **process_hits[0],
            "id": "adjacent",
            "neighbor_of": "email-0",
            "text": "The adjacent email discusses shipment timing.",
        })
    erp = {
        "id": "erp",
        "source_id": "erp",
        "title": "Order history",
        "origin": "order_history",
        "rag_only": True,
        "text": "ERP shipment history. " * 25,
    }
    rule = {
        "scope_kind": "concept",
        "scope_key": "sales order",
        "authoritative_origin": "order_history",
        "weight_multiplier": 8.0,
    }
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(
        answer,
        "_lexical_arms",
        lambda *_, **kwargs: (
            [erp] if kwargs.get("extra_where") else process_hits,
            ["lexical_en"],
        ),
    )
    monkeypatch.setattr(answer, "_named_document_hits", lambda *_, **__: [])
    monkeypatch.setattr(answer, "_matching_rules", lambda *_: [rule] if with_rule else [])
    monkeypatch.setattr(answer, "apply_learning_tiebreaker", lambda _, hits, **kw: hits)

    ask = Mock(return_value={})
    stubs = {
        "embed_texts": lambda *_: [[1.0]],
        "_select_entities": lambda *_: [],
        "_expand_parent_threads": lambda *_: neighbours,
        "_quotes_for": lambda *_: [],
        "disagreement_lines": lambda *_, **__: [],
        "_function_report_items": lambda *_, **__: ([], [], []),
        "item_trace_items": lambda *_: ([], []),
        "_flow_items": lambda *_: [],
        "_select_decisions": lambda *_: ([], []),
        "_origin_passage_ids": lambda *_, **__: None,
        "_tokens": lambda text: len(text.split()),
        "_ask": ask,
        "_mark_disputed": lambda *_: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(answer, name, stub)

    # The ERP passage exceeds the operational token cap but fits the prompt.
    result = answer._local_answer(
        "Which shipment rule applies to customer orders?",
        [],
        SimpleNamespace(brain_answer_context_tokens=200),
        {},
    )

    trace = result["_trace"]
    assert "rag_only_lookup" in trace["strategies_fired"]
    prompt = ask.call_args.args[0]
    assert erp["text"].strip() in prompt
    if with_rule:
        assert trace["candidates_retrieved"][0]["id"] == "erp"
    else:
        assert neighbours[0]["text"] in prompt


def test_route_functions_tie_breaks_by_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: equal routing weights break deterministically by function key."""
    functions = [
        {"id": "2", "key": "sampling", "name": "Sampling", "description": "Samples"},
        {"id": "1", "key": "licensing", "name": "Licensing", "description": "Licenses"},
        {"id": "3", "key": "it-systems", "name": "IT", "description": "Systems"},
        {"id": "4", "key": "finance", "name": "Finance", "description": "Money"},
    ]
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(answer, "load_functions", lambda _c: functions)
    monkeypatch.setattr(answer, "_route_functions_via_decision", lambda *_a: None)
    monkeypatch.setattr(answer, "build_function_prompt", lambda *_a: "prompt")
    monkeypatch.setattr(
        answer,
        "_ask",
        lambda *_a: {
            "functions": [
                {"key": "sampling", "weight": 0.6},
                {"key": "licensing", "weight": 0.6},
                {"key": "it-systems", "weight": 0.6},
            ]
        },
    )

    routed = answer._route_functions("How do approvals work?", [], Settings(), {})
    assert [item["key"] for item in routed] == ["it-systems", "licensing", "sampling"]


def test_open_corpus_vector_excludes_rag_only_only_for_question_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: hybrid questions exclude rag_only on open-corpus vector; vector-only keeps it."""
    def _run_select(question: str | None) -> list[tuple[str, int]]:
        conn = Mock()
        conn.transaction.return_value = nullcontext()
        conn.execute.return_value.fetchall.return_value = []
        monkeypatch.setattr(
            answer,
            "get_pool",
            lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
        )
        monkeypatch.setattr(answer, "_lexical_arms", lambda *_, **__: ([], []))
        monkeypatch.setattr(answer, "_named_document_hits", lambda *_, **__: [])
        monkeypatch.setattr(answer, "_matching_rules", lambda *_: [])
        monkeypatch.setattr(answer, "_select_operational", lambda *_, **__: ([], []))
        monkeypatch.setattr(answer, "apply_learning_tiebreaker", lambda _, hits, **kw: hits)
        answer._select_chunks([1.0], [], question=question)
        return [
            (call.args[0], call.args[1][-1])
            for call in conn.execute.call_args_list
            if "WHERE c.embedding IS NOT NULL" in call.args[0]
        ]

    # Only the open-corpus query (told apart by its limit) carries the filter.
    q_sqls = _run_select("How do licensing approvals work?")
    filtered = [limit for sql, limit in q_sqls if "AND s.ingest_tier != 'rag_only'" in sql]
    assert filtered == [answer.CHUNKS_UNRESTRICTED]
    assert len(q_sqls) > 1

    v_sqls = _run_select(None)
    assert v_sqls and all("!= 'rag_only'" not in sql for sql, _ in v_sqls)


def test_sources_stay_interleaved_after_a_learning_boost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1121, #1208: a boosted re-sort cannot hand the first places to one source."""
    from brain.learnings import rerank

    def row(chunk_id: str, source_id: str, distance: float) -> tuple:
        return (
            chunk_id, source_id, source_id, None, "approval steps", False,
            None, None, None, "full", "email", "text", 0, distance,
        )

    found = [row(f"a{n}", "A", 0.1 + n / 100) for n in range(4)] + [row("b0", "B", 0.2)]

    def execute(sql: str, params: list | None = None) -> Mock:
        rows = found if "AND s.ingest_tier != 'rag_only'" in sql else []
        return Mock(**{"fetchall.return_value": rows})

    conn = SimpleNamespace(execute=execute, transaction=nullcontext)
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(answer, "_lexical_arms", lambda *_, **__: ([], []))
    monkeypatch.setattr(answer, "_named_document_hits", lambda *_, **__: [])
    monkeypatch.setattr(answer, "_matching_rules", lambda *_: [])
    monkeypatch.setattr(answer, "_select_operational", lambda *_, **__: ([], []))
    monkeypatch.setattr(
        answer,
        "apply_learning_tiebreaker",
        lambda _, hits, **__: rerank(hits, {"a1": 0.15}),
    )
    hits = answer._select_chunks([1.0], [], question="How do approvals work?")
    assert [hit["id"] for hit in hits] == ["a1", "b0", "a0", "a2", "a3"]


def test_a_boost_never_moves_ordinary_evidence_ahead_of_authoritative() -> None:
    """#2033: spreading sources again keeps each group's positions."""
    from brain.learnings import authority_group, rerank

    def hit(chunk_id: str, source_id: str, score: float, **extra: object) -> dict:
        return {"id": chunk_id, "source_id": source_id, "score": score, **extra}

    ranked = [
        hit("gold1", "G", 0.9, authority_tier="gold"),
        hit("gold2", "G", 0.8, authority_tier="gold"),
        hit("a0", "A", 0.7),
        hit("a1", "A", 0.69),
        hit("b0", "B", 0.6),
        hit("old", "C", 0.5, superseded=True),
    ]
    spread = answer._diversify_groups(rerank(ranked, {"a1": 0.15}))
    assert [item["id"] for item in spread] == ["gold1", "gold2", "a1", "b0", "a0", "old"]
    assert [authority_group(item) for item in spread] == [
        authority_group(item) for item in ranked
    ]


def test_a_boost_never_moves_a_routine_record_ahead_of_a_rule_backed_one() -> None:
    """#2033: a business rule lifts its records out of the routine tier."""
    from brain.learnings import rerank

    def hit(chunk_id: str, score: float, **extra: object) -> dict:
        return {"id": chunk_id, "source_id": chunk_id, "score": score, "rag_only": True, **extra}

    ranked = [hit("erp", 0.9, rule_backed=True), hit("chat1", 0.85), hit("chat2", 0.84)]
    boosted = rerank(ranked, {"chat2": 0.15})
    assert [item["id"] for item in boosted] == ["erp", "chat2", "chat1"]
    assert answer._diversify_groups(boosted) == boosted


def test_diversify_by_source_interleaves_round_robin() -> None:
    """#768: distinct sources lead round-robin before any source claims extra slots."""
    items = [
        {"id": "A1", "source_id": "A"},
        {"id": "A2", "source_id": "A"},
        {"id": "A3", "source_id": "A"},
        {"id": "A4", "source_id": "A"},
        {"id": "B1", "source_id": "B"},
        {"id": "B2", "source_id": "B"},
        {"id": "C1", "source_id": "C"},
    ]
    out = answer._diversify_by_source(items, max_per_source=3)
    assert [item["id"] for item in out] == ["A1", "B1", "C1", "A2", "B2", "A3", "A4"]


def test_function_assign_build_prompt_includes_aliases() -> None:
    """#768: build_prompt serializes non-empty aliases and omits blank ones."""
    from brain.function_assign import build_prompt  # noqa: PLC0415

    prompt = build_prompt(
        "Sample routing check",
        [
            {
                "key": "licensing",
                "name": "Licensing",
                "description": "Brand deals",
                "aliases": [" Brand Licensing ", "", "  "],
            },
            {
                "key": "it-systems",
                "name": "IT & Systems",
                "description": "Tools",
                "aliases": ["", "   "],
            },
        ],
    )
    assert '"aliases": ["Brand Licensing"]' in prompt
    assert prompt.count('"aliases"') == 1


def test_function_scoped_authority_rule_does_not_flood_general_process_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: function-scoped rules stay passive on general process queries; concept rules stay targeted."""
    process_hits = [
        {"id": f"doc-{index}", "source_id": f"doc-{index}", "origin": None}
        for index in range(3)
    ]
    fn_rule = {
        "scope_kind": "function",
        "scope_key": "licensing",
        "authoritative_origin": "designflow_plm",
        "weight_multiplier": 3.0,
    }
    concept_rule = {
        "scope_kind": "concept",
        "scope_key": "sales order",
        "authoritative_origin": "order_history",
        "weight_multiplier": 8.0,
    }
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(
        answer, "_lexical_arms", lambda *_, **__: (process_hits, ["lexical_en"])
    )
    monkeypatch.setattr(answer, "_named_document_hits", lambda *_, **__: [])
    monkeypatch.setattr(answer, "apply_learning_tiebreaker", lambda _, hits, **kw: hits)

    op_calls: list[tuple[list[str], bool]] = []
    real_select_op = answer._select_operational

    def _fake_op(_q, _vec, _fids, _hist, origins, _conn, *, include_general=True, **_):
        op_calls.append((list(origins), include_general))
        return [], []

    monkeypatch.setattr(answer, "_select_operational", _fake_op)
    monkeypatch.setattr(answer, "_matching_rules", lambda *_: [fn_rule])
    answer._select_chunks(
        [1.0], [], question="What do buyers and licensors disagree on about approvals?"
    )
    assert op_calls == []

    monkeypatch.setattr(answer, "_matching_rules", lambda *_: [fn_rule, concept_rule])
    answer._select_chunks(
        [1.0], [], question="Which shipment rule applies to customer orders?"
    )
    assert op_calls == [(["order_history"], False)]

    # Verify _select_operational itself caps designated origin lexical search at OPERATIONAL_CAP
    # and skips origin=None when include_general=False.
    lex_calls: list[tuple[str | None, int | None]] = []

    def _rec_lex(_c, _q, _s, _w, _p, *, extra_where="", limit=None, **_):
        lex_calls.append((extra_where, limit))
        return [], []

    monkeypatch.setattr(answer, "_lexical_arms", _rec_lex)
    monkeypatch.setattr(answer, "_select_operational", real_select_op)
    monkeypatch.setattr(answer, "_origin_passage_ids", lambda *_, **__: None)
    answer._select_operational(
        "Which shipment rule applies?",
        "[1.0]",
        None,
        False,
        ["order_history"],
        conn,
        include_general=False,
    )
    assert lex_calls == [
        (
            " AND s.ingest_tier = 'rag_only' AND lower(btrim(s.origin)) = %s",
            answer.OPERATIONAL_CAP,
        )
    ]


def test_route_functions_uses_decision_classifier_and_scales_multi_function_weights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: decision routing scales multi-function softmax weights and falls back to _ask."""
    functions = [
        {"id": "1", "key": "licensing", "name": "Licensing", "description": "Deals"},
        {"id": "2", "key": "it-systems", "name": "IT", "description": "Systems"},
        {"id": "3", "key": "sampling", "name": "Sampling", "description": "Samples"},
    ]
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(answer, "load_functions", lambda _c: functions)

    # 2-way split (0.26, 0.24) scales to (0.52, 0.48)
    monkeypatch.setattr(
        answer,
        "_route_functions_via_decision",
        lambda *_a: ({"licensing": 0.26, "it-systems": 0.24, "sampling": 0.05}, "liquid"),
    )
    routed_two = answer._route_functions(
        "Who owns portal setup?", [], SimpleNamespace(brain_decision_function_threshold=0.2), {}
    )
    assert [(r["key"], r["weight"]) for r in routed_two] == [
        ("licensing", 0.52),
        ("it-systems", 0.48),
    ]

    monkeypatch.setattr(
        answer,
        "_route_functions_via_decision",
        lambda *_a: ({"sampling": 0.50, "licensing": 0.36, "it-systems": 0.14}, "liquid"),
    )
    routed_three = answer._route_functions(
        "Which teams are involved?", [], SimpleNamespace(brain_decision_function_threshold=0.1), {}
    )
    assert [(r["key"], r["weight"]) for r in routed_three] == [
        ("sampling", 1.0),
        ("licensing", 0.72),
        ("it-systems", 0.28),
    ]

    # Single pick stays unscaled (0.25 * 1 == 0.25 -> hybrid)
    monkeypatch.setattr(
        answer,
        "_route_functions_via_decision",
        lambda *_a: ({"licensing": 0.25, "it-systems": 0.1}, "liquid"),
    )
    routed_one = answer._route_functions(
        "Who approves?", [], SimpleNamespace(brain_decision_function_threshold=0.2), {}
    )
    assert [(r["key"], r["weight"]) for r in routed_one] == [("licensing", 0.25)]

    # None from decision falls back to _ask
    monkeypatch.setattr(answer, "_route_functions_via_decision", lambda *_a: None)
    monkeypatch.setattr(answer, "build_function_prompt", lambda *_a: "prompt")
    monkeypatch.setattr(
        answer, "_ask", lambda *_a: {"functions": [{"key": "sampling", "weight": 0.8}]}
    )
    routed_fb = answer._route_functions("How do samples work?", [], SimpleNamespace(), {})
    assert [(r["key"], r["weight"]) for r in routed_fb] == [("sampling", 0.8)]


def test_company_wide_decision_uses_global_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import function_assign

    monkeypatch.setattr(
        answer, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(Mock()))
    )
    monkeypatch.setattr(
        answer, "load_functions", lambda _conn: [{"key": "licensing", "id": "1"}]
    )
    monkeypatch.setattr(function_assign, "decisions_available", lambda _settings: True)
    monkeypatch.setattr(function_assign, "decision_model", lambda _settings: "liquid")

    def decide(_passage, questions, **_kwargs):
        criteria = questions["primary_function"]["criteria"]
        assert set(criteria) == {"licensing", "__company_wide__"}
        return {
            "answers": {
                "primary_function": {
                    "probabilities": {"__company_wide__": 0.6, "licensing": 0.4}
                }
            }
        }

    monkeypatch.setattr(function_assign, "post_decision", decide)
    global_answer = Mock(return_value={"mode_used": "global"})
    monkeypatch.setattr(answer, "_global_answer", global_answer)
    monkeypatch.setattr(answer, "_verify_support", lambda result, *_args: result)

    question = "What are our biggest company-wide bottlenecks?"
    settings = SimpleNamespace()
    usage = {}
    assert answer._answer_core(question, "auto", [], settings, usage, "executive") == {
        "mode_used": "global"
    }
    global_answer.assert_called_once_with(question, [], settings, usage)


def test_assemble_context_item_token_cap_protects_process_passages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: oversized rag_only chunks cannot starve process passages in budget."""
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    giant_rag = " ".join(["erp"] * 40)
    small_rag = " ".join(["log"] * 10)
    proc_1 = " ".join(["policy"] * 12)
    proc_2 = " ".join(["rule"] * 12)
    passages = [giant_rag, small_rag, proc_1, proc_2]
    rendered, total, kept = answer._assemble_context(
        [("passages", passages, "\n\n".join)],
        ceiling=120,
        item_cap=("passages", {0, 1}, answer.OPERATIONAL_CAP),
        item_token_cap=("passages", {0, 1}, 25),
    )
    assert total <= 120
    # giant_rag (cost 43 > 25) is skipped without burning item_cap, small_rag (13) fits, both process survive.
    assert kept[0] == [1, 2, 3]
    assert "policy" in rendered["passages"] and "rule" in rendered["passages"]


def test_evidence_reserve_share_gives_passages_at_least_40_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#768: summaries/graph/quotes cannot squeeze passages below 40% of ceiling."""
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    passage_share = answer.EVIDENCE_RESERVE_SHARE * (1 - answer.QUOTE_RESERVE_SHARE)
    assert passage_share >= 0.40
    ceiling = 1000
    summary_items = [" ".join(["summary"] * 100) for _ in range(10)]
    quote_items = ['{"q": "' + " ".join(["quote"] * 40) + '"}' for _ in range(10)]
    passage_items = [" ".join(["passage"] * 90) for _ in range(6)]
    rendered, total, kept = answer._assemble_context(
        [
            ("function_reports", summary_items, "\n".join),
            ("quotes", quote_items, lambda items: "[" + ",".join(items) + "]"),
            ("passages", passage_items, "\n\n".join),
        ],
        ceiling=ceiling,
        group_cap=({"function_reports"}, int(ceiling * (1 - answer.EVIDENCE_RESERVE_SHARE))),
        tier_caps={"quotes": int(ceiling * answer.EVIDENCE_RESERVE_SHARE * answer.QUOTE_RESERVE_SHARE)},
    )
    assert total <= ceiling
    assert len(kept[2]) >= 4
    assert answer._tokens(rendered["passages"]) >= 360



@pytest.mark.parametrize("operational_lookup,expected_records", [(True, 5), (False, 1)])
def test_global_budget_caps_operational_passages(
    monkeypatch: pytest.MonkeyPatch, operational_lookup: bool, expected_records: int
) -> None:
    records = [
        {
            "id": f"record-{i}",
            "source_id": f"source-{i}",
            "title": "Record",
            "text": " ".join(["record"] * 15),
            "rag_only": True,
        }
        for i in range(8)
    ]
    process = {
        "id": "process",
        "source_id": "process-source",
        "title": "Process",
        "text": "Purchase approval requires sign-off.",
    }

    def select_chunks(*_args, retrieval):
        retrieval.is_operational_lookup = operational_lookup
        return [*records[:-1], process]

    ask = Mock(return_value={})
    stubs = {
        "get_pool": lambda: SimpleNamespace(connection=lambda: nullcontext(None)),
        "_load_reports": lambda *_: [],
        "disagreement_evidence": lambda *_, **__: [],
        "embed_texts": lambda *_: [[1.0]],
        "_select_chunks": select_chunks,
        "_expand_parent_threads": lambda *_: [records[-1]],
        "_quotes_for": lambda *_: [],
        "_tokens": lambda text: len(text.split()),
        "_ask": ask,
        "_mark_disputed": lambda *_: None,
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(answer, name, stub)

    settings = SimpleNamespace(brain_answer_context_tokens=400)
    answer._global_answer("What happened?", [], settings, {})

    prompt = ask.call_args.args[0]
    assert prompt.count(answer.OPERATIONAL_PREFIX) == expected_records
    assert process["text"] in prompt


def test_lens_prior_scopes_reports_without_scoping_passages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    licensing = {"id": "licensing-id", "key": "licensing", "name": "Licensing"}
    logistics = {"id": "logistics-id", "key": "logistics", "name": "Logistics"}
    local_answer = Mock(return_value={})
    pool = SimpleNamespace(connection=lambda: nullcontext(None))
    monkeypatch.setattr(answer, "get_pool", lambda: pool)
    monkeypatch.setattr(answer, "load_functions", lambda _: [licensing, logistics])
    monkeypatch.setattr(
        answer, "_route_functions", lambda *_: [dict(logistics, weight=0.3)]
    )
    monkeypatch.setattr(answer, "_local_answer", local_answer)
    monkeypatch.setattr(answer, "_verify_support", lambda result, *_: result)

    result = answer._answer_core(
        "Where is it stuck?", "auto", [], Settings(), {}, "licensing"
    )

    assert result["lens_trace"]["prior_applied"] is True
    kwargs = local_answer.call_args.kwargs
    assert kwargs["prioritized_report_ids"] == ["licensing-id", "logistics-id"]
    assert kwargs["function_ids"] is None
    assert kwargs["with_company_report"] is True


def test_slow_passage_search_keeps_what_other_searches_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1920: one cancelled statement used to discard every passage found."""
    row = (
        "policy", "policy", "title", None, "approved first", False,
        None, None, None, "full", "business_rules", "text", 0, 0.1,
    )

    def execute(sql: str, params: list | None = None) -> Mock:
        if "s.origin = 'business_rules'" in sql and "ts_rank_cd" not in sql:
            if "AND s.origin = 'business_rules'" in sql:
                return Mock(**{"fetchall.return_value": [row]})
        if "ORDER BY c.embedding" in sql and "ts_rank_cd" not in sql:
            raise QueryCanceled("canceling statement due to statement timeout")
        return Mock(**{"fetchall.return_value": []})

    conn = SimpleNamespace(execute=execute, transaction=nullcontext)
    monkeypatch.setattr(
        answer,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(answer, "_configure_hnsw_scan", lambda _: None)
    monkeypatch.setattr(answer, "_matching_rules", lambda *_: [])

    strategies: list[str] = []
    hits = answer._select_chunks([1.0], [], strategies=strategies)

    assert [hit["id"] for hit in hits] == ["policy"]
    assert "skipped_passages_open_timeout" in strategies


def test_each_code_is_searched_on_its_own() -> None:
    """#1920: a common date must not crowd an exact order number out."""
    assert lexical.simple_queries("Status of PO-4471 on 2026-12-01?") == [
        ("plainto_tsquery('simple', %s)", ["po-4471"]),
        ("plainto_tsquery('simple', %s)", ["2026-12-01"]),
    ]
    assert lexical.simple_queries("who approves artwork") == []


def test_search_past_its_deadline_is_not_started() -> None:
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    strategies: list[str] = []

    assert (
        answer._bounded_rows(
            conn, "named_document", "SELECT 1", [], deadline=0.0, strategies=strategies
        )
        == []
    )
    conn.execute.assert_not_called()
    assert strategies == ["skipped_named_document_timeout"]


def test_word_search_ranks_a_bounded_pool_inside_the_scope() -> None:
    """#1920: ranking every match of a common word ran past a minute."""
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = []

    answer._lexical_arms(
        conn, "customer order", "false", " AND scope_marker", [], vec="[1.0]"
    )

    sql, params = next(
        call.args for call in conn.execute.call_args_list if "WITH near" in call.args[0]
    )
    pool = sql.split("SELECT ts_rank_cd")[0]
    assert "scope_marker" in pool
    assert "ORDER BY c.embedding <=> %s::vector LIMIT %s" in pool
    assert answer.LEXICAL_CANDIDATE_POOL in params
    assert sql.count("%s") == len(params)


@pytest.mark.parametrize("build", [answer._local_answer, answer._global_answer])
def test_off_mode_keeps_employee_dispute_warnings(monkeypatch: pytest.MonkeyPatch, build: Any) -> None:
    text = "The warehouse lead checks every sample."
    chunks = [{"id": "c", "source_id": "s", "title": "Procedure", "text": text}]
    quotes = [{"chunk_id": "c", "quote": text}]
    ask = Mock(return_value={"answer_md": "", "citations": []})
    for name, stub in {
        "get_pool": lambda: SimpleNamespace(connection=lambda: nullcontext(None)),
        "embed_texts": lambda *_: [[1.0]],
        "_select_chunks": lambda *a, **kw: chunks,
        "_expand_parent_threads": lambda *_: [],
        "_quotes_for": lambda *a, **kw: quotes,
        "_global_passages": lambda *_: (chunks, quotes, []),
        "_measured_items": lambda *_: ([], []),
        "_exception_rollup_lines": lambda *_: [],
        "disputed_statements": lambda conn, ids: {"c": [text]},
        "_ask": ask,
    }.items():
        monkeypatch.setattr(answer, name, stub)

    build("Who checks the sample?", [], Settings(brain_answer_map_mode="off"), {})
    assert answer.DISPUTED_NOTE in ask.call_args.args[0]
    assert quotes[0]["note"] == answer.DISPUTED_NOTE
