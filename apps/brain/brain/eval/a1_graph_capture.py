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

# Legacy mailboxes without a recorded backfill start have an unknown start.
WINDOW_SQL = (
    "SELECT lower(r.email), (cs.cursor->>('backfill_since:' || r.employee_id::text))::timestamptz, "
    "(cs.cursor->>r.employee_id::text)::timestamptz FROM cmap.intake_roster r "
    "LEFT JOIN cmap.connector_state cs ON cs.origin = 'email' "
    "WHERE r.active AND r.email IS NOT NULL AND 'email' = ANY(r.origins)"
)

# B1 loss trace: is an in-window missing message stored under another thread?
IDENTITY_SQL = (
    "SELECT DISTINCT COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))) "
    "FROM cmap.intake_item WHERE origin = 'email' "
    "AND COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))) = ANY(%s)"
)
# Per normalized internetMessageId: true if any active copy, false if only retracted.
GLOBAL_SQL = (
    "SELECT COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))), "
    "bool_or(retracted_at IS NULL) FROM cmap.intake_item WHERE origin = 'email' "
    "AND COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))) = ANY(%s) GROUP BY 1"
)
# Delta reads use receivedDateTime >= watermark - 15 min.
LATE_AFTER_SECONDS = 15 * 60
TRACE_FOLDERS = ("inbox", "sentitems", "archive")

Lookup = Callable[[str, str], list[dict[str, Any]]]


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
    conn: Any, lookup: Lookup, frozen_ids: list[str] | None = None,
    *, private: bool = False,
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
    # Keep each copy's timestamp and mailbox bounds together.
    copies: dict[str, list[tuple[Any, Any, Any]]] = {}
    # Per message: largest created-minus-received lag and the folders holding it.
    lag: dict[str, float] = {}
    folders: dict[str, set[str]] = {}
    boxes_of: dict[str, set[str]] = {}
    graph_ids: dict[str, set[str]] = {}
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
        for m in msgs:
            if m.get("isDraft"):
                continue
            mid = m.get("internetMessageId") or m.get("id")
            source_copies += 1
            source_ids.add(mid)
            found.add(cid)
            when = _parse_ts(m.get("receivedDateTime"))
            created = _parse_ts(m.get("createdDateTime"))
            if when and created:
                lag[mid] = max(lag.get(mid, 0.0), (created - when).total_seconds())
            folders.setdefault(mid, set()).add(m.get("_folder") or "unknown")
            boxes_of.setdefault(mid, set()).add(box)
            if m.get("id"):
                graph_ids.setdefault(mid, set()).add(str(m["id"]))
            start, mark = windows.get(box, (None, None))
            copies.setdefault(mid, []).append((when, start, mark))

    received = {mid: _representative_window(windows) for mid, windows in copies.items()}

    oracle_active: set[str] = set()
    oracle_retracted: set[str] = set()
    oracle_checked: set[str] = set()
    complete = searched - incomplete
    # One scan for all conversations: a query per conversation rescanned the
    # whole email table each time and took most of an hour in production.
    # Every Oracle lookup below scans all email rows by raw JSON ids (no index);
    # give this eval job's transaction room instead of the default timeout.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    rows = conn.execute(ORACLE_SQL, (sorted(conversations),)).fetchall()
    for cid, mid, retracted in rows:
        if mid:
            (oracle_retracted if retracted else oracle_active).add(mid)
            if not retracted and cid in complete:
                oracle_checked.add(mid)

    # #768 B1 correction: a source message counts as held when Oracle stores it
    # under the same normalized internetMessageId in ANY thread (381 of 385
    # "in-window missing" were filed under another conversation).
    def _norm(value: str) -> str:
        return value.strip().strip("<>").strip().lower()

    norms = sorted({_norm(s) for s in source_ids})
    held = {
        r[0]: r[1]
        for r in (conn.execute(GLOBAL_SQL, (norms,)).fetchall() if norms else [])
    }
    per_conversation_missing = source_ids - oracle_active - oracle_retracted
    active_any = {s for s in source_ids if s in oracle_active or held.get(_norm(s)) is True}
    retracted_any = {
        s for s in source_ids if s in oracle_retracted or held.get(_norm(s)) is False
    }
    missing = source_ids - active_any - retracted_any

    result: dict[str, Any] = {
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
        "matched": len(active_any),
        "matched_retracted_only": len(retracted_any - active_any),
        "missing_in_oracle": len(missing),
        "missing_per_conversation_match": len(per_conversation_missing),
        "in_oracle_not_at_source": len(oracle_checked - source_ids),
        **_missing_split(missing, received),
        "missing_in_window_trace": _trace(conn, missing, received, lag, folders),
        "source_sha256": _digest(source_ids),
        "oracle_active_sha256": _digest(oracle_active),
    }
    if private:
        # B1 trace: identifiers go to private storage only, never to logs.
        result["_private_in_window_missing"] = [
            {
                "internet_message_id": mid,
                "graph_ids": sorted(graph_ids.get(mid, ())),
                "mailboxes": sorted(boxes_of.get(mid, ())),
                "folders": sorted(folders.get(mid, ())),
                "received": _iso(received[mid][0]),
                "window_start": _iso(received[mid][1]),
                "watermark": _iso(received[mid][2]),
            }
            for mid in sorted(_in_window(missing, received))
        ]
    return result


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _in_window(
    missing: set[str], received: dict[str, tuple[Any, Any, Any]]
) -> list[str]:
    return [mid for mid in missing if _window_bucket(*received[mid]) == "in_window"]


