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
        ("d1", "s1", "Licensing", "exception", False),
        ("d2", "s2", "Licensing", "override", False),
        ("d5", "s5", "Licensing", "approval", False),
        ("d3", "s3", "Sampling", "exception", False),
    ]
    conn = MagicMock()
    conn.transaction.return_value = nullcontext()
    conn.execute.return_value.fetchall.return_value = rows
    pool = MagicMock()
    pool.connection.return_value = nullcontext(conn)
    monkeypatch.setattr(ans, "get_pool", lambda: pool)
    monkeypatch.setattr(
        ans,
        "load_functions",
        lambda _: [
            {"id": "lic", "name": "Licensing", "key": "licensing", "aliases": []}
        ],
    )
    calc.reset()
    assert ans._exception_rollup_lines("Who approves samples?") == []
    lines = ans._exception_rollup_lines("Where do most exceptions happen?")
    claim = re.match(r"VERIFIED CALCULATION (\[calc:\w+\]): (.*)", lines[1])
    assert claim and "not confirmed: about 2 recorded in Licensing" in claim[2]
    assert "not confirmed by a person" in lines[0] and "'about N'" in lines[0]
    assert "among 3 decisions" in claim[2]
    cid = calc.CALC_MARKER.findall(claim[2])[0]
    known = calc.registered()[cid]
    assert calc.check_computed_claim(claim[2], known, lambda ids: set(ids)) is None
    assert calc.check_computed_claim(claim[2], known, lambda ids: set()) is not None
    # The same count stated as exact does not pass.
    exact = claim[2].replace("not confirmed: about ", "not confirmed: ")
    assert calc.check_computed_claim(exact, known, lambda ids: set(ids)) is not None
    assert lines[-1].endswith(
        "1. review exceptions in Licensing; 2. review exceptions in Sampling"
    )
    first = next(c for c in calc.registered().values() if c.kind == "first_action")
    first_line = next(line for line in lines if "Recommended first action" in line)
    assert "evidenced count, not confirmed:" in first_line
    assert first_line == (
        f"VERIFIED CALCULATION [calc:{first.id}]: Recommended first action by evidenced count, "
        "not confirmed: "
        f"review exceptions in Licensing [calc:{first.id}]."
    )
    first_claim = first_line.split(": ", 1)[1]
    assert calc.check_computed_claim(first_claim, first, lambda ids: set(ids)) is None
    # A newly added exception that flips the leader invalidates the first action.
    rows.extend([("d8", "s8", "Sampling", "exception", False), ("d9", "s9", "Sampling", "exception", False)])
    assert calc.check_computed_claim(first_claim, first, lambda ids: set(ids)) is not None

    rows[:] = [("d4", "s4", "Licensing", "approval", False)]
    lines = ans._exception_rollup_lines(
        "Licensing exceptions last month?", ["lic", "other"]
    )
    sql, params = conn.execute.call_args.args
    assert "d.function_id = ANY" in sql and params[-1] == ["lic"]
    assert ">= date_trunc('month', now()) - interval '1 month'" in sql
    assert "< date_trunc('month', now())" in sql
    assert len(lines) == 2  # No first action for zero exceptions.
    claim = lines[1].split(": ", 1)[1]
    assert "about 0 recorded in Licensing last month" in claim
    known = calc.registered()[calc.CALC_MARKER.findall(claim)[0]]
    assert calc.check_computed_claim(claim, known, lambda ids: ids) is None
    assert calc.check_computed_claim(claim, known, lambda ids: set()) is not None
    assert ans._exception_rollup_lines("Exceptions in 2024?") == []
    rows[:] = [("d6", "s6", "Licensing", "exception", True)]
    lines = ans._exception_rollup_lines("Licensing exceptions last month?")
    claim = lines[1].split(": ", 1)[1]
    assert "about 1 with no decision date" in claim and "last month" not in claim
    known = calc.registered()[calc.CALC_MARKER.findall(claim)[0]]
    assert calc.check_computed_claim(claim, known, lambda ids: ids) is None
    assert lines[-1].endswith("1. date the undated exceptions")
    assert any(
        "Recommended first next check, not confirmed: date the undated exceptions" in line
        for line in lines
    )
    rows.clear()
    assert ans._exception_rollup_lines("Exceptions?", ["lic"]) == []
    assert conn.execute.call_args.args[1][-1] == ["lic"]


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


def test_trimmed_rollup_keeps_only_displayed_decision_citable(monkeypatch) -> None:
    from unittest.mock import MagicMock

    from brain.answer import answer as ans

    rows = [{"chunk_id": "hidden"}, {"chunk_id": "shown"}]
    arms = {
        "exception_rollup": ["roll-up", "x" * 200],
        "decisions": (["y" * 200, "visible decision"], rows),
    }
    monkeypatch.setattr(ans, "get_pool", MagicMock())
    monkeypatch.setattr(ans, "embed_texts", lambda *_: [[]])
    monkeypatch.setattr(ans, "_select_entities", lambda *_: [])
    monkeypatch.setattr(ans, "_prefetch", lambda _: None)
    monkeypatch.setattr(
        ans, "_optional", lambda name, fn, default, *_: arms.get(name, default)
    )
    monkeypatch.setattr(ans, "_tokens", len)
    monkeypatch.setattr(ans, "_ask", lambda *_: {})
    chunks = MagicMock(return_value=[])
    monkeypatch.setattr(ans, "_decision_chunks", chunks)
    ans._local_answer(
        "Where are exceptions?", [], MagicMock(brain_answer_context_tokens=100), {}
    )
    chunks.assert_called_once_with([rows[1]])
