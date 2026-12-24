"""Auditor-only register of real employee question candidates (#768, plan A2).

Reads mail and Teams chats straight from Microsoft Graph, never Oracle's copies
or derived tables. Keeps question-like messages written by people in the staff
directory, drops any that hold a credential, and samples them per department,
language and exception type in a fixed digest order.

The text is sealed to the auditor's public key (job payload ``public_key``), so
nothing that can read the database can read it. Rows live in ``audit_private``,
which no API or screen reads; they are deleted by the auditor after retrieval,
and replaced together on the next run. Logs counts only.

Job payload: ``{"public_key": "<PEM>", "since": "YYYY-MM-DD"}``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from threading import get_ident
from typing import Any

import httpx
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from brain.graph_ms import GRAPH, get_retry, graph_pages, graph_token
from brain.intake.clean import html_to_text
from brain.intake.screen import contains_secret

logger = logging.getLogger(__name__)

DEFAULT_SINCE = "2026-09-10"
BUDGET_SECONDS = 25 * 60
MAIL_SHARE = 0.65
PER_BUCKET = 25
MAX_TEXT = 2000
# A1 rehearsal products are never scored cases.
_REHEARSAL = (
    "MTC6XSWMD01",
    "MTC6XMVSP01",
    "MTC6XDYNX01",
    "MTC6XDYTS01",
    "AA166MSFSH05",
)
_EXCLUDED_FOLDERS = ("junkemail", "deleteditems")

# Screening keywords only; the auditor adjudicates the real exception type.
_EXCEPTIONS = {
    "reversed_approval": r"revok|unapprov|no longer approv|reject\w* after|撤销",
    "late_approval": r"(late|delay\w*|still waiting).{0,40}approv|approv\w*.{0,40}(late|delay)",
    "missed_inspection": r"inspect|验货|检验",
    "conflicting_ship_dates": r"ship(ping)? date|ex[- ]?factory|船期|出货日|交期",
    "split_order": r"\bsplit|分批|拆单",
    "partial_shipment": r"partial|short[- ]?ship|部分出货|少货",
    "return": r"\breturn(ed|s)?\b|退货",
    "cancellation": r"cancel|取消",
    "unresolved_handoff": r"any update|follow(ing)? up|who is (handling|working)|waiting on|跟进",
}
_ROLE_GROUPS = (
    ("qc", "quality_control"),
    ("quality", "quality_control"),
    ("sourcing", "sourcing"),
    ("logistic", "logistics"),
    ("production", "production"),
    ("sales", "sales"),
    ("lic", "licensing"),
    ("design", "design"),
)
# Directory role names carry "-Lic" on designers; they stay designers.
_DESIGN_FIRST = ("creative designer", "technical designer", "tech designer")

PEOPLE_SQL = """
SELECT lower(e.email),
       concat_ws('|', (SELECT string_agg(r.role_name, '|')
                         FROM public.employee_directory_roles r
                        WHERE r.employee_id = e.id),
                 e.department, array_to_string(e.departments, '|'), e.role)
  FROM public.employees e
 WHERE e.email IS NOT NULL AND e.disabled_at IS NULL
