"""The pairs one contradictions scan compares, found without holding the map in memory.

The relations and the pairs already judged go into a private temporary SQLite file
on disk (``sqlite3.connect("")``; SQLite deletes it). The pairs are then found one
group of names at a time (#2771).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from datetime import date
from itertools import groupby
from typing import Any

CONFLICT_REL_TYPES = frozenset({"OWNS", "RESPONSIBLE_FOR", "PRECEDES", "APPROVES"})
STATEMENT_ENTITY_TYPES = frozenset({"Rule", "Metric"})
MAX_PAIRS_PER_GROUP = 12

_COLUMNS = (
    "id",
    "rel_type",
    "stance",
    "from_entity",
    "to_entity",
    "from_type",
    "to_type",
    "source_id",
    "effective_date",
    "visibility_scope",
)


def pair_key(rel_a: str, rel_b: str) -> tuple[str, str]:
    """The same key for both orders of one pair."""
    return (rel_a, rel_b) if rel_a <= rel_b else (rel_b, rel_a)


def _in(values: Iterable[str]) -> str:
    return "(" + ", ".join(f"'{value}'" for value in sorted(values)) + ")"


# Each query: the group, then the relation and its source, oldest source first.
_BY_TRIPLE = (
    "SELECT from_entity || to_entity || rel_type, id, source_id, stance FROM rel "
    f"WHERE rel_type IN {_in(CONFLICT_REL_TYPES)} "
    "ORDER BY from_entity, to_entity, rel_type, created, id"
)
# Two statements can share both their names. The name seen first takes that pair.
_BY_STATEMENT = (
    "WITH side AS ("
    " SELECT from_entity AS name, id, source_id, stance, "
    "  printf('%020d', created) || id || '0' AS place "
    f" FROM rel WHERE from_type IN {_in(STATEMENT_ENTITY_TYPES)} "
    " UNION ALL "
    " SELECT to_entity, id, source_id, stance, printf('%020d', created) || id || '1' "
    f" FROM rel WHERE to_type IN {_in(STATEMENT_ENTITY_TYPES)}"
    ") SELECT min(place) OVER (PARTITION BY name) AS first, id, source_id, stance "
    "FROM side ORDER BY first, place"
)
_BY_STANCE = (
    "SELECT from_entity || to_entity, id, source_id, stance FROM rel "
    "WHERE stance IN ('policy', 'practice') "
    "ORDER BY from_entity, to_entity, stance, created, id"
)


class ScanFile:
    """The relations of one scan, on disk."""

    def __init__(self) -> None:
        self._db = sqlite3.connect("")
        self._db.execute(
            "CREATE TABLE rel (id TEXT PRIMARY KEY, rel_type TEXT, stance TEXT, "
            "from_entity TEXT, to_entity TEXT, from_type TEXT, to_type TEXT, "
            "source_id TEXT, effective_date TEXT, visibility_scope TEXT, "
            "created INTEGER) WITHOUT ROWID"
        )
        self._db.execute(
            "CREATE TABLE seen (a TEXT, b TEXT, PRIMARY KEY (a, b)) WITHOUT ROWID"
        )
        self._db.execute(
            "CREATE TABLE pair (a TEXT, b TEXT, older TEXT, newer TEXT, kind TEXT, "
            "PRIMARY KEY (a, b)) WITHOUT ROWID"
        )

    def __enter__(self) -> ScanFile:
        return self

    def __exit__(self, *_: object) -> None:
        self._db.close()

    def add(self, relations: Iterable[dict[str, Any]]) -> None:
        self._db.executemany(
            f"INSERT OR IGNORE INTO rel VALUES ({', '.join('?' * (len(_COLUMNS) + 1))})",
            (
                (
                    *(rel[column] for column in _COLUMNS[:8]),
                    rel["effective_date"].isoformat() if rel["effective_date"] else None,
                    rel["visibility_scope"],
                    round(rel["source_created_at"].timestamp() * 1_000_000),
                )
                for rel in relations
            ),
        )

    def add_seen(self, pairs: Iterable[tuple[str, str]]) -> None:
        """Pairs that already have a verdict: skipped, and not counted in a group."""
        self._db.executemany(
            "INSERT OR IGNORE INTO seen VALUES (?, ?)",
            (pair_key(a, b) for a, b in pairs),
        )

    def find_pairs(self, source_id: str | None = None) -> int:
        """Find the cross-source, conflict-prone pairs and return how many.

        Groups: same (from, to, rel_type) of kind OWNS/RESPONSIBLE_FOR/PRECEDES/
        APPROVES; statements about the same Rule/Metric entity; policy-vs-practice
        stance pairs on the same (from, to). Each gives ``MAX_PAIRS_PER_GROUP`` new
        pairs at most. A scoped run keeps only pairs that touch ``source_id``.
        """
        for kind, query in (
            ("pair", _BY_TRIPLE),
            ("statement", _BY_STATEMENT),
            ("stance", _BY_STANCE),
        ):
            for _, rows in groupby(self._db.execute(query), key=lambda row: row[0]):
                members = list(rows)
                if kind == "stance" and len({row[3] for row in members}) < 2:
                    continue
                self._pick(kind, members, source_id)
        return int(self._db.execute("SELECT count(*) FROM pair").fetchone()[0])

    def _pick(self, kind: str, members: list[tuple[Any, ...]], scope: str | None) -> None:
        picked = 0
        for index, (_, older, source_a, _) in enumerate(members):
            for _, newer, source_b, _ in members[index + 1 :]:
                if source_a == source_b or scope not in (None, source_a, source_b):
                    continue
                key = pair_key(older, newer)
                picked += self._db.execute(
                    "INSERT OR IGNORE INTO pair SELECT ?, ?, ?, ?, ? "
                    "WHERE NOT EXISTS (SELECT 1 FROM seen WHERE a = ? AND b = ?)",
                    (*key, older, newer, kind, *key),
                ).rowcount
                if picked >= MAX_PAIRS_PER_GROUP:
                    return

    def pairs(self) -> Iterator[tuple[dict[str, Any], dict[str, Any], str]]:
        """The pairs found, each with the kind of group that gave it.

        Statements about one rule are many and seldom clash, so they come last."""
        columns = ", ".join(f"{side}.{c}" for side in ("x", "y") for c in _COLUMNS)
        width = len(_COLUMNS) + 1
        for row in self._db.execute(
            f"SELECT p.kind, {columns} FROM pair p "
            "JOIN rel x ON x.id = p.older JOIN rel y ON y.id = p.newer "
            "ORDER BY p.kind = 'statement', p.a, p.b"
        ):
            yield _relation(row[1:width]), _relation(row[width:]), row[0]

    def step_orders(self) -> list[dict[str, Any]]:
        """Every PRECEDES relation, about 1 in 200 of the map."""
        return [
            _relation(row)
            for row in self._db.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM rel WHERE rel_type = 'PRECEDES' "
                "ORDER BY created, id"
            )
        ]


def _relation(row: tuple[Any, ...]) -> dict[str, Any]:
    rel = dict(zip(_COLUMNS, row, strict=True))
    day = rel["effective_date"]
    rel["effective_date"] = date.fromisoformat(day) if day else None
    return rel
