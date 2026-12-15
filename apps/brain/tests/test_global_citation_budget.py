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


def test_global_exception_totals_and_trimmed_report_keep_their_sources(monkeypatch):
    from unittest.mock import MagicMock

    from brain.answer import calc

    first, second, third, shown, hidden = [str(UUID(int=i)) for i in range(1, 6)]
    rows = [("a", first, "Design"), ("b", second, "Design"), ("c", third, "Sales")]
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = rows
    conn.execute.return_value.fetchone.return_value = ("Source title",)
    monkeypatch.setattr(answer, "get_pool", lambda: SimpleNamespace(
        connection=lambda: nullcontext(conn)
    ))
    company = {
        "id": "company", "title": "Company", "level": 2, "summary": "Summary",
        "findings": [
            {"text": "Shown finding", "source_ids": [shown]},
            {"text": "Hidden finding", "source_ids": [hidden]},
        ],
    }
    monkeypatch.setattr(answer, "_load_reports", lambda *_: [company])
    monkeypatch.setattr(answer, "disagreement_evidence", lambda *_: [])
    monkeypatch.setattr(answer, "_global_passages", lambda *_: ([], [], []))
    # Four roll-up lines, two report headers and exactly one finding fit.
    monkeypatch.setattr(answer, "_tokens", lambda text: len(text.splitlines()))
    calc.reset()

    def draft(prompt, *_):
        assert "Shown finding" in prompt and "Hidden finding" not in prompt
        totals = [
            line for line in prompt.splitlines() if line.startswith("VERIFIED CALCULATION [calc:")
        ]
        assert len(totals) == 2
        assert totals[0].endswith(f"(sources: {first}, {second})")
        assert totals[1].endswith(f"(sources: {third})")
        claims = [line.split(": ", 1)[1].rsplit(" (sources: ", 1)[0] for line in totals]
        assert "2 recorded in Design" in claims[0]
        assert "1 recorded in Sales" in claims[1]
        ranking = next(line for line in prompt.splitlines() if line.startswith("Ranked candidate"))
        assert ranking.endswith(f"(sources: {first}, {second}, {third})")
        return {
            "answer_md": (
                f"{claims[0][:-1]} [1]. {claims[1][:-1]} [2]. "
                "Review Design first [3]. Shown [4]. Hidden [5]. Wrong source [6]."
            ),
            "citations": [
                {"source_id": first, "finding": claims[0]},
                {"source_id": third, "finding": claims[1]},
                {"source_id": second, "finding": ranking.rsplit(" (sources: ", 1)[0]},
                {"source_id": shown, "finding": "Shown finding"},
                {"source_id": hidden, "finding": "Hidden finding"},
                {"source_id": third, "finding": claims[0]},
            ],
        }

    monkeypatch.setattr(answer, "_ask", draft)
    settings = SimpleNamespace(brain_answer_context_tokens=28)
    result = answer._global_answer("Where do most exceptions happen?", [], settings, {})
    assert [item["source_id"] for item in result["citations"]] == [
        first, third, second, shown,
    ]
    assert "[1]" in result["answer_md"] and "[2]" in result["answer_md"]
