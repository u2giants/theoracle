"""Guard against a start-up schema file narrowing a rule a later file widened.

Every file in brain/sql runs at each start-up, in name order. On 2026-12-02 an
older file (016) unconditionally re-added the read_state rule without
'skipped', which a later file (054) had allowed, so the brain could not start
(#768). Unconditional definitions (outside a guarded DO block) of the same
constraint must therefore all allow exactly the same values.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parents[1] / "brain" / "sql"
ADD = re.compile(
    r"ADD\s+CONSTRAINT\s+(\w+)\s+CHECK\s*\((.*?)\)\s*(?:NOT\s+VALID\s*)?;", re.S | re.I
)
DO_BLOCK = re.compile(r"DO\s+\$\$.*?\$\$", re.S | re.I)


def _values(body: str) -> frozenset[str]:
    return frozenset(re.findall(r"'([^']*)'", body))


def test_unguarded_check_constraints_agree() -> None:
    defs: dict[str, list[tuple[str, frozenset[str]]]] = defaultdict(list)
    for path in sorted(SQL_DIR.glob("*.sql")):
        text = DO_BLOCK.sub("", path.read_text())
        for name, body in ADD.findall(text):
            defs[name].append((path.name, _values(body)))
    drift = {
        name: [f for f, _ in items]
        for name, items in defs.items()
        if len({v for _, v in items}) > 1
    }
    assert not drift, f"start-up schema files disagree on allowed values: {drift}"
