"""Exercise final-prompt evidence selection without a database or model."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from brain.answer import answer


def test_global_citations_follow_trimmed_findings_points_and_disagreements(monkeypatch):
    sources = [str(UUID(int=i)) for i in range(1, 8)]
    long_text = "hidden " * 100
    company = {
        "id": "company",
        "title": "Company",
        "level": 2,
        "summary": "Summary",
        "findings": [
            {"text": "Shown finding", "source_ids": [sources[0]]},
            {"text": long_text, "source_ids": [sources[1]]},
        ],
    }
    function = dict(company, id="function", level=1)
    points = [
        {"text": "Shown point", "source_ids": [sources[2]]},
        {"text": long_text, "source_ids": [sources[3]]},
    ]
    conflict_row = (
        "id", "conflict", "disputed ownership",
        "quote", "description", "owns", "practice", "Policy", None,
        "quote", "description", "owns", "practice", "Notes", None,
        sources[4], sources[5],
    )
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        conflict_row,
        (*conflict_row[:2], long_text, *conflict_row[3:15], sources[6], sources[5]),
    ]
    conn.execute.return_value.fetchone.return_value = ("Source title",)
    pool = SimpleNamespace(connection=lambda: nullcontext(conn))
    monkeypatch.setattr(answer, "get_pool", lambda: pool)
    monkeypatch.setattr(answer, "_load_reports", lambda *_: [company, function])
    monkeypatch.setattr(answer, "_map_points", lambda *_: points)
    monkeypatch.setattr(answer, "_global_passages", lambda *_: ([], [], []))
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    def draft(prompt, *_args):
        dispute = next(
            line.removeprefix("- ").rsplit(" (sources: ", 1)[0]
            for line in prompt.splitlines()
            if line.startswith("- ") and sources[4] in line
        )
        findings = [
            "Shown finding", long_text, "Shown point", long_text,
            dispute, dispute, long_text,
        ]
        return {
            "answer_md": " ".join(f"Claim [{i}]." for i in range(1, 8)),
            "citations": [
                {"source_id": source, "finding": finding}
                for source, finding in zip(sources, findings, strict=True)
            ],
        }

    ask = Mock(side_effect=draft)
    monkeypatch.setattr(answer, "_ask", ask)

    settings = SimpleNamespace(brain_answer_context_tokens=60)
    result = answer._global_answer("Who owns approval?", [], settings, {})
    trace = result["_trace"]
    assert set(trace["source_ids"]) == set(sources)
    assert "Shown point" not in str(trace)
    assert "hidden" not in str(trace)
    prompt = ask.call_args.args[0]
    assert "hidden" not in prompt
    assert [item["source_id"] for item in result["citations"]] == [
        sources[0], sources[2], sources[4], sources[5],
    ]
    for item in result["citations"]:
        assert item["source_id"] in prompt
        assert item["quote"] in prompt


@pytest.mark.parametrize(
    "question, expected_records",
    [("What happened to PO-123?", 5), ("How does shipping work?", 1)],
)
def test_global_caps_operational_passages(monkeypatch, question, expected_records):
    chunks = [
        {
            "id": f"chunk-{index}",
            "source_id": f"source-{index}",
            "title": f"Shipping evidence {index}",
            "text": "The shipping desk recorded the dispatch.",
            "rag_only": index < 8,
        }
        for index in range(10)
    ]
    pool = SimpleNamespace(connection=lambda: nullcontext(None))
    monkeypatch.setattr(answer, "get_pool", lambda: pool)
    monkeypatch.setattr(answer, "_load_reports", lambda *_: [])
    monkeypatch.setattr(answer, "disagreement_evidence", lambda *_: [])
    monkeypatch.setattr(answer, "_global_passages", lambda *_: (chunks, [], []))
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    ask = Mock(return_value={})
    monkeypatch.setattr(answer, "_ask", ask)

    settings = SimpleNamespace(brain_answer_context_tokens=300)
    answer._global_answer(question, [], settings, {})

    prompt = ask.call_args.args[0]
    assert prompt.count(answer.OPERATIONAL_PREFIX) == expected_records
    assert "[chunk_id: chunk-8]" in prompt
    assert "[chunk_id: chunk-9]" in prompt
