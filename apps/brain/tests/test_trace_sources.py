"""Source attribution for answer traces, including delayed writes."""

from unittest.mock import MagicMock
from uuid import UUID

from brain.answer import answer as answer_mod


def test_trace_sources_include_rows_and_evidence_once() -> None:
    chunk, decision, report, point = [str(UUID(int=i)) for i in range(10, 14)]
    rows = [{"source_id": chunk}, {"source_id": decision}]
    evidence = [
        None,  # report heading
        {"source_ids": [report, chunk.upper(), "bad-id"]},
        {"source_ids": [point, report]},
    ]
    assert answer_mod._trace_source_ids(rows, evidence) == sorted(
        [chunk, decision, report, point]
    )


def test_delayed_trace_skips_forgotten_source(monkeypatch) -> None:
    pool = MagicMock()
    monkeypatch.setattr(answer_mod, "get_pool", lambda: pool)
    conn = pool.connection.return_value.__enter__.return_value
    ids = [str(UUID(int=1)), str(UUID(int=2))]
    conn.execute.return_value.fetchall.return_value = [(ids[0],)]

    answer_mod._write_trace({"source_ids": ids})

    conn.execute.assert_called_once()
    query, params = conn.execute.call_args.args
    assert "retracted_at IS NULL" in query and "FOR SHARE" in query
    assert params == (ids,)
    conn.commit.assert_not_called()
