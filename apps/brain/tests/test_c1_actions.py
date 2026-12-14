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
