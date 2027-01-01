"""ClickUp intake collector (plan_pm_message_intake.md step 1.2, issue #607).

Run: ``python -m brain.intake.clickup --days 90 --people <first>,<first> [--dry-run]``

Stores one intake thread per ClickUp task (``thread_key`` = task id). Each
thread opens with a header turn from speaker ``ClickUp`` whose field values
are copied exactly, one field per line, then the task description and each
comment as their own items with author and timestamp. Rows go to
``cmap.intake_item`` and ``cmap.intake_thread``; both upserts are idempotent.

``--dry-run`` pages and fetches exactly as a real run does, prints COUNTS
ONLY and writes nothing. Environment: DATABASE_URL, CLICKUP_API_TOKEN.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
from psycopg.types.json import Jsonb

from brain.config import get_settings
from brain.db import NETWORK_LIMITS
from brain.graph_ms import get_retry
from brain.intake.screen import safe_title, screen
from brain.intake.sizing import (
    CLICKUP,
    clickup_member,
    comment_replies,
    involves,
    resolve_people,
    task_comments,
    task_pages,
    window_tasks,
)
from brain.read.attachment_relevance import reconsider_task_design_skips
from brain.read.chunk import count_tokens
from ops import intake_bridge
from ops.intake_adapter import Message

ORIGIN = "clickup"
SPEAKER = "ClickUp"
logger = logging.getLogger(__name__)


def _one_line(value: Any) -> str:
    """Field value as typed, with line breaks shown as escapes so each field stays on one line."""
    text = "" if value is None else str(value)
    return text.replace("\r", "\\r").replace("\n", "\\n")


def _ms_to_dt(value: Any) -> datetime | None:
    """ClickUp epoch milliseconds (string or int) to an aware UTC datetime; None if absent or malformed."""
    if value in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def header_text(task: dict) -> str:
    """The header turn: six labelled fields plus populated typed custom fields."""
    deps = "; ".join(
        f"{d.get('task_id')} depends on {d.get('depends_on')}"
        for d in task.get("dependencies") or []
    )
    fields = (
        ("Task name", task.get("name")),
        ("List", (task.get("list") or {}).get("name")),
        ("Status", (task.get("status") or {}).get("status")),
        (
            "Assignee",
            ", ".join(
                str(u.get("username") or "") for u in task.get("assignees") or []
            ),
        ),
        ("Due date", task.get("due_date")),
        ("Dependencies", deps),
    )
    lines = [f"{label}: {_one_line(value)}" for label, value in fields]
    if task.get("custom_fields"):
        from brain.intake.clickup_fields import format_custom_field_lines  # noqa: PLC0415

        lines.extend(format_custom_field_lines(task))
    return "\n".join(lines)


def _item(
    external_id: str,
    task_id: str,
    author_ref: str | None,
    sent_at: datetime | None,
    body: str,
    raw: dict,
) -> dict:
    return {
        "external_id": external_id,
        "thread_key": task_id,
        "author_ref": author_ref,
        "sent_at": sent_at,
        "body_text": body,
        "raw": raw,
        "content_hash": hashlib.sha256(body.encode()).hexdigest(),
    }


def task_items(task: dict, comments: list[dict]) -> list[dict]:
    """Header, description (when non-empty) and comments of one task, in order."""
    tid = str(task["id"])
    created = _ms_to_dt(task.get("date_created"))
    creator = str((task.get("creator") or {}).get("id") or "") or None
    items = [
        _item(f"task:{tid}:header", tid, SPEAKER, created, header_text(task), task)
    ]
    description = task.get("text_content") or ""
    if description.strip():
        items.append(
            _item(f"task:{tid}:description", tid, creator, created, description, task)
        )
    for cm in comments:
        items.append(
            _item(
                f"comment:{cm['id']}",
                tid,
                str((cm.get("user") or {}).get("id") or "") or None,
                _ms_to_dt(cm.get("date")),
                cm.get("comment_text") or "",
                cm,
            )
        )
    return items


def with_replies(
    c: httpx.Client, comments: list[dict], counts: Counts | None = None
) -> list[dict]:
    """The comments plus the replies inside them, which ClickUp lists apart (#2596).

    A reply carries ``parent_comment_id``. A comment whose replies ClickUp
    refuses is counted in ``comment_errors``; any other failure raises.
    """
    out = list(comments)
    for cm in comments:
        if not int(cm.get("reply_count") or 0):
            continue
        cid = str(cm["id"])
        try:
            replies = comment_replies(c, cid)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            if counts is not None:
                counts.comment_errors += 1
            continue
        out.extend({**reply, "parent_comment_id": cid} for reply in replies)
    return out


def gone_comments(
    conn: psycopg.Connection, task_id: str, items: list[dict], counts: Counts
) -> list[str]:
    """Stored comments and replies that ClickUp no longer lists on a task just read.

    Only a complete, successful read may say so (#2624): not when ClickUp refused
    the task's comments, and not for the replies of a comment whose replies read
    do not match its own ``reply_count``. One stored in the last minutes stays,
    since a run beside this one may have read it after our list was made.
    """
    if task_id in counts.unread:
        return []
    comments = [it for it in items if it["external_id"].startswith("comment:")]
    listed = {it["external_id"] for it in comments}
    replies = Counter(it["raw"].get("parent_comment_id") for it in comments)
    unsure = {
        cid
        for it in comments
        if not it["raw"].get("parent_comment_id")
        and str(it["raw"].get("reply_count"))
        != str(replies[cid := it["external_id"].removeprefix("comment:")])
    }
    rows = conn.execute(
        "SELECT external_id, raw->>'parent_comment_id' FROM cmap.intake_item "
        "WHERE origin = 'clickup' AND thread_key = %s AND external_id LIKE 'comment:%%' "
        "AND retracted_at IS NULL AND drop_reason IS NULL "
        "AND collected_at < now() - interval '15 minutes'",
        (task_id,),
    ).fetchall()
    return [ext for ext, parent in rows if ext not in listed and parent not in unsure]


def collect(
    c: httpx.Client,
    people: list[tuple[str, str]],
    since: datetime,
    counts: Counts | None = None,
    *,
    skip_unmatched: bool = False,
) -> Iterator[tuple[dict, list[dict]]]:
    """Yield (task, items) for each task in the window where a named person is involved.

    ``skip_unmatched`` (the per-person collection partitions) treats a person
    who is no longer a ClickUp member as having nothing to collect instead of
    failing the partition on every run (#768: one removed member failed 76
    runs in a row and held the ClickUp connector degraded).
    """
    seen: set[str] = set()
    teams = get_retry(c, f"{CLICKUP}/team").json()["teams"]
    matched_people: set[int] = set()
    team_wanted: list[tuple[dict, set[str]]] = []
    for team in teams:
        uids = [clickup_member(team.get("members") or [], e, n) for e, n in people]
        for idx, u in enumerate(uids):
            if u is not None:
                matched_people.add(idx)
        wanted = {str(u) for u in uids if u is not None}
        if wanted:
            team_wanted.append((team, wanted))
    if people and len(matched_people) < len(people):
        missing = len(people) - len(matched_people)
        if skip_unmatched:
            logger.warning(
                "ClickUp: %d person(s) not matched to exactly one member; skipped",
                missing,
            )
            return
        raise RuntimeError(
            f"ClickUp: {missing} person(s) not matched to exactly one member"
        )
    for team, wanted in team_wanted:
        for task in window_tasks(c, team["id"], since):
            tid = str(task["id"])
            if tid in seen:
                continue
            try:
                comments = task_comments(c, tid)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (403, 404):
                    raise
                logger.warning(
                    "ClickUp comment fetch skipped (HTTP %s)",
                    exc.response.status_code,
                )
                if counts is not None:
                    counts.comment_errors += 1
                    counts.unread.add(tid)
                comments = []
            comments = with_replies(c, comments, counts)
            if not involves(task, wanted, comments):
                continue
            seen.add(tid)
            if not task.get("team_id"):
                task = {**task, "team_id": team["id"]}
            yield task, task_items(task, comments)


_UPSERT_ITEM = """
INSERT INTO cmap.intake_item
  (origin, external_id, thread_key, author_ref, sent_at, body_text, raw, content_hash, drop_reason,
   collected_at)
VALUES ('clickup', %(external_id)s, %(thread_key)s, %(author_ref)s, %(sent_at)s,
        %(body_text)s, %(raw)s, %(content_hash)s, %(drop_reason)s, now())
ON CONFLICT (origin, external_id) DO UPDATE SET
  thread_key = EXCLUDED.thread_key,
  author_ref = EXCLUDED.author_ref,
  sent_at = EXCLUDED.sent_at,
  body_text = EXCLUDED.body_text,
  raw = EXCLUDED.raw,
  content_hash = EXCLUDED.content_hash,
  drop_reason = COALESCE(EXCLUDED.drop_reason, cmap.intake_item.drop_reason),
  collected_at = now()
-- A row blanked by the secret rule is never written back.
WHERE cmap.intake_item.drop_reason IS DISTINCT FROM 'secret'
-- #768 1.2: a retracted item is never restored by re-collection.
  AND NOT cmap.intake_item.suppress_recollect
"""

_UPSERT_THREAD = """
INSERT INTO cmap.intake_thread
  (origin, thread_key, title, started_at, ended_at, item_count, token_count)
VALUES ('clickup', %(thread_key)s, %(title)s, %(started_at)s, %(ended_at)s,
        %(item_count)s, %(token_count)s)
ON CONFLICT (origin, thread_key) DO UPDATE SET
  title = EXCLUDED.title,
  started_at = EXCLUDED.started_at,
  ended_at = EXCLUDED.ended_at,
  item_count = EXCLUDED.item_count,
  token_count = EXCLUDED.token_count,
  updated_at = now()
"""


def store_task(
    conn: psycopg.Connection, task: dict, items: list[dict], *, ops_allowed: bool | None = None,
) -> int:
    """Upsert one task's items and its thread; re-running changes nothing new."""
    from brain.intake.retract import lock_intake_source_changes

    ops_on = intake_bridge.available(conn)
    if ops_on:
        lock_intake_source_changes(conn)
    searchable = 0
    for it in items:
        # B2: screen credentials before anything is written.
        body, raw, chash, drop = screen(it["body_text"], it["raw"], it["content_hash"])
        written = conn.execute(
            _UPSERT_ITEM,
            {
                **it,
                "body_text": body,
                "raw": Jsonb(raw),
                "content_hash": chash,
                "drop_reason": drop,
            },
        )
        if ops_on and written.rowcount:
            if drop or ops_allowed is False:
                intake_bridge.withdraw(conn, "clickup_private_task", it["external_id"])
            elif ops_allowed:
                intake_bridge.publish(conn, Message(
                    "clickup_private_task", it["external_id"], body,
                    str(task.get("team_id") or "clickup"), it["external_id"],
                    conversation_key=it["thread_key"], author=it["author_ref"],
                    sent_at=it["sent_at"], restore_copy=True,
                ), track_obligations=True)
                searchable += bool(body.strip())
    times = [it["sent_at"] for it in items if it["sent_at"]]
    task_id = str(task["id"])
    title = safe_title(task.get("name"))
    previous = conn.execute(
        "SELECT title FROM cmap.intake_thread WHERE origin = 'clickup' AND thread_key = %s "
        "FOR NO KEY UPDATE",
        (task_id,),
    ).fetchone()
    conn.execute(
        _UPSERT_THREAD,
        {
            "thread_key": task_id,
            "title": title,
            "started_at": min(times, default=None),
            "ended_at": max(times, default=None),
            "item_count": len(items),
            "token_count": sum(count_tokens(it["body_text"]) for it in items),
        },
    )
    if previous is None or previous[0] != title:
        reconsider_task_design_skips(conn, task_id)
    return searchable


def workspace_tasks(c: httpx.Client, team_id: str) -> Iterator[dict]:
    """Every task of one team, open, closed and archived, all pages, no date floor."""
    for archived in ("false", "true"):
        yield from task_pages(
            c,
            team_id,
            {"include_closed": "true", "subtasks": "true", "archived": archived},
        )


def collect_workspace(
    c: httpx.Client, known: dict[str, str], counts: Counts | None = None
) -> Iterator[tuple[dict, list[dict]]]:
    """Yield (task, items) for every task in every team, whoever is on it (#768).

    ``known`` maps task id to the ``date_updated`` already stored; a task whose
    ``date_updated`` is unchanged is skipped without fetching its comments, so a
    re-run after an interruption resumes cheaply.
    """
    seen: set[str] = set()
    for team in get_retry(c, f"{CLICKUP}/team").json()["teams"]:
        for task in workspace_tasks(c, team["id"]):
            tid = str(task["id"])
            if tid in seen:
                continue
            seen.add(tid)
            if counts is not None:
                counts.tasks += 1
            if known.get(tid) == str(task.get("date_updated") or ""):
                continue
            try:
                comments = task_comments(c, tid)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (403, 404):
                    raise
                if counts is not None:
                    counts.comment_errors += 1
                    counts.unread.add(tid)
                comments = []
            yield {**task, "team_id": task.get("team_id") or team["id"]}, task_items(
                task, with_replies(c, comments, counts)
            )


@dataclass
class Counts:
    tasks: int = 0
    items: int = 0
    tokens: int = 0
    comment_errors: int = 0
    # Tasks whose comments ClickUp refused, so their list proves nothing.
    unread: set[str] = field(default_factory=set)


def run(
    c: httpx.Client,
    people: list[tuple[str, str]],
    since: datetime,
    conn: psycopg.Connection | None = None,
) -> Counts:
    """Collect every involved task; store it when a connection is given (dry run otherwise)."""
    counts = Counts()
    for task, items in collect(c, people, since, counts=counts):
        counts.tasks += 1
        counts.items += len(items)
        counts.tokens += sum(count_tokens(it["body_text"]) for it in items)
        if conn is not None:
            store_task(conn, task, items)
    return counts


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--people", required=True, help="comma-separated first names")
    ap.add_argument(
        "--dry-run", action="store_true", help="print counts only; write nothing"
    )
    a = ap.parse_args(argv)
    settings = get_settings()
    since = datetime.now(UTC) - timedelta(days=a.days)
    people = resolve_people([p.strip() for p in a.people.split(",")])
    print(f"# ClickUp intake, last {a.days} days, {len(people)} people")
    if not settings.clickup_api_token:
        raise SystemExit("CLICKUP_API_TOKEN is not set")
    headers = {"Authorization": settings.clickup_api_token}
    with httpx.Client(headers=headers, timeout=60) as c:
        if a.dry_run:
            counts = run(c, people, since)
        else:
            with psycopg.connect(settings.database_url, **NETWORK_LIMITS) as conn:
                counts = run(c, people, since, conn)
    print(
        f"tasks {counts.tasks}  items {counts.items}  tokens {counts.tokens}"
        f"{'  (dry run, nothing written)' if a.dry_run else '  (stored)'}"
    )
    if counts.comment_errors:
        print(f"  skipped comments (403/404): {counts.comment_errors}")


if __name__ == "__main__":
    main()