"""
ROSTER_SQL = (
    "SELECT lower(email), origins FROM cmap.intake_roster WHERE active AND email IS NOT NULL"
    " ORDER BY 1"
)
SCHEMA_SQL = (
    "CREATE SCHEMA IF NOT EXISTS audit_private",
    "REVOKE ALL ON SCHEMA audit_private FROM PUBLIC",
    """CREATE TABLE IF NOT EXISTS audit_private.question_candidates (
         id text PRIMARY KEY, kind text NOT NULL, meta jsonb NOT NULL,
         wrapped_key bytea, cipher bytea,
         created_at timestamptz NOT NULL DEFAULT now())""",
    "ALTER TABLE audit_private.question_candidates ENABLE ROW LEVEL SECURITY",
    "REVOKE ALL ON audit_private.question_candidates FROM PUBLIC",
)
INSERT_SQL = (
    "INSERT INTO audit_private.question_candidates (id, kind, meta, wrapped_key, cipher) "
    "VALUES (%s, %s, %s, %s, %s)"
)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def group_of(roles: str) -> str:
    parts = [p.strip().lower() for p in roles.split("|")]
    # QC staff also hold "production coordinator"; the narrower group wins.
    if any(p == "qc" or p.startswith("quality") for p in parts):
        return "quality_control"
    for part in parts:
        if part.startswith(_DESIGN_FIRST) or part.endswith("designer"):
            return "design"
        for needle, group in _ROLE_GROUPS:
            if needle in part:
                return group
    return "other"


def language_of(text: str) -> str:
    if re.search(r"[一-鿿]", text):
        return "mandarin"
    if "¿" in text or re.search(
        r"\b(porque|cuando|gracias|tiene|están|por favor)\b", text, re.I
    ):
        return "spanish"
    return "english"


def is_question(text: str) -> bool:
    bare = re.sub(r"https?://\S+", "", text).strip()
    return len(bare) >= 15 and ("?" in bare or "？" in bare)


class Sample:
    """Lowest digests win in every (department, language, exception) bucket."""

    def __init__(self) -> None:
        self.buckets: dict[tuple[str, str, str], dict[str, dict]] = {}
        self.seen: set[str] = set()
        self.counts: dict[str, int] = {}

    def add(
        self,
        source: str,
        message_id: str,
        family: str,
        department: str,
        text: str,
        sent: str,
    ) -> None:
        text = text.strip()
        message = _sha(message_id)
        if message in self.seen or not is_question(text):
            return
        if any(item in text.upper() for item in _REHEARSAL):
            return
        if contains_secret(text, None):
            self.counts["secret_dropped"] = self.counts.get("secret_dropped", 0) + 1
            return
        self.seen.add(message)
        found = [k for k, v in _EXCEPTIONS.items() if re.search(v, text, re.I)]
        language = language_of(text)
        key = f"{source}:{department}:{language}"
        self.counts[key] = self.counts.get(key, 0) + 1
        bucket = self.buckets.setdefault(
            (department, language, found[0] if found else "routine"), {}
        )
        rank = _sha("audit-q" + message_id)
        bucket[rank] = {
            "message_hash": message,
            "family": _sha(family),
            "source": source,
            "department": department,
            "language": language,
            "exception_types": found,
            "sent_at": sent,
            "text": text[:MAX_TEXT],
        }
        if len(bucket) > PER_BUCKET:
            del bucket[max(bucket)]

    def rows(self) -> Iterator[tuple[str, dict]]:
        for bucket in self.buckets.values():
            yield from bucket.items()


def collect(
    client: httpx.Client,
    roster: list[tuple[str, list[str]]],
    departments: dict[str, str],
    since: datetime,
    clock: Callable[[], float] = time.monotonic,
    budget: float = BUDGET_SECONDS,
) -> tuple[Sample, dict[str, Any]]:
    stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    sample = Sample()
    stats: dict[str, Any] = {
        "mailboxes_full": 0,
        "mailboxes_partial": 0,
        "chats_read": 0,
        "chats_unread": 0,
        "errors": {},
    }
    start = clock()
    mail_end, end = start + budget * MAIL_SHARE, start + budget

    def fail(area: str, exc: Exception) -> None:
        code = (
            f"http_{exc.response.status_code}"
            if isinstance(exc, httpx.HTTPStatusError)
            else type(exc).__name__
        )
        key = f"{area}:{code}"
        stats["errors"][key] = stats["errors"].get(key, 0) + 1

    # Each mailbox gets an equal share of the time left, newest mail first.
    def remaining() -> float:
        seconds = limit - clock()
        if seconds <= 0:
            raise TimeoutError("Collection deadline reached")
        return seconds

    order = sorted((email for email, origins in roster if "email" in origins), key=_sha)
    teams = [email for email, origins in roster if "teams_chat" in origins]
    text_body = {"Prefer": 'outlook.body-content-type="text"'}
    client.headers.update(text_body)
    for position, person in enumerate(order):
        base = f"{GRAPH}/users/{person}"
        now = clock()
        if now >= mail_end:
            stats["mailboxes_partial"] += len(order) - position
            break
        limit = now + (mail_end - now) / (len(order) - position)
        try:
            excluded = {
                get_retry(
                    client,
                    f"{base}/mailFolders/{f}",
                    params={"$select": "id"},
                    remaining=remaining,
                ).json()["id"]
                for f in _EXCLUDED_FOLDERS
            }
            params = {
                "$select": "id,internetMessageId,conversationId,from,isDraft,"
                "parentFolderId,receivedDateTime,uniqueBody",
                "$filter": f"receivedDateTime ge {stamp}",
                "$orderby": "receivedDateTime desc",
                "$top": 100,
            }
            for m in graph_pages(
                client, f"{base}/messages", params, remaining=remaining
            ):
                if m.get("isDraft") or m.get("parentFolderId") in excluded:
                    continue
                sender = (
                    (m.get("from") or {}).get("emailAddress", {}).get("address") or ""
                ).lower()
                if sender in departments:
                    message_id = m.get("internetMessageId") or m["id"]
                    sample.add(
                        "mail",
                        message_id,
                        "mail:" + (m.get("conversationId") or message_id),
                        departments[sender],
                        (m.get("uniqueBody") or {}).get("content") or "",
                        m["receivedDateTime"],
                    )
            stats["mailboxes_full"] += 1
        except (TimeoutError, httpx.TimeoutException):
            stats["mailboxes_partial"] += 1
        except Exception as exc:  # noqa: BLE001 - counted, never fatal
            fail("mail", exc)

    limit = end
    by_user_id: dict[str, str] = {}
    for email in sorted(departments) if teams else ():
        if clock() >= end:
            stats["errors"]["user:TimeoutError"] = 1
            break
        try:
            found = get_retry(
                client,
                f"{GRAPH}/users/{email}",
                params={"$select": "id"},
                remaining=remaining,
            )
            by_user_id[found.json()["id"]] = departments[email]
        except Exception as exc:  # noqa: BLE001
            fail("user", exc)

    chats: set[str] = set()
    for person in teams:
        if clock() >= end:
            stats["errors"]["chat_list:TimeoutError"] = 1
            break
        try:
            for chat in graph_pages(
                client,
                f"{GRAPH}/users/{person}/chats",
                {"$top": 50},
                remaining=remaining,
            ):
                chats.add(chat["id"])
        except Exception as exc:  # noqa: BLE001
            fail("chat_list", exc)
    queue = sorted(chats, key=_sha)
    for position, chat in enumerate(queue):
        if clock() >= end:
            stats["chats_unread"] += len(queue) - position
            break
        try:
            params = {"$top": 50, "$orderby": "createdDateTime desc"}
            for m in graph_pages(
                client, f"{GRAPH}/chats/{chat}/messages", params, remaining=remaining
            ):
                if m["createdDateTime"] < stamp:
                    break
                user = ((m.get("from") or {}).get("user") or {}).get("id")
                if (
                    user in by_user_id
                    and m.get("messageType") == "message"
                    and not m.get("deletedDateTime")
                ):
                    sample.add(
                        "teams",
                        f"{chat}/{m['id']}",
                        "teams:" + chat,
                        by_user_id[user],
                        html_to_text((m.get("body") or {}).get("content") or ""),
                        m["createdDateTime"],
                    )
            stats["chats_read"] += 1
        except Exception as exc:  # noqa: BLE001
            stats["chats_unread"] += 1
            fail("chat_messages", exc)
    stats["candidates"] = sample.counts
    return sample, stats


def store(conn: Any, public_pem: str, sample: Sample, stats: dict[str, Any]) -> int:
    public = serialization.load_pem_public_key(public_pem.encode())
    oaep = padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
    )
    for statement in SCHEMA_SQL:
        conn.execute(statement)
    # Serialize writers even when the previous draw is empty. The caller commits
    # the replacement and its summary together.
    conn.execute("LOCK TABLE audit_private.question_candidates IN EXCLUSIVE MODE")
    conn.execute("DELETE FROM audit_private.question_candidates")
    stored = 0
    for rank, row in sample.rows():
        key = Fernet.generate_key()
        seal = Fernet(key)
        cipher = seal.encrypt(row["text"].encode())
        metadata = {k: v for k, v in row.items() if k != "text"}
        metadata["rank"] = rank
        meta = {"sealed": seal.encrypt(json.dumps(metadata).encode()).decode()}
        conn.execute(
            INSERT_SQL,
            (
                uuid.uuid4().hex,
                "candidate",
                json.dumps(meta),
                public.encrypt(key, oaep),
                cipher,
            ),
        )
        stored += 1
    summary = json.dumps({**stats, "stored": stored})
    conn.execute(INSERT_SQL, ("summary", "summary", summary, None, None))
    return stored


def handle_audit_question_candidates(job: dict[str, Any]) -> None:
    from brain.db import get_pool

    payload = job.get("payload") or {}
    public_pem = payload["public_key"]
    serialization.load_pem_public_key(public_pem.encode())  # fail before reading
    since = datetime.fromisoformat(payload.get("since") or DEFAULT_SINCE).replace(
        tzinfo=UTC
    )
    with get_pool().connection() as conn:
        roster = conn.execute(ROSTER_SQL).fetchall()
        departments = {
            email: group_of(roles or "")
            for email, roles in conn.execute(PEOPLE_SQL).fetchall()
        }
    # HTTPX logs request URLs. Suppress only this job's thread.
    httpx_logger = logging.getLogger("httpx")
    thread_id = get_ident()

    def hide_request(record: logging.LogRecord) -> bool:
        return record.thread != thread_id

    httpx_logger.addFilter(hide_request)
    try:
        with httpx.Client(
            headers={"Authorization": f"Bearer {graph_token()}"}, timeout=60
        ) as client:
            sample, stats = collect(client, roster, departments, since)
    finally:
        httpx_logger.removeFilter(hide_request)
    with get_pool().connection() as conn:
        stored = store(conn, public_pem, sample, stats)
        conn.commit()
    logger.info("audit_question_candidates stored %d", stored)
