"""Apply the cmap schema migrations: ``python -m brain.migrate``."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg

from brain.config import get_settings
from brain.db import _CONCURRENT_INDEX, bulk_read, get_pool, run_sql
from brain.versions import recompute_if_due, recompute_relation_status

logger = logging.getLogger(__name__)

SQL_DIR = Path(__file__).resolve().parent / "sql"
_CONCURRENT_INDEX_TARGET = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+CONCURRENTLY\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?[\w.]+\s+ON\s+(?:ONLY\s+)?(cmap\.[a-z_][a-z0-9_]*)",
    re.IGNORECASE | re.MULTILINE,
)


def is_concurrent_index(path: Path) -> bool:
    """A CREATE INDEX CONCURRENTLY file: an optional speed-up, built in the background.

    A unique index is a rule, not a speed-up, so it is never deferred.
    """
    found = _CONCURRENT_INDEX.search(path.read_text(encoding="utf-8"))
    return found is not None and found.group(0).split()[1].upper() != "UNIQUE"


def build_concurrent_indexes() -> list[str]:
    """Build CONCURRENTLY index files without holding up start-up.

    A long build on a large table must not keep the API (and its health
    check) down; an interrupted build is dropped and rebuilt next time.
    Returns the names of the files that failed.
    """
    failed: list[str] = []
    frozen = get_settings().brain_legacy_graphrag_frozen
    for path in sorted(SQL_DIR.glob("*.sql")):
        if not is_concurrent_index(path):
            continue
        try:
            if frozen:
                targets = _CONCURRENT_INDEX_TARGET.findall(path.read_text(encoding="utf-8"))
                if targets:
                    with get_pool().connection() as conn:
                        absent = conn.execute(
                            "SELECT 1 FROM unnest(%s::text[]) AS target(name) "
                            "WHERE to_regclass(target.name) IS NULL LIMIT 1",
                            ([table.lower() for table in targets],),
                        ).fetchone()
                    if absent is not None:
                        logger.info("concurrent index skipped (retired table absent): %s", path.name)
                        continue
            run_sql(path)
            logger.info("concurrent index built: %s", path.name)
        except Exception:  # noqa: BLE001 — a missing speed-up never stops the brain
            logger.exception("concurrent index build failed: %s", path.name)
            failed.append(path.name)
    return failed


_RECORD_SQL = """
CREATE SCHEMA IF NOT EXISTS cmap;
CREATE TABLE IF NOT EXISTS cmap.schema_file (
  name text PRIMARY KEY,
  sha256 text NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now(),
  seconds double precision NOT NULL
);
ALTER TABLE cmap.schema_file ENABLE ROW LEVEL SECURITY;
"""


def fingerprint(path: Path) -> str:
    """SHA-256 of a setup file; Windows and Linux copies give the same one."""
    text = path.read_text(encoding="utf-8")  # reads every line ending as \n
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@contextmanager
def _only_one_start_up() -> Iterator[dict[str, str]]:
    """Hold the start-up lock; give the recorded fingerprint of each file.

    The lock belongs to one connection, held (outside any transaction) until
    the run ends. A second container waits for it, at most 15 minutes; past
    that it fails, and the container already serving stays.
    """
    with get_pool().connection() as conn:
        conn.autocommit = True
        try:
            conn.execute("SET statement_timeout = '16min'")
            conn.execute("SET lock_timeout = '15min'")
            conn.execute("SELECT pg_advisory_lock(hashtext('cmap.migrate'))")
            try:
                conn.execute(_RECORD_SQL)
                rows = conn.execute("SELECT name, sha256 FROM cmap.schema_file")
                yield {str(name): str(sha) for name, sha in rows.fetchall()}
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtext('cmap.migrate'))")
        finally:
            conn.execute("RESET statement_timeout")
            conn.execute("RESET lock_timeout")
            conn.autocommit = False


def _apply(path: Path, sha256: str) -> float:
    """Run one file and record it in the same transaction; return its seconds."""
    started = time.monotonic()

    def record(conn: psycopg.Connection) -> None:
        conn.execute(
            "INSERT INTO cmap.schema_file (name, sha256, seconds) VALUES (%s, %s, %s) "
            "ON CONFLICT (name) DO UPDATE SET sha256 = EXCLUDED.sha256, "
            "applied_at = now(), seconds = EXCLUDED.seconds",
            (path.name, sha256, time.monotonic() - started),
        )

    run_sql(path, on_applied=record)
    return time.monotonic() - started


def migrate(replay_all: bool = False) -> None:
    """Apply each new or changed SQL file in ``brain/sql``, in filename order.

    ``cmap.schema_file`` remembers what was applied (#2104). ``replay_all``, or
    the setting ``BRAIN_MIGRATE_REPLAY_ALL``, runs every file again. Optional
    concurrent indexes and the relation-status recompute are left to
    ``after_start_up``.
    """
    replay_all = replay_all or get_settings().brain_migrate_replay_all
    timings: list[tuple[str, float]] = []
    skipped = 0
    with _only_one_start_up() as recorded:
        for path in sorted(SQL_DIR.glob("*.sql")):
            if is_concurrent_index(path):
                continue  # built after start-up by build_concurrent_indexes
            sha256 = fingerprint(path)
            if not replay_all and recorded.get(path.name) == sha256:
                skipped += 1
                continue
            seconds = _apply(path, sha256)
            timings.append((path.name, seconds))
            logger.info("migrate file: %s %.2fs", path.name, seconds)
    slowest = ", ".join(
        f"{name} {seconds:.2f}s"
        for name, seconds in sorted(timings, key=lambda t: t[1], reverse=True)[:5]
    )
    logger.info(
        "migrate files: %d applied, %d skipped in %.1fs; slowest: %s",
        len(timings),
        skipped,
        sum(seconds for _, seconds in timings),
        slowest or "none",
    )


def refresh_relation_status() -> None:
    """Recompute relation statuses (D2) beside a running API.

    #1920: at start-up this held the API down for 12 minutes, planned as
    millions of one-row index probes. ``bulk_read`` reads sequentially and
    bounds the statement; a failure is logged and the next projection
    recomputes. Left to a waiting or running project job, which recomputes
    before it rebuilds the map, and skipped when one already has: each pass
    reads about 5 GB (#1920).
    """
    if get_settings().brain_legacy_graphrag_frozen:
        return

    def due(last: float | None) -> bool:
        if last is not None:
            return False
        with get_pool().connection() as conn:
            return conn.execute(
                "SELECT to_regclass('cmap.relation_fact_dirty') IS NOT NULL "
                "AND to_regclass('cmap.relation') IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM cmap.job "
                "WHERE kind = 'project' AND state IN ('queued', 'running'))"
            ).fetchone() == (True,)

    def run() -> None:
        with get_pool().connection() as conn:
            with bulk_read(conn):
                counts = recompute_relation_status(conn)
            conn.commit()
        logger.info("relation status after start-up: %s", counts)

    try:
        recompute_if_due(due, run)
    except psycopg.Error:
        logger.exception("relation status recompute after start-up failed")


def after_start_up() -> None:
    """The slow, optional work that must not keep the API down.

    Indexes come first: a slow recompute must not hold back the searches that
    wait for them (#1920).
    """
    build_concurrent_indexes()
    refresh_relation_status()


def main() -> None:
    """Apply the whole schema, indexes included, and report success."""
    migrate()
    refresh_relation_status()
    if failed := build_concurrent_indexes():
        raise SystemExit(f"index builds failed: {', '.join(failed)}")
    print("cmap schema applied")


if __name__ == "__main__":
    main()
