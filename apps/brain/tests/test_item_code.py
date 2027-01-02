"""Two real item codes are two items; a misread code is matched as before (#3235)."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import psycopg
import pytest

from brain.config import get_settings
from brain.corrections import Corrections
from brain.extract.normalize import normalize_name
from brain.resolve import item_code
from brain.resolve.item_code import another_item, item_codes
from brain.resolve.resolve import (
    Mention,
    ResolveIndex,
    _blocker,
    _blocker_for,
    _try_deterministic_match,
)

MAT, CHEST, SET = "abc12dyzz01", "abc12dyzz02", "set99dyzz01"
KNOWN = frozenset({MAT, CHEST, SET})


@pytest.mark.parametrize(
    ("name", "entry", "refused"),
    [
        (CHEST, [MAT], True),
        (MAT, [CHEST], True),
        (f"{CHEST} toy chest", ["door mat", f"{MAT} door mat"], True),
        (MAT, [f"{MAT} door mat"], False),
        (CHEST, ["toy chest"], False),  # the entry has no code
        ("toy chest", [MAT], False),
        ("abc12dyzzo1", [MAT], False),  # misread
        ("abc12dyzz", [MAT], False),  # cut
        (CHEST, ["abc12dyzzo2"], False),  # the entry has only a misread code
        ("mqz001234", [MAT], False),  # an RFQ number
        (f"{SET} set of {MAT} and {CHEST}", [MAT], False),
        (CHEST, [f"{MAT} {CHEST}"], False),  # an entry of both
        (SET, [MAT], True),  # the set is an item of its own
    ],
)
def test_only_another_real_code_is_refused(name: str, entry: list[str], refused: bool) -> None:
    assert another_item(name, entry, KNOWN) is refused


def _index() -> ResolveIndex:
    index = ResolveIndex()
    index.item_codes = KNOWN
    for eid, name in (("mat", "ABC12DYZZ01 Door Mat"), ("chest", "Toy chest")):
        index.add_entity(eid, "Product", name, f"Listed with {MAT} and {CHEST}.")
    index.add_alias("chest", "Product", CHEST)
    return index


def _refused(name: str, etype: str = "Product", index: ResolveIndex | None = None) -> set[str]:
    index = index or _index()
    blocked = _blocker_for(Corrections(), f"{normalize_name(name, etype)}|{etype}", index)
    return {eid for eid in index.entity_meta if blocked(eid)}


def test_matching_refuses_the_entry_of_another_item() -> None:
    assert _refused("ABC12DYZZ02") == {"mat"}
    assert _refused("ABC12DYZZ01") == {"chest"}
    assert _refused("SET99DYZZ01") == {"mat", "chest"}


def test_punctuation_on_both_matching_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("brain.resolve.resolve.item_codes", lambda: KNOWN)
    index = ResolveIndex()
    index.item_codes = KNOWN
    canonical = "Mat:ABC12DYZZ01"
    index.add_entity("mat", "Product", canonical, "")
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (canonical, "Product")
    for surface, refused in (
        ("ABC12DYZZ02-Toy", True),
        ("Toy(ABC12DYZZ02)Chest", True),
        ("ABC12DYZZ02/ABC12DYZZ01", False),
        ("ABC12DYZZO2-Toy", False),
    ):
        key = f"{normalize_name(surface, 'Product')}|Product"
        conn.execute.return_value.fetchall.side_effect = [[("mat", canonical, "Product")], []]
        assert _blocker(conn, Corrections(), key)("mat") is refused
        assert _blocker_for(Corrections(), key, index)("mat") is refused


def test_matching_keeps_every_other_name() -> None:
    assert _refused("ABC12DYZZO1") == set()
    # "Tech pack" gathers the tech packs of many items.
    assert _refused("Tech pack ABC12DYZZ02", "Artifact") == set()
    without_list = _index()
    without_list.item_codes = frozenset()
    assert _refused("ABC12DYZZ02", index=without_list) == set()


def test_a_correction_by_a_person_wins() -> None:
    class Merged(Corrections):
        def merge_partner(self, name_key: str) -> str | None:
            return f"{CHEST}|Product" if name_key == f"{MAT}|Product" else None

    mention = Mention("m", "Product", MAT.upper(), MAT, None, "", "", False)
    assert _try_deterministic_match(mention, _index(), Merged(), {}) == ("correction", "chest")


def test_the_single_name_path_refuses_too(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    monkeypatch.setattr("brain.resolve.resolve.item_codes", lambda: KNOWN)
    entity_id = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Product', 'ABC12DYZZ01 Door Mat') RETURNING id::text"
    ).fetchone()[0]
    assert _blocker(db, Corrections(), f"{CHEST}|Product")(entity_id)
    assert not _blocker(db, Corrections(), f"{MAT}|Product")(entity_id)
    assert not _blocker(db, Corrections(), "abc12dyzzo2|Product")(entity_id)


class _Source:
    read_only = False

    def __enter__(self) -> _Source:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def execute(self, *_: Any) -> _Source:
        return self

    def fetchall(self) -> list[tuple[str]]:
        return [("ABC12DYZZ01",), ("AB1C2D-3456",), ("ABCDEFGHIJK",)]


def test_the_list_is_kept_and_survives_a_failed_read(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def connect(*_: Any, **__: Any) -> _Source:
        calls.append("read")
        if len(calls) == 2:
            raise psycopg.OperationalError("gone")
        return _Source()

    monkeypatch.setattr(item_code, "_codes", frozenset())
    monkeypatch.setattr(item_code, "_read_again_at", 0.0)
    monkeypatch.setattr(item_code.psycopg, "connect", connect)
    monkeypatch.setenv("DFLOW_DIRECTORY_DATABASE_URL", "")
    monkeypatch.setenv("ORDER_HISTORY_DATABASE_URL", "")
    get_settings.cache_clear()
    try:
        assert item_codes() == frozenset() and not calls  # no database is set
        monkeypatch.setenv("ORDER_HISTORY_DATABASE_URL", "postgresql://test")
        get_settings.cache_clear()
        assert item_codes() == item_codes() == {MAT}
        assert len(calls) == 1
        monkeypatch.setattr(item_code, "_read_again_at", 0.0)
        assert item_codes() == {MAT} and len(calls) == 2
    finally:
        get_settings.cache_clear()
