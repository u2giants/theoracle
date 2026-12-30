"""The free channel's count and pace, shared by every process through the database (#3071)."""

from __future__ import annotations

from brain import google_free
from brain.db import get_pool


def _calls() -> int:
    with get_pool().connection() as conn:
        row = conn.execute("SELECT sum(calls) FROM cmap.google_free_day").fetchone()
    return int(row[0]) if row else 0


def test_the_day_stops_at_its_limit() -> None:
    assert [google_free._take(3, 1) for _ in range(5)] == [True, True, True, False, False]
    assert _calls() == 3


def test_tokens_set_the_pace() -> None:
    """Half a minute's tokens in one call use up the burst: the next one is paid."""
    assert google_free._take(10_000, google_free.TOKENS_PER_MINUTE / 2) is True
    assert google_free._take(10_000, 1) is False
    with get_pool().connection() as conn:
        conn.execute("UPDATE cmap.google_free_day SET next_at = now()")
    assert google_free._take(10_000, 1) is True


def test_yesterday_does_not_count() -> None:
    google_free._take(1, 1)
    with get_pool().connection() as conn:
        conn.execute("UPDATE cmap.google_free_day SET day = day - 1")
    assert google_free._take(1, 1) is True
