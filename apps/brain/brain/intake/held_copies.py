"""Why do the copies of a held email differ? A bounded, read-only check (#2271).

Intake holds an email for review when two mailbox copies have another sender or
text, but keeps only the first text. This reads the copies of a few named emails
again and reports how they differ: item ids, fixed categories and lengths only.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from collections import Counter
from threading import get_ident
from typing import Any

import httpx
from psycopg.types.json import Json

from brain.graph_ms import GRAPH, get_retry
from brain.intake.graph_mail import TEXT_BODY

MAX_ITEMS = 20
MAX_COPIES = 4
CHECK_SECONDS = 900.0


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


def check_held_copies(
    pool: Any, client: httpx.Client, item_ids: list[str]
) -> dict[str, Any]:
    """Compare the readable copies of held emails; changes no email.

    The report is saved on the email connector's cursor as ``held_copy_check``.
    Holds no database connection while Graph answers.
    """
    deadline = time.monotonic() + CHECK_SECONDS

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("held copy check reached its time limit")
        return left

    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT i.id::text, i.raw->'uniqueBody'->>'content', "
            "i.raw->'body'->>'content', lower(i.author_ref), o.mailbox, o.provider_id "
            "FROM cmap.intake_item i JOIN cmap.mail_occurrence o "
            "ON o.intake_item_id = i.id AND o.removed_at IS NULL "
            "LEFT JOIN cmap.mailbox_freshness f "
            "ON f.tenant_id = o.tenant_id AND f.mailbox = o.mailbox "
            "WHERE i.id = ANY(%s::uuid[]) AND i.origin = 'email' AND i.restricted_review "
            "AND i.retracted_at IS NULL AND i.drop_reason IS NULL "
            "AND COALESCE(f.state, 'fresh') <> 'denied' ORDER BY i.id, o.mailbox",
            (item_ids[:MAX_ITEMS],),
        ).fetchall()
    items: dict[str, list[tuple[Any, ...]]] = {}
    for row in rows:
        if len(items.setdefault(row[0], [])) < MAX_COPIES:
            items[row[0]].append(row[1:])
    totals: Counter[str] = Counter()
    report: dict[str, Any] = {"items": {}}
    # httpx logs each address it reads, which names the mailbox. This thread only.
    http_log = logging.getLogger("httpx")
    thread = get_ident()

    def hide(record: logging.LogRecord) -> bool:
        return record.thread != thread

    http_log.addFilter(hide)
    try:
        for item_id, copies in items.items():
            found: list[str] = []
            report["items"][item_id] = found
            first: tuple[str, str] | None = None
            for stored, history, sender, mailbox, provider_id in copies:
                try:
                    m = get_retry(
                        client,
                        f"{GRAPH}/users/{mailbox}/messages/{provider_id}",
                        params={"$select": "from,uniqueBody,body"},
                        headers=TEXT_BODY,
                        remaining=remaining,
                    ).json()
                except (httpx.HTTPError, ValueError):
                    found.append("unreadable")
                    totals["unreadable"] += 1
                    continue
                own = str((m.get("uniqueBody") or {}).get("content") or "")
                full = str((m.get("body") or {}).get("content") or "")
                address = ((m.get("from") or {}).get("emailAddress") or {}).get("address")
                same_sender = str(address or "").lower() == (sender or "")
                kinds = [
                    f"stored_text:{compare(stored or '', own)}",
                    f"stored_full:{compare(history, full) if history else 'none'}",
                    f"sender:{'same' if same_sender else 'other'}",
                ]
                if first is None:
                    first = (own, full)
                else:
                    kinds.append(f"copies_text:{compare(first[0], own)}")
                    kinds.append(f"copies_full:{compare(first[1], full)}")
                totals.update(kinds)
                found.append(" ".join([*kinds, f"chars:{len(stored or '')}/{len(own)}"]))
    except TimeoutError:
        report["stopped_early"] = True
    finally:
        http_log.removeFilter(hide)
    report["totals"] = dict(totals)
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = cursor || "
            "jsonb_build_object('held_copy_check', %s::jsonb) WHERE origin = 'email'",
            (Json(report),),
        )
        conn.commit()
    return report
