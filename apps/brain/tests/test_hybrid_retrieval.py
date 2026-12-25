"""Hybrid lexical + vector retrieval (#768 Step 5.1).

Synthetic fixtures only. Embeddings are pinned with ``_direction`` so the
cosine to the question is exactly ``cos(theta)``; a theta of 1.4 puts a chunk
far below the 0.25 similarity floor, so only the lexical arm can find it.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

import pytest
from test_answer import (
    _direction,
    _seed_functions,
    answer_env,  # noqa: F401,F811 — fixture
    fake_answer,
    fake_embeds,
)

from brain.answer import answer as answer_mod
from brain.answer import lexical
from brain.answer.answer import answer_question
from brain.embed import vector_literal

FAR = 1.4  # cos(1.4) ≈ 0.17 < SIMILARITY_FLOOR


def _source(
    db: Any,
    tag: str,
    *,
    kind: str = "text",
    origin: str | None = None,
    tier: str = "full",
    authority: str = "standard",
) -> str:
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state, "
        "origin, ingest_tier, map_eligible, authority_tier) "
        "VALUES (%s, %s, %s, %s, 10, 'read', %s, %s, %s, %s) RETURNING id::text",
        (
            kind,
            f"synthetic {tag}",
            f"test/hybrid-{tag}.txt",
            hashlib.sha256(tag.encode()).hexdigest(),
            origin,
            tier,
            tier == "full",
            authority,
        ),
    ).fetchone()
    db.commit()
    return str(row[0])


def _chunk(
    db: Any,
    source_id: str,
    text: str,
    *,
    ordinal: int = 0,
    theta: float = 0.0,
    function_id: str | None = None,
    weight: float = 0.9,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count, embedding) "
        "VALUES (%s, %s, '{}'::jsonb, %s, 10, %s::vector) RETURNING id::text",
        (source_id, ordinal, text, vector_literal(_direction(theta))),
    ).fetchone()
    chunk_id = str(row[0])
    if function_id is not None:
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, %s, 'auto')",
            (chunk_id, function_id, weight),
        )
    db.commit()
    return chunk_id


def _q() -> list[float]:
    return _direction(0.0)


# ---------------------------------------------------------------- query build


def test_long_question_still_gets_lexical_hits(db: Any) -> None:
    """An OR query: one matching word in a long question is enough."""
    ids = _seed_functions(db)
    src = _source(db, "long")
    target = _chunk(
        db,
        src,
        "Countersignature happens in the licensing portal.",
        theta=FAR,
        function_id=ids["licensing"],
    )
    question = (
        "Could you please explain to me in detail who exactly handles the "
        "countersignature step for our seasonal programs this year and why?"
    )
    assert lexical.english_query(question) is not None
    strategies: list[str] = []
    hits = answer_mod._select_chunks(
        _q(), [], False, [ids["licensing"]], question, strategies
    )
    assert [hit["id"] for hit in hits] == [target]
    assert "lexical_en" in strategies


def test_code_token_matched_on_simple_config_inside_long_question(db: Any) -> None:
    """A PO number buried in a long question matches the ``simple`` column."""
    ids = _seed_functions(db)
    src = _source(db, "code")
    target = _chunk(
        db,
        src,
        "Shipment for PO-4471 left the warehouse on Tuesday.",
        theta=FAR,
        function_id=ids["logistics"],
    )
    assert lexical.code_tokens("Where is po-4471 now?") == ["po-4471"]
    strategies: list[str] = []
    hits = answer_mod._select_chunks(
        _q(),
        [],
        False,
        [ids["logistics"]],
        "I keep hearing different stories, so where did the container for "
        "PO-4471 actually end up after it was released by the factory?",
        strategies,
    )
    assert target in [hit["id"] for hit in hits]
    assert "lexical_simple" in strategies


def test_lexical_arm_excludes_long_rag_only_from_process_top_n(db: Any) -> None:
    """#768: long rag_only chunks cannot crowd a process chunk out of lexical top-N."""
    ids = _seed_functions(db)
    for index in range(12):
        _chunk(
            db,
            _source(db, f"rag-{index}", origin="email", tier="rag_only"),
            (" ".join(["packaging"] * 120)) + f" thread note {index}.",
            theta=FAR,
            function_id=ids["licensing"],
        )
    process_chunk = _chunk(
        db,
        _source(db, "proc-sop", tier="full"),
        "Standard packaging SOP specifies carton seal.",
        theta=FAR,
        function_id=ids["licensing"],
    )
    hits = answer_mod._select_chunks(
        _q(),
        [],
        False,
        [ids["licensing"]],
        "What is the packaging SOP carton seal?",
    )
    assert process_chunk in [hit["id"] for hit in hits]


