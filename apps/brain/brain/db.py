"""Postgres access for the brain service."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Json
from psycopg_pool import ConnectionPool

from brain.config import Settings, get_settings
from brain.questions import pause_job_thread

_pool: ConnectionPool | None = None
# #1920: worker threads fill the shared pool, so a question (and the health
# check) waited for a connection until its searches ran out of time.
_question_pool: ConnectionPool | None = None
# Every other API request waited the same way behind the jobs. They get a pool of
# their own too, so a slow page cannot use up the questions' connections.
_page_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()
_USED_BY: ContextVar[str] = ContextVar("connections_used_by", default="jobs")
logger = logging.getLogger(__name__)

# For every connection to a database. On 2026-12-25 the network dropped 11 of them
# with a statement on its way, and each job waited over 15 minutes for an answer:
# Linux gives up only after 15 tries. Now it is an error after about a minute and
# the job is tried again. A long query is not cut: the server's machine still
# acknowledges.
NETWORK_LIMITS: dict[str, Any] = {
    "keepalives": 1,
    "keepalives_idle": 30,  # seconds
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60_000,  # milliseconds
}
# The health check logs only when the database turns unhealthy, not on every probe.
_database_unhealthy = False


@contextmanager
def _connections_for(user: str) -> Iterator[None]:
    token = _USED_BY.set(user)
    try:
        yield
    finally:
        _USED_BY.reset(token)


def question_connections() -> AbstractContextManager[None]:
    """Take connections from the questions' own pool inside this block."""
    return _connections_for("questions")


def for_question() -> bool:
    """True inside ``question_connections``: a person waits for this work."""
    return _USED_BY.get() == "questions"


def page_connections() -> AbstractContextManager[None]:
    """Take connections from the API requests' own pool inside this block."""
    return _connections_for("pages")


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

# The entity embedding IVFFlat index (sql/063) was retired in sql/167 once
# answer search and resolve._shortlist moved to entity_embedding_bq_hnsw_idx
# (sql/089) + cmap.entity_vector (sql/158); no IVFFlat indexes remain.
VECTOR_SESSION_SETTINGS: tuple[str, ...] = ()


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


def _restore_session(conn: psycopg.Connection) -> None:
    """Undo a session limit a borrower set, before the next one gets it (#1921)."""
    if getattr(conn, "limits_set", False):
        conn.execute("RESET idle_in_transaction_session_timeout")
        conn.execute("RESET statement_timeout")
        conn.commit()
        conn.limits_set = False


_held = threading.local()

# A stopping process ends its jobs' statements. The database finishes a statement
# whose client has gone: two 60 s reads a stopped app left behind took the disk
# from the first question after a release (#1920).
STOP_CANCEL_S = 3.0
_stopping = threading.Event()
# Each held connection with the mark of the job that took it.
_job_conns: dict[psycopg.Connection, threading.Event | None] = {}
_job_conns_lock = threading.Lock()
_job_mark: ContextVar[threading.Event | None] = ContextVar("job_cut_mark", default=None)
_unmarked_cut = threading.Event()  # cut on a thread that carries no job's mark


class Stopping(Exception):
    """This process is stopping: its jobs start nothing more."""


def stopping() -> bool:
    return _stopping.is_set()


def _mark_cut(mark: threading.Event | None) -> None:
    (mark or _unmarked_cut).set()


@contextmanager
def job_run() -> Iterator[Callable[[], bool]]:
    """Around one job: yields whether the stop has cut anything the job did.

    A job can catch a cut and return as if done, so its return does not tell.
    """
    mark = threading.Event()
    token = _job_mark.set(mark)
    try:
        yield lambda: mark.is_set() or _unmarked_cut.is_set()
    finally:
        _job_mark.reset(token)


def end_job_reads(wait_s: float = STOP_CANCEL_S) -> None:
    """Cancel what this process's jobs are running, and let them start no more.

    Only connections this process's job pool handed out are touched.
    """
    _stopping.set()
    until = time.monotonic() + wait_s
    while True:
        with _job_conns_lock:
            held = list(_job_conns.items())
        if not held or time.monotonic() >= until:
            return
        for conn, mark in held:
            if conn.closed or conn.info.transaction_status != psycopg.pq.TransactionStatus.ACTIVE:
                continue
            _mark_cut(mark)
            try:
                conn.cancel_safe(timeout=1.0)
            except Exception as exc:  # noqa: BLE001 - the stop goes on
                logger.warning("could not cancel a job's statement: %s", type(exc).__name__)
        time.sleep(0.1)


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
        if stopping():
            _mark_cut(_job_mark.get())
            raise Stopping("the brain is stopping")
        with super().connection(timeout) as conn:
            with _job_conns_lock:
                # Shutdown may have started while we waited for a connection.
                if stopping():
                    _mark_cut(_job_mark.get())
                    raise Stopping("the brain is stopping")
                _job_conns[conn] = _job_mark.get()
            _held.depth = depth + 1
            try:
                yield conn
            finally:
                _held.depth = depth
                with _job_conns_lock:
                    _job_conns.pop(conn, None)


