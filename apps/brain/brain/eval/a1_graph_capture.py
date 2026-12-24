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
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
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

# Per mailbox: start of its collection window, its newest collected watermark, and
# whether that start was recorded by the collector (``mail_floor:<employee>:<days>``).
# Older backfills recorded none. Completion time minus today's window length is then
# only the latest the start can have been: mail after it was covered, mail before it
# may have been (#1437).
WINDOW_SQL = (
    "SELECT lower(r.email), "
    "LEAST(f.floor, r.backfill_done_at - make_interval(days => r.backfill_days)), "
    "(cs.cursor->>r.employee_id::text)::timestamptz, f.floor IS NOT NULL "
    "FROM cmap.intake_roster r "
    "LEFT JOIN cmap.connector_state cs ON cs.origin = 'email' "
    "LEFT JOIN LATERAL (SELECT min(k.value::timestamptz) AS floor "
    "FROM jsonb_each_text(cs.cursor) k "
    "WHERE starts_with(k.key, 'mail_floor:' || r.employee_id::text || ':')) f ON true "
    "WHERE r.active AND r.email IS NOT NULL AND 'email' = ANY(r.origins)"
)

# Per normalized internetMessageId: true if any active copy, false if only retracted.
GLOBAL_SQL = (
    "SELECT COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))), "
    "bool_or(retracted_at IS NULL) FROM cmap.intake_item WHERE origin = 'email' "
    "AND COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))) = ANY(%s) GROUP BY 1"
)
# B1 continuity: the conversation ids Oracle stored for each normalized message id.
CONV_SQL = (
    "SELECT COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId'))), "
    "array_agg(DISTINCT COALESCE(raw->>'conversationId', '')) FROM cmap.intake_item "
    "WHERE origin = 'email' "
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
    conn: Any,
    lookup: Lookup,
    frozen_ids: list[str] | None = None,
    *,
    private: bool = False,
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

    def _norm(value: str) -> str:
        return value.strip().strip("<>").strip().lower()

    failures: dict[str, int] = {}
    source_copies = 0
    source_ids: set[str] = set()
    original_ids: dict[str, str] = {}
    source_conv: dict[str, set[str]] = {}
    coverage: dict[str, set[str]] = {}
    # Earliest in-window receipt, with the bounds of that same copy.
    received: dict[str, tuple[Any, Any, Any]] = {}
    lag: dict[str, float] = {}
    folders: dict[str, set[str]] = {}
    private_copies: dict[str, list[dict[str, Any]]] = {}
    windows = {r[0]: r[1:] for r in conn.execute(WINDOW_SQL).fetchall()}
    # Release the read snapshot: every Graph lookup below may be slow (#1698).
    conn.commit()
    before_need: dict[str, int] = {}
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
            internet_id = m.get("internetMessageId")
            mid = _norm(internet_id) if internet_id else m.get("id")
            source_copies += 1
            source_ids.add(mid)
            source_conv.setdefault(mid, set()).add(str(m.get("conversationId") or cid))
            found.add(cid)
            when = _parse_ts(m.get("receivedDateTime"))
            start, mark, recorded = windows.get(box, (None, None, False))
            position = _window_position(when, start, mark, recorded=recorded)
            coverage.setdefault(mid, set()).add(position)
            if position == "before":
                # C3: days a window must widen to reach this copy (least needed).
                need = (start - when).days + 1
                before_need[mid] = min(before_need.get(mid, need), need)
            if position != "in_window":
                continue

            prev = received.get(mid)
            if prev is None or when < prev[0]:
                received[mid] = (when, start, mark)
            created = _parse_ts(m.get("createdDateTime"))
            if created:
                lag[mid] = max(lag.get(mid, 0.0), (created - when).total_seconds())
            folder = m.get("_folder") or "unknown"
            folders.setdefault(mid, set()).add(folder)
            if private:
                original_ids.setdefault(mid, internet_id or mid)
                private_copies.setdefault(mid, []).append(
                    {
                        "mailbox": box,
                        "graph_id": str(m["id"]) if m.get("id") else None,
                        "folder": folder,
                        "received": _iso(when),
                        "window_start": _iso(start),
                        "watermark": _iso(mark),
                    }
                )

    oracle_active: set[str] = set()
    oracle_retracted: set[str] = set()
    oracle_checked: set[str] = set()
    oracle_same_conversation: set[str] = set()
    complete = searched - incomplete
    # One scan for all conversations: a query per conversation rescanned the
    # whole email table each time and took most of an hour in production.
    # Every Oracle lookup below scans all email rows by raw JSON ids (no index);
    # give this eval job's transaction room instead of the default timeout.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    rows = conn.execute(ORACLE_SQL, (sorted(conversations),)).fetchall()
    for cid, mid, retracted in rows:
        if mid:
            mid = _norm(mid)
            (oracle_retracted if retracted else oracle_active).add(mid)
            if cid in source_conv.get(mid, ()):
                oracle_same_conversation.add(mid)
            if not retracted and cid in complete:
                oracle_checked.add(mid)

    # #768 B1 correction: a source message counts as held when Oracle stores it
    # under the same normalized internetMessageId in ANY thread (381 of 385
    # "in-window missing" were filed under another conversation).
    norms = sorted(source_ids)
    held = {
        r[0]: r[1]
        for r in (conn.execute(GLOBAL_SQL, (norms,)).fetchall() if norms else [])
    }
    per_conversation_missing = source_ids - oracle_same_conversation
    active_any = {
        s for s in source_ids if s in oracle_active or held.get(s) is True
    }
    retracted_any = {
        s for s in source_ids if s in oracle_retracted or held.get(s) is False
    }
    missing = source_ids - active_any - retracted_any
    # Classify messages held only under another key: counts, no content.
    other = sorted(per_conversation_missing - missing)
    stored = (
        dict(conn.execute(CONV_SQL, (other,)).fetchall())
        if other
        else {}
    )
    from brain.intake.graph_mail import exchange_conversation_key

    continuity: dict[str, int] = {}
    for s in other:
        convs = set(stored.get(s) or [])
        src_ex = {k for c in source_conv[s] if (k := exchange_conversation_key(c))}
        stored_ex = {k for c in convs if (k := exchange_conversation_key(c))}
        if source_conv[s] & convs:
            kind = "same_conversation_id_format_differs"
        elif src_ex and (src_ex & stored_ex):
            kind = "same_exchange_conversation_other_mailbox"
        elif convs == {""}:
            kind = "stored_without_conversation_id"
        elif len(convs) > 1:
            kind = "stored_under_several_conversations"
        else:
            kind = "stored_under_different_conversation"
        continuity[kind] = continuity.get(kind, 0) + 1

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
        "held_under_other_key": continuity,
        "in_oracle_not_at_source": len(oracle_checked - source_ids),
        **_missing_split(missing, received, coverage),
        "missing_before_window_extra_days": _need_buckets(
            missing, before_need, coverage
        ),
        "missing_in_window_trace": _trace(
            conn, missing, received, lag, folders, source_conv
        ),
        "source_sha256": _digest(source_ids),
        "oracle_active_sha256": _digest(oracle_active),
    }
    if private:
        # B1 trace: identifiers go to private storage only, never to logs.
        result["_private_in_window_missing"] = [
            {
                "internet_message_id": original_ids[mid],
                "graph_ids": sorted(
                    {c["graph_id"] for c in private_copies[mid] if c["graph_id"]}
                ),
                "mailboxes": sorted({c["mailbox"] for c in private_copies[mid]}),
                "folders": sorted(folders.get(mid, ())),
                "copies": private_copies[mid],
                "received": _iso(received[mid][0]),
                "window_start": _iso(received[mid][1]),
                "watermark": _iso(received[mid][2]),
            }
            for mid in sorted(missing & received.keys(), key=original_ids.__getitem__)
        ]
    return result


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


