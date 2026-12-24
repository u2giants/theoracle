"""Linked passages in batches and recounts in batches (#1920)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from brain.answer import answer
from brain.resolve import resolve


def _row(chunk: str, distance: float) -> tuple[Any, ...]:
    return (chunk, *[None] * 12, distance)


def test_batches_return_what_one_statement_would(monkeypatch: pytest.MonkeyPatch) -> None:
    sources = [f"s{n:03d}" for n in range(95)]
    seen: list[list[str]] = []

    def rows(conn: Any, name: str, sql: str, params: list[Any], **_: Any) -> list[Any]:
        seen.append(params[1])
        return [_row(f"c-{source}", int(source[1:]) % 37 / 100) for source in params[1]]

    monkeypatch.setattr(answer, "_bounded_rows", rows)
    got = answer._linked_rows(
        None, "sql", ["v", sources, "v"], deadline=time.monotonic() + 30, strategies=[]
    )
    assert [s for batch in seen for s in batch] == sources
    everything = sorted(
        (_row(f"c-{s}", int(s[1:]) % 37 / 100) for s in sources),
        key=lambda row: (row[13], row[0]),
    )
    assert got == everything[: answer.CHUNKS_RESTRICTED]


def test_a_timeout_keeps_what_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    strategies: list[str] = []
    calls: list[int] = []

    def rows(conn: Any, name: str, sql: str, params: list[Any], **kw: Any) -> list[Any]:
        calls.append(1)
        if len(calls) == 1:
            return [_row("first", 0.1)]
        kw["strategies"].append("skipped_passages_linked_timeout")
        return []

    monkeypatch.setattr(answer, "_bounded_rows", rows)
    got = answer._linked_rows(
        None,
        "sql",
        ["v", [str(n) for n in range(200)], "v"],
        deadline=time.monotonic() + 30,
        strategies=strategies,
    )
    assert got == [_row("first", 0.1)]
    assert len(calls) == 2


def test_recount_batches_cover_every_name_once() -> None:
    ids = {f"{n:04d}" for n in range(125)}
    batches = resolve._count_batches(ids)
    assert [len(batch) for batch in batches] == [50, 50, 25]
    assert set().union(*batches) == ids
    assert resolve._count_batches(set()) == []
