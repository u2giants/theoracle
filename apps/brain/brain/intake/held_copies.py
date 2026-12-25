"""Release held emails whose copies are proved to match (#2271).

Intake holds an email for review when two mailbox copies have another sender or
text, but keeps only the first text. This reads every copy again and releases an
email only when all of them match what is stored. The rest stay held. It reports
item ids and fixed categories only: no name, address or text.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from threading import get_ident
from typing import Any

import httpx
from psycopg.types.json import Json

from brain.graph_ms import GRAPH, get_retry
from brain.intake.clean import capture_body
from brain.intake.graph_mail import TEXT_BODY
from brain.intake.mail_copies import same_text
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


# Every current copy of one held email. A withdrawn email is not released here.
_COPIES_SQL = (
    "SELECT i.raw->'uniqueBody'->>'content', i.raw->'body'->>'content', "
    "lower(i.author_ref), o.mailbox, o.provider_id, COALESCE(f.state, 'fresh') = 'denied' "
    "FROM cmap.intake_item i JOIN cmap.mail_occurrence o "
    "ON o.intake_item_id = i.id AND o.removed_at IS NULL "
    "LEFT JOIN cmap.mailbox_freshness f "
    "ON f.tenant_id = o.tenant_id AND f.mailbox = o.mailbox "
    "WHERE i.id = %s::uuid AND i.origin = 'email' AND i.restricted_review "
    "AND i.retracted_at IS NULL AND i.drop_reason IS NULL ORDER BY o.mailbox, o.provider_id"
)


def _differences(
    client: httpx.Client, copies: list[tuple[Any, ...]], remaining: Callable[[], float]
) -> list[str]:
    """How the copies differ from what is stored; empty when every one matches."""
    if not copies:
        return ["no_copy"]
    found: set[str] = set()
    for stored, history, sender, mailbox, provider_id, denied in copies:
        if denied or stored is None:
            found.add("denied" if denied else "nothing_stored")
            continue
        try:
            m = get_retry(
                client,
                f"{GRAPH}/users/{mailbox}/messages/{provider_id}",
                params={"$select": "from,uniqueBody,body"},
                headers=TEXT_BODY,
                remaining=remaining,
            ).json()
            capture_body(m)  # as intake stores it: dropped when it adds nothing
        except (httpx.HTTPError, ValueError):
            found.add("unreadable")
            continue
        own = str((m.get("uniqueBody") or {}).get("content") or "")
        full = str((m.get("body") or {}).get("content") or own)
        address = ((m.get("from") or {}).get("emailAddress") or {}).get("address")
        if str(address or "").lower() != (sender or ""):
            found.add("sender")
        if not same_text(stored, own):
            found.add(f"text:{compare(stored, own)}")
        if history is not None and not same_text(history, full):
            found.add(f"full:{compare(history, full)}")
    return sorted(found)


def release_held_copies(
    pool: Any, client: httpx.Client, *, limit: int = 50, after: str | None = None
) -> dict[str, Any]:
    """Release held emails whose every copy still matches, in id order after ``after``.

    A released email is stamped ``held_copy_released`` in its evidence, so the
    release can be found and undone, and its conversation is rebuilt. The report
    is saved on the email connector's cursor. Holds no database connection while
    Graph answers.
    """
    deadline = time.monotonic() + RELEASE_SECONDS

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("held copy release reached its time limit")
        return left

    with pool.connection() as conn:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT id::text FROM cmap.intake_item WHERE origin = 'email' "
                "AND restricted_review AND retracted_at IS NULL AND drop_reason IS NULL "
                "AND (%(after)s::uuid IS NULL OR id > %(after)s::uuid) ORDER BY id LIMIT %(n)s",
                {"after": after, "n": max(1, min(limit, MAX_ITEMS))},
            ).fetchall()
        ]
    released: list[str] = []
    held: dict[str, list[str]] = {}
    report: dict[str, Any] = {"last_id": after, "released": released, "held": held}
    # httpx logs each address it reads, which names the mailbox. This thread only.
    http_log = logging.getLogger("httpx")
    thread = get_ident()

    def hide(record: logging.LogRecord) -> bool:
        return record.thread != thread

    http_log.addFilter(hide)
    try:
        for item_id in ids:
            remaining()
            with pool.connection() as conn:
                copies = conn.execute(_COPIES_SQL, (item_id,)).fetchall()
            differences = _differences(client, copies, remaining)
            if not differences and not _release(pool, item_id, copies):
                differences = ["changed_meanwhile"]
            if differences:
                held[item_id] = differences
            else:
                released.append(item_id)
            report["last_id"] = item_id
    except TimeoutError:
        report["stopped_early"] = True
    finally:
        http_log.removeFilter(hide)
    report["totals"] = dict(
        Counter(["released"] * len(released) + [kind for kinds in held.values() for kind in kinds])
    )
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = cursor || "
            "jsonb_build_object('held_copy_release', %s::jsonb) WHERE origin = 'email'",
            (Json(report),),
        )
        conn.commit()
    return report


def _release(pool: Any, item_id: str, proved: list[tuple[Any, ...]]) -> bool:
    """Release one email, unless its copies are no longer the ones just proved."""
    with pool.connection() as conn:
        lock_intake_source_changes(conn)
        if conn.execute(_COPIES_SQL, (item_id,)).fetchall() != proved:
            return False
        key = conn.execute(
            "UPDATE cmap.intake_item SET restricted_review = false, withdrawal_evidence = "
            "COALESCE(withdrawal_evidence, '{}'::jsonb) "
            "|| jsonb_build_object('held_copy_released', now()) "
            "WHERE id = %s::uuid RETURNING thread_key",
            (item_id,),
        ).fetchone()[0]
        queue_thread_reassembly(conn, "email", key)
        conn.commit()
    return True
