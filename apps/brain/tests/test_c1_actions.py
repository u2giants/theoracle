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
        ("d1", "s1", "Licensing"),
        ("d2", "s2", "Licensing"),
        ("d3", "s3", "Sampling"),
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


def test_failure_class_names_type_and_status_without_text() -> None:
    import httpx

    from brain.answer import answer as ans

    request = httpx.Request("POST", "https://example.invalid/v1")
    response = httpx.Response(429, request=request)
    err = httpx.HTTPStatusError("secret body text", request=request, response=response)
    assert ans._failure_class(err) == "answer_attempt_failed:HTTPStatusError:429"
    wrapped = ans.AnswerError("model said something")
    wrapped.__cause__ = httpx.ReadTimeout("slow")
    assert ans._failure_class(wrapped) == "answer_attempt_failed:ReadTimeout"
