"""A source's reading state across the whole chain (repair plan A2).

``queued`` -> ``reading`` (read_source running) -> ``extracting`` (passages
stored, flat and relationship extraction under way) -> ``read``, or
``partial`` when some passages could not be extracted, or ``failed``.
A passage whose model call failed after its retries is recorded in
``cmap.extraction`` with ``prompt_hash = 'failed'`` and the error text, so
the loss is counted and visible instead of silent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from brain.db import get_pool

logger = logging.getLogger(__name__)

FAILED_HASH = "failed"
MAX_ERROR_CHARS = 2000
NO_CONTENT_ERROR = "no readable content"
# Stands beside the state ``read``: see ``brain.read.kept_marks``.
KEPT_MARKS_ERROR = "the old passages stay: the stored file still shows something that was taken out"
CHUNK_ATTEMPTS = 3
BACKOFF_SECONDS = 1.0


def with_retries[T](
    call: Callable[[], T],
    label: str,
    fatal: tuple[type[BaseException], ...] = (),
) -> T:
    """Run ``call`` up to three times with exponential backoff.

    Exceptions in ``fatal`` (the per-job call cap) are never retried.
    """
    for attempt in range(1, CHUNK_ATTEMPTS + 1):
        try:
            return call()
        except fatal:
            raise
        except Exception as exc:
            if attempt == CHUNK_ATTEMPTS:
                raise
            logger.warning("%s failed (%s); retry %d", label, exc, attempt)
            time.sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


def set_read_state(source_id: str, state: str, error: str | None) -> None:
    """Record where the source stands and, when it matters, why."""
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.source SET read_state = %s, read_error = %s WHERE id = %s",
            (state, error[:MAX_ERROR_CHARS] if error else None, source_id),
        )
        conn.commit()


def record_chunk_failure(chunk_id: str, stage: str, error: str) -> None:
    """Note that this passage's extraction failed after its retries."""
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload, error) "
            "VALUES (%s, %s, %s, '-', '{}'::jsonb, %s) "
            "ON CONFLICT (chunk_id, stage, prompt_hash) DO UPDATE "
            "SET error = EXCLUDED.error, created_at = now()",
            (chunk_id, stage, FAILED_HASH, error[:MAX_ERROR_CHARS]),
        )
        conn.commit()


def clear_chunk_failure(conn: Any, chunk_id: str, stage: str) -> None:
    """Forget an earlier failure once the passage has been extracted."""
    conn.execute(
        "DELETE FROM cmap.extraction WHERE chunk_id = %s AND stage = %s AND prompt_hash = %s",
        (chunk_id, stage, FAILED_HASH),
    )


def failed_chunk_count(conn: Any, source_id: str) -> tuple[int, int]:
    """``(passages with a recorded failure, passages)`` for one source."""
    row = conn.execute(
        "SELECT count(DISTINCT e.chunk_id), "
        "(SELECT count(*) FROM cmap.chunk WHERE source_id = %s) "
        "FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "WHERE c.source_id = %s AND e.error IS NOT NULL",
        (source_id, source_id),
    ).fetchone()
    return int(row[0]), int(row[1])


def lock_source_generation(
    conn: Any, source_id: str, first_chunk_id: str | None
) -> bool:
    """Keep replacement reads from racing a generation's terminal writes."""
    if (
        conn.execute(
            "SELECT 1 FROM cmap.source WHERE id = %s AND retracted_at IS NULL FOR NO KEY UPDATE",
            (source_id,),
        ).fetchone()
        is None
    ):
        return False
    # A failed reread can leave the previous chunks in place. The empty-source
    # completion is the exception so it can still send its failure reply.
    return conn.execute(
        "SELECT (SELECT c.id::text FROM cmap.chunk c WHERE c.source_id = s.id "
        "ORDER BY c.ordinal LIMIT 1) IS NOT DISTINCT FROM %s "
        "AND (s.read_state <> 'failed' "
        "OR (%s::text IS NULL AND s.read_error IS NOT DISTINCT FROM %s)) "
        "AND NOT (s.read_state IN ('queued', 'reading') AND EXISTS ("
        " SELECT 1 FROM cmap.job j WHERE j.kind = 'read_source' "
        " AND j.payload->>'source_id' = s.id::text AND j.state IN ('queued', 'running')"
        ")) FROM cmap.source s WHERE s.id = %s",
        (first_chunk_id, first_chunk_id, NO_CONTENT_ERROR, source_id),
    ).fetchone()[0]


# What a job that did nothing says about itself, in ``payload.skipped`` (#2239).
SKIPPED_SUPERSEDED = (
    "nothing done: the source was read again, replaced or withdrawn, or its last reading failed"
)


def note_skipped(job_id: Any, reason: str | None) -> None:
    """Record on the job why it did nothing; ``None`` forgets an earlier note."""
    if job_id is None:
        return
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET payload = (payload - 'skipped') "
            "|| jsonb_strip_nulls(jsonb_build_object('skipped', %s::text)) WHERE id = %s",
            (reason, job_id),
        )
        conn.commit()


def reopen_failed_source(source_id: str, first_chunk_id: str | None) -> None:
    """Let a job queued again on a failed source do its work (#2239).

    While a source stays ``failed``, its jobs' results count as superseded. That
    is right only when the failure is a reading's: then the passages in place
    are not the ones that were asked for, and the source stays failed.
    """
    if first_chunk_id is None:
        return
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.source s SET read_state = 'extracting', read_error = NULL "
            "WHERE s.id = %s AND s.read_state = 'failed' AND s.retracted_at IS NULL "
            "AND (SELECT c.id::text FROM cmap.chunk c WHERE c.source_id = s.id "
            "ORDER BY c.ordinal LIMIT 1) = %s "
            "AND COALESCE((SELECT j.state FROM cmap.job j WHERE j.kind = 'read_source' "
            "AND j.payload->>'source_id' = s.id::text "
            "ORDER BY j.finished_at DESC NULLS FIRST LIMIT 1), 'done') = 'done'",
            (source_id, first_chunk_id),
        )
        conn.commit()


def finish_source(
    source_id: str, *, generation: tuple[str | None] | None = None
) -> str | None:
    """Finish the current source, or return None if a reread superseded it."""
    with get_pool().connection() as conn:
        if generation is not None and not lock_source_generation(
            conn, source_id, generation[0]
        ):
            return None
        failed, total = failed_chunk_count(conn, source_id)
        if total == 0:
            state, error = "failed", NO_CONTENT_ERROR
        elif failed:
            state, error = (
                "partial",
                f"{failed} of {total} passages could not be read; retry to try them again",
            )
        else:
            state, error = "read", None
        conn.execute(
            "UPDATE cmap.source SET read_state = %s, read_error = "
            "CASE WHEN read_error = %s THEN read_error ELSE %s END WHERE id = %s",
            (state, KEPT_MARKS_ERROR, error, source_id),
        )
        conn.commit()
    return state
