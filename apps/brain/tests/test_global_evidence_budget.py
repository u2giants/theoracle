"""Global citations and disagreements share the final answer's context budget."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.answer import answer as answer_mod


def test_global_evidence_after_trim(monkeypatch):
    shown, hidden, mapped = [f"00000000-0000-4000-8000-{i:012}" for i in range(3)]
    long_text = "oversized " * 200
    reports = [
        {
            "id": "company",
            "level": 2,
            "title": "Company",
            "summary": "Summary",
            "findings": [
                {"text": "Visible finding", "source_ids": [shown]},
                {"text": long_text + "finding", "source_ids": [hidden]},
            ],
        },
        {"id": "team", "level": 1, "title": "Team", "findings": []},
    ]
    monkeypatch.setattr(answer_mod, "_load_reports", lambda *_: reports)
    monkeypatch.setattr(answer_mod, "_map_points", lambda *_: [
        {"text": long_text + "point", "source_ids": [mapped], "relevance": 1}
    ])
    monkeypatch.setattr(answer_mod, "framing_block", lambda *_: "")
    monkeypatch.setattr(answer_mod, "get_pool", MagicMock())
    monkeypatch.setattr(answer_mod, "_tokens", lambda text: len(text.split()))
    monkeypatch.setattr(answer_mod, "disagreement_lines", lambda *_: [
        long_text + "conflict", "Disputed deadline"
    ])

    def ask(prompt, *_):
        assert "oversized" not in prompt
        assert "Visible finding" in prompt
        assert "SOURCES DISAGREE:\n- Disputed deadline" in prompt
        return {
            "answer_md": "Claims [1] [2] [3].",
            "citations": [{"source_id": source} for source in (shown, hidden, mapped)],
        }

    monkeypatch.setattr(answer_mod, "_ask", ask)
    result = answer_mod._global_answer(
        "Question?", [], SimpleNamespace(brain_answer_context_tokens=40), {}
    )
    assert [(c["source_id"], c["quote"]) for c in result["citations"]] == [
        (shown, "Visible finding")
    ]
