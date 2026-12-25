"""Bring back emails hidden by mistake, each on fresh proof of its own (#2271).

Intake holds an email for review when two mailbox copies have another sender or
text, but keeps only the first text; most holds also withdrew the email. This
reads every copy again and releases an email only when all of them match what is
stored. A second check looks up emails closed because no mailbox copy was found.
The rest stay as they are. Reports hold item ids and fixed categories only: no
name, address or text.
"""

from __future__ import annotations

import difflib
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from threading import get_ident
from typing import Any
from uuid import UUID

import httpx
from psycopg.types.json import Json

from brain.graph_ms import GRAPH, GraphPagingError, get_retry
from brain.intake.clean import capture_body
from brain.intake.graph_mail import TEXT_BODY, _excluded_folder_ids, _item
from brain.intake.mail_copies import record_occurrence, same_text
from brain.intake.passwords import strip_passwords
from brain.intake.reopen import reopen_on_change
from brain.intake.retract import lock_intake_source_changes, queue_thread_reassembly

MAX_ITEMS = 300
RELEASE_SECONDS = 900.0


def compare(a: str, b: str) -> str:
    """The mildest way in which two texts differ."""
    if a.replace("\r\n", "\n").strip() == b.replace("\r\n", "\n").strip():
        return "same"
    a, b = " ".join(a.split()), " ".join(b.split())
    if a == b:
        return "spacing"
    a, b = (" ".join(re.sub(r"<?https?://\S+", " ", t).split()) for t in (a, b))
    if a == b:
        return "links"
    a, b = (" ".join(re.findall(r"\w+", t.lower())) for t in (a, b))
    if a == b:
        return "punctuation"
    short, long = sorted((a, b), key=len)
    if not short:
        return "one_empty"
    if long.startswith(short + " "):
        return "more_after"
    if long.endswith(" " + short):
        return "more_before"
    if f" {short} " in long:
        return "more_around"
    # Bounded: a long pair is judged on its first words.
    ratio = difflib.SequenceMatcher(None, a.split()[:3000], b.split()[:3000], False).ratio()
    return f"words_{int(ratio * 10) * 10}"


# Held emails: still collected, or withdrawn by the hold itself (no other reason known).
_HELD = {
    False: "i.restricted_review AND i.retracted_at IS NULL",
    True: "i.restricted_review AND i.retracted_at IS NOT NULL "
    "AND i.withdrawal_reason = 'unknown_legacy'",
}
_COPIES_SQL = (
    "SELECT i.raw->'uniqueBody'->>'content', i.raw->'body'->>'content', "
    "lower(i.author_ref), o.mailbox, o.provider_id, COALESCE(f.state, 'fresh') = 'denied' "
    "FROM cmap.intake_item i JOIN cmap.mail_occurrence o "
    "ON o.intake_item_id = i.id AND o.removed_at IS NULL "
    "LEFT JOIN cmap.mailbox_freshness f "
    "ON f.tenant_id = o.tenant_id AND f.mailbox = o.mailbox "
    "WHERE i.id = %s::uuid AND i.origin = 'email' AND i.drop_reason IS NULL AND "
)
_COPIES_ORDER = " ORDER BY o.mailbox, o.provider_id"
# An email closed because the December re-read found no mailbox copy of it.
_MISSING = (
    "i.retracted_at IS NULL AND NOT i.restricted_review AND i.raw ? 'internetMessageId' "
    "AND NOT EXISTS (SELECT 1 FROM cmap.mail_occurrence o WHERE o.intake_item_id = i.id) "
    "AND EXISTS (SELECT 1 FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id "
    "WHERE t.origin = 'email' AND t.thread_key = i.thread_key AND t.verdict = 'kept' "
    "AND s.quarantine_reason = 'b1_no_mailbox_copy')"
)
_SELECT = "id,internetMessageId,conversationId,subject,from,sentDateTime,receivedDateTime,"
_SELECT += "parentFolderId,uniqueBody,body"

Judge = Callable[[str, Callable[[], float]], tuple[list[str], Callable[[], bool]]]


