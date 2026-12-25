"""Apply the cmap schema migrations: ``python -m brain.migrate``."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import psycopg

from brain.corrections import migrate_review_flags
from brain.db import _CONCURRENT_INDEX, get_pool, run_sql
from brain.versions import recompute_relation_status

logger = logging.getLogger(__name__)

SQL_DIR = Path(__file__).resolve().parent / "sql"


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
    for path in sorted(SQL_DIR.glob("*.sql")):
        if not is_concurrent_index(path):
            continue
        try:
            run_sql(path)
            logger.info("concurrent index built: %s", path.name)
        except Exception:  # noqa: BLE001 — a missing speed-up never stops the brain
            logger.exception("concurrent index build failed: %s", path.name)
            failed.append(path.name)
    return failed


def migrate() -> None:
    """Apply every SQL file in ``brain/sql`` in filename order, then data steps.

    Each file is idempotent, so running this repeatedly is safe. The
    review-flag backfill (G1) and the relation-status recompute (D2) run after
    the SQL so their values come from the one shared Python code; both are
    idempotent and log counts. Optional concurrent indexes are left to
    ``build_concurrent_indexes``.
    """
    timings: list[tuple[str, float]] = []
    for path in sorted(SQL_DIR.glob("*.sql")):
        if is_concurrent_index(path):
            continue  # built after start-up by build_concurrent_indexes
        started = time.monotonic()
        run_sql(path)
        seconds = time.monotonic() - started
        timings.append((path.name, seconds))
        logger.info("migrate file: %s %.2fs", path.name, seconds)
    slowest = ", ".join(
        f"{name} {seconds:.2f}s"
        for name, seconds in sorted(timings, key=lambda t: t[1], reverse=True)[:5]
    )
    logger.info(
        "migrate files: %d applied in %.1fs; slowest: %s",
        len(timings),
        sum(seconds for _, seconds in timings),
        slowest,
    )
    with get_pool().connection() as conn:
        counts = migrate_review_flags(conn)
        conn.commit()
        # The whole-table status recompute outgrew the role's statement
        # timeout and crash-looped start-up (2026-12-07). Bounded at 15 min;
        # past that start-up goes on, and the next projection recomputes it.
        conn.execute("SET LOCAL statement_timeout = '15min'")
        try:
            status_counts: dict[str, int] | str = recompute_relation_status(conn)
            conn.commit()
        except psycopg.errors.QueryCanceled:
            conn.rollback()
            status_counts = "skipped: timed out, the next projection recomputes it"
            logger.warning("relation status recompute timed out at start-up; skipped")
    logger.info(
        "migrate data steps: review_flag→correction %s, relation status %s",
        counts,
        status_counts,
    )


def main() -> None:
    """Apply the whole schema, indexes included, and report success."""
    migrate()
    if failed := build_concurrent_indexes():
        raise SystemExit(f"index builds failed: {', '.join(failed)}")
    print("cmap schema applied")


if __name__ == "__main__":
    main()
