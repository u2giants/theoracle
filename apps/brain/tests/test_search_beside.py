"""The passage searches run beside the graph step (#1920).

Same statements, same passages, same order as one after another; with no second
connection free they run after the graph step, as before.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import PoolTimeout
from test_answer import (
    _direction,
    _seed_function_chunk,
    _seed_functions,
)

from brain.answer import answer as answer_mod

QUESTION = "Who records the licensor approval in the approval log?"


def _seed(db: Any) -> tuple[list[str], str]:
    """Passages for every search; returns the departments and a linked source."""
    licensing = _seed_functions(db)["licensing"]
    chunks = [
        _seed_function_chunk(
            db,
            licensing,
            f"Step {number}: the licensor approval goes in approval log {number}.",
            f"step-{number}",
            theta=theta,
        )
        for number, theta in enumerate((0.3, 0.1, 0.5, 0.2, 0.4))
    ]
    row = db.execute(
        "SELECT source_id::text FROM cmap.chunk WHERE id = %s", (chunks[2],)
    ).fetchone()
    db.execute(
        "UPDATE cmap.source SET authority_tier = 'authoritative' WHERE id = "
        "(SELECT source_id FROM cmap.chunk WHERE id = %s)",
        (chunks[4],),
    )
    db.commit()
    return [licensing], str(row[0])


def _one_after_another(
    functions: list[str], linked: str
) -> tuple[list[dict[str, Any]], list[str]]:
    strategies: list[str] = []
    hits = answer_mod._select_chunks(
        _direction(0.0),
        [linked],
        function_ids=functions,
        question=QUESTION,
        strategies=strategies,
        nodes=[],
    )
    return hits, strategies


def _beside(functions: list[str], strategies: list[str]) -> answer_mod._SearchBeside:
    return answer_mod._SearchBeside(
        lambda graph: answer_mod._search_beside(
            graph,
            _direction(0.0),
            False,
            functions,
            QUESTION,
            strategies,
            answer_mod._ChunkRetrieval(),
        )
    )


@pytest.mark.parametrize("timed_out", [None, "passages_authoritative"])
def test_same_passages_in_the_same_order(
    db: Any,
    monkeypatch: pytest.MonkeyPatch,
    timed_out: str | None,
) -> None:
    functions, linked = _seed(db)
    ran: list[str] = []
    documents_searched = threading.Event()
    real_rows, real_named = answer_mod._bounded_rows, answer_mod._named_document_hits

    def rows(conn: Any, name: str, *args: Any, **kwargs: Any) -> list[Any]:
        ran.append(name)
        if name == timed_out:
            kwargs["timeout_ms"], kwargs["deadline"] = 0, None
        return real_rows(conn, name, *args, **kwargs)

    def named(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        try:
            return real_named(*args, **kwargs)
        finally:
            documents_searched.set()

    monkeypatch.setattr(answer_mod, "_bounded_rows", rows)
    monkeypatch.setattr(answer_mod, "_named_document_hits", named)
    expected, expected_strategies = _one_after_another(functions, linked)
    assert len(expected) == 5
    statements = sorted(ran)
    ran.clear()
    documents_searched.clear()

    strategies: list[str] = []
    with _beside(functions, strategies) as beside:
        assert beside.future is not None
        # Everything that needs only the question finishes before the graph step.
        assert documents_searched.wait(timeout=20)
        assert "passages_linked" not in ran
        beside.graph_found([linked], [])
    assert beside.future.result(timeout=20) == expected
    assert sorted(ran) == statements
    assert sorted(strategies) == sorted(expected_strategies)
    if timed_out:
        assert f"skipped_{timed_out}_timeout" in strategies


@pytest.mark.parametrize(
    ("stats", "free"),
    [
        ({"pool_max": 10, "pool_size": 10, "pool_available": 2}, True),
        ({"pool_max": 10, "pool_size": 3, "pool_available": 0}, True),
        ({"pool_max": 10, "pool_size": 10, "pool_available": 1}, False),
        (
            {
                "pool_max": 10,
                "pool_size": 3,
                "pool_available": 3,
                "requests_waiting": 1,
            },
            False,
        ),
        ({}, False),
    ],
)
def test_searches_start_early_only_with_a_connection_to_spare(
    monkeypatch: pytest.MonkeyPatch, stats: dict[str, int], free: bool
) -> None:
    pool = SimpleNamespace(
        connection=lambda: nullcontext(None), get_stats=lambda: stats
    )
    monkeypatch.setattr(answer_mod, "get_pool", lambda: pool)
    assert answer_mod._second_connection_free() is free
    if not free:
        with _beside([], []) as beside:
            beside.graph_found([], [])
        assert beside.future is None and beside.prefetched(0.0) is None


def test_a_connection_taken_meanwhile_means_one_after_another(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    functions, linked = _seed(db)
    expected, _ = _one_after_another(functions, linked)
    real = answer_mod.get_pool()

    def connection(timeout: float | None = None) -> Any:
        if timeout is not None:
            raise PoolTimeout("none free")
        return real.connection()

    pool = SimpleNamespace(connection=connection, get_stats=real.get_stats)
    monkeypatch.setattr(answer_mod, "get_pool", lambda: pool)
    with _beside(functions, []) as beside:
        beside.graph_found([linked], [])
    assert beside.future is not None
    assert beside.future.result(timeout=20) == expected


def test_a_failed_graph_step_does_not_leave_the_search_waiting(db: Any) -> None:
    functions, _ = _seed(db)
    with pytest.raises(RuntimeError), _beside(functions, []) as beside:
        raise RuntimeError("graph step")
    assert beside.future is not None
    assert isinstance(beside.future.exception(timeout=20), answer_mod.AnswerError)


def test_the_linked_search_does_not_wait_for_the_others(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It runs as soon as the graph step ends, so the time limit cannot starve it."""
    functions, linked = _seed(db)
    graph: Future[answer_mod._GraphPart] = Future()
    ran: list[str] = []
    real_rows = answer_mod._bounded_rows

    def rows(conn: Any, name: str, *args: Any, **kwargs: Any) -> list[Any]:
        ran.append(name)
        if not graph.done():
            graph.set_result(([linked], [], time.monotonic()))
        return real_rows(conn, name, *args, **kwargs)

    monkeypatch.setattr(answer_mod, "_bounded_rows", rows)
    answer_mod._select_chunks(
        _direction(0.0),
        [],
        function_ids=functions,
        question=QUESTION,
        strategies=[],
        graph=graph,
    )
    assert ran[:2] == ["passages_authoritative", "passages_linked"]