class _Folders:
    """The Junk and Deleted folder ids of each mailbox, read once."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client
        self._ids: dict[str, set[str]] = {}

    def removed(self, mailbox: str, message: dict[str, Any]) -> bool:
        if mailbox not in self._ids:
            self._ids[mailbox] = _excluded_folder_ids(self._client, mailbox, strict=True)
        return str(message.get("parentFolderId") or "") in self._ids[mailbox]


def _message_differences(
    m: dict[str, Any], stored: str, history: str | None, sender: str | None
) -> set[str]:
    """How one mailbox copy differs from what is stored."""
    capture_body(m)  # as intake stores it: dropped when it adds nothing
    found: set[str] = set()
    own = str((m.get("uniqueBody") or {}).get("content") or "")
    full = str((m.get("body") or {}).get("content") or own)
    address = ((m.get("from") or {}).get("emailAddress") or {}).get("address")
    if str(address or "").lower() != (sender or ""):
        found.add("sender")
    if not same_text(stored, own):
        found.add(f"text:{compare(stored, own)}")
    if history is not None and not same_text(history, full):
        found.add(f"full:{compare(history, full)}")
    return found


def _differences(
    client: httpx.Client,
    folders: _Folders,
    copies: list[tuple[Any, ...]],
    remaining: Callable[[], float],
) -> list[str]:
    """How the copies differ from what is stored; empty when every one matches."""
    if not copies:
        return ["no_copy"]
    found: set[str] = set()
    kept = 0
    for stored, history, sender, mailbox, provider_id, denied in copies:
        if denied or stored is None:
            found.add("denied" if denied else "nothing_stored")
            continue
        try:
            m = get_retry(
                client,
                f"{GRAPH}/users/{mailbox}/messages/{provider_id}",
                params={"$select": "from,parentFolderId,uniqueBody,body"},
                headers=TEXT_BODY,
                remaining=remaining,
            ).json()
            removed = folders.removed(mailbox, m)
        except (httpx.HTTPError, GraphPagingError, ValueError):
            found.add("unreadable")
            continue
        kept += not removed
        found |= _message_differences(m, stored, history, sender)
    if not found and not kept:
        return ["removed_by_owner"]
    return sorted(found)


def _batch(
    pool: Any,
    name: str,
    where: str,
    judge: Judge,
    *,
    limit: int,
    after: str | None,
    act: bool,
    skip: Sequence[str],
) -> dict[str, Any]:
    """Judge emails in id order after ``after``; restore the proved ones only if ``act``.

    The ids in ``skip`` stay as they are and are reported as ``skipped``.

    The report is saved on the email connector's cursor under ``name``. Holds no
    database connection while Graph answers.
    """
    # A mistyped id stops the job: it must never let its email through.
    left_out = {str(UUID(item)) for item in skip}
    deadline = time.monotonic() + RELEASE_SECONDS

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"{name} reached its time limit")
        return left

    with pool.connection() as conn:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT i.id::text FROM cmap.intake_item i WHERE i.origin = 'email' "
                f"AND i.drop_reason IS NULL AND {where} "
                "AND (%(after)s::uuid IS NULL OR i.id > %(after)s::uuid) "
                "ORDER BY i.id LIMIT %(n)s",
                {"after": after, "n": max(1, min(limit, MAX_ITEMS))},
            ).fetchall()
        ]
    proved: list[str] = []
    held: dict[str, list[str]] = {}
    outcome = "released" if act else "would_release"
    report: dict[str, Any] = {"last_id": after, outcome: proved, "held": held}
    # httpx logs each address it reads, which names the mailbox. This thread only.
    http_log = logging.getLogger("httpx")
    thread = get_ident()

    def hide(record: logging.LogRecord) -> bool:
        return record.thread != thread

    http_log.addFilter(hide)
    try:
        for item_id in ids:
            remaining()
            if item_id in left_out:
                held[item_id] = ["skipped"]
                report["last_id"] = item_id
                continue
            differences, restore = judge(item_id, remaining)
            if not differences and act and not restore():
                differences = ["changed_meanwhile"]
            if differences:
                held[item_id] = differences
            else:
                proved.append(item_id)
            report["last_id"] = item_id
    except TimeoutError:
        report["stopped_early"] = True
    finally:
        http_log.removeFilter(hide)
    report["totals"] = dict(
        Counter([outcome] * len(proved) + [kind for kinds in held.values() for kind in kinds])
    )
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = cursor || "
            "jsonb_build_object(%s::text, %s::jsonb) WHERE origin = 'email'",
            (name, Json(report)),
        )
        conn.commit()
    return report


def release_held_copies(
    pool: Any,
    client: httpx.Client,
    *,
    limit: int = 50,
    after: str | None = None,
    withdrawn: bool = False,
    act: bool = True,
    skip: Sequence[str] = (),
) -> dict[str, Any]:
    """Release held emails whose every copy still matches what is stored.

    With ``withdrawn``, the ones the hold also withdrew. A released email is
    stamped ``held_copy_released`` in its evidence, so the release can be found
    and undone, and its conversation is rebuilt.
    """
    copies_sql = _COPIES_SQL + _HELD[withdrawn] + _COPIES_ORDER
    folders = _Folders(client)

    def judge(
        item_id: str, remaining: Callable[[], float]
    ) -> tuple[list[str], Callable[[], bool]]:
        with pool.connection() as conn:
            copies = conn.execute(copies_sql, (item_id,)).fetchall()
        return _differences(client, folders, copies, remaining), lambda: _release(
            pool, item_id, copies, copies_sql
        )

    name = "withdrawn_copy_release" if withdrawn else "held_copy_release"
    return _batch(pool, name, _HELD[withdrawn], judge, limit=limit, after=after, act=act, skip=skip)


def _release(pool: Any, item_id: str, proved: list[tuple[Any, ...]], copies_sql: str) -> bool:
    """Release one email, unless its copies are no longer the ones just proved."""
    with pool.connection() as conn:
        lock_intake_source_changes(conn)
        if conn.execute(copies_sql, (item_id,)).fetchall() != proved:
            return False
        key = conn.execute(
            "UPDATE cmap.intake_item SET restricted_review = false, withdrawal_evidence = "
            "COALESCE(withdrawal_evidence, '{}'::jsonb) "
            "|| jsonb_build_object('held_copy_released', now()) "
            # A withdrawn one keeps the time, so its old source may be rebuilt.
            "|| CASE WHEN retracted_at IS NULL THEN '{}'::jsonb ELSE jsonb_build_object("
            "'restored_retractions', "
            "COALESCE(withdrawal_evidence->'restored_retractions', '[]'::jsonb) "
            "|| jsonb_build_array(retracted_at), 'prior_reason', withdrawal_reason) END, "
            "retracted_at = NULL, suppress_recollect = false, withdrawal_reason = NULL, "
            "withdrawal_scope = NULL, withdrawal_origin = NULL "
            "WHERE id = %s::uuid RETURNING thread_key",
            (item_id,),
        ).fetchone()[0]
        reopen_on_change(conn, "email", key)
        queue_thread_reassembly(conn, "email", key)
        conn.commit()
    return True


def find_missing_copies(
    pool: Any,
    client: httpx.Client,
    *,
    limit: int = 20,
    after: str | None = None,
    act: bool = False,
    skip: Sequence[str] = (),
) -> dict[str, Any]:
    """Look up emails closed for having no mailbox copy, by their message id.

    Asks the collected mailboxes the email names, or all of them when it names
    none. One found outside Junk and Deleted that matches what is stored counts;
    ``act`` records that copy and reopens the conversation.
    """
    folders = _Folders(client)
    with pool.connection() as conn:
        owners = {
            str(email).lower(): (str(email), str(employee))
            for email, employee in conn.execute(
                "SELECT r.email, r.employee_id FROM cmap.intake_roster r "
                "LEFT JOIN cmap.mailbox_freshness f ON f.mailbox = r.email "
                "WHERE r.active AND 'email' = ANY(r.origins) AND r.email <> '' "
                "AND COALESCE(f.state, 'fresh') <> 'denied' AND NOT EXISTS ("
                "SELECT 1 FROM public.employees e "
                "WHERE e.id = r.employee_id AND e.disabled_at IS NOT NULL)"
            ).fetchall()
        }

    def judge(
        item_id: str, remaining: Callable[[], float]
    ) -> tuple[list[str], Callable[[], bool]]:
        with pool.connection() as conn:
            raw, sender, key = conn.execute(
                "SELECT raw, lower(author_ref), thread_key FROM cmap.intake_item "
                "WHERE id = %s::uuid",
                (item_id,),
            ).fetchone()
        people = [raw.get("from"), *(raw.get("toRecipients") or []), *(raw.get("ccRecipients") or [])]
        named = {
            str(((p or {}).get("emailAddress") or {}).get("address") or "").lower() for p in people
        }
        boxes = [owners[box] for box in sorted(named & owners.keys())]
        found: set[str] = set() if boxes else {"names_no_mailbox"}
        message_id = str(raw["internetMessageId"]).replace("'", "''")
        for mailbox, employee in boxes or [owners[box] for box in sorted(owners)]:
            try:
                messages = get_retry(
                    client,
                    f"{GRAPH}/users/{mailbox}/messages",
                    params={
                        "$filter": f"internetMessageId eq '{message_id}'",
                        "$select": _SELECT,
                    },
                    headers=TEXT_BODY,
                    remaining=remaining,
                ).json()["value"]
                for m in messages:
                    if folders.removed(mailbox, m):
                        found.add("removed_by_owner")
                        continue
                    stored = str((raw.get("uniqueBody") or {}).get("content") or "")
                    history = (raw.get("body") or {}).get("content")
                    differs = _message_differences(m, stored, history, sender)
                    if not differs:
                        return [], lambda m=m, mailbox=mailbox, employee=employee: _reopen(
                            pool, item_id, key, mailbox, employee, m
                        )
                    found |= differs
            except (httpx.HTTPError, GraphPagingError, ValueError, KeyError):
                found.add("unreadable")
        return sorted(found | {"not_found"}), lambda: False

    return _batch(pool, "missing_copy_lookup", _MISSING, judge, limit=limit, after=after, act=act, skip=skip)


def _reopen(
    pool: Any, item_id: str, key: str, mailbox: str, employee: str, m: dict[str, Any]
) -> bool:
    """Record the copy just found and rebuild its conversation."""
    strip_passwords([m])  # before the lock: it may ask a model
    it = _item(m)
    with pool.connection() as conn:
        lock_intake_source_changes(conn)
        if conn.execute(
            f"SELECT 1 FROM cmap.intake_item i WHERE i.id = %s::uuid AND {_MISSING}", (item_id,)
        ).fetchone() is None:
            return False
        recorded = record_occurrence(
            conn,
            tenant_id=os.environ.get("AZURE_TENANT_ID") or "default",
            mailbox=mailbox,
            provider_id=str(m["id"]),
            internet_id=m.get("internetMessageId"),
            thread_key=key,
            sender=it.author_ref,
            subject=m.get("subject"),
            sent_at=it.sent_at,
            body_text=it.body_text,
            folder_id=m.get("parentFolderId"),
            allowed_employee_ids=[employee],
            observed_at=datetime.now(UTC),
            raw=m,
        )
        if recorded != item_id:
            conn.rollback()
            return False
        # The hidden version stays closed; without its hash a new one is built.
        conn.execute(
            "UPDATE cmap.source s SET sha256 = s.sha256 || ':b1-set-aside', "
            "quarantine_reason = 'b1_no_mailbox_copy_superseded' FROM cmap.intake_thread t "
            "WHERE t.source_id = s.id AND t.origin = 'email' AND t.thread_key = %s "
            "AND s.quarantine_reason = 'b1_no_mailbox_copy'",
            (key,),
        )
        queue_thread_reassembly(conn, "email", key)
        conn.commit()
    return True
