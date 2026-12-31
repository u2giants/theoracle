"""Put back the item and order numbers that were taken for passwords (#520).

The number is gone from the stored email, so the email is read from its mailbox
again. It replaces the stored one only when nothing differs except what was
removed, and it goes through the same password check first: a real password stays
out. Changes nothing unless told to; the report holds ids and fixed words only.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from typing import Any

import httpx
from psycopg.types.json import Json

from brain.graph_ms import GRAPH, GraphPagingError, get_retry
from brain.intake.graph_mail import TEXT_BODY
from brain.intake.held_copies import (
    _READ,
    MAX_RESTORE,
    Verdict,
    _batch,
    _Folders,
    _message_differences,
    _rebuild_soon,
)
from brain.intake.ingest import _items
from brain.intake.mail_copies import LINKS
from brain.intake.passwords import (
    PASSWORD_REMOVED,
    _without,
    beside_secret_word,
    strip_passwords,
)
from brain.intake.reopen import reopen_on_change
from brain.intake.retract import lock_intake_source_changes, queue_thread_reassembly
from brain.intake.screen import screen

_WHERE = "i.retracted_at IS NULL AND NOT i.restricted_review"
_TEXTS = ("uniqueBody", "body", "capture_gap")
_COPIES_SQL = (
    "SELECT o.mailbox, o.provider_id FROM cmap.mail_occurrence o "
    "LEFT JOIN cmap.mailbox_freshness f USING (tenant_id, mailbox) "
    "WHERE o.intake_item_id = %s::uuid AND o.removed_at IS NULL "
    "AND COALESCE(f.state, 'fresh') <> 'denied' ORDER BY o.mailbox, o.provider_id"
)


def _marks(body_text: str | None, raw: Any) -> int:
    return str((body_text, raw)).count(PASSWORD_REMOVED)


def _compare_marks(before: str, after: str) -> tuple[list[int], set[str]] | None:
    """Which marks of ``before`` are still in ``after`` (1 is the first), and the values
    back in ``after`` that stand beside a word for a password, login or code.

    None when a mark of ``before`` cannot be matched to its value.
    """
    # Copies of one email differ in spaces and empty lines.
    before, after = (
        re.sub(r"\s*\n\s*", "\n", re.sub(r"[^\S\n]+", " ", text)).strip() for text in (before, after)
    )
    first, *parts = before.split(PASSWORD_REMOVED)
    if not after.startswith(first):
        return None
    at, stay, found = len(first), [], set()
    for n, part in enumerate(parts, 1):
        if after.startswith(PASSWORD_REMOVED, at):
            stay.append(n)
            end = at + len(PASSWORD_REMOVED)
            if not after.startswith(part, end):
                return None
        else:
            end = after.find(part, at + 1) if part else len(after)
            if end < 0 or "\n" in after[at:end]:
                return None
            if beside_secret_word(after[at:end], after, at):
                found.add(after[at:end])
        at = end + len(part)
    return (stay, found) if at == len(after) else None


def _pairs(text: str, raw: dict[str, Any], new: str, new_raw: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """The stored and the new form of each text of an email that has a mark."""
    pairs = {"text": (text, new)}
    for key in ("uniqueBody", "body"):
        old, now = (str((r.get(key) or {}).get("content") or "") for r in (raw, new_raw))
        pairs[key] = (old, now)
    return {key: pair for key, pair in pairs.items() if PASSWORD_REMOVED in pair[0]}


def _matching_copy(
    client: httpx.Client,
    folders: _Folders,
    copies: list[tuple[str, str]],
    raw: dict[str, Any],
    sender: str | None,
    remaining: Callable[[], float],
) -> tuple[dict[str, Any] | None, set[str]]:
    """The first mailbox copy that differs only in what was removed, or why none does."""
    stored = str((raw.get("uniqueBody") or {}).get("content") or "")
    history = (raw.get("body") or {}).get("content")
    found: set[str] = set()
    for mailbox, provider_id in copies:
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
                continue
        except (httpx.HTTPError, GraphPagingError, ValueError):
            found.add("unreadable")
            continue
        differs = _message_differences(m, stored, history, sender)
        # Recovery replaces the stored text, so even tracking URLs must match.
        for field in ("uniqueBody", "body"):
            before = (raw.get(field) or {}).get("content") or ""
            after = (m.get(field) or {}).get("content") or ""
            if LINKS.findall(before) != LINKS.findall(after):
                differs.add("links")
        if not differs:
            return m, set()
        found |= differs
    return None, found or {"no_copy"}


def _checked(
    pool: Any, item_id: str, key: str, message: dict[str, Any], stored: str,
    raw: dict[str, Any],
) -> tuple[str, dict[str, Any]] | str:
    """The email's text and record after the password check, or why it has none."""
    text = str((message.get("uniqueBody") or {}).get("content") or "")
    new_raw = {k: v for k, v in raw.items() if k not in _TEXTS}
    new_raw |= {k: message[k] for k in _TEXTS if k in message}
    text, new_raw, _, drop = screen(text.replace("\r\n", "\n").strip(), new_raw, "")
    if drop:
        return "labelled_password"
    with pool.connection() as conn:
        # With the rest of its conversation: there may stand what the value is for.
        rows = _items(conn, "email", key)
        mine = next((r for r in rows if str(r["id"]) == item_id), None)
        if mine is None:
            return "not_used"
        mine |= {"body_text": text, "raw": new_raw}
        removed = strip_passwords(rows, conn)
        conn.commit()
    # The check can miss one. What stood beside a word for a secret stays out anyway.
    beside: set[str] = set()
    for old, new in _pairs(stored, raw, mine["body_text"], mine["raw"]).values():
        marks = _compare_marks(old, new)
        if marks is None:
            return "unclear_value"
        beside |= marks[1]
    if any(secret in str((stored, raw)) for secret in {*removed.secrets, *beside}):
        return "takes_more_out"  # a value that is still there today
    mine |= _without(
        {"body_text": mine["body_text"], "raw": mine["raw"]}, sorted(beside, key=len, reverse=True)
    )
    return "no_answer" if removed.guessed else (mine["body_text"], mine["raw"])


