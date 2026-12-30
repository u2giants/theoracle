"""The pairs one contradictions scan compares, found without holding the map in memory.

The relations and the pairs already judged go into a private temporary SQLite file
on disk (``sqlite3.connect("")``; SQLite deletes it). The pairs are then found one
group of names at a time (#2771).

A statement is a sentence, however many documents repeat it. Each one is compared
with the few earlier ones most likely to clash with it, so the work grows with the
statements, and a late one always gets its turn (#570, #3004).
"""

from __future__ import annotations

import re
import sqlite3
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from itertools import groupby, pairwise
from operator import attrgetter, itemgetter
from typing import Any

CONFLICT_REL_TYPES = frozenset({"OWNS", "RESPONSIBLE_FOR", "PRECEDES", "APPROVES"})
STATEMENT_ENTITY_TYPES = frozenset({"Rule", "Metric"})
# Earlier statements one statement is compared with. Pairs past these are given up
# on purpose: when each was reached in the end, the scans never finished.
COMPARED_WITH = 3
# How many earlier statements of one name and date are looked at to pick them.
LOOK_BACK = 200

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


_ROW = "id, source_id, effective_date, stance, words, speaker, authority, description"
# Each query: the group, the other name, then the statement; oldest source first.
# The groups come in the order their pairs are asked about.
_GROUPS = (
    (
        "pair",
        f"SELECT from_entity || to_entity || rel_type, '', {_ROW} FROM rel "
        f"WHERE rel_type IN {_in(CONFLICT_REL_TYPES)} "
        "ORDER BY from_entity, to_entity, rel_type, created, id",
    ),
    (
        "stance",
        f"SELECT from_entity || to_entity, '', {_ROW} FROM rel "
        "WHERE stance IN ('policy', 'practice') "
        "ORDER BY from_entity, to_entity, created, id",
    ),
    (
        "policy",
        f"SELECT from_entity || to_entity, '', {_ROW} FROM rel WHERE stance = 'policy' "
        "ORDER BY from_entity, to_entity, created, id",
    ),
    *(
        (
            "statement",
            f"SELECT from_entity AS name, to_entity, {_ROW}, created FROM rel "
            f"WHERE from_type = '{entity_type}' "
            f"UNION ALL SELECT to_entity, from_entity, {_ROW}, created FROM rel "
            f"WHERE to_type = '{entity_type}' ORDER BY name, created, id",
        )
        for entity_type in sorted(STATEMENT_ENTITY_TYPES, reverse=True)  # Rule first
    ),
)


@dataclass
class _Statement:
    """One sentence about a name, with every relation read out of it."""

    other: str
    day: str
    stance: str
    words: str
    speaker: str
    authority: int
    description: str
    copies: list[tuple[str, str]] = field(default_factory=list)  # relation, source

    def disagrees(self, other: _Statement) -> bool:
        """A sentence cannot disagree with itself, unless it is credited to two
        different people."""
        return self.words != other.words or bool(
            self.speaker and other.speaker and self.speaker != other.speaker
        )


def _statements(rows: Iterable[tuple[Any, ...]]) -> list[_Statement]:
    """The statements of one group, in the order they arrived."""
    found: dict[tuple[str, str, str], list[_Statement]] = {}
    in_order = []
    for row in rows:
        other, rel_id, source_id, day, stance, words, speaker, authority, text = row[1:10]
        new = _Statement(other, day or "", stance, words, speaker, authority, text)
        same = found.setdefault((new.day, stance, words), [])
        statement = next((old for old in same if not old.disagrees(new)), None)
        if statement is None:
            statement = new
            same.append(new)
            in_order.append(new)
        statement.speaker = statement.speaker or speaker
        statement.copies.append((rel_id, source_id))
    return in_order


def _across_sources(a: _Statement, b: _Statement) -> tuple[str, str] | None:
    """A relation of each, the earliest that come from two documents."""
    first, source = a.copies[0]
    for rel_b, source_b in b.copies:
        if source_b != source:
            return first, rel_b
    for rel_a, source_a in a.copies:
        if source_a != source:
            return rel_a, b.copies[0][0]
    return None


def plain_words(text: str) -> str:
    """The words alone, so that two spellings of one sentence are the same."""
    return " ".join(re.findall(r"\w+", text.lower()))


def _likeness(a: set[str], b: set[str]) -> float:
    return len(a & b) / (len(a | b) or 1)


