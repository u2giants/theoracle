"""Repeated intake and employee feedback during the legacy map freeze."""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from brain.answer import answer
from brain.intake import ingest


@pytest.mark.parametrize("tier", ["indexed_unextracted", "rag_only"])
def test_repeat_intake_defers_extraction(
    monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    monkeypatch.setattr(
        ingest,
        "get_settings",
        lambda: SimpleNamespace(brain_legacy_graphrag_frozen=True),
    )
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [
        ("source", tier, tier != "rag_only", "read", None),
        None,
    ]
    result = ingest._write_ingested(
        conn,
        "teams_chat",
        "thread",
        None,
        datetime.now(UTC),
        old_source="source",
        rows=[],
        turns=[{"text": "Sample received."}],
        check_private=False,
        checked=[],
        cut_lines=0,
        tier="knowledge",
        can_afford=None,
        visibility_scope="workspace",
        allowed_employee_ids=None,
        quarantine_reason=None,
    )
    assert result == ("unchanged", 0)
    calls = conn.execute.call_args_list
    assert not any("INSERT INTO cmap.job" in call.args[0] for call in calls)
    updates = [
        call.args[1] for call in calls if "UPDATE cmap.source SET" in call.args[0]
    ]
    assert updates[0][:2] == ("indexed_unextracted", True)


@pytest.mark.parametrize("mode", ["local", "global"])
def test_off_passages_keep_dispute_warning(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    text = "Place samples in the blue tray."
    chunks = [{"id": "c", "source_id": "s", "title": "Procedure", "text": text}]
    quotes = [{"chunk_id": "c", "quote": text}]
    pool = SimpleNamespace(connection=lambda **_: nullcontext(None))
    monkeypatch.setattr(answer, "get_pool", lambda: pool)
    monkeypatch.setattr(answer, "disputed_statements", lambda *_: {"c": [text]})
    monkeypatch.setattr(answer, "_measured_items", lambda *_: ([], []))
    monkeypatch.setattr(answer, "_exception_rollup_lines", lambda *_: [])
    monkeypatch.setattr(answer, "embed_texts", lambda *_: [[1.0]])
    monkeypatch.setattr(answer, "_select_chunks", lambda *a, **kw: chunks)
    monkeypatch.setattr(answer, "_expand_parent_threads", lambda *_: [])
    monkeypatch.setattr(answer, "_quotes_for", lambda *a, **kw: quotes)
    monkeypatch.setattr(answer, "_global_passages", lambda *_: (chunks, quotes, []))
    monkeypatch.setattr(answer, "_tokens", lambda value: len(value.split()))
    ask = Mock(return_value={"answer_md": "Unknown", "citations": []})
    monkeypatch.setattr(answer, "_ask", ask)
    settings = SimpleNamespace(
        brain_answer_map_mode="off", brain_answer_context_tokens=1000
    )
    respond = answer._local_answer if mode == "local" else answer._global_answer
    respond("Where do samples go?", [], settings, {})
    assert answer.DISPUTED_NOTE in ask.call_args.args[0]
    assert quotes[0]["note"] == answer.DISPUTED_NOTE
