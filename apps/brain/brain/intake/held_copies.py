"""Bring back emails hidden by mistake, each on fresh proof of its own (#2271).

Intake holds an email for review when two mailbox copies have another sender or
text, but keeps only the first text; most holds also withdrew the email. This
reads every copy again and releases an email only when all of them match what is
stored, nobody deleted theirs and none is marked private. A second check looks up
emails closed because no mailbox copy was found; it only counts. Nothing changes
unless a job says so, and a restore can be undone. Reports hold item ids and
fixed categories only: no name, address or text.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from threading import get_ident
from typing import Any
from uuid import UUID

import httpx
from psycopg.types.json import Json

from brain.config import get_settings
from brain.db import INTAKE_BACKFILL_LANE
from brain.graph_ms import GRAPH, GraphPagingError, get_retry, graph_pages
from brain.intake.clean import capture_body
from brain.intake.graph_mail import TEXT_BODY, _excluded_folder_ids
from brain.intake.mail_copies import (
    LINKS,
    _invalidate_item_sources,
    other_document,
    same_text,
)
from brain.intake.reopen import reopen_on_change
from brain.intake.retract import (
    lock_intake_source_changes,
    queue_thread_reassembly,
    retract_intake_item,
)

MAX_ITEMS = 300
MAX_RESTORE = 50  # emails one job may change; 20 of each step are read by hand
RELEASE_SECONDS = 900.0


def _sites(text: str) -> list[str]:
    return re.findall(r"https?://([^/\s<>\"]+)", text.lower())


def compare(a: str, b: str) -> str:
    """The mildest way in which two texts differ."""
    if a.replace("\r\n", "\n").strip() == b.replace("\r\n", "\n").strip():
        return "same"
    a, b = " ".join(a.split()), " ".join(b.split())
    if a == b:
        return "spacing"
    a, b = (" ".join(re.sub(r"(?i)<?https?://\S+", " ", t).split()) for t in (a, b))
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
# An undone restore is never tried again.
_NOT_UNDONE = "NOT COALESCE(i.withdrawal_evidence ? 'restore_undone', false)"
_HELD = {
    False: f"i.restricted_review AND i.retracted_at IS NULL AND {_NOT_UNDONE}",
    True: "i.restricted_review AND i.retracted_at IS NOT NULL "
    f"AND i.withdrawal_reason = 'unknown_legacy' AND {_NOT_UNDONE}",
}
# No version of the conversation's source was live when email x was withdrawn. Only
# versions linked to the present one count: a deletion breaks that chain, but leaves
# older versions behind.
_NO_SOURCE_THEN = (
    "x.retracted_at IS NOT NULL AND x.withdrawal_reason = 'unknown_legacy' AND NOT EXISTS ("
    "WITH RECURSIVE version(id) AS (SELECT t.source_id UNION "
    "SELECT o.supersedes_source_id FROM version v JOIN cmap.source_version o "
    "ON o.source_id = v.id AND o.origin = 'intake_update') "
    "SELECT 1 FROM version v JOIN cmap.source s ON s.id = v.id "
    "WHERE s.created_at <= x.retracted_at "
    "AND COALESCE(s.retracted_at, 'infinity') >= x.retracted_at)"
)
# An admin's deletion of a kept conversation removes its live source and withdraws
# its emails with the same reason as a hold. What may be one stays closed.
_MAYBE_DELETED = (
    "(SELECT CASE WHEN t.source_id IS NULL THEN 'source_gone' "
    f"WHEN EXISTS (SELECT 1 FROM cmap.intake_item x WHERE x.id = i.id AND {_NO_SOURCE_THEN}) "
    "THEN 'no_source_then' "
    "WHEN EXISTS (SELECT 1 FROM cmap.intake_item x WHERE x.origin = 'email' "
    f"AND x.thread_key = t.thread_key AND {_NO_SOURCE_THEN}) "
    "THEN 'other_email_without_source' END "
    "FROM cmap.intake_thread t WHERE i.retracted_at IS NOT NULL AND t.origin = 'email' "
    "AND t.thread_key = i.thread_key AND t.verdict = 'kept')"
)
# A conversation closed as private, or for lack of a usable copy, stays closed.
_CLOSED = (
    "(SELECT 'conversation_closed' FROM cmap.intake_thread t "
    "JOIN cmap.source s ON s.id = t.source_id WHERE t.origin = 'email' "
    "AND t.thread_key = i.thread_key "
    "AND (s.visibility_scope <> 'workspace' OR s.quarantine_reason IS NOT NULL))"
)
_COPIES_SQL = (
    "SELECT i.raw->'uniqueBody'->>'content', i.raw->'body'->>'content', "
    "lower(i.author_ref), o.mailbox, o.provider_id, COALESCE(f.state, 'fresh') = 'denied', "
    f"o.removed_at IS NOT NULL, COALESCE({_CLOSED}, {_MAYBE_DELETED}), "
    # Recording a copy again raises its revision, so a change while reading shows.
    "o.revision "
    "FROM cmap.intake_item i JOIN cmap.mail_occurrence o ON o.intake_item_id = i.id "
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
# The sender's "personal", "private" or "confidential" mark (PidTagSensitivity).
_MARK_ID = "Integer 0x36"
_MARKS = {"1": "personal", "2": "private", "3": "confidential"}
_READ = {
    "$select": "from,parentFolderId,isDraft,uniqueBody,body",
    "$expand": f"singleValueExtendedProperties($filter=id eq '{_MARK_ID}')",
}
MARK_DAYS = 300

# For one email: what keeps it closed, how its copies compare, and how to change it.
Verdict = tuple[list[str], str, Callable[[], bool]]
Judge = Callable[[str, Callable[[], float]], Verdict]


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
    marks = [str(p.get("value")) for p in m.get("singleValueExtendedProperties") or []]
    if marks != ["0"]:
        found.add(f"marked_{_MARKS[marks[0]]}" if marks and marks[0] in _MARKS else "mark_unknown")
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
) -> tuple[list[str], str]:
    """What keeps an email closed (nothing when every copy matches), and how they compare."""
    found: set[str] = set()
    links = False
    first_full: str | None = None
    if all(copy[6] for copy in copies):
        found.add("no_copy")
    for stored, history, sender, mailbox, provider_id, denied, removed, closed, _ in copies:
        if closed:
            found.add(closed)
        if removed:
            found.add("deleted_by_someone")
            continue
        if denied or stored is None:
            found.add("denied" if denied else "nothing_stored")
            continue
        try:
            m = get_retry(
                client,
                f"{GRAPH}/users/{mailbox}/messages/{provider_id}",
                params=_READ,
                headers=TEXT_BODY,
                remaining=remaining,
            ).json()
            if folders.removed(mailbox, m):
                found.add("deleted_by_someone")
            if m.get("isDraft"):
                found.add("draft")
        except (httpx.HTTPError, GraphPagingError, ValueError):
            found.add("unreadable")
            continue
        found |= _message_differences(m, stored, history, sender)
        own = str((m.get("uniqueBody") or {}).get("content") or "")
        if history is None:
            # Nothing stored to compare with: the copies must agree with each other.
            full = str((m.get("body") or {}).get("content") or own)
            first_full = full if first_full is None else first_full
            if not same_text(first_full, full):
                found.add(f"full:copies_{compare(first_full, full)}")
            elif _sites(first_full) != _sites(full):
                found.add("links_other_site")
            if other_document(first_full, full):
                found.add("links_other_document")
        # Each recipient has their own link address, but on the same site.
        whole = str((m.get("body") or {}).get("content") or "")
        for ours, theirs in ((stored, own), (history or "", whole)):
            if other_document(ours, theirs):
                found.add("links_other_document")
            # Not by compare(): a removed password hid the difference there (#2980).
            if same_text(ours, theirs) and LINKS.findall(ours) != LINKS.findall(theirs):
                links = True
                if _sites(ours) != _sites(theirs):
                    found.add("links_other_site")
    return sorted(found), "only_links" if links else "same"


def _chosen_sql(where: str) -> str:
    """The next emails in id order.

    MATERIALIZED: few emails match, so walking the id index until enough are
    found read about half the table, row by row in random order (#2271).
    """
    return (
        "WITH chosen AS MATERIALIZED (SELECT i.id FROM cmap.intake_item i "
        f"WHERE i.origin = 'email' AND i.drop_reason IS NULL AND {where} "
        "AND (%(after)s::uuid IS NULL OR i.id > %(after)s::uuid) "
        "AND (%(ids)s::uuid[] IS NULL OR i.id = ANY(%(ids)s::uuid[]))) "
        "SELECT id::text FROM chosen ORDER BY chosen.id LIMIT %(n)s"
    )


def _batch(
    pool: Any,
    name: str,
    where: str,
    judge: Judge,
    *,
    limit: int,
    after: str | None,
    act: bool,
    skip: Sequence[str] = (),
    only: Sequence[str] | None = None,
    done: tuple[str, str] = ("would_release", "released"),
) -> dict[str, Any]:
    """Judge emails in id order after ``after``; change the proved ones only if ``act``.

    The ids in ``skip`` stay as they are and are reported as ``skipped``.

    The report is saved on the email connector's cursor under ``name``. Holds no
    database connection while Graph answers.
    """
    # A mistyped id stops the job: it must never let its email through.
    left_out = {str(UUID(item)) for item in skip}
    named = None if only is None else [str(UUID(item)) for item in only]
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
                _chosen_sql(where),
                {"after": after, "ids": named, "n": max(1, min(limit, MAX_ITEMS))},
            ).fetchall()
        ]
    proved: list[str] = []
    held: dict[str, list[str]] = {}
    proved_by: Counter[str] = Counter()
    outcome = done[act]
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
            differences, how, change = judge(item_id, remaining)
            if not differences and act and not change():
                differences = ["changed_meanwhile"]
            if differences:
                held[item_id] = differences
            else:
                proved.append(item_id)
                proved_by[how] += 1
            report["last_id"] = item_id
    except TimeoutError:
        report["stopped_early"] = True
    finally:
        http_log.removeFilter(hide)
        if act and proved:
            _start_rebuilds(pool, proved)
    report["totals"] = dict(
        Counter([outcome] * len(proved) + [kind for kinds in held.values() for kind in kinds])
    )
    report["proved_by"] = dict(proved_by)
    _save_report(pool, name, report)
    return report


def _save_report(pool: Any, name: str, report: dict[str, Any]) -> None:
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = cursor || "
            "jsonb_build_object(%s::text, %s::jsonb) WHERE origin = 'email'",
            (name, Json(report)),
        )
        conn.commit()


def release_held_copies(
    pool: Any,
    client: httpx.Client,
    *,
    limit: int = 50,
    after: str | None = None,
    withdrawn: bool = False,
    act: bool = False,
    skip: Sequence[str] = (),
    ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Release held emails whose every copy still matches what is stored, only if ``act``.

    With ``withdrawn``, the ones the hold also withdrew. With ``ids``, no others;
    a release needs them, at most ``MAX_RESTORE``.
    A released email is stamped ``held_copy_released`` in its evidence, so the
    release can be found and undone, and its conversation is rebuilt.
    """
    if act and (ids is None or len(ids) > MAX_RESTORE):
        raise ValueError(f"a restore needs a list of at most {MAX_RESTORE} ids")
    copies_sql = _COPIES_SQL + _HELD[withdrawn] + _COPIES_ORDER
    folders = _Folders(client)

    def judge(item_id: str, remaining: Callable[[], float]) -> Verdict:
        with pool.connection() as conn:
            copies = conn.execute(copies_sql, (item_id,)).fetchall()
        found, how = _differences(client, folders, copies, remaining)
        return found, how, lambda: _release(pool, item_id, copies, copies_sql)

    name = "withdrawn_copy_release" if withdrawn else "held_copy_release"
    return _batch(
        pool, name, _HELD[withdrawn], judge,
        limit=limit, after=after, act=act, skip=skip, only=ids,
    )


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
        _rebuild_soon(conn, key)
        conn.commit()
    return True


def _rebuild_soon(conn: Any, key: str) -> None:
    """Move the conversation's waiting rebuild out of the main line, where thousands wait.

    It starts when the whole list is done (``_start_rebuilds``): one that ran between two
    emails of a conversation built a version that was replaced at once, and paid to have
    it read. Should the job die first, it starts by itself once its time is up.
    """
    if not get_settings().brain_intake_collect_enabled:
        return  # nothing works the backfill lane then
    conn.execute(
        "UPDATE cmap.job SET lane = %s, run_after = now() + make_interval(secs => %s) "
        "WHERE kind = 'intake_ingest' AND state = 'queued' "
        "AND payload->>'thread_prefix' = %s AND payload->>'origin' = 'email'",
        (INTAKE_BACKFILL_LANE, RELEASE_SECONDS, key),
    )


def _start_rebuilds(pool: Any, ids: list[str]) -> None:
    """Let the rebuilds start that ``_rebuild_soon`` held back for these emails."""
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET run_after = now() WHERE kind = 'intake_ingest' "
            "AND state = 'queued' AND run_after > now() AND payload->>'origin' = 'email' "
            "AND payload->>'thread_prefix' IN "
            "(SELECT thread_key FROM cmap.intake_item WHERE id = ANY(%s::uuid[]))",
            (ids,),
        )
        conn.commit()