def put_numbers_back(
    pool: Any, client: httpx.Client, *, ids: Sequence[str], act: bool = False
) -> dict[str, Any]:
    """Read the emails ``ids`` again and store them with their numbers, only if ``act``."""
    if not ids or len(ids) > MAX_RESTORE:
        raise ValueError(f"numbers are put back for 1 to {MAX_RESTORE} emails at a time")
    folders = _Folders(client)

    def no_change() -> bool:
        return False

    def judge(item_id: str, remaining: Callable[[], float]) -> Verdict:
        with pool.connection() as conn:
            key, sender, text, raw = conn.execute(
                "SELECT thread_key, lower(author_ref), body_text, raw "
                "FROM cmap.intake_item WHERE id = %s::uuid",
                (item_id,),
            ).fetchone()
            copies = conn.execute(_COPIES_SQL, (item_id,)).fetchall()
        if not _marks(text, raw):
            return ["nothing_removed"], "", no_change
        message, why = _matching_copy(client, folders, copies, raw, sender, remaining)
        if message is None:
            return sorted(why), "", no_change
        checked = _checked(pool, item_id, key, message, text, raw)
        if isinstance(checked, str):
            return [checked], "", no_change
        new_text, new_raw = checked
        left = _marks(new_text, new_raw)
        if left >= _marks(text, raw):
            return ["still_removed"], "", no_change

        def save() -> bool:
            with pool.connection() as conn:
                lock_intake_source_changes(conn)
                saved = conn.execute(
                    "UPDATE cmap.intake_item SET body_text = %s, raw = %s, content_hash = %s "
                    "WHERE id = %s::uuid AND body_text = %s AND raw = %s::jsonb "
                    "AND retracted_at IS NULL AND NOT restricted_review",
                    (
                        new_text,
                        Json(new_raw),
                        hashlib.sha256(new_text.encode("utf-8")).hexdigest(),
                        item_id,
                        text,
                        Json(raw),
                    ),
                ).rowcount
                if not saved:
                    return False
                reopen_on_change(conn, "email", key)
                queue_thread_reassembly(conn, "email", key)
                _rebuild_soon(conn, key)
                conn.commit()
            return True

        if not left:
            return [], "all_back", save
        places = {
            key: marks[0]
            for key, pair in _pairs(text, raw, new_text, new_raw).items()
            if (marks := _compare_marks(*pair)) and marks[0]
        }
        return [], f"some_left {item_id} {places}", save

    return _batch(
        pool, "numbers_back", _WHERE, judge,
        limit=len(ids), after=None, act=act, only=ids, done=("would_put_back", "put_back"),
    )
