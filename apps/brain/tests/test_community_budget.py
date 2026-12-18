"""Offline regression checks for budget-limited community jobs."""

from unittest.mock import MagicMock

import pytest

from brain.graph import communities


def test_partial_chunk_preserves_reserve():
    reserve = communities.TOP_LEVEL_RESERVE
    cost = communities.L0_CALLS_PER_REPORT
    assert communities._l0_chunk_size(reserve - 1, 100_000) == 0
    assert communities._l0_chunk_size(reserve + cost - 1, 100_000) == 0
    assert communities._l0_chunk_size(reserve + 3 * cost, 100_000) == 3
    assert communities._l0_chunk_size(100_000, 100_000) == communities.L0_ASK_CHUNK


def test_small_job_makes_progress_and_preserves_reserve():
    assert communities._l0_chunk_size(408, 408) > 0
    assert communities._l0_chunk_size(1000, 1000) > 0
    assert communities._l0_chunk_size(500, 1000) == 0


def test_bucket_vectors_bound_shared_cache_and_skip_disjoint(monkeypatch):
    load = MagicMock(side_effect=lambda conn, ids: {eid: [1.0] for eid in ids})
    monkeypatch.setattr(communities, "_entity_vectors", load)
    monkeypatch.setattr(communities, "ENTITY_VECTOR_BATCH_SIZE", 1)
    cache = {}
    last = {"only": 0, "shared": 2, "overflow": 2, "other": 1}

    def fetch(index, ids):
        return communities._load_bucket_vectors(None, cache, last, index, ids)

    assert len(fetch(0, ["only", "shared", "overflow"])) == 3
    assert cache == {"shared": [1.0]}
    assert fetch(1, ["other"]) == {"other": [1.0]}
    assert cache == {"shared": [1.0]}
    assert fetch(2, ["shared", "overflow"]) == {"shared": [1.0], "overflow": [1.0]}
    load.assert_called_with(None, ["overflow"])


@pytest.mark.parametrize(
    ("completed", "remaining", "prior", "continues"),
    [(0, 5, None, False), (3, 5, None, True), (3, 5, 6, True),
     (3, 5, 5, False), (3, 0, 5, False)],
)
def test_continuation_requires_progress(monkeypatch, completed, remaining, prior, continues):
    stats = {"l0_completed": completed, "l0_deferred": remaining, "l0_remaining": remaining}
    monkeypatch.setattr(communities, "run_communities", lambda: stats)
    monkeypatch.setattr(communities, "get_pool", MagicMock())
    queue = MagicMock()
    monkeypatch.setattr(communities, "_enqueue_communities", queue)
    recommend = MagicMock()
    monkeypatch.setattr(communities, "_enqueue_recommend", recommend)
    communities.handle_communities({"id": "source", "payload": {"l0_remaining": prior}})
    if continues:
        queue.assert_called_once_with({"continuation_of": "source", "l0_remaining": remaining})
    else:
        queue.assert_not_called()
    recommend.assert_called_once_with()
