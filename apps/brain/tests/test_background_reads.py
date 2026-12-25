"""The two background reads that starved questions (#1920)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from brain.config import get_settings
from brain.resolve import parties, resolve
from brain.resolve.index import nearest_entities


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


def test_the_nearest_entities_come_from_the_index_in_exact_order(db: Any) -> None:
    """#1920: linking asks for one name's neighbours instead of loading them all."""
    rng = np.random.default_rng(7)

    def vec() -> str:
        return "[" + ",".join(f"{x:.5f}" for x in rng.normal(size=1024)) + "]"

    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 't', 'near/t', 'sha-near', 1) RETURNING id"
    ).fetchone()[0]
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 't', 1) RETURNING id",
        (source,),
    ).fetchone()[0]
    mention = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "quote, embedding) VALUES (%s, 'System', 'X', 'x', 'q', %s::vector) RETURNING id::text",
        (chunk, vec()),
    ).fetchone()[0]
    for n in range(120):
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, embedding) "
            "VALUES (%s, %s, %s::vector)",
            ("System" if n % 2 else "Vendor", f"E{n}", None if n == 1 else vec()),
        )
    exact = [
        row[0]
        for row in db.execute(
            "SELECT id::text FROM cmap.entity WHERE entity_type = 'System' "
            "AND embedding IS NOT NULL ORDER BY embedding <=> "
            "(SELECT embedding FROM cmap.mention WHERE id = %s) LIMIT 25",
            (mention,),
        ).fetchall()
    ]
    assert [row[0] for row in nearest_entities(db, mention, "System", 25)] == exact

    db.execute("SET LOCAL enable_seqscan = off")
    db.execute("SET LOCAL enable_bitmapscan = off")
    db.execute("SET LOCAL enable_sort = off")
    asked: list[Any] = []

    class _Explain:
        transaction = db.transaction

        def execute(self, sql: str, params: Any = None) -> Any:
            if params is not None:
                asked.append(db.execute("EXPLAIN " + sql, params).fetchall())
            return db.execute(sql, params)

    assert [row[0] for row in nearest_entities(_Explain(), mention, "System", 25)] == exact
    assert "entity_embedding_bq_hnsw_idx" in str(asked)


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
