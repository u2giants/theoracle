"""Offline regression check for recommendation evidence."""

from unittest.mock import Mock

from brain.recommend import recommend


def test_context_uses_finding_evidence_without_unverified_report_text(monkeypatch):
    monkeypatch.setattr(recommend, "_fit", lambda lines, _: ("\n".join(lines), False))
    candidate = {
        "finding": {"kind": "bottleneck", "text": "Approvals are delayed."},
        "source_ids": ["source-a", "source-b"],
        "title": "Restricted report title",
        "report_md": "Background drawn from a retracted source.",
    }
    quotes = [{"source_id": "source-a", "quote": "We waited for approval."}]
    titles = {"source-a": "Meeting", "source-b": "Process notes"}

    context = recommend._context(candidate, quotes, titles, Mock())

    assert "Approvals are delayed." in context
    assert "We waited for approval." in context
    assert "source-b: Process notes" in context
    assert candidate["title"] not in context
    assert candidate["report_md"] not in context
