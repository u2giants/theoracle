"""The count of names an earlier full reading left in skipped rows (#2586)."""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Json

from brain.extract import old_table_names, tables
from brain.extract.old_table_names import Together, count_old_names, count_together

HEADER = "| Customer | PO Number | Item # | Order Qty |\n| --- | --- | --- | --- |\n"


@pytest.fixture(autouse=True)
def _clean_from_the_first_passage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(old_table_names, "KEEP_FIRST", 0)


def _file(db: Any, tag: str, texts: list[str]) -> list[str]:
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state) "
        "VALUES ('xlsx', %s, %s, %s, 1, 'read') RETURNING id::text",
        (tag, f"test/{tag}.xlsx", hashlib.sha256(tag.encode()).hexdigest()),
    ).fetchone()[0]
    return [source_id] + [
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, 10) RETURNING id::text",
            (source_id, n, Json({"sheet": "S", "range": "A1:D2"}), text),
        ).fetchone()[0]
        for n, text in enumerate(texts)
    ]


def _name(db: Any, kind: str, name: str) -> str:
    return db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES (%s, %s) RETURNING id::text",
        (kind, name),
    ).fetchone()[0]


def _mention(
    db: Any, chunk_id: str, kind: str, name: str, entity_id: str | None = None
) -> None:
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "description, quote, entity_id) VALUES (%s, %s, %s, %s, 'read by a model', '', %s)",
        (chunk_id, kind, name, name, entity_id),
    )


def test_counts_what_goes_and_what_stays_and_writes_nothing(db: Any) -> None:
    source_id, *chunks = _file(
        db,
        "old-names",
        [f"{HEADER}| ROSS | PO{n:05d} | VSZ14DY{n:04d} | 12 |" for n in range(60)],
    )
    _other, elsewhere = _file(
        db, "old-names-other", ["| A |\n| --- |\n| Ordinary text |"]
    )
    plan = tables.plan_table(
        db.execute(
            "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
            (source_id,),
        ).fetchall()
    )
    skipped = [chunk for chunk in chunks if chunk in plan.skip]
    read = next(chunk for chunk in chunks if chunk not in plan.skip)
    only_here = _name(db, "Metric", "twelve only here")
    also_there = _name(db, "Customer", "also in other text")
    for chunk_id in skipped[:3]:
        _mention(db, chunk_id, "Metric", "twelve only here", only_here)
    _mention(db, skipped[0], "Customer", "also in other text", also_there)
    _mention(db, elsewhere, "Customer", "also in other text", also_there)
    _mention(db, skipped[1], "Artifact", "not linked yet")
    _mention(db, read, "Metric", "in a passage a model reads")
    db.commit()

    before = db.execute("SELECT count(*) FROM cmap.mention").fetchone()
    found = count_old_names(db, source_id)
    assert found["skipped"] == len(skipped) == 40
    assert found["old_mentions_by_type"] == {"Metric": 3, "Customer": 1, "Artifact": 1}
    assert found["not_linked_to_a_name"] == 1
    assert found["names"] == 2
    assert found["names_only_here"] == {"Metric": 1}
    assert (
        found["decisions"] == found["relations"] == found["findings_of_the_file"] == 0
    )
    # The column rule has not run on this file yet: nothing may be removed.
    assert found["column_names_missing"] == found["column_names"] > 0
    assert db.execute("SELECT count(*) FROM cmap.mention").fetchone() == before
    db.commit()

    tables.save_plan(source_id, plan)
    found = count_old_names(db, source_id)
    assert found["column_names_missing"] == 0
    assert found["old_mentions"] == 5  # the rule's own names are not old ones


def test_a_name_in_two_copies_is_only_here_when_both_are_counted(db: Any) -> None:
    name = _name(db, "Vendor", "in both copies")
    copies = []
    for tag in ("old-names-copy-1", "old-names-copy-2"):
        source_id, *chunks = _file(
            db,
            tag,
            [f"{HEADER}| ROSS | PO{n:05d} | VSZ15DY{n:04d} | 12 |" for n in range(60)],
        )
        for chunk_id in chunks:
            _mention(db, chunk_id, "Vendor", "in both copies", name)
        copies.append(source_id)
    db.commit()

    together = Together()
    first = count_old_names(db, copies[0], together)
    assert first["names_only_here"] == {}
    count_old_names(db, copies[1], together)
    # 20 passages of each copy are still read, so the name keeps those mentions.
    assert count_together(db, together)["names_only_here"] == {}
    db.execute(
        "DELETE FROM cmap.mention WHERE entity_id = %s AND NOT chunk_id = ANY(%s::uuid[])",
        (name, _skipped(db, copies)),
    )
    assert count_old_names(db, copies[0])["names_only_here"] == {}
    found = count_together(db, together)
    assert found["names_only_here"] == {"Vendor": 1}
    assert found["old_mentions"] == 80 and found["names"] == 1
    db.rollback()


def _skipped(db: Any, source_ids: list[str]) -> list[str]:
    out: list[str] = []
    for source_id in source_ids:
        rows = db.execute(
            "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
            (source_id,),
        ).fetchall()
        out += tables.plan_table(rows).skip
    return out


def test_the_top_of_each_sheet_is_never_cleaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(old_table_names, "KEEP_FIRST", 2)
    passages = [
        (f"{sheet}{n}", "", {"sheet": sheet}) for sheet in "AB" for n in range(4)
    ]
    skip = {"A1", "A2", "A3", "B0", "B3"}
    assert old_table_names.to_clean_ids(passages, skip) == ["A2", "A3", "B3"]


def test_a_file_that_fails_is_named_and_the_count_goes_on(
    db: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = old_table_names.count_old_names
    source_id, *_chunks = _file(
        db, "old-names-after-a-failure", [f"{HEADER}| ROSS | 1 | 2 | 3 |"]
    )
    db.commit()

    def count(conn: Any, wanted: str, together: Together) -> dict[str, Any]:
        if wanted == "slow":
            raise psycopg.errors.QueryCanceled("secret text")
        return real(conn, wanted, together)

    monkeypatch.setattr(old_table_names, "count_old_names", count)
    monkeypatch.setattr(sys, "argv", ["old_table_names", "slow", source_id])
    old_table_names.main()
    out = capsys.readouterr().out
    first, second, last = [json.loads(line) for line in out.splitlines()]
    assert first == {"source_id": "slow", "failed": "QueryCanceled"}
    assert second["source_id"] == source_id
    assert (last["files_counted"], last["files_failed"]) == (1, 1)
    assert "secret" not in out
