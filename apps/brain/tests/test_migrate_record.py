"""Start-up runs only new or changed setup files (#2104).

Every test uses its own small folder of files and its own empty record, so
the record of the real setup files is never touched.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

import brain.migrate as migrate_mod
from brain.db import run_sql

ONE = "001_table.sql"
TWO = "002_row.sql"


@pytest.fixture()
def files(
    db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Two setup files: one makes a table, one adds a row each time it runs."""
    db.execute("ALTER TABLE cmap.schema_file RENAME TO schema_file_kept")
    db.commit()
    _write(tmp_path, ONE, "CREATE TABLE IF NOT EXISTS public.t2104 (note text);\n")
    _write(tmp_path, TWO, "INSERT INTO public.t2104 VALUES ('first');\n")
    monkeypatch.setattr(migrate_mod, "SQL_DIR", tmp_path)
    monkeypatch.setattr(migrate_mod, "recompute_relation_status", lambda conn: {})
    yield tmp_path
    db.rollback()
    db.execute("DROP TABLE IF EXISTS public.t2104")
    db.execute("DROP TABLE IF EXISTS cmap.schema_file")
    db.execute("ALTER TABLE cmap.schema_file_kept RENAME TO schema_file")
    db.commit()


def _write(folder: Path, name: str, sql: str) -> None:
    (folder / name).write_bytes(sql.encode("utf-8"))


def _notes(db: Any) -> list[str]:
    rows = db.execute("SELECT note FROM public.t2104 ORDER BY note").fetchall()
    db.commit()
    return [row[0] for row in rows]


def _recorded(db: Any) -> dict[str, str]:
    rows = db.execute("SELECT name, sha256 FROM cmap.schema_file").fetchall()
    db.commit()
    return dict(rows)


def test_first_start_applies_everything(db: Any, files: Path) -> None:
    migrate_mod.migrate()
    assert _notes(db) == ["first"]
    assert _recorded(db) == {
        name: migrate_mod.fingerprint(files / name) for name in (ONE, TWO)
    }


def test_second_start_applies_nothing(
    db: Any, files: Path, caplog: pytest.LogCaptureFixture
) -> None:
    migrate_mod.migrate()
    with caplog.at_level(logging.INFO, logger="brain.migrate"):
        migrate_mod.migrate()
    assert _notes(db) == ["first"]
    assert any(
        "migrate files: 0 applied, 2 skipped" in record.getMessage()
        for record in caplog.records
    )


def test_changed_file_runs_again(db: Any, files: Path) -> None:
    migrate_mod.migrate()
    _write(files, TWO, "INSERT INTO public.t2104 VALUES ('second');\n")
    migrate_mod.migrate()
    migrate_mod.migrate()
    assert _notes(db) == ["first", "second"]


def test_windows_line_endings_are_not_a_change(db: Any, files: Path) -> None:
    migrate_mod.migrate()
    _write(files, TWO, "INSERT INTO public.t2104 VALUES ('first');\r\n")
    migrate_mod.migrate()
    assert _notes(db) == ["first"]


def test_failed_file_is_not_recorded(db: Any, files: Path) -> None:
    """The half that worked is undone, start-up fails, and the next one retries."""
    broken = "INSERT INTO public.t2104 VALUES ('half'); SELECT 1/0;\n"
    _write(files, TWO, broken)
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate_mod.migrate()
    assert _notes(db) == []
    assert set(_recorded(db)) == {ONE}
    _write(files, TWO, "INSERT INTO public.t2104 VALUES ('whole');\n")
    migrate_mod.migrate()
    assert _notes(db) == ["whole"]


def test_two_starts_apply_once(db: Any, files: Path) -> None:
    _write(
        files, TWO, "SELECT pg_sleep(1); INSERT INTO public.t2104 VALUES ('first');\n"
    )
    failures: list[BaseException] = []

    def start() -> None:
        try:
            migrate_mod.migrate()
        except BaseException as exc:  # noqa: BLE001 - reported by the assert below
            failures.append(exc)

    starts = [threading.Thread(target=start) for _ in range(2)]
    for thread in starts:
        thread.start()
    for thread in starts:
        thread.join(timeout=60)
    assert failures == []
    assert _notes(db) == ["first"]


def test_old_replay_still_works(db: Any, files: Path) -> None:
    """An image from before the record ignores it and runs every file."""
    migrate_mod.migrate()
    before = _recorded(db)
    for path in sorted(files.glob("*.sql")):
        run_sql(path)
    assert _notes(db) == ["first", "first"]
    assert _recorded(db) == before
    migrate_mod.migrate()
    assert _notes(db) == ["first", "first"]


@pytest.mark.parametrize("how", ["argument", "setting"])
def test_force_replays_everything(
    db: Any, files: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    from brain.config import get_settings

    migrate_mod.migrate()
    if how == "setting":
        monkeypatch.setenv("BRAIN_MIGRATE_REPLAY_ALL", "true")
        get_settings.cache_clear()
    migrate_mod.migrate(replay_all=how == "argument")
    assert _notes(db) == ["first", "first"]


def test_start_up_leaves_an_unreviewed_flag_alone(db: Any, files: Path) -> None:
    """Only an admin turns a "Mark as wrong" flag into a correction (#597)."""
    entity_id = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Person', 'Flagged Person') RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.review_flag (item_type, item_id) VALUES ('entity', %s)",
        (entity_id,),
    )
    db.commit()
    migrate_mod.migrate()
    assert db.execute("SELECT action FROM cmap.review_flag").fetchall() == [(None,)]
    assert db.execute("SELECT count(*) FROM cmap.correction").fetchone() == (0,)
