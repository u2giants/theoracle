"""The two background reads that starved questions (#1920)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from brain.resolve import parties, resolve
from brain.resolve.index import EntityVectorCache, ResolveIndex


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def fetchall(self) -> list[Any]:
        return self.rows


class _Items:
    """cmap.intake_item as the scan sees it: id -> (version, sender, text)."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[str, str, str]] = {}
        self.fetched: list[str] = []
        self.excluded: set[str] = set()

    def execute(self, sql: str, params: Any = None) -> _Result:
        if params is None:
            return _Result([(i, item[0]) for i, item in self.items.items()])
        self.fetched += params[0]
        return _Result(
            [
                (i, self.items[i][0], "email",
                 {"from": {"emailAddress": {"address": self.items[i][1], "name": "Sender"}}},
                 self.items[i][2], None)
                for i in params[0] if i not in self.excluded
            ]
        )


def test_the_sender_scan_reads_only_new_and_changed_items() -> None:
    parties._SCANNED.clear()
    db = _Items()
    db.items = {"a": ("1", "one@x.example", "hello"), "b": ("1", "two@x.example", "hi")}
    assert parties.gather(db)["email:one@x.example"].sent == 1
    assert db.fetched == ["a", "b"]

    db.fetched = []
    db.items["b"] = ("2", "one@x.example", "changed")
    db.items["c"] = ("1", "one@x.example", "new")
    facts = parties.gather(db)
    assert db.fetched == ["b", "c"]
    assert facts["email:one@x.example"].sent == 3
    assert "email:two@x.example" not in facts


def test_a_retracted_item_leaves_the_scan_and_its_text_is_forgotten() -> None:
    parties._SCANNED.clear()
    db = _Items()
    db.items = {"a": ("1", "one@x.example", "private words")}
    assert parties.gather(db)["email:one@x.example"].sent_samples
    del db.items["a"]  # retracted and dropped items are not listed
    assert parties.gather(db) == {}
    assert parties._SCANNED == {}


def test_changed_item_missing_from_second_read_is_forgotten() -> None:
    parties._SCANNED.clear()
    db = _Items()
    db.items = {"a": ("1", "one@x.example", "private words")}
    assert parties.gather(db)["email:one@x.example"].sent_samples
    db.items["a"] = ("2", "one@x.example", "")
    db.excluded.add("a")
    assert parties.gather(db) == {}
    assert parties._SCANNED == {}


class _Vectors:
    def __init__(self) -> None:
        self.asked: list[list[str]] = []

    def cursor(self, binary: bool = False) -> Any:
        outer = self

        class _Cursor:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *exc: Any) -> None:
                return None

            def execute(self, sql: str, params: Any) -> None:
                outer.asked.append(list(params[0]))

            def fetchall(self) -> list[Any]:
                return []

        return _Cursor()


def test_a_vector_is_loaded_again_only_when_the_name_is_described() -> None:
    cache, conn = EntityVectorCache(), _Vectors()
    cache.sync(conn, {"e1": ("Person", None), "e2": ("Person", 3)})
    cache.add_vectors([("e2", "Person", 3, np.ones(4, dtype=np.float32))])
    cache.sync(conn, {"e1": ("Person", None), "e2": ("Person", 3)})
    assert conn.asked == [["e1", "e2"]]
    cache.sync(conn, {"e1": ("Person", 2), "e2": ("Person", 3)})
    assert conn.asked[-1] == ["e1"]


def test_names_created_by_linking_are_not_loaded_again(db) -> None:
    """What linking puts in the cache must match what the next load expects."""
    db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES ('Person', 'Ann')"
    )
    index = ResolveIndex.load(db)
    (eid,), = [(e,) for e in index.entity_vector_version]
    assert index.entity_vector_version[eid] == ("Person", None)
    cache, conn = EntityVectorCache(), _Vectors()
    cache.add_vectors([(eid, "Person", None, np.ones(4, dtype=np.float32))])
    cache.sync(conn, index.entity_vector_version)
    assert conn.asked == []


class _Mentions:
    """500 email sources; only the listed ones have an unlinked mention."""

    def __init__(self, unlinked: set[str]) -> None:
        self.unlinked = unlinked
        self.pages: list[int] = []

    def execute(self, sql: str, params: Any = None) -> _Result:
        if params is None:
            return _Result([(f"{n:04d}", 3) for n in range(500)])
        page, limit = params
        self.pages.append(len(page))
        rows = [
            (s, "Person", "Ann", "ann", None, "q", "t", False, "2026", 0)
            for s in page
            if s in self.unlinked
        ]
        return _Result(rows[:limit])


def test_unlinked_mentions_are_walked_in_pages() -> None:
    db = _Mentions({"0001", "0250", "0450"})
    walk: dict[str, str] = {}
    first = resolve._load_unresolved(db, limit=2, walk_after=walk)
    assert [m.id for m in first] == ["0001", "0250"]
    assert db.pages == [200, 200]
    db.unlinked -= {"0001", "0250"}
    db.pages = []
    assert [m.id for m in resolve._load_unresolved(db, limit=2, walk_after=walk)] == ["0450"]
    assert db.pages == [200, 100]  # carried on where it stopped
    assert walk == {}  # and starts over next time


def test_failed_batch_retries_the_same_unlinked_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolve, "_walk_after", {})
    db = _Mentions({"0001", "0250"})
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = db
    monkeypatch.setattr(resolve, "get_pool", lambda: pool)
    index = ResolveIndex()
    index.add_alias("e1", "Person", "ann")
    monkeypatch.setattr(ResolveIndex, "load", lambda conn: index)
    monkeypatch.setattr(resolve, "get_entity_vector_cache", MagicMock())
    corrections = MagicMock()
    corrections.has_blocking_pair.return_value = False
    monkeypatch.setattr(resolve, "_try_deterministic_match", lambda *args: ("alias", "e1"))
    commit = MagicMock(side_effect=[RuntimeError("link failed"), None])
    monkeypatch.setattr(resolve, "_commit_wave", commit)

    with pytest.raises(RuntimeError, match="link failed"):
        resolve._resolve_batch(MagicMock(), MagicMock(), {}, corrections, limit=2)
    assert resolve._walk_after == {}
    assert resolve._resolve_batch(MagicMock(), MagicMock(), {}, corrections, limit=2) == 2
    assert [m.id for m, _, _ in commit.call_args.args[0]] == ["0001", "0250"]
    assert resolve._walk_after == {resolve._ORIGIN_GROUPS[3]: "0199"}
