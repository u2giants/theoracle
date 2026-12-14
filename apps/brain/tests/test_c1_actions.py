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
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from brain.answer import answer as ans
    from brain.api import decisions

    conn = MagicMock()
    conn.transaction.return_value = nullcontext()
    pool = MagicMock()
    pool.connection.return_value = nullcontext(conn)
    monkeypatch.setattr(ans, "get_pool", lambda: pool)
    monkeypatch.setattr(
        decisions,
        "exception_rollup",
        lambda _c, _e, months=12: {
            "months": 12,
            "cells": [
                {
                    "function": "Licensing",
                    "month": "2026-11",
                    "exceptions": 5,
                    "population": 7,
                }
            ],
            "undated_exceptions": 0,
        },
    )
    assert ans._exception_rollup_lines("Who approves samples?") == []
    lines = ans._exception_rollup_lines("Where do most exceptions happen?")
    assert "Licensing: 5 exceptions or overrides of 7 recorded decisions" in lines[1]
    assert lines[-1].endswith("1. review exceptions in Licensing")