# ------------------------------------------------------------ the named gate


def test_exact_sku_code_found_by_lexical_when_cosine_low(db: Any) -> None:
    """A SKU chunk below the cosine floor survives fusion via its lexical hit."""
    ids = _seed_functions(db)
    src = _source(db, "sku")
    sku_chunk = _chunk(
        db,
        src,
        "SKU VDC83DYMM14 is a retail routine replenishment item.",
        theta=FAR,
        function_id=ids["licensing"],
    )
    near = _chunk(
        db,
        _source(db, "near"),
        "General product catalogue overview.",
        theta=0.1,
        function_id=ids["licensing"],
    )
    vector_only = answer_mod._select_chunks(_q(), [], False, [ids["licensing"]])
    assert sku_chunk not in [hit["id"] for hit in vector_only]
    hits = answer_mod._select_chunks(
        _q(), [], False, [ids["licensing"]], "What is VDC83DYMM14?"
    )
    found = {hit["id"]: hit for hit in hits}
    assert sku_chunk in found and near in found
    assert found[sku_chunk]["arms"] == ["lexical"]


def test_rrf_respects_function_scope_and_supersession(db: Any) -> None:
    """Lexical hits obey the function scope, weight floor, supersession and retraction."""
    ids = _seed_functions(db)
    word = "zebrastripe"
    in_scope = _chunk(
        db,
        _source(db, "in"),
        f"The {word} label is approved.",
        theta=FAR,
        function_id=ids["licensing"],
    )
    _chunk(
        db,
        _source(db, "other"),
        f"The {word} pallet is shipped.",
        theta=FAR,
        function_id=ids["logistics"],
    )
    _chunk(
        db,
        _source(db, "weak"),
        f"The {word} weak link.",
        theta=FAR,
        function_id=ids["licensing"],
        weight=0.1,
    )
    old_src = _source(db, "old")
    _chunk(
        db, old_src, f"The {word} old rule.", theta=FAR, function_id=ids["licensing"]
    )
    new_src = _source(db, "new")
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'admin', now())",
        (new_src, old_src),
    )
    gone = _source(db, "gone")
    _chunk(
        db, gone, f"The {word} retracted note.", theta=FAR, function_id=ids["licensing"]
    )
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    db.commit()
    hits = answer_mod._select_chunks(
        _q(), [], False, [ids["licensing"]], f"Tell me about {word}"
    )
    assert [hit["id"] for hit in hits] == [in_scope]
    history = answer_mod._select_chunks(
        _q(), [], True, [ids["licensing"]], f"Tell me about {word}"
    )
    assert len(history) == 2  # superseded comes back only for history; retracted never
    # RRF: a chunk found by both arms outranks one found by only one arm.
    both = _chunk(
        db,
        _source(db, "both"),
        f"The {word} rule in full.",
        theta=0.0,
        function_id=ids["licensing"],
    )
    vec_only = _chunk(
        db,
        _source(db, "veconly"),
        "Unrelated near text.",
        theta=0.05,
        function_id=ids["licensing"],
    )
    fused = answer_mod._select_chunks(
        _q(), [], False, [ids["licensing"]], f"Tell me about {word}"
    )
    order = [hit["id"] for hit in fused]
    assert order.index(both) < order.index(vec_only)
    assert lexical.rrf([1, 1]) == pytest.approx(2 / 61)


