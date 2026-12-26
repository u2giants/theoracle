"""#768: one timed-out candidate lookup skips that mention, not the batch."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import psycopg
import pytest

from brain.corrections import Corrections
from brain.resolve import resolve


def _mention(n: int) -> resolve.Mention:
    return resolve.Mention(
        id=f"m{n}",
        entity_type="Step",
        surface_name=f"step {n}",
        normalized_name=f"step {n}",
        description=None,
        quote="q",
        source_title="chart",
        has_embedding=True,
    )


def _run(outcomes: list[Any]) -> tuple[dict[str, int], list[str]]:
    assigned: list[str] = []
    calls = iter(outcomes)

    def fake_resolve(_conn: Any, mention: Any, *_a: Any) -> tuple[str, str]:
        outcome = next(calls)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, f"e-{mention.id}"

    stats: dict[str, int] = {}
    mentions = [_mention(n) for n in range(len(outcomes))]
    with (
        patch.object(resolve, "_load_unresolved", return_value=mentions),
        patch.object(resolve, "resolve_mention", side_effect=fake_resolve),
        patch.object(
            resolve, "_assign", side_effect=lambda _c, m, *_a: assigned.append(m.id)
        ),
        patch.object(resolve, "_refresh_counts"),
    ):
        resolve._resolve_loop(MagicMock(), MagicMock(), stats, Corrections())
    return stats, assigned


def test_slow_lookup_skips_only_that_mention() -> None:
    stats, assigned = _run(["alias", psycopg.errors.QueryCanceled(), "new"])
    assert assigned == ["m0", "m2"]
    assert stats["skipped_slow"] == 1


def test_many_slow_lookups_in_a_row_fail_the_batch() -> None:
    outcomes = [psycopg.errors.QueryCanceled()] * resolve.RESOLVE_MAX_SLOW_IN_A_ROW
    with pytest.raises(psycopg.errors.QueryCanceled):
        _run(outcomes)