def _slot_pool(used_by: str) -> ConnectionPool | None:
    if used_by == "questions":
        return _question_pool
    if used_by == "pages":
        return _page_pool
    return _pool


def get_pool(settings: Settings | None = None) -> ConnectionPool:
    """Return the caller's process-wide connection pool, creating it on first use."""
    global _pool, _question_pool, _page_pool
    used_by = _USED_BY.get()
    pool = _slot_pool(used_by)
    if pool is not None:
        return pool
    with _pool_lock:
        pool = _slot_pool(used_by)
        if pool is not None:
            return pool
        cfg = settings if settings is not None else get_settings()
        if cfg.database_url is None:
            raise RuntimeError("DATABASE_URL is not set")
        pool = (_SharedPool if used_by == "jobs" else ConnectionPool)(
            conninfo=cfg.database_url,
            kwargs=NETWORK_LIMITS,
            min_size=1,
            max_size={
                "questions": cfg.brain_db_question_pool_size,
                "pages": cfg.brain_db_page_pool_size,
                "jobs": cfg.brain_db_pool_size,
            }[used_by],
            configure=_configure_connection,
            reset=_restore_session,
            open=True,
        )
        if used_by == "questions":
            _question_pool = pool
        elif used_by == "pages":
            _page_pool = pool
        else:
            _pool = pool
        return pool


def close_pools() -> None:
    """Close and clear all process-wide connection pools."""
    global _pool, _question_pool, _page_pool
    with _pool_lock:
        pools = (_pool, _question_pool, _page_pool)
        _pool = None
        _question_pool = None
        _page_pool = None
        for pool in pools:
            if pool is not None:
                pool.close()


def check_database(settings: Settings | None = None) -> bool:
    """Return True when Postgres answers SELECT 1."""
    global _database_unhealthy
    cfg = settings if settings is not None else get_settings()
    if cfg.database_url is None:
        return False
    # Use the shared pool: a separate connection was refused once other
    # clients filled the session pooler's 15 slots (2026-12-13 9:45 PM EST).
    try:
        # Leave room in the five-second probe for graph connect and read (2s each).
        with question_connections(), get_pool(cfg).connection(timeout=0.5) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        if not _database_unhealthy:
            logger.warning("database health check failed (%s); reporting unhealthy", type(exc).__name__)
        _database_unhealthy = True
        return False
    _database_unhealthy = False
    return True


_CONCURRENT_INDEX = re.compile(
    r"^\s*(CREATE\s+(?:UNIQUE\s+)?|DROP\s+)INDEX\s+CONCURRENTLY\s+"
    r"(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?:(\w+)\.)?(\w+)",
    re.I | re.M,
)
_SQL_COMMENT = re.compile(r"--[^\n]*")


# #1920: labels written since sql/105 live in cmap.chunk_kind; older ones stay
# in the passage row. The only way to read a label; alias the chunk table c.
PASSAGE_KIND_SQL = (
    "COALESCE((SELECT k.passage_kind FROM cmap.chunk_kind k "
    "WHERE k.chunk_id = c.id), c.passage_kind)"
)


EDGE_LOAD_TIMEOUT = "20min"

# #1921: mention and chunk keys are random, so index probes across the whole map
# cost a disk seek each (hours). One pass over each table costs minutes.
_BULK_READ_SETTINGS = (
    ("statement_timeout", EDGE_LOAD_TIMEOUT),
    ("enable_nestloop", "off"),
    ("enable_indexscan", "off"),
    ("enable_indexonlyscan", "off"),
    ("enable_bitmapscan", "off"),
    ("work_mem", "128MB"),
    ("cursor_tuple_fraction", "1"),
)


@contextmanager
def bulk_read(conn: psycopg.Connection) -> Iterator[None]:
    """Plan the whole-map reads inside this block as sequential passes.

    The caller's settings come back afterwards; after a failed statement the
    rollback restores them.
    """
    names = [name for name, _value in _BULK_READ_SETTINGS]
    previous = conn.execute(
        "SELECT " + ", ".join(["current_setting(%s)"] * len(names)), names
    ).fetchone()
    for setting in _BULK_READ_SETTINGS:
        conn.execute("SELECT set_config(%s, %s, true)", setting)
    yield
    for setting in zip(names, previous, strict=True):
        conn.execute("SELECT set_config(%s, %s, true)", setting)


