"""Postgres access for the brain service."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import psycopg
from psycopg.types.json import Json
from psycopg_pool import ConnectionPool

from brain.config import Settings, get_settings
from brain.questions import pause_job_thread

_pool: ConnectionPool | None = None
# #1920: worker threads fill the shared pool, so a question (and the health
# check) waited for a connection until its searches ran out of time.
_question_pool: ConnectionPool | None = None
_FOR_QUESTION: ContextVar[bool] = ContextVar("for_question", default=False)


@contextmanager
def question_connections() -> Iterator[None]:
    """Take connections from the questions' own pool inside this block."""
    token = _FOR_QUESTION.set(True)
    try:
        yield
    finally:
        _FOR_QUESTION.reset(token)


def uuid_ranges(buckets: int = 32) -> list[tuple[str, str]]:
    """Partition the full UUID space into ``buckets`` contiguous inclusive ranges.

    Slicing large whole-corpus scans on a leading UUID index key keeps each
    query's hash/sort working set inside ``work_mem`` and well under the
    role's 2-minute statement timeout (#1850).
    """
    if buckets <= 1 or 256 % buckets != 0:
        raise ValueError(f"buckets must be a divisor of 256 > 1, got {buckets}")
    step = 256 // buckets
    return [
        (
            f"{start:02x}000000-0000-0000-0000-000000000000",
            f"{start + step - 1:02x}ffffff-ffff-ffff-ffff-ffffffffffff",
        )
        for start in range(0, 256, step)
    ]

# The entity embedding index is IVFFlat (sql/063): the server has too little
# memory to build HNSW over ~67k 1024-dim vectors (2026-12-08). Probing 10 of
# its 100 lists keeps recall high; the iterative scan keeps reading lists
# until filtered queries (one entity type, a similarity floor) fill LIMIT.
VECTOR_SESSION_SETTINGS = (
    "SET ivfflat.probes = 10",
    "SET ivfflat.iterative_scan = relaxed_order",
)


def _configure_connection(conn: psycopg.Connection) -> None:
    """Session settings every pooled connection gets once, when opened.

    A setting the server does not know (an older pgvector) is skipped rather
    than failing the connection.
    """
    for statement in VECTOR_SESSION_SETTINGS:
        try:
            conn.execute(statement)
            conn.commit()
        except psycopg.Error:
            conn.rollback()


_held = threading.local()


class _SharedPool(ConnectionPool):
    """The pool jobs share: a job waits here while a question runs (#1920).

    Jobs already running would otherwise keep the disk busy for minutes. A
    thread that already holds a connection never waits, so it cannot sit on a
    transaction or a lock while paused.
    """

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[psycopg.Connection]:
        depth = getattr(_held, "depth", 0)
        if not depth:
            pause_job_thread()
        with super().connection(timeout) as conn:
            _held.depth = depth + 1
            try:
                yield conn
            finally:
                _held.depth = depth


def get_pool(settings: Settings | None = None) -> ConnectionPool:
    """Return the process-wide connection pool, creating it on first use."""
    global _pool, _question_pool
    for_question = _FOR_QUESTION.get()
    pool = _question_pool if for_question else _pool
    if pool is None:
        cfg = settings if settings is not None else get_settings()
        if cfg.database_url is None:
            raise RuntimeError("DATABASE_URL is not set")
        pool = (ConnectionPool if for_question else _SharedPool)(
            conninfo=cfg.database_url,
            min_size=1,
            max_size=(
                cfg.brain_db_question_pool_size
                if for_question
                else cfg.brain_db_pool_size
            ),
            configure=_configure_connection,
            open=True,
        )
        if for_question:
            _question_pool = pool
        else:
            _pool = pool
    return pool


def check_database(settings: Settings | None = None) -> bool:
    """Return True when Postgres answers SELECT 1."""
    cfg = settings if settings is not None else get_settings()
    if cfg.database_url is None:
        return False
    # Use the shared pool: a separate connection was refused once other
    # clients filled the session pooler's 15 slots (2026-12-13 9:45 PM EST).
    try:
        # Leave room in the five-second probe for graph connect and read (2s each).
        with question_connections(), get_pool(cfg).connection(timeout=0.5) as conn:
            conn.execute("SELECT 1")
    except Exception:
        return False
    return True


_CONCURRENT_INDEX = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+CONCURRENTLY\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
    re.I | re.M,
)