@pytest.mark.parametrize("beside", [False, True])
def test_the_linked_passages_survive_when_the_time_runs_out(
    db: Any, monkeypatch: pytest.MonkeyPatch, beside: bool
) -> None:
    """A later search uses up the limit: what the linked search found is kept."""
    functions, linked = _seed(db)
    graph: Future[answer_mod._GraphPart] | None = Future() if beside else None
    strategies: list[str] = []
    real_rows = answer_mod._bounded_rows
    monkeypatch.setattr(answer_mod, "CHUNK_SEARCH_S", 2.0)

    def rows(conn: Any, name: str, *args: Any, **kwargs: Any) -> list[Any]:
        if graph is not None and not graph.done():
            graph.set_result(([linked], [], time.monotonic()))
        if name == "passages_rules":
            time.sleep(2.5)
        return real_rows(conn, name, *args, **kwargs)

    monkeypatch.setattr(answer_mod, "_bounded_rows", rows)
    hits = answer_mod._select_chunks(
        _direction(0.0),
        [] if beside else [linked],
        function_ids=functions,
        question=QUESTION,
        strategies=strategies,
        graph=graph,
    )
    assert linked in {hit["source_id"] for hit in hits}
    assert "skipped_passages_open_timeout" in strategies
    assert "skipped_passages_linked_timeout" not in strategies