@contextmanager
def index_only_pass(conn: psycopg.Connection) -> Iterator[None]:
    """Inside ``bulk_read``, for one statement: read a small index, not its table.

    ``bulk_read`` forbids every index read, because a plain index scan by a
    random key fetches the table a row at a time, which takes hours (#1921).
    An index that already holds every column asked for is read without the
    table, except for pages changed since the last vacuum, and the rows are the
    same either way. Merge joins stay off here: with index reads allowed the
    planner would walk a second index in key order and fetch its table row by
    row. Use it only for a statement whose plan you have seen.
    """
    names = ("enable_indexscan", "enable_indexonlyscan", "enable_mergejoin")
    previous = conn.execute(
        "SELECT " + ", ".join(["current_setting(%s)"] * len(names)), names
    ).fetchone()
    for name, value in zip(names, ("on", "on", "off"), strict=True):
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))
    yield
    for name, value in zip(names, previous, strict=True):
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))


def run_sql(
    path: str | Path,
    settings: Settings | None = None,
    on_applied: Callable[[psycopg.Connection], None] | None = None,
) -> None:
    """Execute one SQL file against the database (used by migrations).

    ``on_applied`` runs in the file's own transaction, so what it writes is
    kept only if the file is. (A concurrent index build has no transaction:
    there it runs once the build has succeeded.)
    """
    cfg = settings if settings is not None else get_settings()
    sql = Path(path).read_text(encoding="utf-8")
    pool = get_pool(cfg)
    concurrent = _CONCURRENT_INDEX.search(sql)
    if concurrent:
        # Concurrent index builds/drops cannot run in a transaction and take no
        # write lock while workers run. Multi-statement SQL sent in one call
        # runs in an implicit transaction block even with autocommit=True, so
        # DROP INDEX CONCURRENTLY files execute one statement at a time. For
        # CREATE, an interrupted build leaves an INVALID index that IF NOT
        # EXISTS would skip forever, so drop it (concurrently) first.
        is_drop = concurrent.group(1).strip().upper().startswith("DROP")
        name = concurrent.group(3)
        with pool.connection() as conn:
            conn.autocommit = True
            try:
                conn.execute("SET statement_timeout = '15min'")
                if is_drop:
                    statements = [
                        stmt.strip()
                        for stmt in _SQL_COMMENT.sub("", sql).split(";")
                        if stmt.strip()
                    ]
                    for statement in statements:
                        conn.execute(statement)
                else:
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
                if on_applied is not None:
                    on_applied(conn)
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
        if on_applied is not None:
            on_applied(conn)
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


def lock_entity_writes(conn: psycopg.Connection, max_wait: str = "20min") -> None:
    """Hold the entity-write lock until this transaction ends.

    Only the wait gets ``max_wait``: the line alone outlived the 2-minute
    statement limit and failed the job that stood in it (#768, #1920). The
    caller's own limit is back before its next statement.
    """
    previous = conn.execute("SELECT current_setting('statement_timeout')").fetchone()[0]
    conn.execute("SELECT set_config('statement_timeout', %s, true)", (max_wait,))
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (ENTITY_WRITE_LOCK,))
    conn.execute("SELECT set_config('statement_timeout', %s, true)", (previous,))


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


def checked_file_sql(alias: str) -> str:
    """While the switch is on, hide an email file, or a chat's PDF or picture, that has
    not passed the private-paper check, and any chat or ClickUp file it could not read
    (#2047). An unreadable file someone looked at (version ``hand``) is shown. A second
    switch hides a file its email did not allow (Q66), until a later email allows it.
    Each setting is read once per query."""
    return (
        f"({alias}.read_error IS DISTINCT FROM 'skipped:email_text' OR NOT COALESCE("
        "(SELECT hide_refused_files FROM cmap.worker_setting WHERE id), false)) AND "
        f"({alias}.file_check IS NOT DISTINCT FROM 'passed' "
        f"OR ({alias}.file_check IS NOT DISTINCT FROM 'unreadable' "
        f"AND {alias}.file_check_version IS NOT DISTINCT FROM 'hand') "
        f"OR {alias}.provider_item_type IS DISTINCT FROM 'attachment' "
        f"OR {alias}.origin IS NULL OR {alias}.origin NOT IN ('email', 'teams_chat', 'clickup') "
        f"OR ({alias}.file_check IS DISTINCT FROM 'unreadable' AND ({alias}.origin = 'clickup' "
        f"OR ({alias}.origin = 'teams_chat' AND {alias}.kind NOT IN ('pdf', 'image')))) "
        "OR NOT COALESCE("
        "(SELECT hide_unchecked_files FROM cmap.worker_setting WHERE id), false))"
    )


# A source counts as live when it is workspace-visible, not retracted and no newer version replaced it.
LIVE_SOURCE_SQL = (
    f"s.retracted_at IS NULL AND s.visibility_scope = 'workspace' AND {checked_file_sql('s')} "
    "AND NOT EXISTS (SELECT 1 FROM cmap.source_version sv "
    "WHERE sv.supersedes_source_id = s.id AND sv.decided_at IS NOT NULL)"
)