NEED_BUCKETS = (30, 90, 180, 275)


def _need_buckets(
    missing: set[str],
    need: dict[str, int],
    coverage: dict[str, set[str]],
) -> dict[str, int]:
    """C3: pre-window missing mail by extra days of window needed to reach it."""
    out: dict[str, int] = {}
    for mid in missing:
        if coverage.get(mid, set()) - {"unknown"} != {"before"} or mid not in need:
            continue
        days = need[mid]
        label = next(
            (f"<={b}" for b in NEED_BUCKETS if days <= b), f">{NEED_BUCKETS[-1]}"
        )
        out[label] = out.get(label, 0) + 1
    return dict(sorted(out.items()))


def _window_position(when: Any, start: Any, mark: Any, *, recorded: bool) -> str:
    if when is None:
        return "unknown"
    if mark is not None and when > mark:
        return "after"
    if start is None or mark is None:
        return "unknown"
    if when < start:
        return "before" if recorded else "unknown"
    return "in_window"


def _parse_ts(value: Any) -> Any:
    if not value:
        return None
    from datetime import datetime

    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _missing_split(
    missing: set[str],
    received: dict[str, tuple[Any, Any, Any]],
    coverage: dict[str, set[str]],
) -> dict[str, Any]:
    """Count each missing message once using its mailbox copies' coverage."""
    before = inside = after = unknown = 0
    by_month: dict[str, int] = {}
    for mid in missing:
        if mid in received:
            inside += 1
            key = received[mid][0].strftime("%Y-%m")
            by_month[key] = by_month.get(key, 0) + 1
        elif coverage[mid] - {"unknown"} == {"before"}:
            before += 1
        elif coverage[mid] - {"unknown"} == {"after"}:
            after += 1
        else:
            # A gap between mailbox windows has no single before/after label.
            unknown += 1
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
    source_conv: dict[str, set[str]],
) -> dict[str, Any]:
    """Counts only: why in-window missing mail was not collected."""
    inside = missing & received.keys()
    from brain.intake.graph_mail import exchange_conversation_key

    def thread(cid: str) -> str:
        return exchange_conversation_key(cid) or cid

    stored = {}
    if inside:
        rows = conn.execute(CONV_SQL, (sorted(inside),)).fetchall()
        stored = {key: {thread(c) for c in convs if c} for key, convs in rows}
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
            1
            for mid in inside
            if stored.get(mid)
            and stored[mid].isdisjoint(map(thread, source_conv[mid]))
        ),
        "arrived_over_15m_after_received": late,
        "lag_unknown": no_lag_data,
        "lag_hours_median": round(median(lags) / 3600, 2) if lags else None,
        "by_folder": dict(sorted(by_folder.items())),
    }


