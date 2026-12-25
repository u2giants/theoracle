"""Auditor source-coverage count (#768): what Microsoft Graph itself holds.

Read-only. For every rostered person it counts mail messages, chat messages and
channel messages created since a given day. Reads no Oracle answers, copies or
derived tables (only the roster of people). Its only write is its own result,
counts and digests, to ``audit_private.job_results`` so it outlives the logs. Logs counts,
status codes and SHA-256 digests; never ids, addresses, names or text.

It also counts activity per New York hour from ``hourly_from`` on (mail received,
chat and channel messages, ClickUp tasks created and last updated), to tell a
quiet day from a source that returns nothing. A ClickUp task carries only its
latest update time, so earlier updates of the same task are not counted.

Chats are visited in digest order. ``chats_only`` skips everything else, and
``chat_after`` resumes after the ``chat_resume_after`` value of the run before;
each run counts only chats it finished, so counts of successive runs add up.
Messages sent by apps and bots are counted apart from those of people.

Job payload: ``{"since": "YYYY-MM-DD", "hourly_from": "YYYY-MM-DD",
"chats_only": false, "chat_after": null}``. The run stops after a fixed time
budget and reports what it did not finish, so a short count cannot pass as full.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from itertools import chain
from threading import get_ident
from typing import Any

import httpx

from brain.config import get_settings
from brain.graph_ms import GRAPH, get_retry, graph_pages, graph_token
from brain.intake.sizing import CLICKUP

logger = logging.getLogger(__name__)

DEFAULT_SINCE = "2026-09-10"
DEFAULT_HOURLY_FROM = "2026-12-04"  # includes the Friday and Saturday a week before
# Fixed offset: every day this job reports on by default is in winter time.
EST = timezone(timedelta(hours=-5))
BUDGET_SECONDS = 25 * 60
_EXCLUDED_FOLDERS = ("junkemail", "deleteditems")
ROSTER_SQL = (
    "SELECT lower(email) FROM cmap.intake_roster WHERE active AND email IS NOT NULL"
    " ORDER BY 1"
)


def _tally(hours: dict[str, int], when: datetime, first: datetime) -> None:
    if when >= first:
        key = when.astimezone(EST).strftime("%Y-%m-%d %H")
        hours[key] = hours.get(key, 0) + 1


def _iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class _OutOfTime(RuntimeError):
    pass


def _digest(values: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(values)).encode()).hexdigest()


def _error_key(exc: Exception) -> str:
    # Never the message: HTTP errors carry the URL, which names a mailbox.
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    return type(exc).__name__


def count_sources(  # noqa: C901 - over the limit before the check existed
    client: httpx.Client,
    people: list[str],
    since: datetime,
    out_of_time: Callable[[], bool],
    hourly_from: datetime | None = None,
    chats_only: bool = False,
    chat_after: str | None = None,
) -> dict[str, Any]:
    first = hourly_from or since
    hourly: dict[str, dict[str, int]] = {
        "mail": {},
        "chat": {},
        "chat_app": {},
        "channel": {},
    }
    stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    errors: dict[str, int] = {}
    mail: set[str] = set()
    chats: set[str] = set()
    chat_messages: set[str] = set()
    app_messages: set[str] = set()
    teams: set[str] = set()
    channels: set[str] = set()
    channel_messages: set[str] = set()
    per_person: list[dict[str, Any]] = []
    unfinished = dict.fromkeys(
        ("mailboxes", "chat_lists", "team_lists", "chats", "channels"), 0
    )

    def fail(area: str, exc: Exception) -> None:
        key = f"{area}:{_error_key(exc)}"
        errors[key] = errors.get(key, 0) + 1

    def pages(url: str, params: dict[str, Any] | None = None) -> Iterator[dict]:
        if out_of_time():
            raise _OutOfTime
        for item in graph_pages(client, url, params):
            yield item
            if out_of_time():
                raise _OutOfTime

    def mailbox(person: str) -> dict[str, int]:
        base = f"{GRAPH}/users/{person}"
        excluded = set()
        for folder in _EXCLUDED_FOLDERS:
            if out_of_time():
                raise _OutOfTime
            response = get_retry(
                client, f"{base}/mailFolders/{folder}", params={"$select": "id"}
            )
            excluded.add(response.json()["id"])
        count = attached = 0
        params = {
            "$select": "id,internetMessageId,isDraft,parentFolderId,hasAttachments,"
            "receivedDateTime",
            "$filter": f"receivedDateTime ge {stamp}",
            "$top": 500,
        }
        for m in pages(f"{base}/messages", params):
            if m.get("isDraft") or m.get("parentFolderId") in excluded:
                continue
            count += 1
            attached += bool(m.get("hasAttachments"))
            key = m.get("internetMessageId") or m["id"]
            if key not in mail:
                mail.add(key)
                _tally(hourly["mail"], _iso(m["receivedDateTime"]), first)
        return {"messages": count, "with_attachments": attached}

    for person in [] if chats_only else people:
        row: dict[str, Any] = {}
        try:
            row = mailbox(person)
        except _OutOfTime:
            unfinished["mailboxes"] += 1
        except Exception as exc:  # noqa: BLE001 - counted, never fatal
            fail("mail", exc)
            row = {"error": _error_key(exc)}
        per_person.append(row)

    for person in people:
        try:
            for chat in pages(f"{GRAPH}/users/{person}/chats", {"$top": 50}):
                chats.add(chat["id"])
        except _OutOfTime:
            unfinished["chat_lists"] += 1
        except Exception as exc:  # noqa: BLE001
            fail("chat_list", exc)
            unfinished["chat_lists"] += 1
        if chats_only:
            continue
        try:
            for team in pages(f"{GRAPH}/users/{person}/joinedTeams"):
                teams.add(team["id"])
        except _OutOfTime:
            unfinished["team_lists"] += 1
        except Exception as exc:  # noqa: BLE001
            fail("team_list", exc)

    # Channels first: they are few and Oracle has never collected them.
    for team in sorted(teams):
        try:
            for channel in pages(f"{GRAPH}/teams/{team}/channels"):
                channels.add(f"{team}/{channel['id']}")
        except _OutOfTime:
            unfinished["channels"] += 1
        except Exception as exc:  # noqa: BLE001
            fail("channel_list", exc)
    for key in sorted(channels):
        team, channel = key.split("/", 1)
        url = f"{GRAPH}/teams/{team}/channels/{channel}/messages"
        try:
            for root in pages(url, {"$top": 50, "$expand": "replies"}):
                next_replies = root.get("replies@odata.nextLink")
                for m in chain(
                    (root,),
                    root.get("replies") or (),
                    pages(next_replies) if next_replies else (),
                ):
                    if (
                        m.get("messageType") == "message"
                        and not m.get("deletedDateTime")
                        and m["createdDateTime"] >= stamp
                    ):
                        message_key = f"{key}/{m['id']}"
                        if message_key not in channel_messages:
                            channel_messages.add(message_key)
                            _tally(hourly["channel"], _iso(m["createdDateTime"]), first)
        except _OutOfTime:
            unfinished["channels"] += 1
        except Exception as exc:  # noqa: BLE001
            fail("channel_messages", exc)

    queue = sorted((_digest([chat]), chat) for chat in chats)
    queue = [pair for pair in queue if not chat_after or pair[0] > chat_after]
    # An undiscovered chat could sort before any new resume marker.
    if unfinished["chat_lists"]:
        unfinished["chats"] = len(queue)
        queue = []
    finished = 0
    resume_after = chat_after
    for position, (mark, chat) in enumerate(queue):
        people_part: list[dict] = []
        app_part: list[dict] = []
        try:
            params = {"$top": 50, "$orderby": "createdDateTime desc"}
            for m in pages(f"{GRAPH}/chats/{chat}/messages", params):
                if m["createdDateTime"] < stamp:
                    break
                if m.get("messageType") == "message" and not m.get("deletedDateTime"):
                    app = (m.get("from") or {}).get("application")
                    (app_part if app else people_part).append(m)
        except _OutOfTime:
            unfinished["chats"] += len(queue) - position
            break
        except Exception as exc:  # noqa: BLE001
            fail("chat_messages", exc)
            unfinished["chats"] += len(queue) - position
            break
        else:
            finished += 1
            for part, seen, tally in (
                (people_part, chat_messages, hourly["chat"]),
                (app_part, app_messages, hourly["chat_app"]),
            ):
                for m in part:
                    seen.add(f"{chat}/{m['id']}")
                    _tally(tally, _iso(m["createdDateTime"]), first)
        resume_after = mark

    return {
        "since": stamp,
        "people": len(people),
        "per_person_mail": per_person,
        "mail_unique": len(mail),
        "mail_sha256": _digest(mail),
        "chats": len(chats),
        "chats_only": chats_only,
        "chats_finished": finished,
        "chat_resume_after": resume_after,
        "chat_messages": len(chat_messages),
        "chat_app_messages": len(app_messages),
        "chat_messages_sha256": _digest(chat_messages),
        "teams": len(teams),
        "channels": len(channels),
        "channel_messages": len(channel_messages),
        "channel_messages_sha256": _digest(channel_messages),
        "hourly_est": hourly,
        "errors": errors,
        "unfinished": unfinished,
        "complete": not errors and not any(unfinished.values()),
    }


def count_clickup(
    client: httpx.Client, first: datetime, out_of_time: Callable[[], bool]
) -> dict[str, Any]:
    """Tasks updated since ``first``, by the hour of creation and of last update."""
    created: dict[str, int] = {}
    updated: dict[str, int] = {}
    seen: set[str] = set()

    def when(ms: str) -> datetime:
        return datetime.fromtimestamp(int(ms) / 1000, UTC)

    try:
        for team in get_retry(client, f"{CLICKUP}/team").json()["teams"]:
            for archived in ("false", "true"):
                for page in range(500):
                    if out_of_time():
                        raise _OutOfTime
                    params = {
                        "include_closed": "true",
                        "subtasks": "true",
                        "archived": archived,
                        "date_updated_gt": int(first.timestamp() * 1000),
                        "page": page,
                    }
                    body = get_retry(
                        client, f"{CLICKUP}/team/{team['id']}/task", params=params
                    ).json()
                    tasks = body.get("tasks", [])
                    for task in tasks:
                        if task["id"] not in seen:
                            seen.add(task["id"])
                            _tally(created, when(task["date_created"]), first)
                            _tally(updated, when(task["date_updated"]), first)
                    if not tasks or body.get("last_page") is True:
                        break
                else:
                    raise RuntimeError("page cap reached")
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        return {"complete": False, "error": _error_key(exc), "tasks": len(seen)}
    return {
        "complete": True,
        "tasks": len(seen),
        "created_hourly_est": created,
        "last_updated_hourly_est": updated,
    }


RESULT_SQL = (
    "CREATE SCHEMA IF NOT EXISTS audit_private",
    "REVOKE ALL ON SCHEMA audit_private FROM PUBLIC",
    """CREATE TABLE IF NOT EXISTS audit_private.job_results (
         id text PRIMARY KEY, result jsonb NOT NULL,
         created_at timestamptz NOT NULL DEFAULT now())""",
    "ALTER TABLE audit_private.job_results ENABLE ROW LEVEL SECURITY",
    "REVOKE ALL ON audit_private.job_results FROM PUBLIC",
)


def store_result(conn: Any, job_id: str, result: dict[str, Any]) -> None:
    for statement in RESULT_SQL:
        conn.execute(statement)
    conn.execute(
        "INSERT INTO audit_private.job_results (id, result) VALUES (%s, %s) "
        "ON CONFLICT (id) DO UPDATE SET result = EXCLUDED.result, created_at = now()",
        (job_id, json.dumps(result, sort_keys=True)),
    )


def handle_audit_source_coverage(job: dict[str, Any]) -> None:
    from brain.db import get_pool

    payload = job.get("payload") or {}
    since = datetime.fromisoformat(payload.get("since") or DEFAULT_SINCE).replace(
        tzinfo=UTC
    )
    first = datetime.fromisoformat(
        payload.get("hourly_from") or DEFAULT_HOURLY_FROM
    ).replace(tzinfo=EST)
    chats_only = bool(payload.get("chats_only"))
    token = get_settings().clickup_api_token
    with get_pool().connection() as conn:
        people = [r[0] for r in conn.execute(ROSTER_SQL).fetchall()]
    deadline = time.monotonic() + BUDGET_SECONDS
    # HTTPX logs request URLs. Suppress only this job's thread.
    httpx_logger = logging.getLogger("httpx")
    thread_id = get_ident()

    def hide_request(record: logging.LogRecord) -> bool:
        return record.thread != thread_id

    httpx_logger.addFilter(hide_request)

    def out_of_time() -> bool:
        return time.monotonic() > deadline

    try:
        # ClickUp first: it is short and must not be starved by the mail walk.
        clickup: dict[str, Any] = {"complete": False, "error": "no_token"}
        if chats_only:
            clickup = {"complete": True, "skipped": True}
        elif token:
            with httpx.Client(headers={"Authorization": token}, timeout=60) as client:
                clickup = count_clickup(client, first, out_of_time)
        with httpx.Client(
            headers={"Authorization": f"Bearer {graph_token()}"}, timeout=60
        ) as client:
            result = count_sources(
                client,
                people,
                since,
                out_of_time,
                first,
                chats_only=chats_only,
                chat_after=payload.get("chat_after"),
            )
        result["clickup"] = clickup
        result["complete"] = result["complete"] and clickup["complete"]
    finally:
        httpx_logger.removeFilter(hide_request)
    logger.info("audit_source_coverage %s", json.dumps(result, sort_keys=True))
    with get_pool().connection() as conn:
        store_result(conn, str(job["id"]), result)
        conn.commit()