def undo_release(
    pool: Any,
    *,
    limit: int = 50,
    after: str | None = None,
    act: bool = False,
    ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Hold restored emails again and hide what was rebuilt from them, only if ``act``.

    Finds them by their stamp, or takes ``ids`` from an earlier report: a later
    removal of a mailbox copy can erase the stamp. Withdraws each one as a new
    hold does, so its conversation leaves search, answers and reports at once and
    is rebuilt from its other emails.
    """
    # Also one that lost its last copy since: that copy may come back.
    where = "NOT i.restricted_review"
    if ids is None:
        where += " AND i.withdrawal_evidence ? 'held_copy_released'"

    def hold_again(item_id: str) -> bool:
        with pool.connection() as conn:
            lock_intake_source_changes(conn)
            row = conn.execute(
                "UPDATE cmap.intake_item i SET restricted_review = true, withdrawal_evidence = "
                "COALESCE(i.withdrawal_evidence, '{}'::jsonb) - 'held_copy_released' "
                "|| jsonb_build_object('restore_undone', now()) "
                f"WHERE i.id = %s::uuid AND {where} RETURNING i.external_id, i.thread_key",
                (item_id,),
            ).fetchone()
            if row is None:
                return False
            _invalidate_item_sources(conn, item_id)
            retract_intake_item(conn, "email", row[0])
            _rebuild_soon(conn, row[1])
            conn.commit()
        return True

    def judge(item_id: str, remaining: Callable[[], float]) -> Verdict:
        del remaining
        return [], "restored", lambda: hold_again(item_id)

    return _batch(
        pool, "restore_undo", where, judge,
        limit=limit, after=after, act=act, only=ids, done=("would_undo", "undone"),
    )


def _mailboxes(conn: Any) -> dict[str, str]:
    """The mailboxes Oracle collects and may read, by lower-case address."""
    return {
        str(email).lower(): str(email)
        for (email,) in conn.execute(
            "SELECT r.email FROM cmap.intake_roster r "
            "LEFT JOIN cmap.mailbox_freshness f ON f.mailbox = r.email "
            "WHERE r.active AND 'email' = ANY(r.origins) AND r.email <> '' "
            "AND COALESCE(f.state, 'fresh') <> 'denied' AND NOT EXISTS ("
            "SELECT 1 FROM public.employees e "
            "WHERE e.id = r.employee_id AND e.disabled_at IS NOT NULL)"
        ).fetchall()
    }


def _addresses(message: dict[str, Any], *fields: str) -> set[str]:
    people: list[Any] = []
    for field in fields:
        value = message.get(field) or []
        people += value if isinstance(value, list) else [value]
    found = {str(((p or {}).get("emailAddress") or {}).get("address") or "").lower() for p in people}
    return found - {""}


def find_missing_copies(
    pool: Any,
    client: httpx.Client,
    *,
    limit: int = 20,
    after: str | None = None,
    skip: Sequence[str] = (),
) -> dict[str, Any]:
    """Count emails closed for having no mailbox copy that a mailbox does hold.

    Looks each up by its message id in the collected mailboxes it names, or in
    all of them when it names none. Changes nothing.
    """
    folders = _Folders(client)
    with pool.connection() as conn:
        owners = _mailboxes(conn)

    def judge(item_id: str, remaining: Callable[[], float]) -> Verdict:
        with pool.connection() as conn:
            raw, sender = conn.execute(
                "SELECT raw, lower(author_ref) FROM cmap.intake_item WHERE id = %s::uuid",
                (item_id,),
            ).fetchone()
        named = sorted(_addresses(raw, "from", "toRecipients", "ccRecipients") & owners.keys())
        stored = str((raw.get("uniqueBody") or {}).get("content") or "")
        history = (raw.get("body") or {}).get("content")
        message_id = str(raw["internetMessageId"]).replace("'", "''")
        found: set[str] = set()
        matched = False
        for box in named or sorted(owners):
            try:
                messages = get_retry(
                    client,
                    f"{GRAPH}/users/{owners[box]}/messages",
                    params={**_READ, "$filter": f"internetMessageId eq '{message_id}'"},
                    headers=TEXT_BODY,
                    remaining=remaining,
                ).json()["value"]
                for m in messages:
                    if m.get("isDraft"):
                        continue
                    if folders.removed(owners[box], m):
                        found.add("deleted_by_someone")
                        continue
                    differs = _message_differences(m, stored, history, sender)
                    found |= differs
                    matched |= not differs
            except (httpx.HTTPError, GraphPagingError, ValueError, KeyError):
                found.add("unreadable")
        if not matched:
            found |= {"not_found"} if named else {"names_no_mailbox", "not_found"}
        return sorted(found), "copy_found", lambda: False

    return _batch(
        pool, "missing_copy_lookup", _MISSING, judge,
        limit=limit, after=after, act=False, skip=skip, done=("found", "found"),
    )


def count_marked_mail(pool: Any, client: httpx.Client) -> dict[str, Any]:
    """Count mail its sender marked personal, private or confidential.

    By mark, direction and month, and whether Oracle uses the email today. Reads
    addresses and dates only. A mailbox that does not even return normal mail for
    the same question is ``no_answer``, with why: its zero would prove nothing.
    """
    from brain.intake.collect import graph_error_code

    since = (datetime.now(UTC) - timedelta(days=MARK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    deadline = time.monotonic() + RELEASE_SECONDS
    with pool.connection() as conn:
        owners = _mailboxes(conn)
    staff = {box.rsplit("@", 1)[-1] for box in owners}
    seen: dict[str, tuple[str, str]] = {}  # the strictest mark of any copy
    no_answer: Counter[str] = Counter()

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("private mark count reached its time limit")
        return left

    def marked(mailbox: str, value: str, top: int) -> Any:
        return graph_pages(
            client,
            f"{GRAPH}/users/{mailbox}/messages",
            {
                "$filter": f"receivedDateTime ge {since} and singleValueExtendedProperties/"
                f"Any(ep: ep/id eq '{_MARK_ID}' and "
                f"cast(ep/value, Edm.Int32) eq {value})",
                "$select": "id,internetMessageId,from,toRecipients,ccRecipients,receivedDateTime",
                "$top": top,
            },
            remaining=remaining,
        )

    http_log = logging.getLogger("httpx")
    thread = get_ident()

    def hide(record: logging.LogRecord) -> bool:
        return record.thread != thread

    http_log.addFilter(hide)
    try:
        for mailbox in owners.values():
            try:
                if next(iter(marked(mailbox, "0", 1)), None) is None:
                    no_answer["no_normal_mail"] += 1
                    continue
                for value, mark in _MARKS.items():
                    for m in marked(mailbox, value, 100):
                        inside = {a.rsplit("@", 1)[-1] in staff for a in _addresses(m, "from")}
                        to = _addresses(m, "toRecipients", "ccRecipients")
                        direction = "incoming"
                        if inside == {True}:
                            all_staff = all(a.rsplit("@", 1)[-1] in staff for a in to)
                            direction = "internal" if all_staff else "outgoing"
                        ref = str(m.get("internetMessageId") or m["id"])
                        kind = f"{mark} {direction} {str(m['receivedDateTime'])[:7]}"
                        seen[ref] = max(seen.get(ref, ("", "")), (value, kind))
            except httpx.HTTPStatusError as exc:
                no_answer[f"{exc.response.status_code} {graph_error_code(exc) or ''}".strip()] += 1
            except (
                httpx.HTTPError, GraphPagingError, ValueError, KeyError, TimeoutError
            ) as exc:
                no_answer[type(exc).__name__] += 1
    finally:
        http_log.removeFilter(hide)
    with pool.connection() as conn:
        used = {
            r[0]
            for r in conn.execute(
                "SELECT i.external_id FROM cmap.intake_item i "
                "JOIN cmap.intake_thread t ON t.origin = i.origin AND t.thread_key = i.thread_key "
                "JOIN cmap.source s ON s.id = t.source_id AND s.retracted_at IS NULL "
                "AND s.visibility_scope <> 'quarantined' WHERE i.origin = 'email' "
                "AND i.external_id = ANY(%s) AND i.retracted_at IS NULL "
                "AND i.drop_reason IS NULL AND NOT i.restricted_review",
                (list(seen),),
            ).fetchall()
        }
    report: dict[str, Any] = {
        "mailboxes": len(owners),
        "no_answer": dict(no_answer),
        "in_oracle": dict(Counter(kind for ref, (_, kind) in seen.items() if ref in used)),
        "not_in_oracle": dict(Counter(kind for ref, (_, kind) in seen.items() if ref not in used)),
    }
    _save_report(pool, "private_mark_count", report)
    return report
