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


def test_thousand_call_job_makes_progress_and_keeps_reserve():
    left = 1000
    completed = 0
    while size := communities._l0_chunk_size(left, 1000):
        completed += size
        left -= size * communities.L0_CALLS_PER_REPORT
    assert completed > 0
    assert 500 <= left < 500 + communities.L0_CALLS_PER_REPORT


def test_bucket_vectors_reuse_overlap_and_bound_disjoint_buckets():
    from unittest.mock import patch

    cache = {}
    rows = {key: [float(i)] for i, key in enumerate("abcdefg")}
    with (
        patch.object(communities, "ENTITY_VECTOR_BATCH_SIZE", 3),
        patch.object(communities, "_entity_vectors", side_effect=lambda _, ids: {
            key: rows[key] for key in ids if key in rows
        }) as fetch,
    ):
        load = communities._load_bucket_vectors
        assert load(None, cache, ["a", "b", "absent"]) == {k: rows[k] for k in "ab"}
        assert load(None, cache, ["b", "absent", "c"]) == {k: rows[k] for k in "bc"}
        fetch.assert_called_with(None, ["c"])
        assert len(cache) <= 3
        assert load(None, cache, list("defg")) == {k: rows[k] for k in "defg"}
        assert len(cache) <= 3
        assert cache.keys() <= set("defg")