def run_sql(path: str | Path, settings: Settings | None = None) -> None:
    """Execute one SQL file against the database (used by migrations)."""
    cfg = settings if settings is not None else get_settings()
    sql = Path(path).read_text(encoding="utf-8")
    pool = get_pool(cfg)
    concurrent = _CONCURRENT_INDEX.search(sql)
    if concurrent:
        # A concurrent index build cannot run in a transaction, and must be
        # the file's only statement. It takes no write lock while workers run.
        # An interrupted build leaves an INVALID index that IF NOT EXISTS would
        # skip forever, so drop it (concurrently) and build again.
        name = concurrent.group(1)
        with pool.connection() as conn:
            conn.autocommit = True
            try:
                conn.execute("SET statement_timeout = '15min'")
                invalid = conn.execute(
                    "SELECT format('%%I.%%I', n.nspname, c.relname) FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = %s AND NOT i.indisvalid",
                    (name,),
                ).fetchall()
                for (qualified,) in invalid:
                    logging.getLogger(__name__).warning(
                        "dropping invalid index %s before rebuilding it", qualified
                    )
                    conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {qualified}")
                conn.execute(sql)
            finally:
                conn.execute("RESET statement_timeout")
                conn.autocommit = False
        return
    with pool.connection() as conn:
        with conn.cursor() as cur:
            # Re-validating a constraint on a large table can pass the role's
            # 2-minute limit and crash-loop start-up (#768, 2026-12-08).
            cur.execute("SET LOCAL statement_timeout = '15min'")
            cur.execute(sql)
        conn.commit()


# Interview fast lane (issue #604). A job inherits the lane of the code that
# queues it, but only the kinds that process one interview answer may enter
# the interview lane; global rebuilds (resolve, project, communities, ...)
# always go to the main lane.
MAIN_LANE = "main"
INTERVIEW_LANE = "interview"
# #768 1.2/1.3: continuous intake runs on its own two lanes so a 90-day
# onboarding backfill never delays the 30-minute delta, and neither waits
# behind (or blocks) main-lane rebuilds. Ingest/project work they queue
# still goes to the main lane.
INTAKE_LANE = "intake"
INTAKE_BACKFILL_LANE = "intake_backfill"
LANE_KINDS = frozenset(
    {"read_source", "classify_extract", "relations", "interview_reply"}
)
current_lane: ContextVar[str] = ContextVar("current_lane", default=MAIN_LANE)


def lane_for(kind: str, lane: str | None = None) -> str:
    """The lane a job of ``kind`` goes to: explicit, else inherited, else main."""
    if kind not in LANE_KINDS or not get_settings().brain_interview_lane_enabled:
        return MAIN_LANE
    return lane or current_lane.get()


# One named advisory lock for the writes that delete or merge shared entity
# rows (#604 plan Step 4, O3): ``drop_orphaned`` and resolve's write phase.
ENTITY_WRITE_LOCK = 604_0001


def lock_entity_writes(conn: psycopg.Connection) -> None:
    """Hold the entity-write lock until this transaction ends."""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (ENTITY_WRITE_LOCK,))


def try_entity_write_lock(conn: psycopg.Connection, wait_seconds: float) -> bool:
    """Take the session-level entity-write lock, waiting at most ``wait_seconds``."""
    import time  # noqa: PLC0415

    deadline = time.monotonic() + wait_seconds
    while True:
        (got,) = conn.execute(
            "SELECT pg_try_advisory_lock(%s)", (ENTITY_WRITE_LOCK,)
        ).fetchone()
        conn.commit()
        if got:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def release_entity_write_lock(conn: psycopg.Connection) -> None:
    conn.rollback()
    conn.execute("SELECT pg_advisory_unlock(%s)", (ENTITY_WRITE_LOCK,))
    conn.commit()


def yield_entity_write_lock(conn: psycopg.Connection) -> bool:
    """Let a queued entity-lock waiter go first, then take the lock back.

    For a holder of the session lock between its own commits. A resolve run
    holds the lock for hours, so the directory sync (and role lifting) behind
    it never ran (#768, 2026-12-09). Returns whether it yielded.
    """
    (waiting,) = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
        "AND classid = 0 AND objid = %s AND objsubid = 1 AND NOT granted)",
        (ENTITY_WRITE_LOCK,),
    ).fetchone()
    conn.commit()
    if not waiting:
        return False
    release_entity_write_lock(conn)
    # A queued waiter makes the try-lock fail until it has finished.
    try_entity_write_lock(conn, wait_seconds=float("inf"))
    return True


def enqueue_job(
    kind: str,
    payload: dict,
    settings: Settings | None = None,
    lane: str | None = None,
) -> str:
    """Insert one queued job and return its id."""
    pool = get_pool(settings)
    with pool.connection() as conn:
        job_id = insert_job(conn, kind, payload, lane)
        conn.commit()
    return job_id


def insert_job(
    conn: psycopg.Connection, kind: str, payload: dict, lane: str | None = None
) -> str:
    """Queue a job as part of the caller's transaction."""
    row = conn.execute(
        "INSERT INTO cmap.job (kind, payload, lane) VALUES (%s, %s, %s) RETURNING id",
        (kind, Json(payload), lane_for(kind, lane)),
    ).fetchone()
    return str(row[0])


# A source counts as live when it is workspace-visible, not retracted and no newer version replaced it.
LIVE_SOURCE_SQL = (
    "s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
    "AND NOT EXISTS (SELECT 1 FROM cmap.source_version sv "
    "WHERE sv.supersedes_source_id = s.id AND sv.decided_at IS NOT NULL)"
)