class ScanFile:
    """The relations of one scan, on disk."""

    def __init__(self) -> None:
        self._db = sqlite3.connect("")
        self._db.execute(
            "CREATE TABLE rel (id TEXT PRIMARY KEY, rel_type TEXT, stance TEXT, "
            "from_entity TEXT, to_entity TEXT, from_type TEXT, to_type TEXT, "
            "source_id TEXT, effective_date TEXT, visibility_scope TEXT, "
            "words TEXT, speaker TEXT, authority INTEGER, description TEXT, "
            "created INTEGER) WITHOUT ROWID"
        )
        self._db.execute(
            "CREATE TABLE seen (a TEXT, b TEXT, PRIMARY KEY (a, b)) WITHOUT ROWID"
        )
        self._db.execute(
            "CREATE TABLE pair (a TEXT, b TEXT, older TEXT, newer TEXT, kind TEXT, "
            "place INTEGER, PRIMARY KEY (a, b)) WITHOUT ROWID"
        )
        self._people: frozenset[str] = frozenset()

    def __enter__(self) -> ScanFile:
        return self

    def __exit__(self, *_: object) -> None:
        self._db.close()

    def add_people(self, first_names: Iterable[str]) -> None:
        """The first names the map knows, to see whom a statement is credited to.
        Call it before ``add``."""
        self._people = frozenset(first_names) - {"the", "a", "an"}

    def _speaker(self, description: str) -> str:
        first = re.match(r"\w+", description.lower())
        return first.group() if first and first.group() in self._people else ""

    def add(self, relations: Iterable[dict[str, Any]]) -> None:
        self._db.executemany(
            f"INSERT OR IGNORE INTO rel VALUES ({', '.join('?' * (len(_COLUMNS) + 5))})",
            (
                (
                    *(rel[column] for column in _COLUMNS[:8]),
                    rel["effective_date"].isoformat() if rel["effective_date"] else None,
                    rel["visibility_scope"],
                    plain_words(rel["quote"]),
                    self._speaker(rel["description"]),
                    rel["authority"],
                    rel["description"],
                    round(rel["source_created_at"].timestamp() * 1_000_000),
                )
                for rel in relations
            ),
        )

    def add_seen(self, pairs: Iterable[tuple[str, str]]) -> None:
        """Pairs that already have a verdict, kept in both orders."""
        self._db.executemany(
            "INSERT OR IGNORE INTO seen VALUES (?, ?)",
            (both for a, b in pairs for both in ((a, b), (b, a))),
        )

    def _judged(self, a: _Statement, b: _Statement) -> bool:
        """Whether any copies of these two statements were compared before."""
        few, many = sorted((a.copies, b.copies), key=len)
        ids = {rel_id for rel_id, _ in many}
        return any(
            other in ids
            for rel_id, _ in few
            for (other,) in self._db.execute("SELECT b FROM seen WHERE a = ?", (rel_id,))
        )

    def find_pairs(self, source_id: str | None = None) -> int:
        """Find the cross-source, conflict-prone pairs and return how many.

        Groups: same (from, to, rel_type) of kind OWNS/RESPONSIBLE_FOR/PRECEDES/
        APPROVES; policy-vs-practice stance pairs on the same (from, to), whatever
        their dates; two policies on the same (from, to) and date (a later one takes
        the place of an earlier); statements about the same Rule or Metric entity. In
        the first and last a statement is compared within its own date, and each date
        with the one before it, which records a change without a question. A scoped run
        keeps only pairs that touch ``source_id``.
        """
        for place, (kind, query) in enumerate(_GROUPS):
            for _, rows in groupby(self._db.execute(query), key=itemgetter(0)):
                statements = _statements(rows)
                if kind == "stance":
                    self._pick(place, kind, statements, source_id)
                    continue
                by_day = attrgetter("day")
                days = [
                    list(day) for _, day in groupby(sorted(statements, key=by_day), by_day)
                ]
                for day in days:
                    self._pick(place, kind, day, source_id)
                if kind == "policy":
                    continue
                for before, after in pairwise(days):
                    self._keep(place, kind, before[0], after[0], source_id)
        return int(self._db.execute("SELECT count(*) FROM pair").fetchone()[0])

    def _pick(
        self, place: int, kind: str, statements: list[_Statement], scope: str | None
    ) -> None:
        """Compare each statement with the earlier ones most likely to clash with it:
        the same sentence credited to somebody else, then one with another second name
        (the same two names mostly say the same again), then the higher authority,
        then the nearest in wording."""
        earlier: deque[tuple[_Statement, set[str]]] = deque(maxlen=LOOK_BACK)
        for new in statements:
            text = set(plain_words(new.description).split())
            likely = sorted(
                (
                    old.words != new.words,
                    old.other == new.other,
                    -old.authority,
                    -_likeness(text, old_text),
                    index,
                )
                for index, (old, old_text) in enumerate(earlier)
                if new.disagrees(old)
                and (kind != "stance" or old.stance != new.stance)
                and _across_sources(old, new)
            )
            for *_, index in likely[:COMPARED_WITH]:
                self._keep(place, kind, earlier[index][0], new, scope)
            earlier.append((new, text))

    def _keep(
        self, place: int, kind: str, old: _Statement, new: _Statement, scope: str | None
    ) -> None:
        found = _across_sources(old, new)
        if found is None or not new.disagrees(old):
            return
        sources = {source for rel_id, source in old.copies + new.copies if rel_id in found}
        if (scope is None or scope in sources) and not self._judged(old, new):
            self._db.execute(
                "INSERT OR IGNORE INTO pair VALUES (?, ?, ?, ?, ?, ?)",
                (*pair_key(*found), *found, kind, place),
            )

    def pairs(self) -> Iterator[tuple[dict[str, Any], dict[str, Any], str]]:
        """The pairs found, each with the kind of group that gave it: the kinds that
        clash most often first, and the newest first within each."""
        columns = ", ".join(f"{side}.{c}" for side in ("x", "y") for c in _COLUMNS)
        width = len(_COLUMNS) + 1
        for row in self._db.execute(
            f"SELECT p.kind, {columns} FROM pair p "
            "JOIN rel x ON x.id = p.older JOIN rel y ON y.id = p.newer "
            "ORDER BY p.place, max(coalesce(x.effective_date, ''), "
            "coalesce(y.effective_date, '')) DESC, p.a, p.b"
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