@contextmanager
def _hide_http_requests() -> Iterator[None]:
    # HTTPX logs request URLs. Suppress only requests on this thread.
    httpx_logger = logging.getLogger("httpx")
    thread_id = get_ident()

    def hide_request(record: logging.LogRecord) -> bool:
        return record.thread != thread_id

    httpx_logger.addFilter(hide_request)
    try:
        yield
    finally:
        httpx_logger.removeFilter(hide_request)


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
        with _hide_http_requests():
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
                try:
                    resp = client.get(
                        f"{base}/mailFolders/{folder}", params={"$select": "id"}
                    )
                    if resp.status_code == 200 and (fid := resp.json().get("id")):
                        named[fid] = folder
                except (httpx.RequestError, TimeoutError, ValueError):
                    continue
            fallback = "other" if len(named) == len(TRACE_FOLDERS) else "unknown"
            kept = [m for m in messages if m.get("parentFolderId") not in excluded]
            for m in kept:
                m["_folder"] = named.get(m.get("parentFolderId"), fallback)
            return kept

    return lookup


def _collector_probe(conn: Any, row: dict[str, Any]) -> list[dict[str, Any]]:
    """B1 diagnosis (private only): replay the collector's catch-up for one message.

    Uses the collector's own headers (immutable ids, text body) and records only
    statuses and field agreement, never content.
    """
    import httpx

    from brain.graph_ms import GRAPH, graph_pages, graph_token
    from brain.intake import graph_mail
    from brain.intake.collect import CLOCK_SKEW_OVERLAP, _mail_baseline

    out: list[dict[str, Any]] = []
    mid = str(row["internet_message_id"]).replace("'", "''")
    copies = {copy["mailbox"]: copy for copy in row["copies"]}
    tracked = {box: _mail_baseline(conn, box)[0] for box in copies}
    conn.commit()
    with (
        _hide_http_requests(),
        httpx.Client(
            headers={"Authorization": f"Bearer {graph_token()}", **graph_mail.TEXT_BODY},
            timeout=60,
        ) as client,
    ):
        for box, copy in sorted(copies.items()):
            probe: dict[str, Any] = {
                "mailbox": box,
                "list_hits": None,
                "inventory_has_it": None,
            }
            try:
                found = client.get(
                    f"{GRAPH}/users/{box}/messages",
                    params={
                        "$filter": f"internetMessageId eq '{mid}'",
                        "$select": "id,parentFolderId,isDraft,receivedDateTime",
                    },
                )
                probe["list_status"] = found.status_code
                hits = None
                if found.is_success:
                    page = found.json()
                    if isinstance(page.get("value"), list):
                        hits = page["value"]
                        if next_link := page.get("@odata.nextLink"):
                            hits.extend(graph_pages(client, next_link, require_value=True))
                        probe["list_hits"] = len(hits)
                for hit in (hits or [])[:1]:
                    got = client.get(
                        f"{GRAPH}/users/{box}/messages/{hit['id']}",
                        params={"$select": graph_mail.SELECT},
                    )
                    probe["get_status"] = got.status_code
                    if got.is_success:
                        body = got.json()
                        probe["same_id"] = str(body.get("id")) == str(hit["id"])
                        probe["same_folder"] = body.get("parentFolderId") == hit.get(
                            "parentFolderId"
                        )
                        probe["is_draft"] = body.get("isDraft")
                stats = graph_mail.Stats()
                # Replay this copy's recorded window with the collector's overlap.
                floor = _parse_ts(copy["window_start"])
                watermark = _parse_ts(copy["watermark"])
                since = (
                    max(floor, watermark - CLOCK_SKEW_OVERLAP) if watermark else floor
                )
                threads, present = graph_mail.reconcile_mailbox(
                    client, box, since, stats, tracked[box], floor
                )
                if hits is not None:
                    probe["inventory_has_it"] = any(h["id"] in present for h in hits)
                probe["caught_up_total"] = stats.caught_up
                probe["skipped"] = dict(stats.skipped)
                probe["caught_it"] = any(
                    i.external_id == row["internet_message_id"]
                    for t in threads
                    for i in t.items
                )
            except Exception as exc:  # noqa: BLE001 - diagnosis only
                probe["error"] = type(exc).__name__
            out.append(probe)
    return out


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
        result = capture(
            conn, _graph_lookup(client), payload.get("ids"), private=private
        )
        # End the read transaction before slow Graph probes: an open snapshot
        # held for the whole probe blocked vacuum and index builds (2026-12-14).
        conn.commit()
        if private:
            from brain.eval.source_coverage import store_result

            if payload.get("diagnose"):
                for row in result.get("_private_in_window_missing", []):
                    row["collector_probe"] = _collector_probe(conn, row)
            store_result(conn, f"a1_graph_capture:{job.get('id')}", result)
            conn.commit()
            result.pop("_private_in_window_missing", None)
            result["private_result_stored"] = True
    logger.info("a1_graph_capture %s", json.dumps(result, sort_keys=True))