def _window_bucket(when: Any, start: Any, mark: Any) -> str:
    if when is None or start is None:
        return "window_unknown"
    if when < start:
        return "before_window"
    if mark is not None and when > mark:
        return "after_last_pass"
    return "in_window"


def _representative_window(copies: list[tuple[Any, Any, Any]]) -> tuple[Any, Any, Any]:
    by_bucket: dict[str, tuple[Any, Any, Any]] = {}
    for copy in copies:
        bucket = _window_bucket(*copy)
        previous = by_bucket.get(bucket)
        if previous is None or (bucket == "in_window" and copy[0] < previous[0]):
            by_bucket[bucket] = copy
    if "in_window" in by_bucket:
        return by_bucket["in_window"]
    if len(by_bucket) == 1:
        return copies[0]
    # A gap between mailboxes has neither a single before nor after label.
    return None, None, None


def _parse_ts(value: Any) -> Any:
    if not value:
        return None
    from datetime import datetime

    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _missing_split(
    missing: set[str], received: dict[str, tuple[Any, Any, Any]]
) -> dict[str, Any]:
    """Counts only: missing mail before its window, inside it, or after the last pass."""
    counts = dict.fromkeys(
        ("before_window", "in_window", "after_last_pass", "window_unknown"), 0
    )
    by_month: dict[str, int] = {}
    for mid in missing:
        when, start, mark = received[mid]
        bucket = _window_bucket(when, start, mark)
        counts[bucket] += 1
        if bucket == "in_window":
            key = when.strftime("%Y-%m")
            by_month[key] = by_month.get(key, 0) + 1
    return {
        **{f"missing_{bucket}": count for bucket, count in counts.items()},
        "missing_in_window_by_month": dict(sorted(by_month.items())),
    }


def _trace(
    conn: Any,
    missing: set[str],
    received: dict[str, tuple[Any, Any, Any]],
    lag: dict[str, float],
    folders: dict[str, set[str]],
) -> dict[str, Any]:
    """Counts only: why in-window missing mail was not collected."""
    inside = _in_window(missing, received)
    norm = {mid: mid.strip().strip("<>").strip().lower() for mid in inside}
    stored = set()
    if inside:
        rows = conn.execute(IDENTITY_SQL, (sorted(set(norm.values())),)).fetchall()
        stored = {r[0] for r in rows}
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
    lags.sort()
    return {
        "count": len(inside),
        "stored_under_other_thread": sum(1 for mid in inside if norm[mid] in stored),
        "arrived_over_15m_after_received": late,
        "lag_unknown": no_lag_data,
        "lag_hours_median": round(lags[len(lags) // 2] / 3600, 2) if lags else None,
        "by_folder": dict(sorted(by_folder.items())),
    }


def _graph_lookup(client: Any) -> Lookup:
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
            excluded = {
                get_retry(
                    client, f"{base}/mailFolders/{folder}", params={"$select": "id"}
                ).json()["id"]
                for folder in _EXCLUDED_FOLDERS
            }
            named: dict[str, str] = {}
            for folder in TRACE_FOLDERS:
                resp = client.get(f"{base}/mailFolders/{folder}", params={"$select": "id"})
                if resp.status_code == 200 and resp.json().get("id"):
                    named[resp.json()["id"]] = folder
            kept = [m for m in messages if m.get("parentFolderId") not in excluded]
            for m in kept:
                m["_folder"] = named.get(m.get("parentFolderId"), "other")
            return kept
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
        payload = job.get("payload") or {}
        private = bool(payload.get("private"))
        result = capture(conn, _graph_lookup(client), payload.get("ids"), private=private)
        if private:
            from brain.eval.source_coverage import store_result

            store_result(conn, f"a1_graph_capture:{job.get('id')}", result)
            result.pop("_private_in_window_missing", None)
            result["private_result_stored"] = True
    logger.info("a1_graph_capture %s", json.dumps(result, sort_keys=True))