def test_vector_rank_is_similarity_not_arm_order(db: Any) -> None:
    """#768 Q4: a closer open-corpus chunk outranks a farther edge-source chunk.

    The edge-source arm runs before the open-corpus arm; its hits must not
    take the better vector ranks just because their query ran first.
    """
    edge_src = _source(db, "edge")
    edge = _chunk(db, edge_src, "Farther graph-linked passage.", theta=0.9)
    near = _chunk(db, _source(db, "open"), "Closer open-corpus passage.", theta=0.2)
    fused = answer_mod._select_chunks(_q(), [edge_src], False, None, "zzqxv")
    order = [hit["id"] for hit in fused]
    assert order.index(near) < order.index(edge)


def test_parent_thread_expansion_preserves_adjacent_caveat(db: Any) -> None:
    """The next message in a Teams thread (a caveat) is pulled in with provenance."""
    src = _source(db, "thread", kind="transcript", origin="teams_chat", tier="rag_only")
    first = _chunk(db, src, "Ship the samples on Friday.", ordinal=0)
    hit = _chunk(db, src, "Approved to ship the Ross samples.", ordinal=1)
    caveat = _chunk(
        db, src, "But only after the licensor signs the label proof.", ordinal=2
    )
    other = _source(db, "doc")
    _chunk(db, other, "Policy doc paragraph two.", ordinal=1)
    chunks = answer_mod._select_chunks(_q(), [], False, None)
    hit_row = next(c for c in chunks if c["id"] == hit)
    with answer_mod.get_pool().connection() as conn:
        out = answer_mod._expand_parent_threads([hit_row], conn, reserve_tokens=1000)
    by_id = {item["id"]: item for item in out}
    assert set(by_id) == {first, caveat}
    assert by_id[caveat]["source_id"] == src
    assert by_id[caveat]["neighbor_of"] == hit
    assert by_id[caveat]["rag_only"] is True
    with answer_mod.get_pool().connection() as conn:
        assert (
            answer_mod._expand_parent_threads([hit_row], conn, reserve_tokens=0) == []
        )
        # Budget: neighbours cost at most 25% of the reserve.
        tight = answer_mod._expand_parent_threads([hit_row], conn, reserve_tokens=60)
    assert sum(answer_mod._tokens(i["text"]) + 3 for i in tight) <= 15
    # A non-thread document never expands.
    doc_row = {
        "id": "x",
        "source_id": other,
        "ordinal": 0,
        "origin": None,
        "kind": "text",
    }
    with answer_mod.get_pool().connection() as conn:
        assert answer_mod._expand_parent_threads([doc_row], conn, 1000) == []


