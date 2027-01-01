"""Email collector (plan_pm_message_intake.md step 5.1, issue #607).

Run: ``python -m brain.intake.graph_mail --days 90 --people <first>,<first> [--dry-run]``

Reads ONLY the mailboxes of the named people (resolved strictly, exactly one
match each): messages received inside the window, newest first, with the
plain-text ``uniqueBody`` as the message's own text and the full ``body``
beside it (B2): the shared cleaner keeps quoted history only where no
accessible identical original exists.
Drafts are skipped. A message present in both mailboxes is stored once (keyed
by its internet message id). One thread per ``conversationId``. Items go to
``cmap.intake_item`` / ``cmap.intake_thread`` with origin ``email``; cleaning
(step 1.4) runs afterwards.

``--dry-run`` prints COUNTS ONLY and writes nothing. Message text, names,
ids and addresses are never printed or logged.

Environment: DATABASE_URL, AZURE_TENANT_ID, AZURE_GRAPH_CLIENT_ID,
AZURE_GRAPH_CLIENT_SECRET.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import random
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property
from itertools import chain
from typing import Any
from urllib.parse import quote

import httpx
import psycopg
from psycopg.types.json import Json

from brain.config import get_settings
from brain.db import NETWORK_LIMITS
from brain.graph_ms import GRAPH, GraphPagingError, get_retry, graph_pages, graph_token
from brain.intake.clean import capture_body
from brain.intake.passwords import strip_passwords
from brain.intake.reopen import reopen_on_change
from brain.intake.screen import safe_title, screen_with_count
from brain.intake.sizing import resolve_people
from brain.read.chunk import count_tokens

ORIGIN = "email"
SELECT = (
    "id,internetMessageId,conversationId,subject,from,sender,toRecipients,"
    "ccRecipients,receivedDateTime,sentDateTime,isDraft,parentFolderId,"
    "internetMessageHeaders,uniqueBody,body,hasAttachments"
)
TEXT_BODY = {"Prefer": 'outlook.body-content-type="text", IdType="ImmutableId"'}
_EXCLUDED_FOLDERS = ("junkemail", "deleteditems")
_EXCHANGE_MAILBOX_UUID = re.compile(
    rb"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def exchange_conversation_key(conversation_id: str | None) -> str | None:
    """Return the mailbox-independent 16-byte Exchange conversation key, or None.

    Microsoft Graph's 59-byte base64url Exchange conversationId embeds the
    queried mailbox's 36-byte ASCII GUID before the shared 16-byte conversation
    id (``00 04 24 00 <36-byte GUID> 00 10 00 <16-byte conversation id>``).
    Stripping the mailbox GUID keeps replies collected from different mailboxes
    in one conversation (#768 B3).
    """
    if not conversation_id:
        return None
    try:
        padded = conversation_id + "=" * (-len(conversation_id) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return None
    if (
        len(raw) != 59
        or raw[:4] != b"\x00\x04\x24\x00"
        or raw[40:43] != b"\x00\x10\x00"
        or not _EXCHANGE_MAILBOX_UUID.match(raw[4:40])
    ):
        return None
    return f"exconv:{raw[43:59].hex()}"


def resolve_email_thread_key(
    conn: Any, conversation_id: str | None, fallback_id: str
) -> str:
    """Resolve an Exchange conversationId to its canonical ``thread_key``."""
    default = conversation_id or fallback_id
    ckey = exchange_conversation_key(conversation_id)
    if ckey is None:
        return default
    row = conn.execute(
        "WITH ins AS ("
        "  INSERT INTO cmap.email_conversation_alias (conversation_key, thread_key) "
        "  VALUES (%s, %s) ON CONFLICT (conversation_key) DO NOTHING "
        "  RETURNING thread_key"
        ") "
        "SELECT thread_key FROM ins "
        "UNION ALL "
        "SELECT thread_key FROM cmap.email_conversation_alias "
        "WHERE conversation_key = %s LIMIT 1",
        (ckey, default, ckey),
    ).fetchone()
    return str(row[0]) if row else default


@dataclass
class Item:
    external_id: str
    thread_key: str
    author_ref: str | None
    sent_at: datetime
    body_text: str
    raw: dict[str, Any]
    content_hash: str


@dataclass
class Thread:
    thread_key: str
    title: str | None
    items: list[Item] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return sum(count_tokens(i.body_text) for i in self.items if i.body_text)


@dataclass
class Stats:
    people: int = 0
    messages_read: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    messages_kept: int = 0
    threads: int = 0
    tokens: int = 0
    # #768 1.2: ids moved to Deleted Items / Junk Email; retracted by the caller.
    deleted: list[str] = field(default_factory=list)
    # B1: per-copy removals as (mailbox, provider id, internet id).
    removed: list[tuple[str, str, str]] = field(default_factory=list)
    # B1: every kept copy as (mailbox, raw message).
    copies: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    # B1: in-window copies the received-date read missed (moved or late), read
    # from the all-folder inventory.
    caught_up: int = 0
    notice_skips: dict[str, str] = field(default_factory=dict)
    recent_ids: set[str] = field(default_factory=set)
    ineligible_ids: set[str] = field(default_factory=set)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _since_param(since: datetime) -> str:
    return since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _item(m: dict[str, Any]) -> Item:
    capture_body(m)  # B2: bounded full-body capture; idempotent
    body = (
        ((m.get("uniqueBody") or {}).get("content") or "").replace("\r\n", "\n").strip()
    )
    sender = ((m.get("from") or {}).get("emailAddress") or {}).get("address")
    return Item(
        external_id=m.get("internetMessageId") or m["id"],
        thread_key=m.get("conversationId") or m["id"],
        author_ref=sender.lower() if sender else None,
        sent_at=_parse(m.get("sentDateTime") or m["receivedDateTime"]),
        body_text=body,
        raw=m,
        content_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
    )


def _excluded_folder_ids(
    client: httpx.Client, mailbox: str, *, strict: bool = False
) -> set[str]:
    """Return folder ids for Junk Email and Deleted Items (best-effort)."""
    ids: set[str] = set()
    for well_known in _EXCLUDED_FOLDERS:
        try:
            resp = client.get(
                f"{GRAPH}/users/{mailbox}/mailFolders/{well_known}",
                params={"$select": "id"},
            )
            if strict:
                # A folder 404 is not a mailbox 404.
                if resp.status_code == 404 or (resp.is_success and not resp.json().get("id")):
                    raise GraphPagingError("missing excluded mail folder")
                resp.raise_for_status()
            if resp.status_code == 200:
                fid = resp.json().get("id")
                if fid:
                    ids.add(str(fid))
        except Exception:  # noqa: BLE001 - never block collection on folder lookup
            if strict:
                raise
    return ids


# Mail a program writes to staff that says nothing Oracle does not get elsewhere (#2271).
# Teams' notices repeat the opening of a chat message (#520), except those that link to
# a channel post: channels are not collected, so such a notice is their only trace.
_TEAMS_NOTICES = "no-reply@teams.mail.microsoft"
_CHANNEL_POST = re.compile(
    r"teams\.microsoft\.com/l/message/19(?::|%3a)[^/?\s<>\"]+(?:@|%40)thread\.(?:tacv2|skype)", re.I
)
# The subjects of the logs Outlook writes for itself, in the languages staff use.
_OUTLOOK_LOG = re.compile(
    r"\s*(?:synchronization log|同步处理日志|modification resolution|ost integrity check)\s*[:：]?\s*",
    re.I,
)


class _MachineMail:
    """Tells mail written by a program from email about the same thing (#2271).

    For Outlook's own logs both the Sync Issues folder and the subject must fit. The
    folder is looked up only when a subject fits; when it cannot be found, no log is
    skipped.
    """

    def __init__(self, client: httpx.Client, mailbox: str) -> None:
        self._client, self._mailbox = client, mailbox

    @cached_property
    def _folder(self) -> str | None:
        try:
            resp = self._client.get(
                f"{GRAPH}/users/{self._mailbox}/mailFolders/syncissues",
                params={"$select": "id"},
            )
            return str(resp.json()["id"]) if resp.status_code == 200 else None
        except Exception:  # noqa: BLE001 - never block collection on folder lookup
            return None

    def kind(self, m: dict[str, Any]) -> str | None:
        """Why the message is not collected; None for ordinary email.

        The mailbox list has no text, so there every notice counts as one of a chat:
        one of a channel is collected when it is new, never by catching up later.
        """
        sender = ((m.get("from") or {}).get("emailAddress") or {}).get("address") or ""
        if sender.strip().lower() == _TEAMS_NOTICES:
            text = "\n".join(
                str((m.get(part) or {}).get("content") or "") for part in ("uniqueBody", "body")
            )
            return None if _CHANNEL_POST.search(text) else "teams_notice"
        folder = m.get("parentFolderId")
        if folder and _OUTLOOK_LOG.fullmatch(m.get("subject") or "") and folder == self._folder:
            return "outlook_log"
        return None


def mailbox_messages(
    client: httpx.Client, mailbox: str, since: datetime, stats: Stats,
    *, excluded_folders: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Non-draft, non-junk messages of one mailbox received inside the window."""
    kept: list[dict[str, Any]] = []
    machine = _MachineMail(client, mailbox)
    params = {
        "$select": SELECT,
        "$filter": f"receivedDateTime ge {_since_param(since)}",
        "$orderby": "receivedDateTime desc",
        "$top": 50,
    }
    for m in graph_pages(client, f"{GRAPH}/users/{mailbox}/messages", params):
        if _parse(m["receivedDateTime"]) < since:
            break
        stats.messages_read += 1
        stats.recent_ids.add(str(m["id"]))
        if m.get("isDraft"):
            stats.skip("draft")
            stats.ineligible_ids.add(str(m["id"]))
            continue
        if reason := machine.kind(m):
            stats.skip(reason)
            stats.notice_skips[str(m["id"])] = reason
            stats.ineligible_ids.add(str(m["id"]))
            continue
        capture_body(m)
        kept.append(m)
    if any(m.get("parentFolderId") for m in kept):
        if excluded_folders is None:
            excluded_folders = _excluded_folder_ids(client, mailbox)
        if excluded_folders:
            filtered: list[dict[str, Any]] = []
            for m in kept:
                if str(m.get("parentFolderId") or "") in excluded_folders:
                    stats.skip("junk_or_deleted")
                    stats.ineligible_ids.add(str(m["id"]))
                    stats.deleted.append(str(m.get("internetMessageId") or m["id"]))
                    stats.removed.append(
                        (
                            mailbox,
                            str(m["id"]),
                            str(m.get("internetMessageId") or m["id"]),
                        )
                    )
                    continue
                filtered.append(m)
            kept = filtered
    return kept


def collect(
    client: httpx.Client, people: list[tuple[str, str]], since: datetime, stats: Stats,
    *, excluded_folders: set[str] | None = None,
) -> list[Thread]:
    """Threads by conversationId across the named mailboxes, oldest first inside each."""
    by_key: dict[str, Thread] = {}
    seen: set[str] = set()
    for mailbox, _ in people:
        stats.people += 1
        for m in mailbox_messages(client, mailbox, since, stats, excluded_folders=excluded_folders):
            strip_passwords([m])
            stats.copies.append((mailbox, m))
            it = _item(m)
            if it.external_id in seen:
                stats.skip("in_both_mailboxes")
                continue
            seen.add(it.external_id)
            group_key = exchange_conversation_key(it.thread_key) or it.thread_key
            th = by_key.setdefault(
                group_key, Thread(it.thread_key, m.get("subject"))
            )
            it.thread_key = th.thread_key
            th.items.append(it)
    threads = list(by_key.values())
    for th in threads:
        th.items.sort(key=lambda i: i.sent_at)
    stats.threads = len(threads)
    stats.messages_kept = sum(len(t.items) for t in threads)
    stats.tokens = sum(t.tokens for t in threads)
    return threads


# Graph's largest page for a light listing: 4x fewer round trips for the
# whole-mailbox inventory that catches moves of old mail (#768 B1).
INVENTORY_PAGE = 1000


# Graph's JSON batch limit for rereading message bodies.
BATCH = 20


def _fetch_one(client: httpx.Client, url: str, pid: str) -> dict[str, Any]:
    try:
        return get_retry(client, f"{url}/{quote(pid, safe='')}", params={"$select": SELECT}).json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise GraphPagingError("mail item changed during inventory") from exc
        raise


def _message_batch(
    client: httpx.Client, mailbox: str, items: list[tuple[str, str, str]]
) -> httpx.Response:
    return client.post(f"{GRAPH}/$batch", json={"requests": [
        {"id": str(n), "method": "GET", "headers": TEXT_BODY,
         "url": f"/users/{mailbox}/messages/{quote(pid, safe='')}?$select={SELECT}"}
        for n, (pid, _, _) in enumerate(items)
    ]})


def _fetch_tracked(
    client: httpx.Client, mailbox: str, url: str, items: list[tuple[str, str, str]]
) -> list[tuple[str, dict[str, Any]]]:
    """Read tracked copies in one $batch call; anything unclear is read singly."""
    bodies: dict[str, dict[str, Any]] = {}
    try:
        resp = _message_batch(client, mailbox, items)
        if resp.is_success:
            for r in resp.json().get("responses") or []:
                n = int(r["id"])
                if r.get("status") == 404:
                    raise GraphPagingError("mail item changed during inventory")
                if r.get("status") == 200 and isinstance(r.get("body"), dict):
                    bodies[items[n][0]] = r["body"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        bodies = {}
    out = []
    for pid, folder, ext in items:
        message = bodies.get(pid) or _fetch_one(client, url, pid)
        if (
            str(message.get("id")) != pid
            or message.get("parentFolderId") != folder
            or (message.get("internetMessageId") or pid) != ext
            or message.get("isDraft")
        ):
            raise GraphPagingError("mail item changed during inventory")
        capture_body(message)
        out.append((mailbox, message))
    return out


CATCH_UP_BUDGET_SECONDS = 120.0


def _catch_up_singly(
    client: httpx.Client, mailbox: str, items: list[tuple[str, str, str]], stats: Stats,
    deadline: float,
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Read catch-up copies one at a time: two tries each, until ``deadline``.

    A mailbox full of messages Graph cannot serve once retried each one eight
    times with waits up to a minute, holding the whole pass on one mailbox for
    15+ minutes (#768 B1, 2026-12-14 3:22 PM EST). What is left over is skipped
    and read again next run. Only a plain 500 can mean one bad message; a
    throttled or unavailable service stops the mailbox (#1781).
    """
    url = f"{GRAPH}/users/{mailbox}/messages"
    consecutive_failures = 0
    for pid, folder, _ in items:
        message = None
        skipped = "catch_up_deferred"
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                r = client.get(
                    f"{url}/{quote(pid, safe='')}", params={"$select": SELECT},
                    timeout=min(60.0, remaining),
                )
            except httpx.TimeoutException:
                if time.monotonic() < deadline:
                    raise
                break
            if r.status_code == 403:
                raise GraphPagingError("mail catch-up item unavailable")
            if r.status_code == 404:
                consecutive_failures = 0
                skipped = "catch_up_unreadable"
                break
            if r.status_code == 429 or r.status_code >= 500:
                wait = max(float(r.headers.get("Retry-After") or 1), 1.0)
                if attempt == 0 and wait < deadline - time.monotonic():
                    time.sleep(wait)
                    continue
                if r.status_code != 500:
                    r.raise_for_status()
                if attempt == 0:
                    break  # no time left to try again: the next run reads it
                # Surface a sustained outage instead of marking the mailbox current.
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    r.raise_for_status()
                skipped = "catch_up_unreadable"
                break
            r.raise_for_status()
            consecutive_failures = 0
            message = r.json()
            break
        if message is None:
            stats.skip(skipped)
            continue
        yield pid, folder, message


def _catch_up_messages(
    client: httpx.Client, mailbox: str, missed: list[tuple[str, str, str]], stats: Stats
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Read all missed copies in batches, stopping at the first provider failure.

    Copies a batch could not serve are read singly afterwards, so they never
    delay readable mail. All of them share one time budget, in random batch
    order, so the same bad messages cannot starve the rest run after run (#1781).
    """
    singles: list[list[tuple[str, str, str]]] = []
    for i in range(0, len(missed), BATCH):
        items = missed[i : i + BATCH]
        response = _message_batch(client, mailbox, items)
        if response.status_code in (403, 404):
            raise GraphPagingError("mail catch-up batch unavailable")
        if response.status_code == 500:
            singles.append(items)
            continue
        response.raise_for_status()
        try:
            subresponses = response.json()["responses"]
        except (ValueError, KeyError, TypeError):
            # An unreadable batch reply stopped every mailbox (#768 B1,
            # 2026-12-14 11:44 AM EST); read this batch one message at a time.
            singles.append(items)
            continue
        by_id = {r["id"]: r for r in subresponses}
        if len(subresponses) != len(items) or by_id.keys() != {
            str(n) for n in range(len(items))
        }:
            raise GraphPagingError("incomplete mail catch-up batch")
        retry: list[tuple[str, str, str]] = []
        for n, (pid, folder, _) in enumerate(items):
            result = by_id[str(n)]
            status = result["status"]
            if status == 404:
                stats.skip("catch_up_unreadable")
                continue
            if status == 500:
                retry.append(items[n])
                continue
            if status == 403:
                raise GraphPagingError("mail catch-up item unavailable")
            if status != 200:
                httpx.Response(status, request=response.request).raise_for_status()
                raise GraphPagingError("unexpected mail catch-up item status")
            yield pid, folder, result["body"]
        singles.append(retry)
    random.shuffle(singles)
    deadline = time.monotonic() + CATCH_UP_BUDGET_SECONDS
    for items in singles:
        yield from _catch_up_singly(client, mailbox, items, stats, deadline)


def reconcile_mailbox(
    client: httpx.Client,
    mailbox: str,
    since: datetime,
    stats: Stats,
    tracked: list[tuple],
    floor: datetime | None = None,
    withdrawn: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[Thread], set[str]]:
    """Read recent bodies and reconcile tracked copies against all current IDs.

    With ``floor``, every folder's current inventory is also the change check:
    an untracked copy received on or after ``floor`` that the received-date
    read missed (moved in from Junk or Deleted Items, or delivered late) is
    read and collected (#768 B1), newest first. ``withdrawn`` external ids are
    withdrawn for good and never stored, so they are not read again each run.
    """
    tracked_ids = {
        pid: removed or reason == "permission_loss"
        for pid, _, removed, reason, _ in tracked
    }
    tracked_external = {ext for _, ext, *_ in tracked}
    url = f"{GRAPH}/users/{mailbox}/messages"
    inventory = graph_pages(
        client, url,
        {"$select": "id,internetMessageId,parentFolderId,isDraft,receivedDateTime,subject,from",
         "$top": INVENTORY_PAGE},
        require_value=True,
    )
    # Check mailbox access before opening individual folders. Only the mailbox
    # request can identify a mailbox 404.
    first = next(inventory, None)
    excluded = _excluded_folder_ids(client, mailbox, strict=True)
    threads = collect(client, [(mailbox, "")], since, stats, excluded_folders=excluded)
    recent = {str(m["id"]) for _, m in stats.copies}
    present: set[str] = set()
    pending: list[tuple[str, str, str]] = []
    machine = _MachineMail(client, mailbox)
    missed: list[tuple[str, str, str, datetime]] = []
    for m in chain(() if first is None else (first,), inventory):
        pid = str(m["id"])
        ext = m.get("internetMessageId") or pid
        folder = m.get("parentFolderId")
        if not folder:
            raise GraphPagingError("missing mail folder on inventory item")
        if folder in excluded or m.get("isDraft"):
            continue
        present.add(pid)
        # By mailbox id first: the list shortens an internet id of over 255 characters.
        if pid in recent or ext in withdrawn or tracked_ids.get(pid) is False or machine.kind(m):
            continue
        if ext not in tracked_external:
            when = m.get("receivedDateTime")
            if floor is not None and when and _parse(when) >= floor:
                missed.append((pid, folder, ext, _parse(when)))
            continue
        pending.append((pid, folder, ext))
    for i in range(0, len(pending), BATCH):
        copies = _fetch_tracked(client, mailbox, url, pending[i : i + BATCH])
        for _, m in copies:
            strip_passwords([m])
        stats.copies.extend(copies)
    missed.sort(key=lambda m: m[3], reverse=True)
    by_key = {
        (exchange_conversation_key(t.thread_key) or t.thread_key): t for t in threads
    }
    catch_up = [m[:3] for m in missed]
    for pid, folder, message in _catch_up_messages(client, mailbox, catch_up, stats):
        if (
            str(message.get("id")) != pid
            or message.get("parentFolderId") != folder
            or message.get("isDraft")
            or not message.get("receivedDateTime")
        ):
            stats.skip("catch_up_changed")
            continue
        strip_passwords([message])
        stats.copies.append((mailbox, message))
        item = _item(message)
        group_key = exchange_conversation_key(item.thread_key) or item.thread_key
        thread = by_key.get(group_key)
        if thread is None:
            thread = by_key[group_key] = Thread(item.thread_key, message.get("subject"))
            threads.append(thread)
        item.thread_key = thread.thread_key
        thread.items.append(item)
        thread.items.sort(key=lambda i: i.sent_at)
        stats.caught_up += 1
    stats.copies = [(box, m) for box, m in stats.copies if str(m["id"]) in present]
    for thread in threads:
        kept = [item for item in thread.items if str(item.raw["id"]) in present]
        if kept and len(kept) != len(thread.items):
            thread.title = kept[0].raw.get("subject")
        thread.items = kept
    stats.removed.extend(
        (mailbox, pid, ext)
        for pid, ext, removed, _, _ in tracked
        if not removed and pid not in present
    )
    return [thread for thread in threads if thread.items], present


_ITEM_SQL = """
INSERT INTO cmap.intake_item
  (origin, external_id, thread_key, author_ref, sent_at, body_text, raw, content_hash,
   drop_reason, updated_at)
VALUES ('email', %(external_id)s, %(thread_key)s, %(author_ref)s,
        %(sent_at)s, %(body_text)s, %(raw)s, %(content_hash)s, %(drop_reason)s, now())
ON CONFLICT (origin, external_id) DO NOTHING
RETURNING id
"""

_REVISION_SQL = """
INSERT INTO cmap.intake_item_revision
  (intake_item_id, revision_no, content_hash, body_text, raw, redacted_credential_spans)
VALUES (%s, %s, %s, %s, %s, %s)
"""

_COPY_FIELDS = {"id", "conversationId", "parentFolderId", "receivedDateTime"}


def _revision_hash(body: str, raw: Any) -> str:
    # Mailbox-specific routing metadata changes when the same message is delivered again.
    content = {k: v for k, v in raw.items() if k not in _COPY_FIELDS} if isinstance(raw, dict) else raw
    encoded = json.dumps([body, content], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def snapshot_mail_copy(conn: Any, item_id: str, count: int, *, initial: bool = False) -> None:
    """Snapshot the locked logical row, never a rejected mailbox variant."""
    row = conn.execute(
        "SELECT i.body_text, i.raw, r.revision_no, r.content_hash "
        "FROM cmap.intake_item i LEFT JOIN LATERAL ("
        "SELECT revision_no, content_hash FROM cmap.intake_item_revision "
        "WHERE intake_item_id = i.id ORDER BY revision_no DESC LIMIT 1"
        ") r ON true WHERE i.id = %s AND NOT i.restricted_review "
        "AND NOT i.suppress_recollect AND i.retracted_at IS NULL "
        "AND i.withdrawal_reason IS DISTINCT FROM 'mandatory_erasure' "
        "AND (NOT %s OR r.revision_no IS NULL)",
        (item_id, initial),
    ).fetchone()
    if row is None:
        return
    old_body, old_raw, revision, previous_hash = row
    # A first snapshot may be a legacy row from before credential screening.
    body, raw, _, _, removed = screen_with_count(old_body, old_raw, "")
    digest = _revision_hash(body, raw)
    if digest != previous_hash:
        conn.execute(
            _REVISION_SQL,
            (item_id, (revision or 0) + 1, digest, body, Json(raw), count + removed),
        )


def _store_item(cur: Any, item: Item, key: str) -> None:
    body, raw, _, drop, count = screen_with_count(item.body_text, item.raw, item.content_hash)
    digest = _revision_hash(body, raw)
    params = {
        "external_id": item.external_id,
        "thread_key": key,
        "author_ref": safe_title(item.author_ref),
        "sent_at": item.sent_at,
        "body_text": body,
        "raw": Json(raw),
        "content_hash": digest,
        "drop_reason": drop,
    }
    cur.execute(_ITEM_SQL, params)
    inserted = cur.fetchone()
    if inserted:
        cur.execute(_REVISION_SQL, (inserted[0], 1, digest, body, Json(raw), count))
        return

    # Lock the parent before allocating a new revision number or checking withdrawal.
    cur.execute(
        "SELECT id, body_text, raw FROM cmap.intake_item "
        "WHERE origin = 'email' AND external_id = %(external_id)s "
        "AND drop_reason IS DISTINCT FROM 'secret' AND NOT suppress_recollect "
        "AND retracted_at IS NULL AND withdrawal_reason IS DISTINCT FROM 'mandatory_erasure' "
        "AND identity_basis IS NULL FOR UPDATE",
        params,
    )
    existing = cur.fetchone()
    if existing is None:
        return
    item_id, old_body, old_raw = existing
    cur.execute(
        "SELECT revision_no, content_hash FROM cmap.intake_item_revision "
        "WHERE intake_item_id = %s ORDER BY revision_no DESC LIMIT 1",
        (item_id,),
    )
    latest = cur.fetchone()
    if latest is None:
        prior_body, prior_raw, _, _, prior_count = screen_with_count(old_body, old_raw, "")
        prior_hash = _revision_hash(prior_body, prior_raw)
        if digest == prior_hash and not prior_count:
            return
        cur.execute(_REVISION_SQL, (item_id, 1, prior_hash, prior_body, Json(prior_raw), prior_count))
        latest = (1, prior_hash)
    else:
        prior_count = 0
    revision_no, previous_hash = latest
    if digest == previous_hash and not prior_count:
        return
    if digest != previous_hash:
        cur.execute(_REVISION_SQL, (item_id, revision_no + 1, digest, body, Json(raw), count))
    cur.execute(
        "UPDATE cmap.intake_item SET thread_key = %(thread_key)s, author_ref = %(author_ref)s, "
        "sent_at = %(sent_at)s, body_text = %(body_text)s, raw = %(raw)s, "
        "content_hash = %(content_hash)s, drop_reason = COALESCE(%(drop_reason)s, drop_reason), "
        "collected_at = now(), updated_at = now() WHERE id = %(item_id)s",
        {**params, "item_id": item_id},
    )


_THREAD_SQL = """
INSERT INTO cmap.intake_thread
  (origin, thread_key, title, started_at, ended_at, item_count, token_count, updated_at)
VALUES ('email', %(thread_key)s, %(title)s, %(started_at)s, %(ended_at)s,
        %(item_count)s, %(token_count)s, now())
ON CONFLICT (origin, thread_key) DO UPDATE SET
  title = EXCLUDED.title,
  started_at = LEAST(cmap.intake_thread.started_at, EXCLUDED.started_at),
  ended_at = GREATEST(cmap.intake_thread.ended_at, EXCLUDED.ended_at),
  item_count = EXCLUDED.item_count,
  token_count = EXCLUDED.token_count,
  updated_at = now()
"""


def store(
    conn: psycopg.Connection, threads: list[Thread], *, copies_recorded: bool = False
) -> None:
    """Upsert threads and their items in one transaction; re-running is harmless."""
    with conn.cursor() as cur:
        for th in threads:
            key = resolve_email_thread_key(conn, th.thread_key, th.thread_key)
            for it in (() if copies_recorded else th.items):
                _store_item(cur, it, key)
            cur.execute(
                _THREAD_SQL,
                {
                    "thread_key": key,
                    "title": safe_title(th.title),
                    "started_at": th.items[0].sent_at,
                    "ended_at": th.items[-1].sent_at,
                    "item_count": len(th.items),
                    "token_count": th.tokens,
                },
            )
            reopen_on_change(cur, "email", key)
    if not copies_recorded:
        conn.commit()


_VERDICT_RANK = {"kept": 0, "pending": 1, "dropped": 2}


def _pick_winner(
    group: list[tuple[str, str, int, bool, datetime | None]],
) -> tuple[str, list[str]]:
    ranked = sorted(
        group,
        key=lambda r: (
            0 if (r[1] == "kept" and r[3]) else 1,
            _VERDICT_RANK.get(r[1], 3),
            -(r[2] or 0),
            r[4] or datetime.max.replace(tzinfo=UTC),
            r[0],
        ),
    )
    return ranked[0][0], [r[0] for r in ranked[1:]]


def merge_split_email_conversations(
    conn: Any, *, limit: int = 100
) -> dict[str, int]:
    """Seed conversation aliases and merge up to ``limit`` split Exchange threads (#768 B3).

    Commits once after alias seeding and once per merged conversation so the
    intake lock is held briefly and interrupted runs resume cleanly.
    """
    from brain.intake.retract import (  # noqa: PLC0415
        lock_intake_source_changes,
        queue_thread_reassembly,
        retract_or_delete_source_data,
        thread_source_ids,
    )

    rows = conn.execute(
        "SELECT t.thread_key, t.verdict, COALESCE(t.item_count, 0), "
        "(s.id IS NOT NULL AND s.retracted_at IS NULL AND s.visibility_scope <> 'quarantined'), "
        "t.started_at "
        "FROM cmap.intake_thread t "
        "LEFT JOIN cmap.source s ON s.id = t.source_id "
        "WHERE t.origin = 'email'"
    ).fetchall()
    by_key: dict[str, list[tuple[str, str, int, bool, datetime | None]]] = {}
    for tk, verdict, icnt, live_src, started in rows:
        ckey = exchange_conversation_key(tk)
        if ckey is not None:
            by_key.setdefault(ckey, []).append(
                (tk, verdict, int(icnt), bool(live_src), started)
            )

    existing_aliases = dict(
        conn.execute(
            "SELECT conversation_key, thread_key FROM cmap.email_conversation_alias"
        ).fetchall()
    )
    to_seed: list[tuple[str, str]] = []
    split_groups: list[tuple[str, str, list[str]]] = []
    for ckey in sorted(by_key):
        group = by_key[ckey]
        winner, losers = _pick_winner(group)
        if ckey not in existing_aliases:
            to_seed.append((ckey, winner))
        if losers:
            split_groups.append((ckey, winner, losers))

    seeded = 0
    if to_seed:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO cmap.email_conversation_alias (conversation_key, thread_key) "
                "VALUES (%s, %s) ON CONFLICT (conversation_key) DO NOTHING",
                to_seed,
            )
        seeded = len(to_seed)
        conn.commit()

    report = {
        "seeded": seeded,
        "merged_groups": 0,
        "merged_threads": 0,
        "items_moved": 0,
        "files_moved": 0,
        "sources_retracted": 0,
        "reopened": 0,
        "remaining_groups": max(0, len(split_groups) - limit),
    }

    for ckey, winner, losers in split_groups[:limit]:
        lock_intake_source_changes(conn)
        present = {
            r[0]
            for r in conn.execute(
                "SELECT thread_key FROM cmap.intake_thread "
                "WHERE origin = 'email' AND thread_key = ANY(%s)",
                ([winner, *losers],),
            ).fetchall()
        }
        active_losers = [tk for tk in losers if tk in present]
        if winner not in present or not active_losers:
            conn.commit()
            continue

        moved_items = conn.execute(
            "UPDATE cmap.intake_item SET thread_key = %s "
            "WHERE origin = 'email' AND thread_key = ANY(%s)",
            (winner, active_losers),
        ).rowcount
        moved_files = conn.execute(
            "UPDATE cmap.message_file SET thread_key = %s "
            "WHERE origin = 'email' AND thread_key = ANY(%s)",
            (winner, active_losers),
        ).rowcount
        if conn.execute(
            "SELECT to_regclass('cmap.exchange_reading') IS NOT NULL"
        ).fetchone()[0]:
            conn.execute(
                "UPDATE cmap.exchange_reading SET thread_key = %s "
                "WHERE origin = 'email' AND thread_key = ANY(%s)",
                (winner, active_losers),
            )

        loser_sources = list(
            dict.fromkeys(
                sid
                for tk in active_losers
                for sid in thread_source_ids(conn, "email", tk)
            )
        )
        if loser_sources:
            shared = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT source_id::text FROM cmap.intake_thread "
                    "WHERE source_id = ANY(%s::uuid[]) "
                    "AND NOT (origin = 'email' AND thread_key = ANY(%s))",
                    (loser_sources, active_losers),
                ).fetchall()
            }
            loser_sources = [sid for sid in loser_sources if sid not in shared]
        if loser_sources:
            retract_or_delete_source_data(
                conn, loser_sources, live_threads=[("email", winner)]
            )

        deleted = conn.execute(
            "DELETE FROM cmap.intake_thread "
            "WHERE origin = 'email' AND thread_key = ANY(%s)",
            (active_losers,),
        ).rowcount

        bounds = conn.execute(
            "SELECT min(sent_at), max(sent_at), count(*) FROM cmap.intake_item "
            "WHERE origin = 'email' AND thread_key = %s AND retracted_at IS NULL",
            (winner,),
        ).fetchone()
        if bounds and bounds[2]:
            conn.execute(
                "UPDATE cmap.intake_thread SET "
                "started_at = LEAST(COALESCE(started_at, %s), %s), "
                "ended_at = GREATEST(COALESCE(ended_at, %s), %s), "
                "item_count = %s, updated_at = now() "
                "WHERE origin = 'email' AND thread_key = %s",
                (bounds[0], bounds[0], bounds[1], bounds[1], bounds[2], winner),
            )

        with conn.cursor() as cur:
            if reopen_on_change(cur, "email", winner):
                report["reopened"] += 1
        w_verdict = conn.execute(
            "SELECT verdict FROM cmap.intake_thread WHERE origin = 'email' AND thread_key = %s",
            (winner,),
        ).fetchone()
        if w_verdict and w_verdict[0] == "kept" and bounds and bounds[2]:
            queue_thread_reassembly(conn, "email", winner)

        conn.execute(
            "INSERT INTO cmap.email_conversation_alias (conversation_key, thread_key) "
            "VALUES (%s, %s) ON CONFLICT (conversation_key) DO UPDATE "
            "SET thread_key = EXCLUDED.thread_key",
            (ckey, winner),
        )
        conn.commit()
        report["merged_groups"] += 1
        report["merged_threads"] += deleted
        report["items_moved"] += moved_items
        report["files_moved"] += moved_files
        report["sources_retracted"] += len(set(loser_sources))

    return report


def _report(stats: Stats, dry_run: bool) -> None:
    print(f"# Email intake ({'dry run, nothing written' if dry_run else 'stored'})")
    print(
        f"mailboxes {stats.people}  messages read {stats.messages_read}  "
        f"kept {stats.messages_kept}  threads {stats.threads}  tokens {stats.tokens}"
    )
    for reason, n in sorted(stats.skipped.items()):
        print(f"  skipped {reason}: {n}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--people", required=True, help="comma-separated first names")
    ap.add_argument("--dry-run", action="store_true", help="print counts only")
    a = ap.parse_args(argv)
    since = datetime.now(UTC) - timedelta(days=a.days)
    people = resolve_people([p.strip() for p in a.people.split(",")])
    stats = Stats()
    with httpx.Client(
        headers={"Authorization": f"Bearer {graph_token()}", **TEXT_BODY}, timeout=60
    ) as client:
        threads = collect(client, people, since, stats)
    if not a.dry_run:
        with psycopg.connect(get_settings().database_url, **NETWORK_LIMITS) as conn:
            store(conn, threads)
    _report(stats, a.dry_run)


if __name__ == "__main__":
    main()
