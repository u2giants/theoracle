"""Open email and Teams sources that no conversation leads to any more (#520).

A conversation leads to its current source and, through ``cmap.source_version``,
to the versions before it. Some older ones lost that link, or their conversation,
and stayed open, so the private-talk check over conversations never reads them.

``check_private_messages`` with ``{"old_copies": true}`` sorts them out. One whose
every message stands word for word in open current conversations is ``covered``:
it needs no question. The others get the same questions as any conversation.
``cut_private_messages`` then withdraws the covered ones, after proving it again
and moving over the facts the other conversation lacks, and gives the others a
version without the private lines. A source that was never read has no passages,
reaches no answer, and is left alone.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Json

from brain import storage as storage_mod
from brain.db import insert_job
from brain.intake.ingest import store_version
from brain.intake.moved_facts import NOTE, bring_back, missing_facts, move_facts
from brain.intake.private_talk import drop_private, split_title, with_title
from brain.intake.retract import (
    lock_intake_source_changes,
    retract_or_delete_source_data,
)
from brain.llm import is_billing_refusal

logger = logging.getLogger(__name__)

AT_ONCE = 40  # copies compared with one search for their message times
Turn = dict[str, Any]
Said = tuple[str, datetime, str]  # speaker, time, full text

_OPEN = (
    "s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
    "AND EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id) "
)
_FIND_SQL = (
    "WITH RECURSIVE v(id) AS ("
    "  SELECT source_id FROM cmap.intake_thread WHERE source_id IS NOT NULL "
    "  UNION SELECT sv.supersedes_source_id FROM cmap.source_version sv "
    "  JOIN v ON sv.source_id = v.id AND sv.origin = 'intake_update'"
    ") SELECT s.id::text FROM cmap.source s WHERE s.origin IN ('email', 'teams_chat') "
    "AND s.storage_path LIKE 'cmap/%%/thread.json' AND " + _OPEN +
    "AND (%(only)s::uuid[] IS NULL OR s.id = ANY(%(only)s::uuid[])) "
    "AND NOT EXISTS (SELECT 1 FROM v WHERE v.id = s.id) ORDER BY s.created_at DESC, s.id DESC"
)
# A page for ``check_stored``; the source id stands where a conversation has its key.
LISTED_SQL = (
    "SELECT s.id::text, s.origin, s.id::text, s.created_at, s.title, "
    "CASE WHEN s.ingest_tier = 'rag_only' THEN 'transactional_routine' END "
    "FROM cmap.source s WHERE s.id = ANY(%(only)s::uuid[]) AND s.retracted_at IS NULL "
    "AND (%(at)s::timestamptz IS NULL "
    "OR (s.created_at, s.id) < (%(at)s::timestamptz, %(id)s::uuid)) "
    "ORDER BY s.created_at DESC, s.id DESC LIMIT %(n)s"
)
_CURRENT_SQL = (
    "SELECT DISTINCT i.sent_at, s.id::text, s.storage_path FROM cmap.intake_item i "
    "JOIN cmap.intake_thread t ON t.origin = i.origin AND t.thread_key = i.thread_key "
    "JOIN cmap.source s ON s.id = t.source_id "
    "WHERE i.origin = %s AND i.sent_at = ANY(%s) AND t.verdict = 'kept' AND " + _OPEN
)


def _file(path: str) -> list[Turn]:
    data = json.loads(storage_mod.get_storage().download(path))
    return data["turns"] if isinstance(data, dict) else data


def render(conn: Any, _origin: str, source_id: str) -> list[Turn]:
    """The messages of a stored copy, from its own file."""
    path = conn.execute(
        "SELECT storage_path FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()[0]
    return _file(path)


def _said(turns: list[Turn]) -> list[Said] | None:
    """The messages to compare; None when a time in them cannot be read."""
    out = []
    for turn in turns:
        try:
            at = datetime.fromisoformat(turn["timestamp"])
        except (KeyError, TypeError, ValueError):
            return None
        if at.tzinfo is None:
            return None
        out.append((str(turn.get("speaker")), at.astimezone(UTC), turn.get("text") or ""))
    return out


def covering(conn: Any, copies: list[tuple[str, str]]) -> dict[str, str]:
    """The copies (id, origin) that say nothing the current conversations do not.

    Each with the conversation that holds most of its lines. Sender, time and full
    text of every message must be the same; anything else is not proof.
    """
    said: dict[str, tuple[str, list[Said]]] = {}
    times: dict[str, set[datetime]] = defaultdict(set)
    for source_id, origin in copies:
        messages = _said(render(conn, origin, source_id))
        if messages:
            said[source_id] = (origin, messages)
            times[origin].update(at for _, at, _ in messages)
    current: dict[tuple[str, datetime], dict[str, str]] = defaultdict(dict)
    for origin, wanted in times.items():
        for at, other, path in conn.execute(_CURRENT_SQL, (origin, list(wanted))).fetchall():
            current[(origin, at.astimezone(UTC))][other] = path
    read: dict[str, set[Said]] = {}
    out = {}
    for source_id, (origin, messages) in said.items():
        paths: dict[str, str] = {}
        for _, at, _ in messages:
            paths |= current.get((origin, at), {})
        for other, path in paths.items():
            if other not in read:
                read[other] = set(_said(_file(path)) or [])
        if all(any(message in read[other] for other in paths) for message in messages):
            lines = {
                other: sum(m[2].count("\n") + 1 for m in messages if m in read[other])
                for other in sorted(paths)
            }
            out[source_id] = max(lines, key=lines.__getitem__)
    return out


def sort_out(conn: Any, only: bool | list[str]) -> dict[str, Any]:
    """The old copies as ``covered`` and, as ``threads``, the ones to ask about."""
    ids = [
        row[0]
        for row in conn.execute(_FIND_SQL, {"only": None if only is True else only}).fetchall()
    ]
    covered: dict[str, str] = {}
    for start in range(0, len(ids), AT_ONCE):
        rows = conn.execute(
            "SELECT id::text, origin FROM cmap.source WHERE id = ANY(%s::uuid[])",
            (ids[start : start + AT_ONCE],),
        ).fetchall()
        covered |= covering(conn, rows)
    return {"covered": covered, "threads": [i for i in ids if i not in covered]}


def settle(conn: Any, source_id: str, *, covered: bool) -> str:
    """Withdraw a covered copy, or give another one a version without its private lines."""
    try:
        outcome = _withdraw(conn, source_id) if covered else _cut(conn, source_id)
    except Exception as exc:  # one bad copy must not stop the rest
        conn.rollback()
        if is_billing_refusal(exc):
            raise
        logger.warning("old copy %s failed: %s", source_id, type(exc).__name__)
        return "failed"
    conn.commit()
    return outcome


def undo(conn: Any, source_ids: list[str]) -> dict[str, int]:
    """Bring covered copies back, one transaction each, and count what happened."""
    counts: dict[str, int] = {}
    for source_id in source_ids:
        outcome = bring_back(conn, source_id)
        conn.commit()
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def _still_there(conn: Any, source_id: str) -> bool:
    lock_intake_source_changes(conn)
    return bool(conn.execute(_FIND_SQL, {"only": [source_id]}).fetchall())


def _withdraw(conn: Any, source_id: str) -> str:
    if not _still_there(conn, source_id):
        return "gone"
    origin = conn.execute(
        "SELECT origin FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()[0]
    new = covering(conn, [(source_id, origin)])
    if not new:  # the current conversation has changed since; the next check asks about it
        return "no_longer_covered"
    facts = missing_facts(conn, source_id, new[source_id])
    if facts is None:
        logger.warning("old copy %s stays: a fact has no passage in its cover", source_id)
        return "fact_without_a_place"
    note = move_facts(conn, facts)
    # Some copies are recorded as the newer version of the conversation that covers
    # them; it would stay hidden behind a withdrawn source.
    record = conn.execute(
        "DELETE FROM cmap.source_version WHERE source_id = %s AND supersedes_source_id = %s "
        "AND origin = 'intake_update' RETURNING decided_at::text",
        (source_id, new[source_id]),
    ).fetchone()
    if record:
        note |= {"newer_than": new[source_id], "decided_at": record[0]}
    conn.execute(
        "UPDATE cmap.source SET read_notes = COALESCE(read_notes, '{}') || %s::jsonb WHERE id = %s",
        (Json({NOTE: note}), source_id),
    )
    retract_or_delete_source_data(conn, [source_id], replaced_by=new)
    return "withdrawn"


def _cut(conn: Any, source_id: str) -> str:
    row = conn.execute(
        "SELECT origin, external_ref, title, effective_date, ingest_tier, map_eligible "
        "FROM cmap.source WHERE id = %s",
        (source_id,),
    ).fetchone()
    if row is None:
        return "gone"
    origin, key, title, day, tier, map_eligible = row
    # Before the lock: its file never changes, and an answer may have to be asked for.
    result = drop_private(conn, with_title(render(conn, origin, source_id), title), origin)
    if result is None:
        return "waiting"
    if not result.lines:
        return "unchanged"
    if not _still_there(conn, source_id):
        return "gone"
    title, turns = split_title(result.turns)
    if not turns:
        retract_or_delete_source_data(conn, [source_id])
        return "empty"
    data = json.dumps(
        {"private_lines_removed": result.lines, "copy_of": source_id, "turns": turns},
        ensure_ascii=False,
        indent=0,
    ).encode("utf-8")
    new_id = store_version(
        conn,
        data,
        origin=origin,
        key=key,
        title=title,
        day=day,
        routing=(tier, map_eligible),
        audience=("workspace", [], None),
    )
    conn.execute("UPDATE cmap.source SET private_cut = true WHERE id = %s", (new_id,))
    conn.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now())",
        (new_id, source_id),
    )
    retract_or_delete_source_data(conn, [source_id], cut_by={source_id: new_id})
    insert_job(conn, "read_source", {"source_id": new_id})
    return "versioned"