def test_rag_only_tagged_and_never_overrides_authoritative_policy(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    """Operational records are capped at 5, tagged, and ranked after process rules."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    policy = _chunk(
        db,
        _source(db, "policy", authority="authoritative"),
        "Every PO-9001 style order needs licensor sign-off before shipping.",
        theta=0.3,
        function_id=ids["licensing"],
    )
    records = []
    for index in range(7):
        src = _source(db, f"op{index}", origin="email", tier="rag_only")
        records.append(
            _chunk(
                db,
                src,
                f"Email {index}: PO-9001 shipped without sign-off.",
                theta=0.0,
                function_id=ids["licensing"],
            )
        )
    assert answer_mod._is_operational_lookup("Status of PO-9001?", 5)
    assert answer_mod._is_operational_lookup("Who approves labels?", 1)
    assert not answer_mod._is_operational_lookup("Who approves labels?", 2)
    fused = answer_mod._select_chunks(
        _q(), [], False, [ids["licensing"]], "Status of PO-9001?"
    )
    assert fused[0]["id"] == policy  # rag_only never outranks a process source
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    answer_question("What is the status of PO-9001?", "auto", [])
    prompt = fake.prompts[-1]
    assert prompt.count(answer_mod.OPERATIONAL_PREFIX) >= 1
    tagged = [
        line for line in prompt.split("\n\n") if "shipped without sign-off" in line
    ]
    assert tagged and all(answer_mod.OPERATIONAL_PREFIX in line for line in tagged)
    assert "sign-off before shipping" in prompt
    assert len(tagged) <= answer_mod.OPERATIONAL_CAP


def test_cjk_simple_fts_matches_entity_and_chunk(db: Any) -> None:
    """Chinese text is matched on the ``simple`` columns (chunks and entity names)."""
    src = _source(db, "cjk")
    target = _chunk(db, src, "授权审批由法务部负责签字。", theta=FAR)
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
        "mention_count, source_count, embedding) VALUES ('Process', '授权审批', '', 1, 1, %s::vector) "
        "RETURNING id::text",
        (vector_literal(_direction(FAR)),),
    ).fetchone()
    entity_id = str(row[0])
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
        "VALUES (%s, 'Process', '授权审批', '授权审批', '授权审批由法务部负责签字。', %s)",
        (target, entity_id),
    )
    db.commit()
    question = "授权审批谁负责？"
    strategies: list[str] = []
    hits = answer_mod._select_chunks(_q(), [], False, None, question, strategies)
    assert target in [hit["id"] for hit in hits]
    assert "lexical_simple" in strategies
    entities = answer_mod._select_entities(question, _q(), False, None, strategies)
    assert entity_id in [item["id"] for item in entities]
    assert "entity_lexical" in strategies


def _titled_source(db: Any, title: str, origin: str | None) -> str:
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state, "
        "origin, ingest_tier, map_eligible, authority_tier) "
        "VALUES ('pdf', %s, %s, %s, 10, 'read', %s, 'full', true, 'standard') "
        "RETURNING id::text",
        (title, f"test/{title}", hashlib.sha256(title.encode()).hexdigest(), origin),
    ).fetchone()
    db.commit()
    return str(row[0])


def test_named_document_joins_candidates_below_both_cutoffs(db: Any) -> None:
    """#768: a question naming an uploaded document retrieves it even when its
    text is far below the cosine floor and shares no word with the question.
    A thread with a matching subject does not; the routed-function scope holds.
    """
    ids = _seed_functions(db)
    sop = _titled_source(db, "1791309313471-SOP_Packaging_creating___saving.pdf", None)
    sop_chunk = _chunk(
        db,
        sop,
        "Save the master file in the shared drive.",
        theta=FAR,
        function_id=ids["licensing"],
    )
    scoped_out = _chunk(db, sop, "Pallet labels go on two sides.", ordinal=1, theta=FAR)
    thread = _titled_source(db, "RE: packaging SOP question", "email")
    thread_chunk = _chunk(db, thread, "Thanks, will check tomorrow.", theta=FAR)
    other = _titled_source(db, "Unrelated_handbook.pdf", None)
    other_chunk = _chunk(db, other, "Holiday calendar for the office.", theta=FAR)
    for index in range(6):
        competitor = _titled_source(db, f"Safety SOP {index}.pdf", None)
        _chunk(
            db,
            competitor,
            "Wear protective equipment.",
            theta=1.35,  # Closer than the named SOP, but still below the vector floor.
            function_id=ids["licensing"],
        )
    question = "How does the packaging SOP compare with actual practice?"
    strategies: list[str] = []
    hits = answer_mod._select_chunks(
        _q(), [], False, [ids["licensing"]], question, strategies
    )
    found = {hit["id"]: hit for hit in hits}
    assert sop_chunk in found
    assert "named_document" in found[sop_chunk]["arms"]
    assert "named_document" in strategies
    assert thread_chunk not in found
    assert other_chunk not in found
    assert scoped_out not in found


def test_named_document_skips_superseded_upload(db: Any) -> None:
    """A superseded upload stays out of current answers through the named arm."""
    old = _titled_source(db, "Pop_Creations_Flow.png", None)
    old_chunk = _chunk(db, old, "Old lane layout.", theta=FAR)
    new = _titled_source(db, "Flow chart full reading", None)
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'admin', now())",
        (new, old),
    )
    db.commit()
    hits = answer_mod._select_chunks(_q(), [], False, None, "What does the flow show?")
    assert old_chunk not in [hit["id"] for hit in hits]


def test_answer_trace_records_kept_and_dropped_items(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
) -> None:
    """One trace row per answer: strategies, kept and dropped items, no text."""
    monkeypatch.setenv("BRAIN_ANSWER_CONTEXT_TOKENS", "300")
    from brain.config import get_settings

    get_settings.cache_clear()
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    for index in range(8):
        _chunk(
            db,
            _source(db, f"budget{index}"),
            (
                f"Procedure step {index}: the licensing desk records the batch "
                f"total and forwards the file for counter-signature. "
            )
            * 4,
            theta=0.05 * index,
            function_id=ids["licensing"],
        )
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    db.execute(
        "INSERT INTO cmap.company_constitution (version, body_md, token_count, active) "
        "VALUES (3, 'POP licenses and makes decor.', 6, true)"
    )
    db.commit()
    real_framing = answer_mod.framing_block

    def framing_then_edit(text: str = "") -> str:
        block = real_framing(text)
        # An admin saves version 4 while the answer is still being written.
        db.execute("UPDATE cmap.company_constitution SET active = false")
        db.execute(
            "INSERT INTO cmap.company_constitution (version, body_md, token_count, active) "
            "VALUES (4, 'Edited.', 1, true) ON CONFLICT DO NOTHING"
        )
        db.commit()
        return block

    monkeypatch.setattr(answer_mod, "framing_block", framing_then_edit)
    question = "How does the licensing desk record batches?"
    result = answer_mod.answer_question(
        question, "auto", [], surface="eval", employee_id=None
    )
    answer_mod.flush_traces()
    assert "vector" in result["strategies_fired"]
    assert "lexical_en" in result["strategies_fired"]
    row = db.execute(
        "SELECT surface, question_hash, candidates_retrieved, items_kept_in_budget, "
        "items_dropped_by_budget, context_tokens, strategies_fired, "
        "constitution_version FROM cmap.answer_trace WHERE id = %s",
        (result["trace_id"],),
    ).fetchone()
    assert row is not None
    surface, qhash, candidates, kept, dropped, tokens, fired, constitution = row
    assert constitution == 3  # the one in the prompt, not the one active now
    assert surface == "eval"
    assert qhash == hashlib.sha256(question.encode()).hexdigest()
    assert len(candidates) == 8
    assert kept and dropped
    assert len(kept) + len(dropped) == len(candidates)
    assert tokens == result["context_tokens"] <= 300
    assert list(fired) == result["strategies_fired"]
    blob = str(candidates) + str(kept) + str(dropped)
    assert "Procedure step" not in blob and question not in blob
    listing = client.get("/answer/traces", headers=admin_headers).json()["traces"]
    assert listing[0]["id"] == result["trace_id"]
    assert listing[0]["kept_count"] == len(kept)
    detail = client.get(f"/answer/traces/{result['trace_id']}", headers=admin_headers)
    assert detail.json()["items_dropped_by_budget"] == dropped


def test_trace_names_no_constitution_when_no_prompt_ran(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """An answer given without a framed prompt does not claim a version."""
    db.execute(
        "INSERT INTO cmap.company_constitution (version, body_md, token_count, active) "
        "VALUES (3, 'POP licenses and makes decor.', 6, true)"
    )
    db.commit()
    monkeypatch.setattr(
        answer_mod, "_answer_core", lambda *_args, **_kw: {"mode_used": "local"}
    )
    result = answer_mod.answer_question("Anything?", surface="eval")
    answer_mod.flush_traces()
    assert db.execute(
        "SELECT constitution_version FROM cmap.answer_trace WHERE id = %s",
        (result["trace_id"],),
    ).fetchone() == (None,)


@pytest.mark.parametrize("hard_delete", [False, True])
def test_a_withdrawal_keeps_who_asked_and_clears_the_titles(
    client: Any, admin_headers: dict[str, str], db: Any, hard_delete: bool
) -> None:
    """#2428: the person, the time and the ids stay, for a late write as well."""
    from brain.intake.retract import retract_or_delete_source_data

    gone, open_one = _source(db, "Secret title"), _source(db, "Other title")
    db.commit()
    person = str(uuid.uuid4())

    def row(sources: list[str]) -> dict[str, Any]:
        items = [
            {"id": f"c{i}", "kind": "chunk", "source_id": sid, "title": "Secret title", "note": "x"}
            for i, sid in enumerate(sources)
        ]
        return {
            "id": str(uuid.uuid4()), "surface": "web", "employee_id": person,
            "question_hash": "h", "mode_used": "local", "lens": None,
            "functions_consulted": [], "strategies_fired": ["vector"],
            "candidates_retrieved": items, "items_kept_in_budget": items[:1],
            "items_dropped_by_budget": [], "context_tokens": 1, "supported_share": None,
            "latency_ms": 1, "source_ids": sources, "constitution_version": None,
        }

    before, late, untouched = row([gone, open_one]), row([gone, open_one]), row([open_one])
    answer_mod._write_trace(before)
    answer_mod._write_trace(untouched)
    asked_at = db.execute(
        "SELECT created_at FROM cmap.answer_trace WHERE id = %s", (before["id"],)
    ).fetchone()[0]
    retract_or_delete_source_data(db, [gone], hard_delete=hard_delete)
    db.commit()
    answer_mod._write_trace(late)

    if hard_delete:
        assert db.execute("SELECT id::text FROM cmap.answer_trace").fetchall() == [
            (untouched["id"],)
        ]
        return
    for trace in (before, late):
        shown = client.get(f"/answer/traces/{trace['id']}", headers=admin_headers).json()
        assert shown["employee_id"] == person and shown["text_cleared_at"]
        assert shown["candidates_retrieved"] == [
            {"id": "c0", "kind": "chunk", "source_id": gone},
            {"id": "c1", "kind": "chunk", "source_id": open_one},
        ]
        assert [item["id"] for item in shown["items_kept_in_budget"]] == ["c0"]
        assert shown["items_dropped_by_budget"] == []
    assert db.execute(
        "SELECT created_at, source_ids::text[] FROM cmap.answer_trace WHERE id = %s",
        (before["id"],),
    ).fetchone() == (asked_at, [gone, open_one])
    shown = client.get(f"/answer/traces/{untouched['id']}", headers=admin_headers).json()
    assert shown["text_cleared_at"] is None
    assert shown["candidates_retrieved"][0]["title"] == "Secret title"


def test_trace_write_failure_never_fails_answer(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    """A broken trace insert is logged and the answer still returns."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    _chunk(
        db, _source(db, "t"), "The licensing desk signs.", function_id=ids["licensing"]
    )
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(answer_mod, "get_pool", _boom, raising=True)
    monkeypatch.setattr(
        answer_mod,
        "_answer_question_inner",
        lambda *a, **k: {
            "answer_md": "ok",
            "mode_used": "local",
            "context_tokens": 0,
        },
    )
    result = answer_mod.answer_question("Who signs?", "auto", [])
    answer_mod.flush_traces()
    assert result["answer_md"] == "ok" and result["trace_id"]
