"""A1 source-side capture (#768): read-only Graph check of the frozen email replay.

Selects the frozen 138-item replay with the same seeded query as the private A1
manifest, looks each conversation up directly in Microsoft Graph in the
mailboxes of roster employees who sent or received it, and compares the
source-side message IDs with Oracle's intake copies. Writes nothing; logs only
counts and SHA-256 digests (never message IDs, subjects, or addresses).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable
from statistics import median
from threading import get_ident
from typing import Any

logger = logging.getLogger(__name__)

SEED = "a1-2026-12-13"
EXPECTED_REPLAY_COUNT = 138
EXPECTED_REPLAY_MD5 = "9bf6388662dcc32bf96f2600d40d6eb6"

REPLAY_SQL = """
WITH x AS (
  SELECT i.id, coalesce(i.drop_reason, 'none') AS dr, t.verdict,
    row_number() OVER (PARTITION BY coalesce(i.drop_reason, 'none'), t.verdict
                       ORDER BY md5(i.id::text || %(seed)s)) AS r
  FROM cmap.intake_item i
  JOIN cmap.intake_thread t ON t.origin = i.origin AND t.thread_key = i.thread_key
  WHERE i.origin = 'email' AND coalesce(i.drop_reason, '') <> 'secret'
    AND i.retracted_at IS NULL)
SELECT x.id::text, i.raw FROM x JOIN cmap.intake_item i ON i.id = x.id
WHERE (dr = 'none' AND verdict = 'kept' AND r <= 40)
   OR (dr = 'none' AND verdict = 'dropped' AND r <= 15)
   OR (dr = 'none' AND verdict = 'pending' AND r <= 15)
   OR (dr <> 'none' AND r <= 6)
