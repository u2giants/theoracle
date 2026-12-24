from __future__ import annotations

import pytest

from brain.db import uuid_ranges


@pytest.mark.parametrize("buckets", [2, 16, 32, 256])
def test_uuid_ranges_cover_full_space_without_gaps(buckets: int) -> None:
    ranges = uuid_ranges(buckets)
    bounds = [
        (int(lo.replace("-", ""), 16), int(hi.replace("-", ""), 16))
        for lo, hi in ranges
    ]
    assert len(bounds) == buckets
    assert bounds[0][0] == 0
    assert bounds[-1][1] == (1 << 128) - 1
    assert all(start <= end for start, end in bounds)
    assert all(bounds[index][1] + 1 == bounds[index + 1][0] for index in range(len(bounds) - 1))


@pytest.mark.parametrize("buckets", [0, 1, 3, 5, 257])
def test_uuid_ranges_reject_invalid_bucket_counts(buckets: int) -> None:
    with pytest.raises(ValueError, match="buckets must be a divisor"):
        uuid_ranges(buckets)
