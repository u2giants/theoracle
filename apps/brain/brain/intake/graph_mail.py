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
import hashlib
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import chain
from typing import Any
from urllib.parse import quote

import httpx
import psycopg
from psycopg.types.json import Json

from brain.config import get_settings
from brain.graph_ms import GRAPH, GraphPagingError, get_retry, graph_pages, graph_token
from brain.intake.clean import capture_body
from brain.intake.reopen import reopen_on_change
from brain.intake.screen import safe_title, screen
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
    catch_up_resume: str | None = None

    def defer(self, pid: str, count: int) -> None:
        if self.catch_up_resume is None:
            self.catch_up_resume = pid
        self.skipped["catch_up_deferred"] = self.skipped.get("catch_up_deferred", 0) + count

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


def mailbox_messages(
    client: httpx.Client, mailbox: str, since: datetime, stats: Stats,
    *, excluded_folders: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Non-draft, non-junk messages of one mailbox received inside the window."""
    kept: list[dict[str, Any]] = []
    params = {
        "$select": SELECT,
        "$filter": f"receivedDateTime ge {_since_param(since)}",
        "$orderby": "receivedDateTime desc",
        "$top": 50,
    }
    for m in graph_pages(client, f"{GRAPH}/users/{mailbox}/messages", params):
        stats.messages_read += 1
        if _parse(m["receivedDateTime"]) < since:
            break
        if m.get("isDraft"):
            stats.skip("draft")
            continue
        kept.append(m)
    if any(m.get("parentFolderId") for m in kept):
        if excluded_folders is None:
            excluded_folders = _excluded_folder_ids(client, mailbox)
        if excluded_folders:
            filtered: list[dict[str, Any]] = []
            for m in kept:
                if str(m.get("parentFolderId") or "") in excluded_folders:
                    stats.skip("junk_or_deleted")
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
            stats.copies.append((mailbox, m))
            it = _item(m)
            if it.external_id in seen:
                stats.skip("in_both_mailboxes")
                continue
            seen.add(it.external_id)
            th = by_key.setdefault(
                it.thread_key, Thread(it.thread_key, m.get("subject"))
            )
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
    client: httpx.Client, mailbox: str, items: list[tuple[str, str, str]],
    *, timeout: float = 60.0,
) -> httpx.Response:
    return client.post(f"{GRAPH}/$batch", timeout=timeout, json={"requests": [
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
        out.append((mailbox, message))
    return out


CATCH_UP_BUDGET_SECONDS = 120.0


def _catch_up_singly(
    client: httpx.Client, mailbox: str, items: list[tuple[str, str, str]], stats: Stats,
    deadline: float,
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Try each copy twice within the mailbox's shared catch-up deadline."""
    url = f"{GRAPH}/users/{mailbox}/messages"
    consecutive_failures = 0
    for index, (pid, folder, _) in enumerate(items):
        message = None
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stats.defer(pid, len(items) - index)
                return
            r = client.get(
                f"{url}/{quote(pid, safe='')}", params={"$select": SELECT},
                timeout=min(60.0, remaining),
            )
            if r.status_code == 403:
                raise GraphPagingError("mail catch-up item unavailable")
            if r.status_code == 404:
                consecutive_failures = 0
                break
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == 0:
                    delay = max(1.0, float(r.headers.get("Retry-After", "1")))
                    if time.monotonic() + delay >= deadline:
                        if r.status_code != 500:
                            r.raise_for_status()
                        stats.defer(pid, len(items) - index)
                        return
                    time.sleep(delay)
                    continue
                if r.status_code != 500:
                    r.raise_for_status()
                # Surface a sustained outage instead of marking the mailbox current.
                consecutive_failures += 1
                if consecutive_failures >= 3 or time.monotonic() >= deadline:
                    r.raise_for_status()
                break
            r.raise_for_status()
            consecutive_failures = 0
            message = r.json()
            break
        if message is None:
            stats.skip("catch_up_unreadable")
            continue
        yield pid, folder, message


def _catch_up_messages(
    client: httpx.Client, mailbox: str, missed: list[tuple[str, str, str]], stats: Stats
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Read all missed copies in batches, stopping at the first provider failure."""
    deadline = time.monotonic() + CATCH_UP_BUDGET_SECONDS
    resume = stats.catch_up_resume
    stats.catch_up_resume = None
    if resume:
        # Start with deferred work, then wrap to newer arrivals and prior failures.
        start = next((i for i, item in enumerate(missed) if item[0] == resume), 0)
        missed = missed[start:] + missed[:start]
    for i in range(0, len(missed), BATCH):
        remaining = deadline - time.monotonic()
        if stats.catch_up_resume or remaining <= 0:
            stats.defer(missed[i][0], len(missed) - i)
            return
        items = missed[i : i + BATCH]
        response = _message_batch(client, mailbox, items, timeout=min(60.0, remaining))
        if response.status_code in (403, 404):
            raise GraphPagingError("mail catch-up batch unavailable")
        if response.status_code == 500:
            yield from _catch_up_singly(client, mailbox, items, stats, deadline)
            continue
        response.raise_for_status()
        try:
            subresponses = response.json()["responses"]
        except (ValueError, KeyError, TypeError):
            # An unreadable batch reply stopped every mailbox (#768 B1,
            # 2026-12-14 11:44 AM EST); read this batch one message at a time.
            yield from _catch_up_singly(client, mailbox, items, stats, deadline)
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
        yield from _catch_up_singly(client, mailbox, retry, stats, deadline)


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
        client, url, {"$select": "id,internetMessageId,parentFolderId,isDraft,receivedDateTime",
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
        if pid in recent or ext in withdrawn:
            continue
        if ext not in tracked_external:
            when = m.get("receivedDateTime")
            if floor is not None and when and _parse(when) >= floor:
                missed.append((pid, folder, ext, _parse(when)))
            continue
        if tracked_ids.get(pid) is False:
            continue
        pending.append((pid, folder, ext))
    for i in range(0, len(pending), BATCH):
        stats.copies.extend(_fetch_tracked(client, mailbox, url, pending[i : i + BATCH]))
    missed.sort(key=lambda m: m[3], reverse=True)
    by_key = {t.thread_key: t for t in threads}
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
        stats.copies.append((mailbox, message))
        item = _item(message)
        thread = by_key.get(item.thread_key)
        if thread is None:
            thread = by_key[item.thread_key] = Thread(item.thread_key, message.get("subject"))
            threads.append(thread)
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
   drop_reason)
VALUES ('email', %(external_id)s, %(thread_key)s, %(author_ref)s,
        %(sent_at)s, %(body_text)s, %(raw)s, %(content_hash)s, %(drop_reason)s)
ON CONFLICT (origin, external_id) DO UPDATE SET
  thread_key = EXCLUDED.thread_key,
  author_ref = EXCLUDED.author_ref,
  sent_at = EXCLUDED.sent_at,
  body_text = EXCLUDED.body_text,
  raw = EXCLUDED.raw,
  content_hash = EXCLUDED.content_hash,
  drop_reason = COALESCE(EXCLUDED.drop_reason, cmap.intake_item.drop_reason),
  collected_at = now()
-- A row blanked by the secret rule (step 1.4) is never written back.
WHERE cmap.intake_item.drop_reason IS DISTINCT FROM 'secret'
-- #768 1.2: a retracted item is never restored by re-collection.
  AND NOT cmap.intake_item.suppress_recollect
  AND cmap.intake_item.identity_basis IS NULL
"""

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
            for it in (() if copies_recorded else th.items):
                # B2: screen credentials before anything is written.
                body, raw, chash, drop = screen(it.body_text, it.raw, it.content_hash)
                cur.execute(
                    _ITEM_SQL,
                    {
                        "external_id": it.external_id,
                        "thread_key": it.thread_key,
                        "author_ref": it.author_ref,
                        "sent_at": it.sent_at,
                        "body_text": body,
                        "raw": Json(raw),
                        "content_hash": chash,
                        "drop_reason": drop,
                    },
                )
            cur.execute(
                _THREAD_SQL,
                {
                    "thread_key": th.thread_key,
                    "title": safe_title(th.title),
                    "started_at": th.items[0].sent_at,
                    "ended_at": th.items[-1].sent_at,
                    "item_count": len(th.items),
                    "token_count": th.tokens,
                },
            )
            reopen_on_change(cur, "email", th.thread_key)
    if not copies_recorded:
        conn.commit()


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
        with psycopg.connect(get_settings().database_url) as conn:
            store(conn, threads)
    _report(stats, a.dry_run)


if __name__ == "__main__":
    main()
