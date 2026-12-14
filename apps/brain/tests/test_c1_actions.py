"""C1 live ranked-action producer: offline, synthetic counts only."""

from __future__ import annotations

from brain.answer.calc import rollup_actions


def test_largest_evidenced_concentration_leads_and_unknown_is_a_check() -> None:
    rollup = {
        "cells": [
            {
                "function": "Sourcing",
                "month": "2026-11",
                "exceptions": 2,
                "population": 9,
            },
            {
                "function": "Licensing",
                "month": "2026-11",
                "exceptions": 5,
                "population": 7,
            },
            {
                "function": "Sourcing",
                "month": "2026-10",
                "exceptions": 1,
                "population": 4,
            },
            {
                "function": "Design",
                "month": "2026-10",
                "exceptions": 0,
                "population": 3,
            },
        ],
        "undated_exceptions": 4,
    }
    ranked = rollup_actions(rollup)
    assert [a.id for a in ranked] == [
        "review exceptions in Licensing",
        "review exceptions in Sourcing",
        "date the undated exceptions",
    ]
    assert ranked[1].impact == 3.0
    assert ranked[-1].next_check and not ranked[-1].evidenced


def test_empty_rollup_ranks_nothing() -> None:
    assert rollup_actions({"cells": [], "undated_exceptions": 0}) == []


def test_rollup_lines_only_for_exception_questions(monkeypatch) -> None:
    import re
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from brain.answer import answer as ans
    from brain.answer import calc

    rows = [
        ("d1", "s1", "Licensing", True, False),
        ("d2", "s2", "Licensing", True, False),
        ("d3", "s3", "Sampling", True, False),
        ("d4", "s4", "Licensing", False, False),
    ]
    conn = MagicMock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = rows
    pool = MagicMock()
    pool.connection.return_value = nullcontext(conn)
    monkeypatch.setattr(ans, "get_pool", lambda: pool)
    calc.reset()
    assert ans._exception_rollup_lines("Who approves samples?") == []
    lines = ans._exception_rollup_lines("Where do most exceptions happen?")
    claim = re.match(r"VERIFIED CALCULATION (\[calc:\w+\]): (.*)", lines[1])
    assert claim and "Exceptions or overrides: 2 recorded in Licensing" in claim[2]
    cid = calc.CALC_MARKER.findall(claim[2])[0]
    known = calc.registered()[cid]
    assert calc.check_computed_claim(claim[2], known, lambda ids: set(ids)) is None
    assert calc.check_computed_claim(claim[2], known, lambda ids: set()) is not None
    assert lines[-1].endswith(
        "1. review exceptions in Licensing; 2. review exceptions in Sampling"
    )
    assert "Total decisions: 3 recorded in Licensing" in lines[2]
    total = calc.registered()[calc.CALC_MARKER.findall(lines[2])[0]]
    assert calc.check_computed_claim(
        lines[2].split(": ", 1)[1], total, lambda ids: ids - {"s4"}
    ) is not None

    conn.execute.return_value.fetchall.return_value = [
        ("d5", "s5", "Licensing", True, True)
    ]
    calc.reset()
    lines = ans._exception_rollup_lines("Where do most exceptions happen?")
    assert "Undated exceptions or overrides: 1 with no decision date" in lines[1]
    assert lines[-1].endswith("1. date the undated exceptions")
