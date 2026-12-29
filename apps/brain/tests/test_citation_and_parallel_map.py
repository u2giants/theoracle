"""#768 Step 5.4: final-prompt citation binding and the parallel map step.

Synthetic fixtures only; every model call is a deterministic fake.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from test_answer import (
    _seed_function_chunk,
    _seed_functions,
    _seed_text,
    _wrap,
    answer_env,  # noqa: F401  (pytest fixture)
    fake_answer,
    fake_embeds,
)

from brain.answer import answer as answer_mod
from brain.answer.answer import AnswerCapReached, answer_question
from brain.config import get_settings


def _texts() -> list[str]:
    return [
        (
            f"Procedure step {index}: the licensing desk records the batch total "
            f"and forwards the file for counter-signature on page {index}. "
        )
        * 4
        for index in range(8)
    ]


def test_verbatim_fragment_is_too_short_to_cite() -> None:
    quote = "The repair desk logs each approved change."
    chunk = {
        "id": "chunk",
        "source_id": "source",
        "title": "Repair records",
        "locator": None,
        "text": quote,
    }
    _, citations = answer_mod._finalize_citations(
        "A short excerpt [1]. A complete excerpt [2].",
        [
            {"chunk_id": "chunk", "quote": "The repair desk"},
            {"chunk_id": "chunk", "quote": quote},
        ],
        [chunk],
        prompt_text=quote,
    )
    assert [cite["quote"] for cite in citations] == [quote]


def test_failed_rewrite_moves_topic_to_unknowns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        answer_mod, "_run_checks", lambda *_: ({0: "supported", 1: "not"}, 0)
    )
    monkeypatch.setattr(answer_mod, "_rewrite_sentence", lambda *_: (None, 0))
    result = answer_mod._verify_support(
        {
            "answer_md": "The desk logs changes. [1] Robots approve changes. [2]",
            "citations": [{"quote": "the repair desk logs changes"}, {"quote": "robots"}],
            "unknowns": [],
        },
        get_settings(),
        {},
    )
    assert result["answer_md"] == "The desk logs changes. [1]"
    assert len(result["citations"]) == 1
    assert any("Robots approve changes" in topic for topic in result["unknowns"])


def test_global_citations_bind_to_findings_and_cap_markers(db: Any) -> None:
    sources = [
        _seed_text(db, f"Source evidence {index}.", f"global-{index}")
        for index in range(4)
    ]
    findings = [f"The review desk recorded decision {index}." for index in range(4)]
    evidence = [
        {"text": finding, "source_ids": [source]}
        for source, finding in zip(sources, findings, strict=True)
    ]
    citations = [{"source_id": sources[1], "finding": findings[0]}] + [
        {"source_id": source, "finding": finding}
        for source, finding in zip(sources, findings, strict=True)
    ]
    md, kept = answer_mod._finalize_global(
        "The desk kept records [1][2][3][4][5]. Other details [5].",
        citations,
        evidence,
    )
    assert md == "The desk kept records. [1] [2] [3] Other details. [4]"
    assert [(cite["source_id"], cite["quote"]) for cite in kept] == list(
        zip(sources, findings, strict=True)
    )


def test_abstention_gives_a_next_contact() -> None:
    result = answer_mod._verify_support(
        {
            "answer_md": "The date is Tuesday. (uncited)",
            "citations": [],
            "_abstention": "Ask Jane, who owns scheduling.",
        },
        get_settings(),
        {},
    )
    assert result["answer_md"] == (
        "I couldn't verify an answer. Ask your manager who can confirm it."
    )
    assert result["supported_share"] == 0
    assert "_abstention" not in result


def test_dropped_list_item_leaves_no_dangling_number(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        answer_mod, "_run_checks",
        lambda planned, _: ({index: "supported" for index, *_ in planned}, 0),
    )
    md = answer_mod._renumber("1. Unverified date [1]\n2. Confirmed date [2]", {2: 1})
    result = answer_mod._verify_support(
        {"answer_md": md, "citations": [{"quote": "The schedule confirms the date."}]},
        get_settings(),
        {},
    )
    assert result["answer_md"] == "1. Confirmed date [1]"
    assert result["unknowns"] == ["Could not verify: 1. Unverified date"]


def test_soft_wrap_keeps_qualification_with_citation(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def check(planned, _settings):
        seen.extend(sentence for _, sentence, _ in planned)
        return {index: "supported" for index, *_ in planned}, 0

    monkeypatch.setattr(answer_mod, "_run_checks", check)
    draft = "- For orders above $500,\n  manager approval is required [1].\n- Shipping time"
    result = answer_mod._verify_support(
        {"answer_md": answer_mod._renumber(draft, {1: 1}), "citations": [{"quote": draft}]},
        get_settings(),
        {},
    )
    assert len(seen) == 1 and "For orders above $500," in seen[0]
    assert "manager approval is required" in seen[0]
    assert result["answer_md"] == "- For orders above $500, manager approval is required. [1]"
    assert result["unknowns"] == ["Could not verify: - Shipping time"]


@pytest.mark.parametrize("draft", ["250 [1]", "250 [1]."])
def test_numeric_answers_require_support(monkeypatch: pytest.MonkeyPatch, draft: str) -> None:
    monkeypatch.setattr(
        answer_mod, "_run_checks",
        lambda planned, _: ({index: "supported" for index, *_ in planned}, 0),
    )
    md = answer_mod._renumber(f"{draft}\n\n300", {1: 1})
    result = answer_mod._verify_support(
        {"answer_md": md, "citations": [{"quote": "The order total is 250 units."}]},
        get_settings(),
        {},
    )
    assert result["answer_md"] == draft
    assert result["supported_share"] == 1
    assert result["unknowns"] == ["Could not verify: 300"]
    assert not answer_mod._has_factual_content("1.")
    assert not answer_mod._has_factual_content("[1]")


def test_trimmed_and_compressed_chunks_rejected_from_citations(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    """Only chunks (and text) that reached the final prompt can be cited."""
    monkeypatch.setenv("BRAIN_ANSWER_CONTEXT_TOKENS", "300")
    get_settings.cache_clear()
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    texts = _texts()
    chunk_ids = [
        _seed_function_chunk(db, ids["licensing"], text, f"c{index}")
        for index, text in enumerate(texts)
    ]

    # A "compressor" that cuts each passage just before " and forwards".
    def lossy(passages: list[str], *_args: Any) -> str:
        return "\n\n".join(p.split(" and forwards", 1)[0] for p in passages)

    monkeypatch.setattr(answer_mod, "COMPRESS_MIN_TOKENS", 0)
    monkeypatch.setattr(answer_mod, "_compress_passages", lossy)
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    citations: list[dict[str, Any]] = []
    for chunk_id, text in zip(chunk_ids, texts, strict=True):
        citations.append({"chunk_id": chunk_id, "quote": text[:40]})
    # Compressed away: in every stored chunk, but cut from the prompt.
    for chunk_id, text in zip(chunk_ids, texts, strict=True):
        citations.append({"chunk_id": chunk_id, "quote": text[60:110]})
    fake.override = {
        "answer_md": " ".join(
            f"Claim {n} [{n}]." for n in range(1, len(citations) + 1)
        ),
        "citations": citations,
    }
    result = answer_question("How does the licensing desk record batches?", "auto", [])
    prompt = fake.prompts[-1]
    shown = {
        cid
        for cid, text in zip(chunk_ids, texts, strict=True)
        if text[:40] in prompt and text[60:110] not in prompt
    }
    assert shown and len(shown) < len(chunk_ids)  # the budget really trimmed
    cited = [item["chunk_id"] for item in result["citations"]]
    assert set(cited) == shown  # trimmed chunks never cited
    assert all(len(item["quote"]) == 40 for item in result["citations"])
    assert any("Claim" in topic for topic in result["unknowns"])


def test_trimmed_chunk_never_falls_back_to_source_citation(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    """Adversarial: a dropped chunk citation carrying its source id stays dropped."""
    monkeypatch.setenv("BRAIN_ANSWER_CONTEXT_TOKENS", "300")
    get_settings.cache_clear()
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    texts = _texts()
    chunk_ids = [
        # Distinct similarity so the last chunk is reliably the one trimmed
        # (equal scores tie-break on random chunk ids since #1141).
        _seed_function_chunk(db, ids["licensing"], text, f"d{index}", 0.05 * index)
        for index, text in enumerate(texts)
    ]
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    rows = {
        str(r[0]): str(r[1])
        for r in db.execute(
            "SELECT id::text, source_id::text FROM cmap.chunk"
        ).fetchall()
    }
    fake.override = {
        "answer_md": "Claim [1].",
        "citations": [
            {
                "chunk_id": chunk_ids[-1],
                "source_id": rows[chunk_ids[-1]],
                "quote": texts[-1][:40],
            }
        ],
    }
    result = answer_question("How does the licensing desk record batches?", "auto", [])
    assert texts[-1][:40] not in fake.prompts[-1]
    assert result["citations"] == []


def _reports(count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": f"r{index}",
            "level": 1,
            "title": f"Report {index}",
            "summary": f"Summary {index}",
            "findings": [
                {
                    "kind": "fact",
                    "text": f"finding {index}",
                    "source_ids": [f"s{index}"],
                }
            ],
            "function_id": None,
        }
        for index in range(count)
    ]


def test_parallel_map_points_merges_usage_validates_batch_sources_and_preserves_ties(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batches run at once; usage merges; foreign sources drop; ties stay ordered."""
    lock = threading.Lock()
    active = {"now": 0, "peak": 0}
    lenses: list[str | None] = []

    def fake_post(messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
            lenses.append(answer_mod._LENS.get())
        time.sleep(0.05)
        present = [
            int(line.split("Report ", 1)[1])
            for line in prompt.splitlines()
            if line.startswith("## Report ")
        ]
        first = present[0]
        points = [
            # Equal relevance everywhere: order must be batch asc, point asc.
            {
                "text": f"finding {first}",
                "source_ids": [f"s{first}", "s-foreign"],
                "relevance": 5,
            },
            {"text": f"finding {present[-1]}", "source_ids": [f"s{present[-1]}"], "relevance": 5},
        ]
        if first == 10:
            points.append({"text": "finding 12", "source_ids": ["s12"], "relevance": 9})
            points.append({"text": "finding 11", "source_ids": ["s12"], "relevance": 7})
            points.append({"text": "stolen", "source_ids": ["s12"], "relevance": 7})
        with lock:
            active["now"] -= 1
        return _wrap({"points": points})

    monkeypatch.setattr(answer_mod, "_post_chat", fake_post)
    token = answer_mod._LENS.set("finance")
    try:
        usage: dict[str, int] = {"frontier_calls": 1, "frontier_tokens": 7}
        points = answer_mod._map_points("Q?", _reports(35), get_settings(), usage)
    finally:
        answer_mod._LENS.reset(token)
    assert active["peak"] > 1  # really parallel
    assert active["peak"] <= answer_mod.MAP_WORKERS
    assert lenses == ["finance"] * 4  # context (lens) reaches every worker
    assert usage == {"frontier_calls": 5, "frontier_tokens": 7 + 4 * 50}
    texts = [point["text"] for point in points]
    assert texts == [
        "finding 12",
        "finding 0",
        "finding 9",
        "finding 10",
        "finding 19",
        "finding 20",
        "finding 29",
        "finding 30",
        "finding 34",
    ]
    by_text = {point["text"]: point for point in points}
    assert by_text["finding 0"]["source_ids"] == ["s0"]  # s-foreign dropped
    assert all("_order" not in point for point in points)


def test_parallel_map_respects_frontier_cap_before_calling(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parallel batches cannot overrun BRAIN_MAX_FRONTIER_CALLS_PER_JOB."""
    calls: list[int] = []
    monkeypatch.setattr(
        answer_mod, "_post_chat", lambda *_a: calls.append(1) or _wrap({"points": []})
    )
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "3")
    get_settings.cache_clear()
    with pytest.raises(AnswerCapReached):
        answer_mod._map_points("Q?", _reports(35), get_settings(), {})
    assert calls == []


def test_abstained_flag_prepends_gap_and_contact_even_with_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        answer_mod, "_run_checks", lambda *_: ({0: "supported"}, 0)
    )
    result = answer_mod._verify_support(
        {
            "answer_md": "The workflow covers sheet creation steps. [1]",
            "citations": [{"quote": "The workflow covers sheet creation steps in DesignFlow."}],
            "unknowns": ["No end-to-end duration recorded"],
            "_abstained": True,
            "_abstention": "The documents do not state the end-to-end duration; ask IT & Systems.",
        },
        get_settings(),
        {},
    )
    assert result["answer_md"].startswith(
        "I couldn't verify a complete answer. Ask your manager who can confirm "
        "the remaining details."
    )
    assert "[1]" in result["answer_md"]
    assert len(result["citations"]) == 1
    assert "_abstained" not in result
    assert result["supported_share"] == pytest.approx(0.3333)


def test_global_answer_includes_and_verifies_map_wide_passages(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    fake_embeds(monkeypatch, {})
    source_id = _seed_text(
        db,
        "Product cost and wholesale price are agreed before the purchase order is cut.",
        "business-process",
    )
    old_passage = "Product cost and wholesale price were set after the purchase order."
    old_source = _seed_text(db, old_passage, "superseded-business-process")
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'admin', now())",
        (source_id, old_source),
    )
    db.commit()
    chunk_id = str(
        db.execute(
            "SELECT id::text FROM cmap.chunk WHERE source_id = %s",
            (source_id,),
        ).fetchone()[0]
    )
    fake = fake_answer(monkeypatch)
    fake.override = {
        "answer_md": "Product cost and wholesale price are agreed before the purchase order [1].",
        "citations": [
            {
                "chunk_id": chunk_id,
                "quote": "Product cost and wholesale price are agreed before the purchase order is cut.",
            }
        ],
        "unknowns": [],
    }
    result = answer_question("How do product cost and wholesale price move?", "global", [])
    assert result["mode_used"] == "global"
    assert "PASSAGES (verbatim source text" in fake.prompts[-1]
    assert old_passage not in fake.prompts[-1]
    assert len(result["citations"]) == 1
    assert result["citations"][0]["chunk_id"] == chunk_id
    assert result["supported_share"] == pytest.approx(1.0)


def test_company_wide_only_routing_searches_all_functions(
    answer_env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    db.execute(
        "INSERT INTO cmap.function (key, name, active) VALUES ('executive-company-wide', 'Executive/Company-wide', true)"
    )
    db.commit()
    _seed_function_chunk(
        db,
        ids["licensing"],
        "Packaging SOP files are saved under the shared server packaging folder.",
        "pkg-sop",
    )
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "executive-company-wide", "weight": 0.9}]
    result = answer_question("How do packaging files get saved?", "local", [])
    assert [f["key"] for f in result["functions_consulted"]] == ["executive-company-wide"]
    assert "shared server packaging folder" in fake.prompts[-1]


def test_finalize_citations_batches_source_lookups_and_skips_pool_for_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from contextlib import contextmanager

    # 1. Chunk-only citations must not check out a pool connection or query DB.
    def fail_pool() -> Any:
        raise AssertionError("get_pool() must not be called for chunk-only citations")

    monkeypatch.setattr(answer_mod, "get_pool", fail_pool)
    quote = "The licensing team reviews each artwork submission before printing."
    md, kept = answer_mod._finalize_citations(
        "The licensing team reviews artwork [1].",
        [{"chunk_id": "chunk-1", "quote": quote}],
        [
            {
                "id": "chunk-1",
                "source_id": "src-1",
                "title": "Artwork SOP",
                "locator": {"page": 1},
                "text": quote,
            }
        ],
        prompt_text=quote,
    )
    assert md == "The licensing team reviews artwork. [1]"
    assert kept == [
        {
            "source_id": "src-1",
            "title": "Artwork SOP",
            "chunk_id": "chunk-1",
            "quote": quote,
            "locator": {"page": 1},
        }
    ]

    # 2. Source-level citations batch all visible source lookups into 1 SQL query.
    source_ids = [str(uuid.UUID(int=i + 1)) for i in range(10)]
    hidden_id = str(uuid.UUID(int=999))
    findings = [
        f"Policy rule {i}: records are retained for inspection." for i in range(10)
    ]
    evidence = [
        {"text": finding, "source_ids": [sid]}
        for sid, finding in zip(source_ids, findings, strict=True)
    ]
    evidence.append(
        {"text": "Restricted policy rule hidden from user.", "source_ids": [hidden_id]}
    )
    evidence.append(
        {"text": "Non-UUID citation text should be dropped.", "source_ids": ["REPORTS"]}
    )

    raw_citations = (
        [{"source_id": source_ids[0], "finding": findings[0]}]
        + [{"source_id": hidden_id, "finding": "Restricted policy rule hidden from user."}]
        + [{"source_id": "REPORTS", "finding": "Non-UUID citation text should be dropped."}]
        + [
            {"source_id": sid, "finding": finding}
            for sid, finding in zip(source_ids[1:], findings[1:], strict=True)
        ]
    )
    draft_sentences = " ".join(
        f"Claim {i} [{i + 1}]." for i in range(len(raw_citations))
    )

    executed: list[tuple[str, Any]] = []
    checkouts = {"count": 0}

    class _FakeCursor:
        def __init__(self, rows: list[tuple[str, str]]) -> None:
            self._rows = rows

        def fetchall(self) -> list[tuple[str, str]]:
            return self._rows

    class _FakeConn:
        def execute(self, sql: str, params: Any = None) -> _FakeCursor:
            executed.append((sql, params))
            return _FakeCursor(
                [(sid, f"Source Title {idx}") for idx, sid in enumerate(source_ids)]
            )

    class _FakePool:
        @contextmanager
        def connection(self) -> Any:
            checkouts["count"] += 1
            yield _FakeConn()

    monkeypatch.setattr(answer_mod, "get_pool", lambda: _FakePool())

    batched_md, batched_kept = answer_mod._finalize_citations(
        draft_sentences,
        raw_citations,
        [],
        evidence,
        employee_id=None,
        bind_findings=True,
    )
    assert checkouts["count"] == 1
    assert len(executed) == 1
    sql, params = executed[0]
    assert "ANY(%s::uuid[])" in sql
    assert params[0] == [source_ids[0], hidden_id, *source_ids[1:]]
    assert [(item["source_id"], item["title"], item["quote"]) for item in batched_kept] == [
        (sid, f"Source Title {idx}", finding)
        for idx, (sid, finding) in enumerate(zip(source_ids, findings, strict=True))
    ]
    assert "[1]" in batched_md
    assert "[10]" in batched_md
    assert "[11]" not in batched_md
    assert "[12]" not in batched_md

