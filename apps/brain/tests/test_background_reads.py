"""The two background reads that starved questions (#1920)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from brain import contradictions, questions, reembed
from brain.config import get_settings
from brain.graph import project as project_mod
from brain.resolve import parties, resolve, vector_files
from brain.resolve.index import EntityVectorCache, ResolveIndex, get_entity_vector_cache
from brain.resolve.vector_files import VectorFiles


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


def test_the_scan_and_a_load_finish_while_questions_never_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1920: they step aside for questions, and questions without end cannot starve them."""
    parties._SCANNED.clear()
    monkeypatch.setattr(questions, "MAX_HOLD_S", 1.0)
    monkeypatch.setattr(questions, "PAUSE_STEP_S", 0.05)
    monkeypatch.setattr(project_mod, "LOAD_MAX_PAUSE_S", 0.5)
    db = _Items()
    db.items = {str(n): ("1", "one@x.example", "words") for n in range(3 * parties.SCAN_BATCH)}
    done: list[float] = []

    def job() -> None:
        copier = project_mod._Copier(None, 1)  # type: ignore[arg-type]
        for _ in range(50):
            copier.pause()
        assert copier.paused < 1.0  # one load waits its limit once, not per step
        done.append(parties.gather(db)["email:one@x.example"].sent)

    thread = threading.Thread(target=job, name="brain-worker-test", daemon=True)
    with questions.answering():
        thread.start()
        thread.join(timeout=20)

    assert done == [3 * parties.SCAN_BATCH]
    parties._SCANNED.clear()


def test_the_contradiction_scan_steps_aside_between_its_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1920: it read the map in one go, beside every question."""
    steps: list[str] = []

    class _Conn:
        def execute(self, sql: str, params: Any = None) -> _Result:
            if "canonical_name" in sql:
                return _Result([])
            # Two batches of chunk ids, then none.
            chunks = {"00000000-0000-0000-0000-000000000000": "a", "a": "b"}
            return _Result([(chunks[params[0]],)] if params[0] in chunks else [])

    monkeypatch.setattr(contradictions, "_relations", lambda *a: steps.append("read") or [])
    monkeypatch.setattr(contradictions, "pause_job_thread", lambda: steps.append("pause"))
    contradictions._load_relations(_Conn(), MagicMock())
    assert steps == ["read", "pause", "read", "pause"]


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


class _Halves(_Vectors):
    """Answers with a real vector; ``fail_at`` makes that batch time out."""

    def __init__(self, fail_at: int | None = None) -> None:
        super().__init__()
        self.fail_at = fail_at

    def cursor(self, binary: bool = False) -> Any:
        outer, inner = self, super().cursor(binary)

        class _Cursor(type(inner)):  # type: ignore[misc]
            def execute(self, sql: str, params: Any) -> None:
                super().execute(sql, params)
                if len(outer.asked) == outer.fail_at:
                    raise TimeoutError("canceling statement due to statement timeout")

            def fetchall(self) -> list[Any]:
                half = np.array([1, 0, 0, 0], dtype=">f2").tobytes()
                return [(eid, b"\x00\x04\x00\x00" + half) for eid in outer.asked[-1]]

        return _Cursor()


def _store(tmp_path: Path, model: str = "m1") -> VectorFiles:
    return VectorFiles(tmp_path / "v", model, 4)


def test_a_restart_during_the_load_goes_on_where_it_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2314: every release used to throw away the whole load."""
    from brain.resolve import index as index_mod

    monkeypatch.setattr(index_mod, "PART_ROWS", 2)
    live = {f"e{n}": ("Person", None if n else 3) for n in range(5)}
    stopped = _Halves(fail_at=3)
    cache = EntityVectorCache(_store(tmp_path))
    with pytest.raises(TimeoutError):
        cache.sync(stopped, live)
    assert stopped.asked == [["e0", "e1"], ["e2", "e3"], ["e4"]]

    # The same process and a new one both ask only for the rest.
    again = _Halves()
    cache.sync(again, live)
    assert again.asked == [["e4"]]
    fresh, conn = EntityVectorCache(_store(tmp_path)), _Halves()
    fresh.sync(conn, live)
    assert conn.asked == []
    query = np.array([[1, 0, 0, 0]], dtype=np.float32)
    assert sorted(fresh.shortlist_batch("Person", query, 9)[0]) == sorted(live)

    # A new description, a new type and a deleted name are not taken from disk.
    del live["e4"]
    live["e0"], live["e1"] = ("Person", 6), ("Role", None)
    changed, conn = EntityVectorCache(_store(tmp_path)), _Halves()
    changed.sync(conn, live)
    assert conn.asked == [["e0", "e1"]]
    assert "e4" not in changed.shortlist_batch("Person", query, 9)[0]


