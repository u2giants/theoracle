"""Offline regression checks for budget-limited community jobs."""

from unittest.mock import MagicMock

import pytest

from brain.graph import communities


def test_partial_chunk_preserves_reserve():
    reserve = communities.TOP_LEVEL_RESERVE
    cost = communities.L0_CALLS_PER_REPORT
    assert communities._l0_chunk_size(reserve - 1) == 0
    assert communities._l0_chunk_size(reserve + cost - 1) == 0
    assert communities._l0_chunk_size(reserve + 3 * cost) == 3
    assert communities._l0_chunk_size(100_000) == communities.L0_ASK_CHUNK


@pytest.mark.parametrize(
    ("completed", "remaining", "prior", "continues"),
    [(0, 5, None, False), (3, 5, None, True), (3, 5, 6, True),
     (3, 5, 5, False), (3, 0, 5, False)],
)
def test_continuation_requires_progress(monkeypatch, completed, remaining, prior, continues):
    stats = {"l0_completed": completed, "l0_deferred": remaining, "l0_remaining": remaining}
    monkeypatch.setattr(communities, "run_communities", lambda **_: stats)
    monkeypatch.setattr(communities, "get_pool", MagicMock())
    queue = MagicMock()
    monkeypatch.setattr(communities, "_enqueue_communities", queue)
    recommend = MagicMock()
    monkeypatch.setattr(communities, "_enqueue_recommend", recommend)
    payload = {"l0_remaining": prior, "build_since": "2026-01-01"}
    communities.handle_communities({"id": "source", "payload": payload})
    if continues:
        queue.assert_called_once_with(
            {"continuation_of": "source", "l0_remaining": remaining, "build_since": "2026-01-01"}
        )
    else:
        queue.assert_not_called()
    recommend.assert_called_once_with()


def test_a_small_cap_still_pays_for_topic_reports() -> None:
    """#1890: a fixed reserve left a cap of 1,000 or less no topic report at all."""
    assert communities._top_level_reserve(5_000) == communities.TOP_LEVEL_RESERVE
    for cap in (408, 1_000):
        reserve = communities._top_level_reserve(cap)
        assert reserve >= 200
        assert communities._l0_chunk_size(cap, reserve) > 0