"""
FROZEN_SQL = (
    "SELECT id::text, raw FROM cmap.intake_item WHERE id = ANY(%(ids)s::uuid[])"
)
ORACLE_SQL = (
    "SELECT raw->>'conversationId', raw->>'internetMessageId', retracted_at IS NOT NULL "
    "FROM cmap.intake_item WHERE origin = 'email' AND raw->>'conversationId' = ANY(%s)"
)
ROSTER_SQL = (
    "SELECT lower(email) FROM cmap.intake_roster WHERE active AND email IS NOT NULL"
    " AND 'email' = ANY(origins)"
)

# Per mailbox: start of its collection window, and its newest collected watermark.
WINDOW_SQL = (
    "SELECT lower(r.email), r.backfill_done_at - make_interval(days => r.backfill_days), "
    "(cs.cursor->>r.employee_id::text)::timestamptz FROM cmap.intake_roster r "
    "LEFT JOIN cmap.connector_state cs ON cs.origin = 'email' "
    "WHERE r.active AND r.email IS NOT NULL AND 'email' = ANY(r.origins)"
)

# B1 loss trace: is an in-window missing message stored under another thread?
IDENTITY_SQL = (
    "SELECT DISTINCT lower(trim(both '<> ' from raw->>'internetMessageId')), thread_key "
    "FROM cmap.intake_item WHERE origin = 'email' "
    "AND lower(trim(both '<> ' from raw->>'internetMessageId')) = ANY(%s)"
)
# Delta reads use receivedDateTime >= watermark - 15 min.
LATE_AFTER_SECONDS = 15 * 60
TRACE_FOLDERS = ("inbox", "sentitems", "archive")

Lookup = Callable[[str, str], list[dict[str, Any]]]


class _FolderLookupResult(list[dict[str, Any]]):
    def __init__(self, messages: list[dict[str, Any]], failures: list[str]):
        super().__init__(messages)
        self.failures = failures


def _digest(values: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(values)).encode()).hexdigest()


def _addresses(raw: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for key in ("from", "sender"):
        addr = ((raw.get(key) or {}).get("emailAddress") or {}).get("address")
        if addr:
            out.add(str(addr).lower())
    for key in ("toRecipients", "ccRecipients"):
        for r in raw.get(key) or []:
            addr = (r.get("emailAddress") or {}).get("address")
            if addr:
                out.add(str(addr).lower())
    return out


def capture(
    conn: Any, lookup: Lookup, frozen_ids: list[str] | None = None
) -> dict[str, Any]:
    """Compare Graph source copies with Oracle copies for the frozen replay.

    ``frozen_ids`` (from the job payload) pins the exact replay; otherwise the
    seeded query is re-run and the digest shows whether it still matches.
    """
    if frozen_ids:
        rows = conn.execute(FROZEN_SQL, {"ids": frozen_ids}).fetchall()
    else:
        rows = conn.execute(REPLAY_SQL, {"seed": SEED}).fetchall()
    ids = sorted(r[0] for r in rows)  # byte order == Postgres COLLATE "C"
    replay_md5 = hashlib.md5(",".join(ids).encode()).hexdigest()  # noqa: S324 - matches manifest
    roster = {r[0] for r in conn.execute(ROSTER_SQL).fetchall()}

    pairs: set[tuple[str, str]] = set()
    conversations: set[str] = set()
    no_mailbox = 0
    for _id, raw in rows:
        raw = raw or {}
        cid = raw.get("conversationId")
        if not cid:
            continue
        conversations.add(cid)
        boxes = _addresses(raw) & roster
        if not boxes:
            no_mailbox += 1
        pairs.update((box, cid) for box in boxes)

    failures: dict[str, int] = {}
    source_copies = 0
    source_ids: set[str] = set()
    # Per message: (earliest received, earliest window start, newest watermark).
    received: dict[str, tuple[Any, Any, Any]] = {}
    # Per message: largest created-minus-received lag and the folders holding it.
    lag: dict[str, float] = {}
    folders: dict[str, set[str]] = {}
    source_threads: dict[str, set[str]] = {}
    windows = {r[0]: (r[1], r[2]) for r in conn.execute(WINDOW_SQL).fetchall()}
    found: set[str] = set()
    incomplete: set[str] = set()
    searched = {cid for _, cid in pairs}
    for box, cid in sorted(pairs):
        try:
            msgs = lookup(box, cid)
        except Exception as exc:  # noqa: BLE001 - counted, never fatal
            incomplete.add(cid)
            key = type(exc).__name__
            failures[key] = failures.get(key, 0) + 1
            continue
        if isinstance(msgs, _FolderLookupResult):
            incomplete.add(cid)
            for key in msgs.failures:
                failures[key] = failures.get(key, 0) + 1
        for m in msgs:
            if m.get("isDraft"):
                continue
            mid = m.get("internetMessageId") or m.get("id")
            source_copies += 1
            source_ids.add(mid)
            source_threads.setdefault(mid, set()).add(cid)
            found.add(cid)
            when = _parse_ts(m.get("receivedDateTime"))
            created = _parse_ts(m.get("createdDateTime"))
            if when and created:
                lag[mid] = max(lag.get(mid, 0.0), (created - when).total_seconds())
            folders.setdefault(mid, set()).add(m.get("_folder") or "unknown")
            start, mark = windows.get(box, (None, None))
            prev = received.get(mid)
            if prev is None:
                received[mid] = (when, start, mark)
            else:
                received[mid] = (
                    min((t for t in (prev[0], when) if t), default=None),
                    min((t for t in (prev[1], start) if t), default=None),
                    max((t for t in (prev[2], mark) if t), default=None),
                )

    oracle_active: set[str] = set()
    oracle_retracted: set[str] = set()
    oracle_checked: set[str] = set()
    complete = searched - incomplete
    # One scan for all conversations: a query per conversation rescanned the
    # whole email table each time and took most of an hour in production.
    rows = conn.execute(ORACLE_SQL, (sorted(conversations),)).fetchall()
    for cid, mid, retracted in rows:
        if mid:
            (oracle_retracted if retracted else oracle_active).add(mid)
            if not retracted and cid in complete:
                oracle_checked.add(mid)

    return {
        "replay_count": len(ids),
        "replay_md5": replay_md5,
        "replay_matches_manifest": (
            len(ids) == EXPECTED_REPLAY_COUNT and replay_md5 == EXPECTED_REPLAY_MD5
        ),
        "conversations": len(conversations),
        "items_without_roster_mailbox": no_mailbox,
        "mailbox_lookups": len(pairs),
        "lookup_failures": failures,
        "conversations_found_at_source": len(found),
        "source_copies": source_copies,
        "source_unique": len(source_ids),
        "oracle_active_unique": len(oracle_active),
        "oracle_retracted_unique": len(oracle_retracted - oracle_active),
        "matched": len(source_ids & oracle_active),
        "missing_in_oracle": len(source_ids - oracle_active - oracle_retracted),
        "in_oracle_not_at_source": len(oracle_checked - source_ids),
        **_missing_split(source_ids - oracle_active - oracle_retracted, received),
        "missing_in_window_trace": _trace(
            conn,
            source_ids - oracle_active - oracle_retracted,
            received,
            lag,
            folders,
            source_threads,
        ),
        "source_sha256": _digest(source_ids),
        "oracle_active_sha256": _digest(oracle_active),
    }


def _parse_ts(value: Any) -> Any:
    if not value:
        return None
    from datetime import datetime

    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _missing_split(
    missing: set[str], received: dict[str, tuple[Any, Any, Any]]
) -> dict[str, Any]:
    """Counts only: missing mail before its window, inside it, or after the last pass."""
    before = inside = after = unknown = 0
    by_month: dict[str, int] = {}
    for mid in missing:
        when, start, mark = received.get(mid, (None, None, None))
        if when is None or start is None:
            unknown += 1
        elif when < start:
            before += 1
        elif mark is not None and when > mark:
            after += 1
        else:
            inside += 1
            key = when.strftime("%Y-%m")
            by_month[key] = by_month.get(key, 0) + 1
    return {
        "missing_before_window": before,
        "missing_in_window": inside,
        "missing_after_last_pass": after,
        "missing_window_unknown": unknown,
        "missing_in_window_by_month": dict(sorted(by_month.items())),
    }


def _trace(
    conn: Any,
    missing: set[str],
    received: dict[str, tuple[Any, Any, Any]],
    lag: dict[str, float],
    folders: dict[str, set[str]],
    source_threads: dict[str, set[str]],
) -> dict[str, Any]:
    """Counts only: why in-window missing mail was not collected."""
    inside = []
    for mid in missing:
        when, start, mark = received.get(mid, (None, None, None))
        if when is not None and start is not None and when >= start:
            if mark is None or when <= mark:
                inside.append(mid)
    norm = {mid: mid.strip().strip("<>").strip().lower() for mid in inside}
    stored: dict[str, set[str]] = {}
    if inside:
        rows = conn.execute(IDENTITY_SQL, (sorted(set(norm.values())),)).fetchall()
        for identity, thread in rows:
            stored.setdefault(identity, set()).add(thread)
    by_folder: dict[str, int] = {}
    late = no_lag_data = 0
    lags: list[float] = []
    for mid in inside:
        key = "+".join(sorted(folders.get(mid, {"unknown"})))
        by_folder[key] = by_folder.get(key, 0) + 1
        if mid not in lag:
            no_lag_data += 1
            continue
        lags.append(lag[mid])
        if lag[mid] > LATE_AFTER_SECONDS:
            late += 1
    return {
        "count": len(inside),
        "stored_under_other_thread": sum(
            bool(stored.get(norm[mid], set()) - source_threads[mid]) for mid in inside
        ),
        "arrived_over_15m_after_received": late,
        "lag_unknown": no_lag_data,
        "lag_hours_median": round(median(lags) / 3600, 2) if lags else None,
        "by_folder": dict(sorted(by_folder.items())),
    }


def _graph_lookup(client: Any) -> Lookup:
    import httpx

    from brain.graph_ms import GRAPH, get_retry, graph_pages
    from brain.intake.graph_mail import _EXCLUDED_FOLDERS

    def lookup(mailbox: str, conversation_id: str) -> list[dict[str, Any]]:
        cid = conversation_id.replace("'", "''")
        params = {
            "$filter": f"conversationId eq '{cid}'",
            "$select": (
                "id,internetMessageId,isDraft,parentFolderId,receivedDateTime,createdDateTime"
            ),
            "$top": 50,
        }
        base = f"{GRAPH}/users/{mailbox}"
        # HTTPX logs request URLs. Suppress only this lookup's thread.
        httpx_logger = logging.getLogger("httpx")
        thread_id = get_ident()

        def hide_request(record: logging.LogRecord) -> bool:
            return record.thread != thread_id

        httpx_logger.addFilter(hide_request)
        try:
            messages = list(graph_pages(client, f"{base}/messages", params))
            if not any(message.get("parentFolderId") for message in messages):
                return messages
            excluded: set[str] = set()
            named: dict[str, str] = {}
            failures: list[str] = []
            for folder in (*_EXCLUDED_FOLDERS, *TRACE_FOLDERS):
                is_excluded = folder in _EXCLUDED_FOLDERS
                try:
                    url = f"{base}/mailFolders/{folder}"
                    params = {"$select": "id"}
                    if is_excluded:
                        resp = get_retry(client, url, params=params)
                    else:
                        resp = client.get(url, params=params)
                    if not is_excluded and resp.status_code == 404:
                        continue
                    resp.raise_for_status()
                    folder_id = resp.json()["id"]
                    if not folder_id:
                        raise ValueError("Missing folder ID")
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    failures.append(type(exc).__name__)
                    continue
                if is_excluded:
                    excluded.add(folder_id)
                else:
                    named[folder_id] = folder
            kept = [m for m in messages if m.get("parentFolderId") not in excluded]
            for m in kept:
                fallback = "unknown" if failures or not m.get("parentFolderId") else "other"
                m["_folder"] = named.get(m.get("parentFolderId"), fallback)
            return _FolderLookupResult(kept, failures) if failures else kept
        finally:
            httpx_logger.removeFilter(hide_request)

    return lookup


def handle_a1_graph_capture(job: dict[str, Any]) -> None:
    import httpx

    from brain.db import get_pool
    from brain.graph_ms import graph_token

    with (
        httpx.Client(
            headers={"Authorization": f"Bearer {graph_token()}"}, timeout=60
        ) as client,
        get_pool().connection() as conn,
    ):
        ids = (job.get("payload") or {}).get("ids")
        result = capture(conn, _graph_lookup(client), ids)
    logger.info("a1_graph_capture %s", json.dumps(result, sort_keys=True))