def test_a_name_added_while_linking_is_found_and_saved(tmp_path: Path) -> None:
    query = np.array([[0, 1, 0, 0]], dtype=np.float32)
    cache = EntityVectorCache(_store(tmp_path))
    cache.sync(_Halves(), {"old": ("Person", 3)})
    # Described again with the same count: only the saved copy tells the difference.
    cache.add_vectors([("new", "Person", None, query[0]), ("old", "Person", 3, -query[0])])
    assert cache.shortlist_batch("Person", query, 1) == [["new"]]
    later, conn = EntityVectorCache(_store(tmp_path)), _Halves()
    later.sync(conn, {"old": ("Person", 3), "new": ("Person", None)})
    assert conn.asked == []
    assert later.shortlist_batch("Person", query, 2) == [["new", "old"]]
    assert later._by_id["old"][2].tolist() == [0, -1, 0, 0]


def test_failed_vector_update_reloads_same_count_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = {"e1": ("Person", 3)}
    cache = EntityVectorCache(_store(tmp_path))
    cache.sync(_Halves(), live)
    assert _store(tmp_path).part_count() == 1
    with monkeypatch.context() as patch:
        patch.setattr(vector_files, "MIN_FREE_BYTES", 2**80)
        cache.add_vectors([("e1", "Person", 3, np.ones(4, dtype=np.float32))])
    conn = _Halves()
    EntityVectorCache(_store(tmp_path)).sync(conn, live)
    assert conn.asked == [["e1"]]


def test_reset_during_vector_load_prevents_old_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.resolve import index

    files = _store(tmp_path)
    entry = ("e1", "Person", 3, np.ones(4, dtype=np.float32))
    assert files.save([entry] * 3)  # enough duplicates to trigger a rewrite
    monkeypatch.setattr(index, "_VECTOR_CACHES", {})
    monkeypatch.setattr(index, "_vector_files", lambda cfg: files)
    cache = get_entity_vector_cache()
    monkeypatch.setattr(index, "pause_job_thread", index.drop_entity_vector_caches)
    cache.sync(_Halves(), {"e1": ("Person", 3)})
    assert files.part_count() == 0


def test_a_damaged_old_or_full_store_only_means_a_normal_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = {"e1": ("Person", None)}
    folder = tmp_path / "v"

    def asked(model: str = "m1") -> list[list[str]]:
        conn = _Halves()
        EntityVectorCache(_store(tmp_path, model)).sync(conn, live)
        return conn.asked

    assert asked() == [["e1"]]
    assert asked() == []
    (part,) = folder.glob("*.npz")
    part.write_bytes(part.read_bytes()[:-60])
    (folder / "half.tmp").write_bytes(b"x")
    assert asked() == [["e1"]]
    assert not list(folder.glob("*.tmp"))
    assert asked("another model") == [["e1"]]

    _store(tmp_path).clear()
    monkeypatch.setattr(vector_files, "MIN_FREE_BYTES", 2**80)
    assert asked() == [["e1"]]
    assert not list(folder.glob("*"))


def test_saved_parts_are_rewritten_when_mostly_out_of_date(tmp_path: Path) -> None:
    live = {"e1": ("Person", None)}
    cache = EntityVectorCache(_store(tmp_path))
    for _ in range(3):
        cache.add_vectors([("e1", "Person", None, np.ones(4, dtype=np.float32))])
    conn = _Halves()
    EntityVectorCache(_store(tmp_path)).sync(conn, live)
    assert conn.asked == []
    assert len(list((tmp_path / "v").glob("*.npz"))) == 1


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
    monkeypatch.setattr(resolve, "_load_known_after", lambda: None)  # no open walk
    for _ in range(2):
        with pytest.raises(RuntimeError):
            resolve.run_resolve(get_settings())
    assert taken == [["0001", "0250"], ["0001", "0250"]]


def test_a_full_re_embed_drops_the_cached_vectors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A new embedding model rewrites vectors without changing their version."""
    monkeypatch.setattr(reembed, "run_reembed", lambda *a, **k: {})
    monkeypatch.setattr(reembed, "_merge_payload", lambda *a: None)
    from brain.resolve import index as index_mod

    monkeypatch.setattr(get_settings(), "brain_import_dir", str(tmp_path), raising=False)
    monkeypatch.setattr(index_mod, "stage_model", lambda *a: "m1")
    index_mod._VECTOR_CACHES.clear()
    before = get_entity_vector_cache()
    entry = ("e1", "Person", None, np.ones(4, dtype=np.float32))
    before.add_vectors([entry])
    assert list(tmp_path.rglob("*.npz"))
    reembed.handle_reembed({"id": 1, "payload": {"missing_only": True}})
    assert get_entity_vector_cache() is before
    reembed.handle_reembed({"id": 2, "payload": {}})
    assert get_entity_vector_cache() is not before
    # Nothing old is left, and a run still holding the old copy saves nothing.
    before.add_vectors([entry])
    assert not list(tmp_path.rglob("*.npz"))
    index_mod._VECTOR_CACHES.clear()
