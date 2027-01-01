"""Exercise final-prompt evidence selection without a database or model."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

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
        sources[4], sources[5], False,
    )
    conflict_rows = [
        conflict_row,
        (*conflict_row[:2], long_text, *conflict_row[3:15], sources[6], sources[5], False),
    ]

    def execute(sql, params=None):
        if "SELECT s.id::text, s.title FROM cmap.source s WHERE s.id = ANY(%s::uuid[])" in sql:
            return SimpleNamespace(
                fetchall=lambda: [(sid, "Source title") for sid in params[0]]
            )
        return SimpleNamespace(
            fetchall=lambda: conflict_rows,
            fetchone=lambda: ("Source title",),
        )

    conn = Mock()
    conn.execute.side_effect = execute
    pool = SimpleNamespace(connection=lambda: nullcontext(conn))
    monkeypatch.setattr(answer, "get_pool", lambda: pool)
    monkeypatch.setattr(answer, "_load_reports", lambda *_: [company, function])
    monkeypatch.setattr(answer, "_map_points", lambda *_: points)
    monkeypatch.setattr(answer, "_global_passages", lambda *_: ([], [], []))
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    monkeypatch.setattr("brain.disagreement_read.shown_titles", lambda _conn, titles: titles)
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


def test_rollup_lines_do_not_shift_the_company_findings_evidence(monkeypatch):
    """#1731: with only some report lines shown, exactly those stay citable."""
    shown, hidden = str(UUID(int=1)), str(UUID(int=2))
    long_text = "hidden " * 100
    company = {
        "id": "company", "title": "Company", "level": 2, "summary": "Summary",
        "findings": [
            {"text": long_text, "source_ids": [hidden]},
            {"text": "Shown finding", "source_ids": [shown]},
        ],
    }
    def execute(sql, params=None):
        if "SELECT s.id::text, s.title FROM cmap.source s WHERE s.id = ANY(%s::uuid[])" in sql:
            return SimpleNamespace(
                fetchall=lambda: [(sid, "Source title") for sid in params[0]]
            )
        return SimpleNamespace(fetchone=lambda: ("Source title",))

    conn = Mock()
    conn.execute.side_effect = execute
    monkeypatch.setattr(
        answer, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(conn))
    )
    monkeypatch.setattr(answer, "_load_reports", lambda *_: [company])
    monkeypatch.setattr(answer, "disagreement_evidence", lambda *_, **__: [])
    monkeypatch.setattr(answer, "_global_passages", lambda *_: ([], [], []))
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.split()))
    monkeypatch.setattr(
        answer, "_exception_rollup_lines", lambda *_: ["Roll-up:", "Count one", "Count two"]
    )
    monkeypatch.setattr(
        answer,
        "_ask",
        lambda *_: {
            "answer_md": "Seen [1]. Not seen [2].",
            "citations": [
                {"source_id": shown, "finding": "Shown finding"},
                {"source_id": hidden, "finding": long_text},
            ],
        },
    )
    settings = SimpleNamespace(brain_answer_context_tokens=60)
    result = answer._global_answer("Where are most exceptions?", [], settings, {})
    assert [item["source_id"] for item in result["citations"]] == [shown]
