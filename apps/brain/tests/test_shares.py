"""CI splits the suite over parallel jobs: no test file may be lost or run twice."""

from __future__ import annotations

import pytest
from conftest import files_in_share


def test_every_file_is_in_exactly_one_share() -> None:
    counts = {f"test_{n}.py": n % 7 + 1 for n in range(50)}
    shares = [files_in_share(counts, index, 3) for index in range(3)]
    assert sorted(name for share in shares for name in share) == sorted(counts)
    sizes = [sum(counts[name] for name in share) for share in shares]
    assert max(sizes) - min(sizes) <= max(counts.values())


def test_a_share_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ValueError):
        files_in_share({"test_a.py": 1}, 3, 3)


def test_temporary_proof_that_a_failing_share_turns_the_check_red() -> None:
    raise AssertionError("on purpose; removed in the next commit")
