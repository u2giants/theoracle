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
    assert "(uncited)" in result["answer_md"]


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
                "text": f"p{first}-a",
                "source_ids": [f"s{first}", "s-foreign"],
                "relevance": 5,
            },
            {"text": f"p{first}-b", "source_ids": [f"s{present[-1]}"], "relevance": 5},
        ]
        if first == 10:
            points.append({"text": "top", "source_ids": ["s12"], "relevance": 9})
            points.append({"text": "stolen", "source_ids": ["s0"], "relevance": 7})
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
        "top",
        "stolen",
        "p0-a",
        "p0-b",
        "p10-a",
        "p10-b",
        "p20-a",
        "p20-b",
        "p30-a",
        "p30-b",
    ]
    by_text = {point["text"]: point for point in points}
    assert by_text["p0-a"]["source_ids"] == ["s0"]  # s-foreign dropped
    assert by_text["stolen"]["source_ids"] == []  # s0 was not in batch 2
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
