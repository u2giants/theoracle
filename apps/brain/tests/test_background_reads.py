"""The two background reads that starved questions (#1920)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from brain import reembed
from brain.config import get_settings
from brain.resolve import parties, resolve
from brain.resolve.index import EntityVectorCache, ResolveIndex, get_entity_vector_cache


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
        self.withdrawn: set[str] = set()  # listed, gone by the second read

    def execute(self, sql: str, params: Any = None) -> _Result:
        if params is None:
            return _Result([(i, item[0]) for i, item in self.items.items()])
        self.fetched += params[0]
        return _Result(
            [
                (i, self.items[i][0], "email",
                 {"from": {"emailAddress": {"address": self.items[i][1], "name": "Sender"}}},
                 self.items[i][2], None)
                for i in params[0]
                if i not in self.withdrawn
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


def test_an_item_withdrawn_between_the_two_reads_keeps_no_text() -> None:
    parties._SCANNED.clear()
    db = _Items()
    db.items = {"a": ("1", "one@x.example", "private words")}
    assert parties.gather(db)
    db.items["a"] = ("2", "one@x.example", "private words")
    db.withdrawn = {"a"}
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


def test_unlinked_mentions_are_walked_in_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolve, "_walk_after", {})
    db = _Mentions({"0001", "0250", "0450"})
    first = resolve._load_unresolved(db, limit=2)
    assert [m.id for m in first] == ["0001", "0250"]
    assert db.pages == [200, 200]
    db.unlinked -= {"0001", "0250"}
    db.pages = []
    assert [m.id for m in resolve._load_unresolved(db, limit=2)] == ["0450"]
    assert db.pages == [200, 100]  # carried on where it stopped
    assert resolve._walk_after == {}  # and starts over next time


def test_a_failed_batch_is_taken_again_by_its_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolve, "_walk_after", {})
    db = _Mentions({"0001", "0250", "0450"})
    taken: list[list[str]] = []

    def failing_batch(*args: Any, **kwargs: Any) -> int:
        taken.append([m.id for m in resolve._load_unresolved(db, limit=2)])
        raise RuntimeError("write failed")

    monkeypatch.setattr(resolve, "_resolve_batch", failing_batch)
    monkeypatch.setattr(resolve, "get_pool", MagicMock())
    monkeypatch.setattr(resolve, "load_corrections", MagicMock())
    for _ in range(2):
        with pytest.raises(RuntimeError):
            resolve.run_resolve(get_settings())
    assert taken == [["0001", "0250"], ["0001", "0250"]]


def test_a_full_re_embed_drops_the_cached_vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new embedding model rewrites vectors without changing their version."""
    monkeypatch.setattr(reembed, "run_reembed", lambda *a, **k: {})
    monkeypatch.setattr(reembed, "_merge_payload", lambda *a: None)
    before = get_entity_vector_cache()
    reembed.handle_reembed({"id": 1, "payload": {"missing_only": True}})
    assert get_entity_vector_cache() is before
    reembed.handle_reembed({"id": 2, "payload": {}})
    assert get_entity_vector_cache() is not before
