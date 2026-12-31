"""Who sent each message, for conversations read before that was stored (#3159).

Free: no model and no new reading. A stored conversation keeps the file its
passages were cut from. Its messages are stored only when every passage still
follows from them; otherwise an empty row says so, and the careful guess of
``read/writer.py`` stays. A run that stops goes on where it was. A file that could
not be fetched just now gets no row, so a later run takes it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from typing import Any

import httpx
from psycopg.types.json import Json

from brain import storage as storage_mod
from brain.db import get_pool
from brain.read.transcript import Turn, parse_turns
from brain.read.writer import fingerprint

logger = logging.getLogger(__name__)

AT_ONCE = 100
DOWNLOADS = 4
WAITS = (1, 4, 15)  # seconds before a failed download is tried again

_NEXT_SQL = (
    "SELECT s.id::text, s.storage_path FROM cmap.source s "
    "WHERE s.id > %s::uuid AND s.storage_path LIKE 'cmap/%%/thread.json' "
    "AND s.retracted_at IS NULL "
    "AND EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id) "
    "AND NOT EXISTS (SELECT 1 FROM cmap.conversation_messages m WHERE m.source_id = s.id) "
    "ORDER BY s.id LIMIT %s"
)


def _follows(passages: Sequence[tuple[Any, str]], turns: Sequence[Turn]) -> bool:
    """Whether every ``(turn number, text)`` was cut from these messages, in this order."""
    said = [f"{turn.speaker}: {turn.text.strip()}" for turn in turns]
    if not passages or passages[0][0] != 1:
        return False
    ends = [*(later[0] for _, later in pairwise(passages)), len(turns) + 1]
    for (first, text), end in zip(passages, ends, strict=True):
        if not isinstance(first, int) or not isinstance(end, int) or not 1 <= first <= len(turns):
            return False
        label = f"{turns[first - 1].speaker}: "
        piece = text.startswith(label) and text.removeprefix(label) in turns[first - 1].text
        # A piece of one long message, or whole messages up to the next passage.
        if text != "\n".join(said[first - 1 : end - 1]) and not (piece and 0 <= end - first <= 1):
            return False
    return True


def store_messages(conn: Any, source_id: str, turns: Sequence[Turn] | None) -> bool:
    """Write who sent each message; an empty row when the passages do not follow from them."""
    passages = conn.execute(
        "SELECT locator->'turn', text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
        (source_id,),
    ).fetchall()
    known = turns is not None and _follows(passages, turns)
    messages = [
        # A break in the sender's name is a line of the passage too.
        [t.speaker, t.t0, f"{t.speaker}: {t.text.strip()}".count("\n") + 1]
        for t in turns or ()
    ]
    conn.execute(
        "INSERT INTO cmap.conversation_messages (source_id, messages, passages) "
        "VALUES (%s, %s, %s) ON CONFLICT (source_id) DO UPDATE "
        "SET messages = EXCLUDED.messages, passages = EXCLUDED.passages",
        (
            source_id,
            Json(messages) if known else None,
            [fingerprint(*passage) for passage in passages] if known else [],
        ),
    )
    return known


def messages_in(data: bytes) -> list[Turn] | None:
    """The messages of a stored conversation file; None when it is none."""
    try:
        return [turn for turn in parse_turns(data.decode("utf-8")) if turn.text.strip()]
    except ValueError:
        return None


def _turns(path: str) -> tuple[bool, list[Turn] | None]:
    """Whether the answer is final, and the messages; a missing file has none."""
    for wait in (*WAITS, None):
        try:
            return True, messages_in(storage_mod.get_storage().download(path))
        except (storage_mod.StorageError, httpx.HTTPError) as exc:
            if getattr(exc, "status", None) == 404:
                return True, None
            if wait is None:
                logger.warning("a stored conversation could not be fetched now", exc_info=True)
            else:
                time.sleep(wait)
    return False, None


def handle_fill_messages(job: dict[str, Any]) -> None:
    """Store the messages of old conversations; ``{"limit": n}`` stops after n of them."""
    left = (job.get("payload") or {}).get("limit")
    after, stored, unknown, later = "00000000-0000-0000-0000-000000000000", 0, 0, 0
    with ThreadPoolExecutor(DOWNLOADS) as pool:
        while left is None or left > 0:
            with get_pool().connection() as conn:
                rows = conn.execute(
                    _NEXT_SQL, (after, AT_ONCE if left is None else min(left, AT_ONCE))
                ).fetchall()
            if not rows:
                break
            files = list(pool.map(_turns, [path for _, path in rows]))
            if len(files) == AT_ONCE and not any(final for final, _ in files):
                raise storage_mod.StorageError("no stored conversation can be fetched")
            with get_pool().connection() as conn:
                for (source_id, _), (final, turns) in zip(rows, files, strict=True):
                    if not final:
                        later += 1
                        continue
                    # A reading of the same conversation at this moment writes its own row.
                    if not conn.execute(
                        "SELECT 1 FROM cmap.source WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED",
                        (source_id,),
                    ).fetchone():
                        continue
                    known = store_messages(conn, source_id, turns)
                    stored, unknown = stored + known, unknown + (not known)
                conn.commit()
            after = rows[-1][0]
            left = None if left is None else left - len(rows)
    logger.info(
        "messages stored for %d old conversations, %d left alone, %d for a later run",
        stored,
        unknown,
        later,
    )
