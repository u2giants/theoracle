"""Continuous incremental message collection: the ``intake_collect`` job (#768 Step 1.2).

Collects ClickUp, Teams chat and Exchange mail for every active
``cmap.intake_roster`` employee, one ``(origin, employee_id)`` partition at a
time, with its own watermark in ``cmap.connector_state.cursor``:

* Delta reads resume at ``partition_watermark - 15 min``; a
  partition's watermark advances only when that partition succeeded
  completely, and ``watermark_at`` is the oldest partition watermark, so a
  failed partition never lets the shared origin watermark move past it.
* Per-origin error state: 401/403 -> ``auth_expired`` (re-probed every
  30 min, so one stray 401 never stops an origin for good; #768 C3,
  2026-12-15), 429 -> ``rate_limited`` and other failures -> ``degraded``,
  each with a backoff of ``min(30 min, 5 min x 2^failures)``. A paused, expired or
  backing-off origin is skipped and reported; every healthy origin still
  collects in the same job.
* ``mode="backfill"`` jobs (one employee, ``backfill_days``) are queued and
  run separately, so onboarding never blocks the delta cadence.
* Deletions: Teams ``deletedDateTime`` and mail moved to Deleted Items/Junk
  retract that one item; ClickUp tasks missing after a clean full pass are
  probed and retracted only on 404. An archived task is finished work and
  stays (OPS-11, Albert 2026-12-24). Older stream history below a watermark is
  never tombstoned.

Logs and job results carry counts only: no names, addresses or message text.
"""

from __future__ import annotations

import json
import logging
import os
import time
import traceback
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import psycopg
from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import INTAKE_BACKFILL_LANE, INTAKE_LANE, MAIN_LANE, get_pool, insert_job
from brain.intake import clickup_docs_daily
from brain.intake.retract import (
    has_mail_occurrence,
    lock_intake_source_changes,
    queue_thread_reassembly,
    retract_intake_item,
)
from ops import intake_bridge
from ops.intake_adapter import Message

logger = logging.getLogger(__name__)

ORIGINS = ("clickup", "teams_chat", "email")
CLOCK_SKEW_OVERLAP = timedelta(minutes=15)
MAX_BACKOFF_SECONDS = 1800  # the 30-minute rule: no hold may exceed this
BASE_BACKOFF_SECONDS = 300
MAX_INTERVAL_SECONDS = 1800
CLICKUP_PROBE_LIMIT = 25
TASK_FILES_PER_JOB = 100
_NOT_DEPARTED = (
    "AND NOT EXISTS (SELECT 1 FROM public.employees e "
    "WHERE e.id = r.employee_id AND e.disabled_at IS NOT NULL) "
)


@dataclass
class Person:
    employee_id: str
    email: str | None
    display_name: str
    origins: list[str]
    backfill_days: int
    backfill_done_at: datetime | None
    updated_at: datetime
    mail_floor: datetime | None = None


@dataclass
class PartitionResult:
    threads_written: int = 0
    deleted: list[str] = field(default_factory=list)  # external ids to retract
    retracted: int = 0  # items the fetcher already retracted itself
    seen: set[str] = field(default_factory=set)  # ClickUp task ids in the pass
    complete: bool = True


Fetcher = Callable[[Any, Person, datetime], PartitionResult]


def _queue_unscoped_ingest(conn: Any) -> None:
    """Queue collected work unless a regular or hourly sweep will already pick it up."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('cmap.intake.hourly_sweep'))")
    conn.execute(
        "INSERT INTO cmap.job (kind, payload) SELECT 'intake_ingest', '{}'::jsonb "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_ingest' "
        "AND state = 'queued' "
        "AND payload IN ('{}'::jsonb, jsonb_build_object('hourly_sweep', true)))"
    )


def no_account(exc: BaseException) -> bool:
    """The person has no mailbox or Teams user (Graph 404).

    That is a fact about one person, not an outage: it must neither back off
    the whole origin for everyone else nor keep their backfill re-queuing.
    (A person who left ClickUp is skipped inside ``clickup.collect``, #1009.)
    """
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404


def classify_error(exc: BaseException) -> tuple[str, str]:
    """(status, short error) for one partition failure; never echoes URLs or addresses."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            detail = graph_error_code(exc)
            return "auth_expired", f"HTTP {code}" + (f" {detail}" if detail else "")
        if code == 429:
            return "rate_limited", "HTTP 429"
        return "degraded", f"HTTP {code}"
    if isinstance(exc, httpx.TimeoutException):
        return "degraded", "timeout"
    # Where it failed (file:line of the innermost frame), never the message,
    # so an unexplained error such as JSONDecodeError can be traced (#768 C3).
    ours = [
        f for f in traceback.extract_tb(exc.__traceback__)
        if f"{os.sep}brain{os.sep}" in f.filename or "/brain/" in f.filename
    ]
    where = f" at {Path(ours[-1].filename).name}:{ours[-1].lineno}" if ours else ""
    return "degraded", f"{type(exc).__name__}{where}"


# --- real fetchers (tests replace FETCHERS / PROBES) -------------------------


def _people(person: Person) -> list[tuple[str, str]]:
    if not person.email:
        raise ValueError("roster employee has no email")
    return [(person.email, person.display_name)]


def _queue_task_files(conn: Any, workspace_id: str, task_ids: list[str]) -> None:
    """Fetch the files of tasks just stored; one waiting pass per task (#2555).

    Caller commits, together with the tasks.
    """
    waiting = {
        r[0]
        for r in conn.execute(
            "SELECT jsonb_array_elements_text(payload->'task_ids') FROM cmap.job "
            "WHERE kind = 'intake_collect' AND state = 'queued' "
            "AND payload->>'mode' = 'clickup_content' AND payload->>'pass' = 'new_tasks' "
            "AND payload->>'workspace_id' = %s",
            (workspace_id,),
        ).fetchall()
    }
    ids = [t for t in task_ids if t not in waiting]
    for start in range(0, len(ids), TASK_FILES_PER_JOB):
        payload = {
            "mode": "clickup_content",
            "pass": "new_tasks",
            "workspace_id": workspace_id,
            "include_docs": False,
            "include_fields_refresh": False,
            "task_ids": ids[start : start + TASK_FILES_PER_JOB],
        }
        conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane) VALUES ('intake_collect', %s, %s)",
            (Json(payload), INTAKE_BACKFILL_LANE),
        )


def _fetch_clickup(conn: Any, person: Person, since: datetime) -> PartitionResult:
    from brain.intake import clickup, clickup_docs

    settings = get_settings()
    if not settings.clickup_api_token:
        raise RuntimeError("CLICKUP_API_TOKEN is not set")
    out = PartitionResult()
    with httpx.Client(
        headers={"Authorization": settings.clickup_api_token}, timeout=60
    ) as c:
        clickup_docs.refresh_spaces(conn, c)
        conn.commit()  # hold no lock across the task requests
        counts = clickup.Counts()
        acls: dict[str, clickup_docs.WorkspaceAcl] = {}
        changed: dict[str, list[str]] = {}
        ops_on = intake_bridge.available(conn)
        conn.commit()
        expected_items = searchable = 0
        for task, items in clickup.collect(
            c, _people(person), since, counts, skip_unmatched=True
        ):
            workspace_id = str(task["team_id"])
            if ops_on and workspace_id not in acls:
                acls[workspace_id] = clickup_docs.resolve_workspace_acl(c, conn, workspace_id)
                conn.commit()
            known = conn.execute(
                "SELECT raw->>'date_updated' FROM cmap.intake_item "
                "WHERE origin = 'clickup' AND external_id = %s",
                (f"task:{task['id']}:header",),
            ).fetchone()
            if known is None or known[0] != str(task.get("date_updated") or ""):
                changed.setdefault(workspace_id, []).append(str(task["id"]))
            acl = acls.get(workspace_id)
            stored = (
                clickup.store_task(
                    conn,
                    task,
                    items,
                    ops_allowed=bool(acl and acl.resolve_task_visibility(task)[0] == "workspace"),
                )
                if ops_on
                else clickup.store_task(conn, task, items)
            )
            searchable += int(stored or 0)
            expected_items += len(items)
            deleted = clickup.gone_comments(conn, str(task["id"]), items, counts)
            out.deleted += deleted
            if ops_on:
                for external in deleted:
                    intake_bridge.withdraw(conn, "clickup_private_task", external)
            out.seen.add(str(task["id"]))
            out.threads_written += 1
            conn.commit()
    # Batch changed tasks per workspace into bounded file jobs.
    for workspace_id, task_ids in changed.items():
        _queue_task_files(conn, workspace_id, task_ids)
    if ops_on:
        scope_id = getattr(person, "employee_id", None) or getattr(person, "email", None) or "clickup"
        intake_bridge.coverage(conn, "clickup", scope_id, since, intake_bridge.Coverage(
            None if counts.unread else expected_items, expected_items, searchable,
        ))
    return out


def _fetch_teams(conn: Any, person: Person, since: datetime) -> PartitionResult:
    from brain.graph_ms import GraphAuth
    from brain.intake import graph_chats

    stats = graph_chats.Stats()
    key = f"chat_replay:{person.employee_id}"
    state = conn.execute(
        "SELECT cursor->%s FROM cmap.connector_state WHERE origin = 'teams_chat'", (key,)
    ).fetchone()
    replay = (state and state[0]) or {}
    conn.commit()
    with httpx.Client(
        auth=GraphAuth(), timeout=60
    ) as client:
        threads = graph_chats.collect(
            client, _people(person), since, stats, pending=replay.get("pending"),
            replay_after=replay.get("after", ""),
        )
    if stats.refused_by:
        logger.info(
            "intake_collect teams_chat refused %s", json.dumps(stats.refused_by)
        )
    lock_intake_source_changes(conn)
    graph_chats.store(conn, threads, commit=False)
    if intake_bridge.available(conn):
        for external in stats.deleted:
            intake_bridge.withdraw(conn, "teams_chat", external)
        intake_bridge.coverage(conn, "teams_chat", person.employee_id, since, intake_bridge.Coverage(
        stats.chats_listed, stats.chats_read,
        len({graph_chats._chat_id(th) for th in threads if any(it.body_text for it in th.items)}),
        ))
    conn.execute(
        "UPDATE cmap.connector_state SET cursor = cursor || jsonb_build_object(%s::text, %s::jsonb) "
        "WHERE origin = 'teams_chat'",
        (key, Json({"pending": stats.pending, "after": stats.replay_after})),
    )
    return PartitionResult(threads_written=len(threads), deleted=list(stats.deleted))


def _mail_baseline(conn: Any, mailbox: str) -> tuple[list[tuple], Any]:
    tenant = os.environ.get("AZURE_TENANT_ID") or "default"
    copies = conn.execute(
        "SELECT o.provider_id, i.external_id, o.removed_at IS NOT NULL, "
        "i.withdrawal_reason, o.revision FROM cmap.mail_occurrence o "
        "JOIN cmap.intake_item i ON i.id = o.intake_item_id "
        "WHERE o.tenant_id = %s AND o.mailbox = %s ORDER BY o.provider_id",
        (tenant, mailbox),
    ).fetchall()
    return copies, _mail_version(conn, tenant, mailbox)


def _mail_version(conn: Any, tenant: str, mailbox: str) -> Any:
    return conn.execute(
        "SELECT updated_at FROM cmap.mailbox_freshness WHERE tenant_id = %s AND mailbox = %s",
        (tenant, mailbox),
    ).fetchone()


_WITHDRAWN_TTL = timedelta(minutes=10)
_withdrawn_cache: tuple[datetime, frozenset[str]] | None = None


def _withdrawn_ids(conn: Any) -> frozenset[str]:
    """Email ids withdrawn for good (no copy is ever stored); cached briefly."""
    global _withdrawn_cache
    from brain.intake.mail_copies import STICKY

    now = datetime.now(UTC)
    if _withdrawn_cache is None or now - _withdrawn_cache[0] > _WITHDRAWN_TTL:
        rows = conn.execute(
            "SELECT external_id FROM cmap.intake_item "
            "WHERE origin = 'email' AND withdrawal_reason = ANY(%s)",
            (sorted(STICKY),),
        ).fetchall()
        _withdrawn_cache = (now, frozenset(r[0] for r in rows))
    return _withdrawn_cache[1]


def _catch_up_floor(person: Person) -> datetime:
    """Oldest receipt the mail catch-up still reads (#768 B1).

    Anchored to the mailbox's first backfill, not a rolling now - backfill_days:
    a rolling floor let mail the backfill missed age out of every later catch-up
    (12 Sep 3-8 messages after the floor passed them).
    """
    if person.mail_floor is not None:
        return person.mail_floor
    # Older backfills did not record their actual cutoff.
    now = datetime.now(UTC)
    return min(person.backfill_done_at or now, now) - timedelta(days=person.backfill_days)


def _read_mail(
    mailbox: str,
    since: datetime,
    tracked: list[tuple],
    floor: datetime | None = None,
    withdrawn: frozenset[str] = frozenset(),
) -> tuple[Any, Any, Any]:
    """Provider paging only; touches no database connection (safe in a thread)."""
    from brain.graph_ms import GraphAuth
    from brain.intake import graph_mail

    stats = graph_mail.Stats()
    with httpx.Client(
        auth=GraphAuth(),
        headers=graph_mail.TEXT_BODY,
        timeout=60,
    ) as client:
        threads, present = graph_mail.reconcile_mailbox(
            client, mailbox, since, stats, tracked, floor, withdrawn
        )
    return threads, present, stats


def _fetch_mail(
    conn: Any,
    person: Person,
    since: datetime,
    *,
    prefetched: tuple[Any, Any] | None = None,
) -> PartitionResult:
    """``prefetched`` is (baseline, _read_mail result) read ahead by the re-read."""
    from brain.graph_ms import GraphPagingError
    from brain.intake import graph_mail
    from brain.intake.retract import lock_intake_source_changes

    mailbox = str(person.email)
    if prefetched is None:
        baseline = _mail_baseline(conn, mailbox)
        withdrawn = _withdrawn_ids(conn)
        # Never hold a transaction (or the shared intake lock) open across
        # provider paging; the baseline check below detects concurrent changes.
        conn.commit()
        floor = _catch_up_floor(person)
        threads, present, stats = _read_mail(
            mailbox, since, baseline[0], floor, withdrawn
        )
    else:
        baseline, (threads, present, stats) = prefetched
    # Backstop (#768 C3): a stuck writer never holds the intake lock forever.
    conn.execute("SET idle_in_transaction_session_timeout = '5min'")
    conn.limits_set = True  # the pool resets it when the connection goes back
    # Check the provider snapshot before the first write.
    lock_intake_source_changes(conn)
    if _mail_baseline(conn, mailbox) != baseline:
        raise GraphPagingError("mail inventory superseded by a concurrent collector")
    pending = list(threads)
    observed = datetime.now(UTC)
    legacy = _record_mail_copies(
        conn,
        person,
        stats,
        present=present,
        defer_removals=prefetched is not None,
        pending_threads=pending,
        observed=observed,
    )
    finishing = prefetched is None and stats.removed
    tenant = os.environ.get("AZURE_TENANT_ID") or "default"
    if finishing:
        version = _mail_version(conn, tenant, mailbox)
    for i in range(0, len(pending), COPY_BATCH):
        if i:
            conn.commit()
            lock_intake_source_changes(conn)
        graph_mail.store(conn, pending[i : i + COPY_BATCH], copies_recorded=True)
    retracted = 0
    for n, ext in enumerate(legacy):
        if n:
            # One retraction can cascade for seconds (orphaned entities, flows);
            # commit each so delta collection never waits minutes (#768 C3).
            conn.commit()
        retracted += retract_intake_item(conn, "email", ext, True)
    if finishing:
        # Thread writes and legacy retractions can also release the lock.
        if _mail_version(conn, tenant, mailbox) != version:
            raise GraphPagingError("mail inventory superseded by a concurrent collector")
        _publish_mail_pass(conn, tenant, mailbox, stats, observed)
    if intake_bridge.available(conn):
        scope = f"{tenant}:{mailbox}"
        for pid, reason in stats.notice_skips.items():
            intake_bridge.receipt(conn, "mail_automated_notice", f"{scope}:{pid}:v1", reason,
                                  details={"policy_version": 1})
        window_copies = {str(m["id"]): m for _, m in stats.copies if str(m["id"]) in stats.recent_ids}
        full = sum("body" in m and not m.get("capture_gap") for m in window_copies.values())
        searchable = conn.execute(
            "SELECT count(*) FROM ops.evidence_occurrence o JOIN ops.evidence_item i ON i.id = o.evidence_id "
            "JOIN LATERAL (SELECT body_text FROM ops.evidence_revision WHERE evidence_id = i.id "
            "ORDER BY revision_no DESC LIMIT 1) r ON true "
            "WHERE i.origin = 'mail' AND i.retracted_at IS NULL AND NOT i.quarantined AND i.erased_at IS NULL "
            "AND o.mailbox_or_channel = %s AND o.provider_copy_id = ANY(%s) AND o.usable "
            "AND o.revoked_at IS NULL AND r.body_text <> ''",
            (intake_bridge.safe_key(scope), [intake_bridge.safe_key(pid) for pid in window_copies]),
        ).fetchone()[0]
        expected = len(stats.recent_ids - stats.ineligible_ids)
        intake_bridge.coverage(conn, "mail", scope, since, intake_bridge.Coverage(
            expected, len(window_copies), searchable,
        ), end=observed)
        intake_bridge.coverage(conn, "mail_body", scope, since, intake_bridge.Coverage(
            expected, full, min(full, searchable),
        ), end=observed)
    return PartitionResult(
        threads_written=len(threads), retracted=retracted,
        complete=not _mail_has_gaps(stats),
    )


def mail_failure_kind(exc: BaseException) -> str:
    """B1 scope classification for one mailbox partition (never the code alone).

    The reader's rights are employee rights, independent of the collector's
    credential: throttling, timeouts and an expired collector token keep the
    last verified snapshot (stale). A 403/404 scoped to this one mailbox is
    treated as grant loss (fail-closed). Paging gaps are incomplete, never
    deletion.
    """
    from brain.graph_ms import GraphPagingError

    if isinstance(exc, GraphPagingError):
        return "incomplete_page"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return "throttled"
        if code == 401:
            return "collector_credential_revoked" if _revoked_graph_auth(exc) else "collector_credential_expired"
        if code in (403, 404):
            return "grant_lost"
        if code >= 500:
            return "provider_outage"
        return "ambiguous"
    if isinstance(exc, (httpx.TimeoutException, psycopg.errors.QueryCanceled)):
        return "timeout"
    return "ambiguous"


def graph_error_code(exc: BaseException) -> str | None:
    """Graph's error code (e.g. MailboxNotEnabledForRESTAPI), letters only; never the message."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    try:
        code = str(exc.response.json()["error"]["code"])
    except Exception:  # noqa: BLE001 - no JSON error body
        return None
    return code[:64] if code.isalpha() else None


def _revoked_graph_auth(exc: httpx.HTTPStatusError) -> bool:
    """Graph's generic InvalidAuthenticationToken also covers ordinary expiry."""
    try:
        payload = exc.response.json()
        error = payload.get("error")
        codes = payload.get("error_codes") or []
        if isinstance(error, dict):
            detail = str(error.get("message") or "").lower()
            return error.get("code") in {"TokenRevoked", "InvalidClientSecret"} or (
                "revoked" in detail or "aadsts7000215" in detail or "aadsts50173" in detail
            )
        return error == "invalid_client" or bool({50173, 7000215, 7000222}.intersection(codes))
    except (AttributeError, TypeError, ValueError):
        return False


def _auth_alert(conn: Any, origin: str, person: Person, exc: BaseException, last_good: str | None) -> None:
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 401:
        return
    if origin not in {"email", "clickup"} or not intake_bridge.available(conn):
        return
    disposition = mail_failure_kind(exc) if origin == "email" else "collector_unauthorized"
    intake_bridge.receipt(conn, "connector_auth", f"{origin}:{person.employee_id}", disposition,
                          details={"last_good": last_good})


def _record_mailbox_stalls(conn: Any, roster: list[Person], now: datetime, interval: int) -> None:
    from brain.intake.mail_copies import freshness

    if not intake_bridge.available(conn):
        return
    tenant = os.environ.get("AZURE_TENANT_ID") or "default"
    for person in roster:
        if not person.email or "email" not in person.origins:
            continue
        snapshot = freshness(conn, tenant, person.email)
        last_good = snapshot["last_verified_at"]
        if snapshot["state"] == "denied":
            continue
        stalled = (
            now - (last_good or person.updated_at)
            >= timedelta(seconds=min(MAX_INTERVAL_SECONDS, max(120, 2 * interval)))
        )
        if stalled or conn.execute(
            "SELECT 1 FROM ops.evidence_item WHERE origin = 'intake_receipt' AND external_id = %s",
            (f"mailbox_stall:{person.employee_id}",),
        ).fetchone():
            intake_bridge.receipt(
                conn, "mailbox_stall", person.employee_id, "stalled" if stalled else "recovered",
                details={"last_good": last_good.isoformat() if last_good else None},
            )
    conn.commit()


def _record_mail_failure(conn: Any, person: Person, exc: BaseException) -> bool:
    from brain.intake import mail_copies

    try:
        mail_copies.record_failure(
            conn,
            os.environ.get("AZURE_TENANT_ID") or "default",
            str(person.email),
            kind=mail_failure_kind(exc),
            at=datetime.now(UTC),
            detail=graph_error_code(exc),
        )
        conn.commit()
        return True
    except Exception:  # noqa: BLE001 - freshness bookkeeping never stops the job
        conn.rollback()
        logger.warning("intake_collect email freshness not recorded")
        return False


# Copies (and threads) written per transaction before the intake lock is released.
COPY_BATCH = 200
# Longest a mail write holds the shared intake lock before committing (#768 C3).
LOCK_HOLD_SECONDS = 5.0


def _release_if_held(conn: Any, since: float) -> float:
    """Commit and re-lock once the lock was held past LOCK_HOLD_SECONDS."""
    if time.monotonic() - since < LOCK_HOLD_SECONDS:
        return since
    conn.commit()
    lock_intake_source_changes(conn)
    return time.monotonic()


def _publish_mail_pass(
    conn: Any, tenant: str, mailbox: str, stats: Any, at: datetime
) -> None:
    """Record a finished pass: fresh, or incomplete when it left mail unread (#2056).

    An incomplete pass keeps the last verified time and leaves a denied mailbox denied.
    """
    from brain.intake import mail_copies

    if _mail_has_gaps(stats):
        mail_copies.record_failure(conn, tenant, mailbox, kind="incomplete_page", at=at)
    else:
        mail_copies.mark_verified(conn, tenant, mailbox, at)


def _mail_has_gaps(stats: Any) -> bool:
    return any(stats.skipped.get(reason) for reason in (
        "catch_up_deferred", "catch_up_unreadable", "catch_up_changed",
    ))


def _record_mail_copies(
    conn: Any,
    person: Person,
    stats: Any,
    *,
    present: set[str],
    defer_removals: bool = False,
    pending_threads: list[Any] | None = None,
    observed: datetime | None = None,
) -> list[str]:
    """B1: store each mailbox copy with its owner's rights; remove copies per mailbox.

    Leave only the uncommitted batch in pending_threads for the caller to store.
    Returns the legacy ids (no recorded copy) that still need whole-item retraction.
    """
    from brain.graph_ms import GraphPagingError
    from brain.intake import graph_mail, mail_copies

    tenant = os.environ.get("AZURE_TENANT_ID") or "default"
    now = observed or datetime.now(UTC)
    owner = [str(person.employee_id)]
    box = str(person.email)
    removals = () if defer_removals else stats.removed
    denied = False
    if removals:
        # Claim a version without publishing a new verification time. A denied
        # mailbox must stay closed until its missing copies have been removed.
        denied = conn.execute(
            "INSERT INTO cmap.mailbox_freshness AS f (tenant_id, mailbox, state, safe_reason, updated_at) "
            "VALUES (%s, %s, 'incomplete', 'removals_pending', %s) "
            "ON CONFLICT (tenant_id, mailbox) DO UPDATE SET updated_at = EXCLUDED.updated_at, "
            "state = CASE WHEN f.state = 'denied' THEN f.state ELSE EXCLUDED.state END, "
            "safe_reason = CASE WHEN f.state = 'denied' THEN f.safe_reason ELSE EXCLUDED.safe_reason END "
            "RETURNING state",
            (tenant, box, now),
        ).fetchone() == ("denied",)
    else:
        _publish_mail_pass(conn, tenant, box, stats, now)
    version = _mail_version(conn, tenant, box)
    # A re-read compares these timestamps with the mailbox verification time.
    conn.execute(
        "UPDATE cmap.mail_occurrence SET last_verified_at = %s "
        "WHERE tenant_id = %s AND mailbox = %s AND removed_at IS NULL "
        "AND provider_id = ANY(%s)",
        (now, tenant, box, list(present)),
    )
    by_key = {
        (graph_mail.exchange_conversation_key(th.thread_key) or th.thread_key): th
        for th in pending_threads or ()
    }
    dirty: dict[str, Any] = {}

    def checkpoint() -> float:
        # Once a copy is tracked, catch-up may never return it again.
        if dirty:
            graph_mail.store(conn, list(dirty.values()), copies_recorded=True)
            dirty.clear()
        conn.commit()
        lock_intake_source_changes(conn)
        if _mail_version(conn, tenant, box) != version:
            raise GraphPagingError("mail inventory superseded by a concurrent collector")
        return time.monotonic()

    held = time.monotonic()
    legacy: list[str] = []

    def remove_missing() -> None:
        nonlocal held
        for mailbox, provider_id, internet_id in removals:
            # Each removal may retract a last copy; never hold the lock for minutes.
            if time.monotonic() - held >= LOCK_HOLD_SECONDS:
                held = checkpoint()
            out = mail_copies.remove_occurrence(
                conn,
                tenant,
                mailbox,
                provider_id,
                reason="folder_removal",
                evidence={"folder": "junk_or_deleted"},
            )
            if out == "unknown" and not has_mail_occurrence(conn, internet_id):
                legacy.append(internet_id)

    if denied:
        remove_missing()
        if not _mail_has_gaps(stats):
            # record_occurrence can now restore verified copies on renewed access.
            conn.execute(
                "UPDATE cmap.mailbox_freshness SET state = 'incomplete', "
                "safe_reason = 'removals_pending' WHERE tenant_id = %s AND mailbox = %s",
                (tenant, box),
            )
    for n, (mailbox, m) in enumerate(stats.copies):
        if n and (n % COPY_BATCH == 0 or time.monotonic() - held >= LOCK_HOLD_SECONDS):
            held = checkpoint()
        it = graph_mail._item(m)
        thread_key = graph_mail.resolve_email_thread_key(
            conn, m.get("conversationId"), str(m["id"])
        )
        mail_copies.record_occurrence(
            conn,
            tenant_id=tenant,
            mailbox=mailbox,
            provider_id=str(m["id"]),
            internet_id=m.get("internetMessageId"),
            thread_key=thread_key,
            sender=it.author_ref,
            subject=m.get("subject"),
            sent_at=it.sent_at,
            body_text=it.body_text,
            folder_id=m.get("parentFolderId"),
            allowed_employee_ids=owner,
            observed_at=now,
            raw=m,
        )
        group_key = graph_mail.exchange_conversation_key(it.thread_key) or it.thread_key
        if group_key in by_key:
            src_th = by_key[group_key]
            existing_th = dirty.get(thread_key)
            if existing_th is None:
                src_th.thread_key = thread_key
                for ti in src_th.items:
                    ti.thread_key = thread_key
                dirty[thread_key] = src_th
            elif existing_th is not src_th:
                seen_ext = {ti.external_id for ti in existing_th.items}
                for ti in src_th.items:
                    if ti.external_id not in seen_ext:
                        ti.thread_key = thread_key
                        existing_th.items.append(ti)
                        seen_ext.add(ti.external_id)
                existing_th.items.sort(key=lambda ti: ti.sent_at)
    if not denied:
        remove_missing()
    if pending_threads is not None:
        pending_threads[:] = dirty.values()
    return legacy


def _probe_clickup_task(task_id: str) -> bool:
    """True only when ClickUp says the task is deleted (404).

    Archived means done, not wrong: an archived task stays (OPS-11).
    """
    from brain.intake.sizing import CLICKUP

    settings = get_settings()
    with httpx.Client(
        headers={"Authorization": settings.clickup_api_token or ""}, timeout=30
    ) as c:
        r = c.get(f"{CLICKUP}/task/{task_id}")
    if r.status_code == 404:
        return True
    r.raise_for_status()
    return False


FETCHERS: dict[str, Fetcher] = {
    "clickup": _fetch_clickup,
    "teams_chat": _fetch_teams,
    "email": _fetch_mail,
}
PROBES: dict[str, Callable[[str], bool]] = {"clickup": _probe_clickup_task}


# --- roster -------------------------------------------------------------------


def seed_roster_if_empty(conn: Any, settings: Settings) -> int:
    """Seed ``cmap.intake_roster`` from BRAIN_INTAKE_INITIAL_ROSTER only while it is empty."""
    raw = (settings.brain_intake_initial_roster or "").strip()
    if not raw:
        return 0
    if conn.execute("SELECT EXISTS (SELECT 1 FROM cmap.intake_roster)").fetchone()[0]:
        return 0
    wanted = [w.strip().lower() for w in raw.split(",") if w.strip()]
    rows = conn.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name) "
        "SELECT e.id, e.email, COALESCE(e.name, '') FROM public.employees e "
        "WHERE lower(e.email) = ANY(%s) OR e.id::text = ANY(%s) "
        "ON CONFLICT (employee_id) DO NOTHING RETURNING employee_id",
        (wanted, wanted),
    ).fetchall()
    conn.commit()
    return len(rows)


def _roster(conn: Any, employee_id: str | None = None) -> list[Person]:
    rows = conn.execute(
        "SELECT employee_id::text, email, display_name, origins, backfill_days, "
        "backfill_done_at, updated_at FROM cmap.intake_roster r WHERE active "
        # A departed employee (directory sync sets disabled_at) is never collected;
        # their already-collected history stays usable (#768 B1, 2026-12-13).
        + _NOT_DEPARTED
        + ("AND employee_id = %s " if employee_id else "")
        + "ORDER BY employee_id",
        (employee_id,) if employee_id else (),
    ).fetchall()
    return [Person(*r) for r in rows]


def _collectable(state: dict[str, Any], now: datetime) -> str | None:
    """None when the origin may collect now, else the reason it is skipped."""
    if state["status"] == "paused":
        return "paused"
    if state["backoff_until"] is not None and state["backoff_until"] > now:
        return "auth_expired" if state["status"] == "auth_expired" else "backoff"
    return None


def _states(conn: Any) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT origin, status, cursor, consecutive_failures, backoff_until "
        "FROM cmap.connector_state"
    ).fetchall()
    return {
        r[0]: {
            "status": r[1],
            "cursor": dict(r[2] or {}),
            "failures": r[3],
            "backoff_until": r[4],
        }
        for r in rows
    }


def _history_reads_running(conn: Any) -> set[str]:
    """Employees whose mail history re-read job is running now."""
    rows = conn.execute(
        "SELECT payload->>'employee_id' FROM cmap.job WHERE kind = 'intake_collect' "
        "AND state = 'running' AND payload ? 'history_days'"
    ).fetchall()
    return {r[0] for r in rows if r[0]}


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def _advance_partition(conn: Any, origin: str, employee_id: str, ts: datetime) -> None:
    """Move one partition's watermark forward (never backward), then commit."""
    conn.execute(
        "UPDATE cmap.connector_state SET cursor = cursor || jsonb_build_object("
        "  %(k)s::text, CASE WHEN cursor->>%(k)s IS NULL "
        "    OR (cursor->>%(k)s)::timestamptz < %(ts)s::timestamptz "
        "  THEN %(ts)s::text ELSE cursor->>%(k)s END), updated_at = now() "
        "WHERE origin = %(o)s",
        {"k": employee_id, "ts": _iso(ts), "o": origin},
    )
    conn.commit()


def _try_advance_partition(
    conn: Any, origin: str, employee_id: str, now: datetime, report: dict[str, Any]
) -> bool:
    try:
        _advance_partition(conn, origin, employee_id, now)
    except Exception as exc:  # noqa: BLE001 - retry from the old watermark
        conn.rollback()
        error = type(exc).__name__
        logger.warning("intake_collect %s watermark deferred: %s", origin, error)
        report["partitions_failed"] += 1
        report["failure_reasons"].append(f"{origin} watermark deferred {error}")
        return False
    return True


def _record_failure(conn: Any, origin: str, status: str, error: str) -> None:
    conn.execute(
        "UPDATE cmap.connector_state SET status = %(s)s, "
        "last_error = %(e)s, last_error_at = now(), "
        "backoff_until = CASE WHEN %(s)s = 'auth_expired' "
        "  THEN now() + make_interval(secs => %(max)s) "
        "  ELSE now() + make_interval(secs => LEAST(%(max)s, "
        "    %(base)s * power(2, LEAST(consecutive_failures, 20)))) END, "
        "consecutive_failures = consecutive_failures + 1, updated_at = now() "
        "WHERE origin = %(o)s AND status <> 'paused'",
        {
            "s": status,
            "e": error,
            "o": origin,
            "max": MAX_BACKOFF_SECONDS,
            "base": BASE_BACKOFF_SECONDS,
        },
    )
    conn.commit()


def _record_success(conn: Any, origin: str) -> None:
    conn.execute(
        "UPDATE cmap.connector_state SET status = 'healthy', last_success_at = now(), "
        "consecutive_failures = 0, last_error = NULL, backoff_until = NULL, "
        "updated_at = now() WHERE origin = %s AND status <> 'paused'",
        (origin,),
    )
    conn.commit()


def _refresh_watermark(conn: Any, origin: str) -> None:
    """watermark_at = the OLDEST active partition watermark (a failed one holds it back)."""
    conn.execute(
        "UPDATE cmap.connector_state cs SET watermark_at = ("
        "  SELECT min((cs.cursor->>r.employee_id::text)::timestamptz) "
        "  FROM cmap.intake_roster r WHERE r.active AND cs.origin = ANY(r.origins) "
        + _NOT_DEPARTED
        + "AND cs.cursor ? r.employee_id::text"
        ") WHERE cs.origin = %s",
        (origin,),
    )
    conn.commit()


def _clickup_tombstones(conn: Any, seen: set[str], report: dict[str, Any]) -> None:
    """After a clean full ClickUp pass, retract known tasks ClickUp says are gone."""
    rows = conn.execute(
        "SELECT DISTINCT thread_key FROM cmap.intake_item "
        "WHERE origin = 'clickup' AND retracted_at IS NULL "
        "AND NOT (thread_key = ANY(%s)) ORDER BY thread_key",
        (list(seen),),
    ).fetchall()
    candidates = [r[0] for r in rows]
    if len(candidates) > CLICKUP_PROBE_LIMIT:
        import random

        candidates = random.sample(candidates, CLICKUP_PROBE_LIMIT)
    for task_id in candidates:
        try:
            gone = PROBES["clickup"](task_id)
        except Exception as exc:  # noqa: BLE001 - a failed probe never deletes
            logger.warning("clickup probe stopped: %s", classify_error(exc)[1])
            return
        if not gone:
            continue
        items = conn.execute(
            "SELECT external_id FROM cmap.intake_item WHERE origin = 'clickup' "
            "AND thread_key = %s AND retracted_at IS NULL",
            (task_id,),
        ).fetchall()
        lock_intake_source_changes(conn)
        if intake_bridge.available(conn):
            for (ext,) in items:
                intake_bridge.withdraw(conn, "clickup_private_task", ext)
        retracted = sum(retract_intake_item(conn, "clickup", ext) for (ext,) in items)
        conn.commit()
        report["retracted"] += retracted


_SOURCE_LOOKUP = """
SELECT s.id::text, s.xmin::text, s.origin, s.kind, s.storage_path, s.read_state,
       s.visibility_scope, s.allowed_employee_ids, s.provider_item_type,
       s.retracted_at, s.created_at, s.read_notes, s.quarantine_reason,
       s.provider_workspace_id, s.provider_item_id
FROM cmap.source s
"""


def _source_origin(origin: str | None, provider_type: str | None, scope: str) -> str:
    if origin == "email":
        return "mail"
    if origin == "teams_chat":
        return "teams_file"
    if origin == "teams_meeting":
        # OPS-13 does not decide meetings. Keep their evidence separate and
        # withheld until a meeting-specific display/use policy exists.
        return "teams_meeting"
    if origin == "clickup" and provider_type == "attachment" and scope == "workspace":
        return "clickup_private_file"
    if scope == "workspace":
        return "workspace_doc"
    return "clickup_doc_restricted" if origin == "clickup" else "uploaded_file_restricted"


def _source_links(conn: Any, sid: str, origin: str | None) -> list[tuple]:
    from brain.intake.email_files import READ, VERDICT
    from brain.intake.message_files import has_usable_carrier

    links = conn.execute(
        "SELECT l.origin, l.locator->>%s, l.locator->'read_sheets' FROM cmap.source_parent_link l "
        "WHERE l.source_id = %s AND l.retracted_at IS NULL AND "
        "l.locator->'acl'->>'scope' IS DISTINCT FROM 'quarantined' "
        "AND (l.origin <> 'email' OR EXISTS ("
        "SELECT 1 FROM cmap.intake_item i WHERE i.origin = l.origin AND i.external_id = l.parent_id "
        "AND i.retracted_at IS NULL AND NOT i.restricted_review "
        "AND i.drop_reason IS DISTINCT FROM 'secret'))",
        (VERDICT, sid),
    ).fetchall()
    if origin == "email":
        return [
            (carrier, decision, sheets) for carrier, decision, sheets in links
            if carrier != "email" or decision == READ
        ] if has_usable_carrier(conn, sid) else []
    return links


def _publish_source(conn: Any, source: tuple, data: bytes | None) -> None:
    from brain.read.attachment_relevance import EXTRACTED_PDF_SUFFIX
    from brain.read.detect import read_kind
    from brain.read.office import OfficeReadError, publish_workbook

    (sid, generation, origin, kind, path, state, scope, allowed, provider_type, gone, created,
     notes, quarantine, workspace_id, provider_id) = source
    kind = read_kind(kind, path)
    external = f"source:{sid}"
    evidence_origin = _source_origin(origin, provider_type, scope)
    for (prior_origin,) in conn.execute(
        "SELECT origin FROM ops.evidence_item WHERE external_id = %s AND retracted_at IS NULL",
        (external,),
    ).fetchall():
        if prior_origin != evidence_origin:
            intake_bridge.withdraw(conn, prior_origin, external)
    disposition = "denied" if gone or quarantine or scope == "quarantined" else (
        "read" if state in ("read", "partial") else "failed" if state == "failed" else "unsupported"
    )
    links = _source_links(conn, sid, origin)
    if origin in ("email", "teams_chat") and not links:
        disposition = "denied"
    sheet = kind in ("xlsx", "csv", "tsv")
    if disposition == "read" and sheet and data is None:
        # Permission can change between the download check and the locked
        # source check. Leave the generation eligible for another pass.
        intake_bridge.receipt(conn, "source_download", sid, "pending")
        return
    text = ""
    collected = searchable = 0
    expected: int | None = 1
    page_outcomes: dict[str, str] = {}
    gaps = (notes or {}).get("unreadable_regions") or []
    if disposition == "read":
        parts = conn.execute(
            "SELECT text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (sid,)
        ).fetchall()
        extracted_pdf = origin == "clickup" and path.endswith(EXTRACTED_PDF_SUFFIX)
        if kind in ("pdf", "image") or extracted_pdf:
            reads = {loc.get("page", 1) for _, loc in parts}
            failed = {(entry.get("locator") or {}).get("page", 1) for entry in gaps}
            expected = max(reads | failed, default=1)
            collected = len(reads)
            searchable = len(reads - failed)
            page_outcomes = {
                **{str(number): "read" for number in reads},
                **{str(number): "partial" if number in reads else "failed" for number in failed},
            }
            if extracted_pdf:
                original = conn.execute(
                    "SELECT max((locator->>'page_count')::integer), "
                    "max((locator->>'pages_inspected')::integer) FROM cmap.source_parent_link "
                    "WHERE source_id = %s AND retracted_at IS NULL "
                    "AND locator ? 'extracted_from_oversized_pdf'", (sid,),
                ).fetchone()
                if original and original[0] and original[1] is not None:
                    expected = original[0]
                    if original[1] < expected:
                        disposition = "partial"
        else:
            collected = searchable = int(bool(parts))
        if state == "partial" or gaps:
            disposition = "partial"
        if not sheet:
            text = "\n".join(part for part, _ in parts)
        if parts:
            message = Message(
                evidence_origin, external, text, external, sid, visibility_scope=scope,
                allowed_employee_ids=tuple(UUID(str(value)) for value in (allowed or [])),
                raw_meta={"source_generation": generation, "disposition": disposition},
                restore_copy=True,
            )
            if sheet and data is not None:
                chosen = frozenset(name for _, _, sheets in links for name in (sheets or []))
                try:
                    row_count = publish_workbook(conn, message, data, kind, sheets=chosen or None)
                except (OfficeReadError, UnicodeError):
                    disposition = "failed"
                    searchable = 0
                    intake_bridge.withdraw(conn, evidence_origin, external)
                else:
                    searchable = int(row_count > 0)
            elif not sheet:
                intake_bridge.publish(conn, message)
        else:
            disposition = "failed"
    elif kind in ("pdf", "image"):
        page_outcomes = {str((entry.get("locator") or {}).get("page", 1)): "failed" for entry in gaps}
        expected = max(map(int, page_outcomes), default=1)
    if disposition in {"denied", "failed", "unsupported"}:
        intake_bridge.withdraw(conn, evidence_origin, external)
    if evidence_origin == "teams_meeting":
        searchable = 0
    intake_bridge.receipt(
        conn, "source_read", sid, disposition,
        details={"generation": generation, "pages": page_outcomes},
    )
    if origin == "clickup" and provider_type == "attachment" and workspace_id and provider_id:
        intake_bridge.receipt(conn, "clickup_attachment", f"{workspace_id}:{provider_id}:{sid}", disposition)
    intake_bridge.coverage(conn, evidence_origin, external, created, intake_bridge.Coverage(
        expected, collected, searchable,
    ), end=created + timedelta(microseconds=1))


def _publish_completed_sources(conn: Any) -> int:
    """Mirror completed reads, never provider bytes before the legacy read gates."""
    from brain import storage
    from brain.read.detect import read_kind

    if not intake_bridge.available(conn):
        return 0
    rows = conn.execute(_SOURCE_LOOKUP + """
        LEFT JOIN ops.evidence_item r ON r.origin = 'intake_receipt'
            AND r.external_id = 'source_read:' || s.id::text
        LEFT JOIN LATERAL (
            SELECT raw_meta FROM ops.evidence_revision WHERE evidence_id = r.id
            ORDER BY revision_no DESC LIMIT 1
        ) revision ON true
        WHERE (s.origin IS NULL OR s.origin = 'teams_meeting' OR
               (s.origin IN ('email', 'teams_chat', 'clickup') AND s.kind <> 'transcript'))
          AND (s.retracted_at IS NOT NULL OR s.read_state IN ('read', 'partial', 'failed', 'skipped'))
          AND revision.raw_meta->>'generation' IS DISTINCT FROM s.xmin::text
        ORDER BY (r.id IS NULL), s.created_at, s.id LIMIT 50
    """).fetchall()
    conn.commit()
    done = 0
    for source in rows:
        sid, _, origin, kind, path, state, scope, _, _, gone, _, _, quarantine, _, _ = source
        data = None
        if read_kind(kind, path) in ("xlsx", "csv", "tsv") and state in ("read", "partial") and not (
            gone or quarantine or scope == "quarantined"
        ):
            can_read = origin not in ("email", "teams_chat") or bool(_source_links(conn, sid, origin))
            conn.commit()
            if can_read:
                try:
                    data = storage.get_storage().download(path)
                except (storage.StorageError, httpx.HTTPError):
                    intake_bridge.receipt(conn, "source_download", sid, "failed")
                    conn.commit()
                    continue
        with conn.transaction():
            lock_intake_source_changes(conn)
            current = conn.execute(_SOURCE_LOOKUP + " WHERE s.id = %s FOR SHARE", (sid,)).fetchone()
            if current != source:
                continue
            _publish_source(conn, source, data)
            done += 1
    return done


def _reconcile_recall_transcripts(conn: Any) -> int:
    """Observe staged Recall deliveries without reading unreviewed meeting text."""
    if not intake_bridge.available(conn):
        return 0
    rows = conn.execute("""
        SELECT t.id::text, t.state, t.created_at, s.read_state, s.retracted_at
        FROM cmap.transcript_candidate t LEFT JOIN cmap.source s ON s.id = t.source_id
        LEFT JOIN ops.evidence_item receipt ON receipt.origin = 'intake_receipt'
            AND receipt.external_id = 'recall_transcript:' || t.id::text
        LEFT JOIN LATERAL (
            SELECT raw_meta->>'disposition' AS disposition FROM ops.evidence_revision
            WHERE evidence_id = receipt.id ORDER BY revision_no DESC LIMIT 1
        ) last ON true
        WHERE t.source_kind = 'recall' AND last.disposition IS DISTINCT FROM CASE
            WHEN s.retracted_at IS NOT NULL OR t.state = 'skipped' THEN 'withheld'
            WHEN t.state = 'failed' OR s.read_state = 'failed' THEN 'failed'
            WHEN s.read_state IN ('read', 'partial') THEN 'reviewed'
            ELSE 'arrived' END
        ORDER BY t.created_at, t.id LIMIT 50
    """).fetchall()
    for sid, state, created, read_state, retracted in rows:
        if retracted or state == "skipped":
            disposition = "withheld"
        elif state == "failed" or read_state == "failed":
            disposition = "failed"
        elif read_state in ("read", "partial"):
            disposition = "reviewed"
        else:
            disposition = "arrived"
        intake_bridge.receipt(conn, "recall_transcript", sid, disposition)
        intake_bridge.coverage(conn, "recall_transcript", sid, created, intake_bridge.Coverage(
            1, 1, 0,
        ), end=created + timedelta(microseconds=1))
    conn.commit()
    return len(rows)


def run_collect(  # noqa: C901 - over the limit before the check existed
    settings: Settings,
    mode: str = "delta",
    employee_id: str | None = None,
    history_days: int | None = None,
    resume_after: datetime | None = None,
) -> dict[str, Any]:
    """Collect every collectable partition once; returns a counts-only report.

    ``history_days`` (backfill only, C3 historical recovery) reads one
    mailbox's email further back than its roster ``backfill_days`` for this
    run alone. Delta passes keep the roster window, so their inventory never
    widens.

    ``resume_after`` (delta only) is when this job's first attempt began: a
    re-claimed job skips every partition whose watermark already moved past it,
    so a restart resumes instead of re-reading every mailbox.
    """
    if history_days is not None and (
        mode != "backfill" or not 1 <= history_days <= 365
    ):
        raise ValueError("history_days needs mode 'backfill' and 1..365 days")
    if mode not in ("delta", "backfill"):
        raise ValueError("mode must be 'delta' or 'backfill'")
    if mode == "backfill" and not employee_id:
        raise ValueError("a backfill needs an employee_id")
    report: dict[str, Any] = {
        "mode": mode,
        "partitions_ok": 0,
        "partitions_failed": 0,
        "partitions_no_account": 0,
        "awaiting_backfill": 0,
        "skipped_origins": {},
        "threads_written": 0,
        "retracted": 0,
        "retractions_deferred": 0,
        "partitions_resumed": 0,
        # Why each failed partition failed (origin, status, safe error; no
        # addresses), so a failed history job says why (#768 C3).
        "failure_reasons": [],
    }
    with get_pool(settings).connection() as conn:
        seed_roster_if_empty(conn, settings)
        roster = _roster(conn, employee_id if mode == "backfill" else None)
        states = _states(conn)
        now = datetime.now(UTC)
        backfill_complete = bool(roster)
        for origin in ORIGINS:
            state = states.get(origin)
            people = [p for p in roster if origin in (p.origins or [])]
            if history_days is not None:
                if origin != "email":
                    continue
                people = [
                    replace(p, backfill_days=history_days)
                    for p in people
                ]
            if state is None or not people:
                continue
            reason = _collectable(state, now)
            if reason == "backoff" and history_days is not None:
                # Backoff follows other mailboxes' failures; a one-mailbox
                # history re-read still runs (#768 C3). Pause/auth still stop it.
                reason = None
            if reason is not None:
                report["skipped_origins"][origin] = reason
                backfill_complete = False
                continue
            ok = 0
            failed = 0
            no_acct = 0
            full_pass = True
            seen: set[str] = set()
            mailbox_failure: tuple[str, str] | None = None
            origin_failed = False
            watermark_deferred = False
            # A long history re-read compares the mailbox's inventory before and
            # after paging; a delta pass on the same mailbox meanwhile superseded
            # it every time (#768 C3, 2026-12-15). The delta waits for it instead.
            # Checked per mailbox: the history read may start during this pass (#1811).
            for person in people:
                if (
                    origin == "email"
                    and history_days is None
                    and person.employee_id in _history_reads_running(conn)
                ):
                    full_pass = False
                    backfill_complete = False
                    continue
                floor = now - timedelta(days=person.backfill_days)
                wm_raw = state["cursor"].get(person.employee_id)
                if mode == "backfill":
                    since = floor
                elif wm_raw is None:
                    # Never collected: the dedicated backfill job owns this partition.
                    report["awaiting_backfill"] += 1
                    full_pass = False
                    continue
                elif resume_after is not None and _parse(wm_raw) >= resume_after:
                    # Done by an earlier attempt of this same job.
                    report["partitions_resumed"] += 1
                    ok += 1
                    continue
                else:
                    since = _parse(wm_raw) - CLOCK_SKEW_OVERLAP
                first_mail_floor_key = None
                if origin == "email":
                    floor_key = f"mail_floor:{person.employee_id}:{person.backfill_days}"
                    saved_floor = state["cursor"].get(floor_key)
                    if history_days is not None:
                        person = replace(person, mail_floor=since)
                    elif saved_floor is not None:
                        person = replace(person, mail_floor=_parse(saved_floor))
                    elif mode == "backfill" and person.backfill_done_at is None:
                        person = replace(person, mail_floor=since)
                        first_mail_floor_key = floor_key
                try:
                    res = FETCHERS[origin](conn, person, since)
                    if first_mail_floor_key is not None:
                        # Save with the email results, even if another origin fails.
                        conn.execute(
                            "UPDATE cmap.connector_state SET cursor = cursor || "
                            "jsonb_build_object(%(key)s::text, %(floor)s::text) "
                            "WHERE origin = 'email' AND NOT (cursor ? %(key)s::text)",
                            {"key": first_mail_floor_key, "floor": _iso(since)},
                        )
                    conn.commit()
                except Exception as exc:  # noqa: BLE001 - one partition never stops others
                    conn.rollback()
                    mail_failure_recorded = True
                    if origin == "email" and person.email:
                        mail_failure_recorded = _record_mail_failure(conn, person, exc)
                    _auth_alert(conn, origin, person, exc, wm_raw)
                    conn.commit()
                    # A known mailbox's 404 must leave requested history pending
                    # for retry, even when its delta checkpoint is unchanged.
                    retry_mail = origin == "email" and mode == "backfill" and wm_raw is not None
                    if no_account(exc) and mail_failure_recorded and not retry_mail:
                        logger.info("intake_collect %s partition: no account", origin)
                        report["partitions_no_account"] += 1
                        # B1: a mailbox error never advances its watermark, so
                        # mail from the outage is read when it returns (#768:
                        # advancing here skipped it for good). The mailbox shows
                        # as denied in mailbox_freshness with its last-good time.
                        if origin == "email":
                            # Without a first watermark only a backfill can retry.
                            backfill_complete = False
                        elif not _try_advance_partition(
                            conn, origin, person.employee_id, now, report
                        ):
                            watermark_deferred = True
                            continue
                        no_acct += 1
                        continue
                    status, error = classify_error(exc)
                    logger.warning(
                        "intake_collect %s partition failed: %s", origin, error
                    )
                    failed += 1
                    full_pass = False
                    report["failure_reasons"].append(f"{origin} {status} {error}")
                    if (
                        origin == "email"
                        # A query timeout only affects this mailbox.
                        and (mail_failure_recorded or isinstance(exc, psycopg.errors.QueryCanceled))
                        and status not in ("auth_expired", "rate_limited")
                    ):
                        # One mailbox's provider error is that mailbox's (stale in
                        # mailbox_freshness); it never backs off every mailbox
                        # (#768 B1, 2026-12-14: one mailbox's HTTP 500 stopped all).
                        mailbox_failure = (status, error)
                        continue
                    _record_failure(conn, origin, status, error)
                    origin_failed = True
                    if status in ("auth_expired", "rate_limited"):
                        break  # the whole origin is unavailable; others still run
                    continue
                report["threads_written"] += res.threads_written
                try:
                    retracted = res.retracted
                    held = time.monotonic()
                    for ext in res.deleted:
                        held = _release_if_held(conn, held)
                        if intake_bridge.available(conn):
                            ops_origin = "teams_chat" if origin == "teams_chat" else "clickup_private_task"
                            intake_bridge.withdraw(conn, ops_origin, ext)
                        if retract_intake_item(conn, origin, ext):
                            retracted += 1
                    conn.commit()
                except Exception as exc:  # noqa: BLE001 - one partition never stops others
                    # Retraction waits on the shared intake lock; a long holder
                    # (ingest, ClickUp projection) can hit the statement timeout
                    # (#768, 2026-12-08). The fetched items are already committed.
                    # Leave this partition's watermark so its deletions are seen
                    # again next delta; every other partition still collects.
                    conn.rollback()
                    logger.warning(
                        "intake_collect %s retraction deferred: %s",
                        origin,
                        type(exc).__name__,
                    )
                    report["retractions_deferred"] += 1
                    full_pass = False
                    backfill_complete = False
                    continue
                report["retracted"] += retracted
                seen |= res.seen
                if not res.complete:
                    full_pass = False
                    backfill_complete = False
                    continue
                if not _try_advance_partition(conn, origin, person.employee_id, now, report):
                    watermark_deferred = True
                    continue
                ok += 1
            report["partitions_ok"] += ok
            report["partitions_failed"] += failed
            if watermark_deferred:
                # Health and refresh writes would hit the same potentially locked row.
                backfill_complete = False
                continue
            if failed:
                backfill_complete = False
                if (
                    mailbox_failure is not None
                    and mode == "delta"
                    and failed + no_acct == len(people)
                    and not origin_failed
                ):
                    # Only a delta pass can establish that every existing mailbox failed.
                    _record_failure(conn, origin, *mailbox_failure)
            # A missing mailbox proves nothing about the others (#1777).
            if (ok or (no_acct and origin != "email")) and not origin_failed:
                _record_success(conn, origin)
                if origin == "clickup" and mode == "delta" and full_pass:
                    try:
                        _clickup_tombstones(conn, seen, report)
                    except Exception as exc:  # noqa: BLE001 - next full pass retries
                        conn.rollback()
                        logger.warning(
                            "intake_collect clickup tombstones deferred: %s",
                            type(exc).__name__,
                        )
                        report["retractions_deferred"] += 1
            _refresh_watermark(conn, origin)
        if mode == "backfill" and history_days is None and backfill_complete:
            # A roster edit during collection may require a different backfill.
            conn.execute(
                "UPDATE cmap.intake_roster SET backfill_done_at = now(), updated_at = now() "
                "WHERE employee_id = %s AND updated_at = %s AND backfill_done_at IS NULL",
                (employee_id, roster[0].updated_at),
            )
            conn.commit()
        if mode == "delta":
            _record_mailbox_stalls(conn, roster, now, int(settings.brain_intake_collect_interval_seconds))
            report["ops_sources"] = _publish_completed_sources(conn)
            report["ops_recall_transcripts"] = _reconcile_recall_transcripts(conn)
        if (
            mode == "delta"
            # Resumed partitions may have committed threads before queuing ingest.
            and (report["threads_written"] or report["partitions_resumed"])
            and settings.brain_intake_enabled
            and settings.brain_intake_max_usd
        ):
            _queue_unscoped_ingest(conn)
            conn.commit()
    if mode == "delta" and settings.brain_intake_enabled:
        # Files run as their own job off the delta lane, so a slow file never holds up mail.
        with get_pool(settings).connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
                "AND payload->>'mode' = 'message_files' AND state IN ('queued', 'running')"
            ).fetchone():
                # insert_job sends non-LANE_KINDS to main, behind map rebuilds.
                conn.execute(
                    "INSERT INTO cmap.job (kind, payload, lane) VALUES ('intake_collect', %s, %s)",
                    (Json({"mode": "message_files"}), INTAKE_BACKFILL_LANE),
                )
                report["files_queued"] = True
            conn.commit()
    return report


FILES_PER_RUN = 100


def run_message_files(
    settings: Settings | None = None,
    *,
    recover_days: int | None = None,
    limit: int = FILES_PER_RUN,
) -> dict[str, Any]:
    """#768 B3: capture files on collected mail and Teams messages (bounded per run).

    ``recover_days`` first flags messages stored before B3 that Graph says carry
    files, for every enabled mailbox, so the sweep recovers them.
    """
    from brain.graph_ms import GraphAuth, item_unreadable
    from brain.intake import message_files

    settings = settings or get_settings()
    report: dict[str, Any] = {}
    try:
        with (
            get_pool(settings).connection() as conn,
            httpx.Client(
                auth=GraphAuth(), timeout=60
            ) as client,
        ):
            if recover_days:
                since = (
                    datetime.now(UTC) - timedelta(days=int(recover_days))
                ).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )  # Graph $filter rejects "+00:00" and microseconds
                flagged = 0
                for person in _roster(conn):
                    if not person.email or "email" not in person.origins:
                        continue
                    try:
                        flagged += message_files.mark_mail_with_files(
                            conn, client, str(person.email), since
                        )
                        conn.commit()
                    except Exception as exc:
                        # One mailbox never stops the rest; an outage does (#1831).
                        if not item_unreadable(exc):
                            raise
                        conn.rollback()
                        logger.warning("message_files recover: %s", type(exc).__name__)
                report["flagged"] = flagged
                report["teams_links_rescan"] = message_files.mark_teams_links(conn)
                conn.commit()
            report.update(message_files.sweep(conn, client, limit=limit))
            if conn.execute(
                "SELECT 1 FROM cmap.connector_state WHERE origin = 'email' "
                "AND NOT (cursor ? 'email_conversation_merge_done')"
            ).fetchone():
                from brain.intake import graph_mail

                merged = graph_mail.merge_split_email_conversations(conn, limit=50)
                report["conversation_merge"] = merged
                if merged["remaining_groups"] == 0:
                    conn.execute(
                        "UPDATE cmap.connector_state "
                        "SET cursor = cursor || '{\"email_conversation_merge_done\": true}'::jsonb "
                        "WHERE origin = 'email'"
                    )
                    conn.commit()
    except Exception as exc:  # noqa: BLE001 - file capture never fails collection
        logger.warning("message_files: deferred (%s)", type(exc).__name__)
        report["deferred"] = type(exc).__name__
    return report


def run_merge_email_conversations(
    settings: Settings | None = None, *, limit: int = 100
) -> dict[str, int]:
    """#768 B3: seed Exchange conversation aliases and merge split email threads."""
    from brain.intake import graph_mail

    settings = settings or get_settings()
    with get_pool(settings).connection() as conn:
        report = graph_mail.merge_split_email_conversations(conn, limit=limit)
        if report["remaining_groups"] == 0:
            conn.execute(
                "UPDATE cmap.connector_state "
                "SET cursor = cursor || '{\"email_conversation_merge_done\": true}'::jsonb "
                "WHERE origin = 'email'"
            )
            conn.commit()
        return report


def run_clickup_workspace(
    settings: Settings, *, limit: int | None = None
) -> dict[str, Any]:
    """Collect every ClickUp task in the workspace, any person, any age (#768).

    Open, closed and archived tasks with all comments. Tasks already stored
    with the same ``date_updated`` are skipped, so the job resumes cheaply.
    ``limit`` ends the run after that many new tasks were stored; the same
    request again takes the next ones, newest first as ClickUp lists them (#2555).
    A task stored before does not count: a protected one (withdrawn, or blanked
    for a credential) never takes the new date and would fill every run (#2565).
    Commits every task. Counts only in the report.
    """
    from brain.intake import clickup, clickup_docs

    if not settings.clickup_api_token:
        raise RuntimeError("CLICKUP_API_TOKEN is not set")
    counts = clickup.Counts()
    written = new = 0
    with get_pool(settings).connection() as conn:
        known = {
            k: v or ""
            for k, v in conn.execute(
                "SELECT thread_key, raw->>'date_updated' FROM cmap.intake_item "
                "WHERE origin = 'clickup' AND external_id LIKE 'task:%%:header'"
            ).fetchall()
        }
        ops_on = intake_bridge.available(conn)
        acls: dict[str, clickup_docs.WorkspaceAcl] = {}
        conn.commit()
        with httpx.Client(
            headers={"Authorization": settings.clickup_api_token}, timeout=60
        ) as c:
            for task, items in clickup.collect_workspace(c, known, counts):
                workspace = str(task.get("team_id") or "")
                if ops_on and workspace and workspace not in acls:
                    acls[workspace] = clickup_docs.resolve_workspace_acl(c, conn, workspace)
                    conn.commit()
                acl = acls.get(workspace)
                clickup.store_task(
                    conn, task, items,
                    ops_allowed=None if acl is None else acl.resolve_task_visibility(task)[0] == "workspace",
                )
                for ext in clickup.gone_comments(
                    conn, str(task["id"]), items, counts
                ):
                    if ops_on:
                        intake_bridge.withdraw(conn, "clickup_private_task", ext)
                    retract_intake_item(conn, "clickup", ext)
                conn.commit()
                written += 1
                new += str(task["id"]) not in known
                if limit is not None and new >= limit:
                    break
    report = {
        "mode": "workspace",
        "tasks_seen": counts.tasks,
        "threads_written": written,
        "new_tasks": new,
        "stopped_at_limit": limit is not None and new >= limit,
        "comment_errors": counts.comment_errors,
    }
    if written and settings.brain_intake_enabled and settings.brain_intake_max_usd:
        with get_pool(settings).connection() as conn:
            _queue_unscoped_ingest(conn)
            conn.commit()
    return report


def run_clickup_paths(settings: Settings) -> dict[str, Any]:
    """Fill each stored ClickUp task's path: rebuilt steps plus ClickUp history (#768)."""
    from brain.intake import clickup_path

    inferred = history = 0
    history_unavailable = None
    with get_pool(settings).connection() as conn:
        rows = conn.execute(
            "SELECT raw FROM cmap.intake_item WHERE origin = 'clickup' "
            "AND external_id LIKE 'task:%%:header'"
        ).fetchall()
        ids = []
        for (raw,) in rows:
            inferred += clickup_path.insert_events(
                conn, clickup_path.inferred_events(raw or {})
            )
            if raw and raw.get("id"):
                ids.append(str(raw["id"]))
        conn.commit()
        if settings.clickup_api_token:
            try:
                with (
                    conn.transaction(),
                    httpx.Client(
                        headers={"Authorization": settings.clickup_api_token},
                        timeout=60,
                    ) as c,
                ):
                    history = clickup_path.insert_events(
                        conn, clickup_path.fetch_history(c, ids)
                    )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (403, 404):
                    raise
                history_unavailable = exc.response.status_code
    return {
        "mode": "clickup_paths",
        "tasks": len(rows),
        "inferred": inferred,
        "history": history,
        "history_unavailable": history_unavailable,
    }


def run_clickup_content(  # noqa: C901 - over the limit before the check existed
    settings: Settings,
    *,
    workspace_id: str | None = None,
    include_docs: bool = True,
    include_files: bool = True,
    include_fields_refresh: bool = True,
    assign_functions: bool = False,
    include_comments: bool = True,
    include_replies: bool = True,
    max_tasks: int | None = None,
    max_attachments: int | None = None,
    task_ids: list[str] | None = None,
    fetch_task_detail: bool = True,
    enqueue_reads: bool = True,
    client: httpx.Client | None = None,
    download_client: httpx.Client | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    """Resumable checkpointed sync for ClickUp Docs, attachments, and typed fields (#768 Step 10)."""
    import hashlib  # noqa: PLC0415
    import json as _json  # noqa: PLC0415
    from contextlib import nullcontext  # noqa: PLC0415

    from brain import function_assign  # noqa: PLC0415
    from brain.intake import clickup, clickup_docs, clickup_files, ingest  # noqa: PLC0415
    from brain.intake.sizing import CLICKUP  # noqa: PLC0415

    needs_clickup_api = bool(include_docs or include_files)
    if needs_clickup_api and client is None and not settings.clickup_api_token:
        raise RuntimeError("CLICKUP_API_TOKEN is not set")

    report: dict[str, Any] = {
        "mode": "clickup_content",
        "workspace_id": workspace_id,
        "docs": {},
        "files_processed": 0,
        "files_created": 0,
        "files_linked_existing": 0,
        "files_unchanged": 0,
        "files_quarantined": 0,
        "files_skipped": 0,
        "files_unlinked": 0,
        "fields_refreshed": 0,
        "fields_unchanged": 0,
        "fields_reingested": 0,
        "functions_assigned": {},
        "status": "healthy",
        "error": None,
    }
    target_task_ids = [str(t).strip() for t in (task_ids or []) if str(t).strip()]
    unassigned_ids: list[str] = []
    pool = get_pool(settings)

    def record_interruption(conn: Any, exc: Exception) -> None:
        status, err = classify_error(exc)
        logger.warning("clickup_content interrupted: %s", err)
        if needs_clickup_api:
            # Work that never contacted ClickUp says nothing about its health (#1117).
            if (
                isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 401
                and intake_bridge.available(conn)
            ):
                intake_bridge.receipt(
                    conn, "connector_auth", f"clickup_content:{workspace_id or 'all'}",
                    "collector_unauthorized",
                )
            _record_failure(conn, "clickup", status, err)
        report["status"] = status
        report["error"] = err
        report["interrupted"] = True

    def count_file(res: dict[str, Any]) -> None:
        report["files_processed"] += 1
        outcome = {
            "created": "files_created",
            "versioned": "files_created",
            "linked_existing": "files_linked_existing",
            "unchanged": "files_unchanged",
            "quarantined": "files_quarantined",
        }.get(str(res.get("status")), "files_skipped")
        report[outcome] += 1

    with pool.connection() as conn:
        state_row = conn.execute(
            "SELECT cursor FROM cmap.connector_state WHERE origin = 'clickup'"
        ).fetchone()
        cursor = dict(state_row[0] or {}) if state_row else {}
        files_cursor = str(cursor.get("clickup_content_files_cursor") or "")

        api_cm = (
            nullcontext(client)
            if (client is not None or not needs_clickup_api)
            else httpx.Client(
                headers={"Authorization": settings.clickup_api_token or ""},
                timeout=60.0,
            )
        )
        dl_cm = (
            nullcontext(download_client or client)
            if (
                download_client is not None
                or client is not None
                or not needs_clickup_api
            )
            else httpx.Client(timeout=120.0)
        )

        with api_cm as cu_cli, dl_cm as dl_cli:
            wid = workspace_id
            try:
                acl = None
                if needs_clickup_api:
                    assert cu_cli is not None
                    if not wid:
                        teams_resp = cu_cli.get(f"{CLICKUP}/team")
                        teams_resp.raise_for_status()
                        teams = teams_resp.json().get("teams") or []
                        if not teams:
                            raise RuntimeError("no_clickup_workspace")
                        wid = str(teams[0]["id"])
                    report["workspace_id"] = wid
                    acl = clickup_docs.resolve_workspace_acl(cu_cli, conn, wid)
                    clickup_docs.remember_spaces(
                        conn, {sid: sp.private for sid, sp in acl.spaces.items()}
                    )
                    conn.commit()

                unread: dict[str, Exception] = {}
                list_errors = None
                media_links: list[dict[str, Any]] = []
                if include_docs:
                    assert cu_cli is not None and wid is not None
                    doc_stats = clickup_docs.sync_workspace_docs(
                        conn, cu_cli, wid, enqueue_reads=enqueue_reads, unread=unread
                    )
                    media_links = list(doc_stats.pop("media_links", []))
                    list_errors = doc_stats.pop("list_meta").get("error_details")
                    report["docs"] = doc_stats

                if include_files:
                    assert (
                        cu_cli is not None
                        and dl_cli is not None
                        and wid is not None
                        and acl is not None
                    )
                    if target_task_ids:
                        sql = (
                            "SELECT thread_key, raw FROM cmap.intake_item "
                            "WHERE origin = 'clickup' AND external_id LIKE 'task:%%:header' "
                            "AND retracted_at IS NULL AND thread_key = ANY(%s) "
                            "ORDER BY thread_key" + (" LIMIT %s" if max_tasks else "")
                        )
                        params: list[Any] = [target_task_ids]
                    else:
                        sql = (
                            "SELECT thread_key, raw FROM cmap.intake_item "
                            "WHERE origin = 'clickup' AND external_id LIKE 'task:%%:header' "
                            "AND retracted_at IS NULL "
                            + ("AND thread_key > %s " if files_cursor else "")
                            + "ORDER BY thread_key"
                            + (" LIMIT %s" if max_tasks else "")
                        )
                        params = []
                        if files_cursor:
                            params.append(files_cursor)
                    if max_tasks:
                        params.append(max_tasks)
                    task_rows = conn.execute(sql, tuple(params)).fetchall()
                    if target_task_ids:
                        # A withdrawn task is not a missing one: never fetch it.
                        withdrawn = {
                            str(r[0])
                            for r in conn.execute(
                                "SELECT thread_key FROM cmap.intake_item "
                                "WHERE origin = 'clickup' AND thread_key = ANY(%s) "
                                "AND external_id LIKE 'task:%%:header' "
                                "AND (retracted_at IS NOT NULL OR suppress_recollect)",
                                (target_task_ids,),
                            ).fetchall()
                        }
                        task_rows = [r for r in task_rows if str(r[0]) not in withdrawn]
                        present = {str(tk) for tk, _ in task_rows} | withdrawn
                        for tid in target_task_ids:
                            if max_tasks and len(task_rows) >= max_tasks:
                                break
                            if tid not in present:
                                task_rows.append((tid, {"id": tid}))
                                present.add(tid)

                    # Doc pictures are few and have no cursor of their own, so they
                    # never use up the limit that tasks advance through.
                    if not target_task_ids and not files_cursor and media_links:
                        for cand in clickup_files.candidates_from_doc_media(
                            wid, media_links
                        ):
                            res = clickup_files.ingest_attachment_candidate(
                                conn,
                                dl_cli,
                                cand,
                                resolver=resolver,
                                enqueue_reads=enqueue_reads,
                            )
                            conn.commit()
                            count_file(res)

                    # Only a complete Docs and media pass can postpone the daily run.
                    if (
                        include_docs and not target_task_ids and not files_cursor
                        and not unread and not list_errors
                    ):
                        conn.execute(
                            "UPDATE cmap.connector_state SET cursor = cursor || "
                            "jsonb_build_object('clickup_content_docs_at', %s::text), updated_at = now() "
                            "WHERE origin = 'clickup'",
                            (_iso(datetime.now(UTC)),),
                        )
                        conn.commit()

                    task_files = 0
                    reached_end = max_tasks is None or len(task_rows) < max_tasks
                    for tkey, raw in task_rows:
                        # Stop only between tasks: the saved position says every
                        # file of the task before it was handled.
                        if max_attachments is not None and task_files >= max_attachments:
                            reached_end = False
                            break
                        task_obj = dict(raw or {})
                        if "id" not in task_obj:
                            task_obj["id"] = tkey
                        scan: dict[str, Any] = {}
                        cands = clickup_files.discover_task_attachments(
                            cu_cli,
                            wid,
                            task_obj,
                            acl=acl,
                            include_comments=include_comments,
                            include_replies=include_replies,
                            fetch_task_detail=fetch_task_detail,
                            scan=scan,
                        )
                        if scan["denied"]:
                            if not clickup_files.workspace_readable(cu_cli, wid):
                                raise RuntimeError(
                                    "ClickUp refused the workspace, not one task"
                                )
                            report["files_unlinked"] += (
                                clickup_files.reconcile_file_links(
                                    conn,
                                    wid,
                                    seen=set(),
                                    task_id=str(tkey),
                                    denied_reason=f"http_{scan['denied']}_denied",
                                )
                            )
                        for cand in cands:
                            res = clickup_files.ingest_attachment_candidate(
                                conn,
                                dl_cli,
                                cand,
                                refresh_url=lambda _url, cand=cand: (
                                    clickup_files.refresh_attachment_url(cu_cli, cand)
                                ),
                                resolver=resolver,
                                enqueue_reads=enqueue_reads,
                            )
                            conn.commit()
                            task_files += 1
                            count_file(res)
                        if scan["complete"]:
                            report["files_unlinked"] += (
                                clickup_files.reconcile_file_links(
                                    conn,
                                    wid,
                                    seen={
                                        (c.surface, c.parent_id, c.provider_id)
                                        for c in cands
                                    },
                                    task_id=str(tkey),
                                )
                            )
                        conn.commit()
                        if not target_task_ids:
                            conn.execute(
                                "UPDATE cmap.connector_state SET cursor = cursor || "
                                "jsonb_build_object('clickup_content_files_cursor', %s::text), "
                                "updated_at = now() WHERE origin = 'clickup'",
                                (str(tkey),),
                            )
                            conn.commit()

                    # The sweep reached the last task: the next run starts over, so
                    # changes to earlier tasks are seen again.
                    if not target_task_ids and reached_end:
                        conn.execute(
                            "UPDATE cmap.connector_state SET cursor = cursor - 'clickup_content_files_cursor', "
                            "updated_at = now() WHERE origin = 'clickup'"
                        )
                        conn.commit()

                if include_fields_refresh:
                    field_sql = (
                        "SELECT id, thread_key, body_text, raw FROM cmap.intake_item "
                        "WHERE origin = 'clickup' AND external_id LIKE 'task:%%:header' "
                        "AND retracted_at IS NULL AND raw ? 'custom_fields' "
                        "AND jsonb_array_length(COALESCE(raw->'custom_fields', '[]'::jsonb)) > 0 "
                        + ("AND thread_key = ANY(%s) " if target_task_ids else "")
                        + "ORDER BY thread_key"
                    )
                    field_params: tuple[Any, ...] = (
                        (target_task_ids,) if target_task_ids else ()
                    )
                    field_rows = conn.execute(field_sql, field_params).fetchall()
                    for item_id, tkey, old_body, raw in field_rows:
                        new_body = clickup.header_text(raw or {})
                        if _json.dumps(old_body or "") == _json.dumps(new_body):
                            report["fields_unchanged"] += 1
                            continue
                        new_hash = hashlib.sha256(new_body.encode("utf-8")).hexdigest()
                        conn.execute(
                            "UPDATE cmap.intake_item SET body_text = %s, content_hash = %s "
                            "WHERE id = %s",
                            (new_body, new_hash, item_id),
                        )
                        conn.execute(
                            "UPDATE cmap.intake_thread SET verdict = 'pending', updated_at = now() "
                            "WHERE origin = 'clickup' AND thread_key = %s "
                            # A targeted refresh versions kept threads below.
                            "AND ((verdict = 'kept' AND NOT %s) "
                            "OR (verdict = 'dropped' AND gate_scores->>'rule' = 'too_short'))",
                            (str(tkey), bool(target_task_ids)),
                        )
                        report["fields_refreshed"] += 1
                    if not target_task_ids:
                        conn.execute(
                            "UPDATE cmap.connector_state SET cursor = cursor || "
                            "jsonb_build_object('clickup_content_fields_version', 'v2'), "
                            "updated_at = now() WHERE origin = 'clickup'"
                        )
                    conn.commit()
                    intake_on = (
                        settings.brain_intake_enabled and settings.brain_intake_max_usd
                    )
                    if target_task_ids and intake_on:
                        # Only a kept thread with a source: its verdict and its
                        # audience are known. Ordinary intake judges the rest (#1117).
                        budget = ingest.RunBudget(ingest.intake_spend_cap(settings))
                        thread_rows = conn.execute(
                            "SELECT t.thread_key, t.title, t.tier, "
                            "s.visibility_scope, s.allowed_employee_ids, "
                            "s.quarantine_reason "
                            "FROM cmap.intake_thread t "
                            "JOIN cmap.source s ON s.id = t.source_id "
                            "WHERE t.origin = 'clickup' AND t.thread_key = ANY(%s) "
                            "AND t.verdict = 'kept' ORDER BY t.thread_key",
                            (target_task_ids,),
                        ).fetchall()
                        now_utc = datetime.now(UTC)
                        for (
                            tkey,
                            ttitle,
                            ttier,
                            vis_scope,
                            allowed_ids,
                            q_reason,
                        ) in thread_rows:
                            rate = ingest.estimated_usd_per_thread_passage(settings, ttier)
                            outcome, _passages = ingest.ingest_thread(
                                conn,
                                "clickup",
                                str(tkey),
                                ttitle,
                                now_utc,
                                tier=ttier,
                                can_afford=lambda p, rate=rate: budget.try_charge(p * rate),
                                visibility_scope=str(vis_scope),
                                allowed_employee_ids=[
                                    str(u) for u in (allowed_ids or [])
                                ],
                                quarantine_reason=q_reason,
                            )
                            if outcome == "capped":
                                report["stopped_at_cap"] = True
                                break
                            if outcome in ("created", "versioned"):
                                sid_row = conn.execute(
                                    "SELECT source_id::text FROM cmap.intake_thread "
                                    "WHERE origin = 'clickup' AND thread_key = %s",
                                    (tkey,),
                                ).fetchone()
                                if sid_row and sid_row[0]:
                                    if enqueue_reads and vis_scope != "quarantined":
                                        insert_job(
                                            conn,
                                            "read_source",
                                            {"source_id": sid_row[0]},
                                            MAIN_LANE,
                                        )
                                    report["fields_reingested"] += 1
                            conn.commit()
                    elif report["fields_refreshed"] > 0 and intake_on:
                        _queue_unscoped_ingest(conn)
                        conn.commit()

                if assign_functions:
                    unassigned_rows = conn.execute(
                        "SELECT DISTINCT ci.source_id::text "
                        "FROM cmap.clickup_content_item ci "
                        "JOIN cmap.chunk c ON c.source_id = ci.source_id "
                        "WHERE ci.status = 'ready' AND ci.source_id IS NOT NULL "
                        "AND (%(wid)s::text IS NULL OR ci.workspace_id = %(wid)s) "
                        "AND (%(tasks)s::text[] IS NULL OR "
                        "  ci.locator_meta->>'task_id' = ANY(%(tasks)s)) "
                        "AND NOT EXISTS ("
                        "  SELECT 1 FROM cmap.chunk_function cf WHERE cf.chunk_id = c.id"
                        ") ORDER BY 1",
                        {"wid": workspace_id, "tasks": target_task_ids or None},
                    ).fetchall()
                    unassigned_ids = [str(r[0]) for r in unassigned_rows if r and r[0]]
                    if target_task_ids:
                        # Targeted task threads (e.g. re-versioned with v2 fields)
                        # whose chunks were never tagged stay invisible to routed
                        # answers; tag them without re-reading (#768 Track C).
                        thread_rows = conn.execute(
                            "SELECT DISTINCT s.id::text FROM cmap.intake_thread t "
                            "JOIN cmap.source s ON s.id = t.source_id "
                            "AND s.retracted_at IS NULL "
                            "JOIN cmap.chunk c ON c.source_id = s.id "
                            "WHERE t.origin = 'clickup' AND t.thread_key = ANY(%s) "
                            "AND NOT EXISTS ("
                            "  SELECT 1 FROM cmap.chunk_function cf WHERE cf.chunk_id = c.id"
                            ") ORDER BY 1",
                            (target_task_ids,),
                        ).fetchall()
                        unassigned_ids = sorted(
                            set(unassigned_ids) | {str(r[0]) for r in thread_rows}
                        )
                    if not unassigned_ids:
                        report["functions_assigned"] = {"classified": 0, "sources": 0}

                # Report incomplete Docs without backing off unrelated tasks.
                if unread or list_errors:
                    error = "ClickUp refused part of the list of Docs"
                    if unread:
                        exc = next(iter(unread.values()))
                        status, error = classify_error(exc)
                        if status in ("auth_expired", "rate_limited"):
                            raise exc
                    report.update(interrupted=True, status="degraded", error=error)
                elif needs_clickup_api:
                    _record_success(conn, "clickup")
            except Exception as exc:  # noqa: BLE001 - preserve committed progress and cursor
                conn.rollback()
                record_interruption(conn, exc)
                report["resumed_from"] = files_cursor
                return report

    report["resumed_from"] = files_cursor
    # Return the intake connection before the classifier waits on the model.
    if unassigned_ids:
        try:
            report["functions_assigned"] = function_assign.assign_sources_functions(
                unassigned_ids, settings=settings
            )
        except Exception as exc:  # noqa: BLE001 - the model's failure, not ClickUp's
            report["status"], report["error"] = classify_error(exc)
            logger.warning("clickup_content tagging failed: %s", report["error"])
    return report


# Graph always supplies a provider id, even without an internet message id.
# Screening blanks both fields, and copy tracking survives metadata loss.
_IMPORTED_MAIL_SQL = (
    "i.identity_basis IS NULL AND i.drop_reason IS DISTINCT FROM 'secret' "
    "AND NOT COALESCE(i.raw ?| ARRAY['id', 'internetMessageId'], false) "
    "AND NOT EXISTS (SELECT 1 FROM cmap.mail_occurrence o WHERE o.intake_item_id = i.id)"
)


def requeue_wrongly_quarantined(conn: Any, floor: datetime) -> int:
    """Rebuild email sources hidden as b1_no_mailbox_copy that still have a usable
    copy, or hold mail whose missing copy proves nothing: imported mail (never read
    from a mailbox) and mail from before ``floor``, where the reread began.

    The hidden version stays quarantined; its content hash is set aside so
    re-assembly builds a fresh version from the still-present mail instead of
    matching the hidden one. Returns the threads newly queued.
    """
    sources = conn.execute(
        "WITH wrong AS (SELECT DISTINCT s.id FROM cmap.source s "
        "JOIN cmap.intake_thread t ON t.source_id = s.id AND t.origin = 'email' "
        "JOIN cmap.intake_item i ON i.origin = 'email' AND i.thread_key = t.thread_key "
        "WHERE s.quarantine_reason = 'b1_no_mailbox_copy' AND i.retracted_at IS NULL "
        "AND (EXISTS (SELECT 1 FROM cmap.mail_occurrence o "
        "  LEFT JOIN cmap.mailbox_freshness f USING (tenant_id, mailbox) "
        "  WHERE o.intake_item_id = i.id AND o.removed_at IS NULL "
        "  AND COALESCE(f.state, 'fresh') <> 'denied') "
        # Imported mail (not read from a mailbox) never has a copy to check.
        f"  OR ({_IMPORTED_MAIL_SQL}) "
        "  OR (i.sent_at < %s AND NOT EXISTS (SELECT 1 FROM cmap.mail_occurrence o "
        "    WHERE o.intake_item_id = i.id)))) "
        "UPDATE cmap.source s SET sha256 = s.sha256 || ':b1-set-aside', "
        "quarantine_reason = 'b1_no_mailbox_copy_superseded' FROM wrong "
        "WHERE s.id = wrong.id RETURNING s.id",
        (floor,),
    ).fetchall()
    keys = conn.execute(
        "SELECT DISTINCT t.thread_key FROM cmap.source s "
        "JOIN cmap.intake_thread t ON t.source_id = s.id AND t.origin = 'email' "
        "JOIN cmap.intake_item i ON i.origin = 'email' AND i.thread_key = t.thread_key "
        "WHERE s.id = ANY(%s::uuid[]) AND i.retracted_at IS NULL",
        ([r[0] for r in sources],),
    ).fetchall()
    return sum(queue_thread_reassembly(conn, "email", key) for (key,) in keys)


def rebuild_lookalike_retractions(conn: Any, limit: int = 200) -> dict[str, int]:
    """Rebuild kept email threads hidden only because another thread was withdrawn (#2030).

    One-time repair, queued by hand. A thread qualifies when its source was retracted
    in the same transaction as a source it was merely guessed to resemble, and none of
    its own messages was ever withdrawn, dropped or held for review. The hidden version
    keeps its retraction; its
    content hash is set aside so ordinary intake, with its gate, cap and mailbox checks,
    builds a new one from the live messages.
    """
    rows = conn.execute(
        "WITH hidden AS (SELECT s.id FROM cmap.source s "
        "WHERE s.origin = 'email' AND s.retracted_at IS NOT NULL "
        "AND s.quarantine_reason IS NULL AND s.visibility_scope = 'workspace' "
        "AND s.sha256 NOT LIKE '%%:look-alike-set-aside' "
        "AND EXISTS (SELECT 1 FROM cmap.source_version v "
        "  JOIN cmap.source n ON n.id = v.source_id WHERE v.supersedes_source_id = s.id "
        "  AND v.origin = 'auto_similarity' AND v.decided_at IS NULL "
        "  AND n.retracted_at = s.retracted_at) "
        "AND EXISTS (SELECT 1 FROM cmap.intake_thread t JOIN cmap.intake_item i "
        "  ON i.origin = t.origin AND i.thread_key = t.thread_key "
        "  WHERE t.source_id = s.id AND t.origin = 'email' AND t.verdict = 'kept' "
        "  AND i.retracted_at IS NULL AND i.drop_reason IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.intake_thread t JOIN cmap.intake_item i "
        "  ON i.origin = t.origin AND i.thread_key = t.thread_key "
        "  WHERE t.source_id = s.id AND (i.retracted_at IS NOT NULL "
        "  OR i.drop_reason IS NOT NULL OR i.restricted_review)) "
        "ORDER BY s.id LIMIT %s) "
        "UPDATE cmap.source s SET sha256 = s.sha256 || ':look-alike-set-aside' "
        "FROM hidden WHERE s.id = hidden.id RETURNING s.id",
        (limit,),
    ).fetchall()
    keys = conn.execute(
        "SELECT thread_key FROM cmap.intake_thread WHERE origin = 'email' "
        "AND verdict = 'kept' AND source_id = ANY(%s::uuid[])",
        ([r[0] for r in rows],),
    ).fetchall()
    queued = sum(queue_thread_reassembly(conn, "email", key) for (key,) in keys)
    return {"sources": len(rows), "queued": queued}


def restore_false_withdrawals(conn: Any) -> int:
    """Clear withdrawals the source disproves (auditor finding, #768 B1).

    Restores an email item only with fresh source proof: a copy re-observed
    present (not junk/deleted, rights not denied) by the re-read. Never
    restores mandatory erasures, credential drops, or threads whose source an
    admin hard-deleted (no source left). Re-assembles each thread.
    """
    rows = conn.execute(
        "UPDATE cmap.intake_item i SET retracted_at = NULL, suppress_recollect = false, "
        "withdrawal_reason = NULL, withdrawal_scope = NULL, withdrawal_origin = NULL, "
        "withdrawal_evidence = jsonb_build_object('restored_retractions', "
        "COALESCE(i.withdrawal_evidence->'restored_retractions', '[]'::jsonb) "
        "|| jsonb_build_array(i.retracted_at), 'proof', 'copy_reobserved_present', "
        "'prior_reason', i.withdrawal_reason) "
        "FROM cmap.intake_thread t WHERE t.origin = i.origin AND t.thread_key = i.thread_key "
        "AND t.source_id IS NOT NULL AND i.origin = 'email' AND i.retracted_at IS NOT NULL "
        "AND i.drop_reason IS NULL "
        "AND COALESCE(i.withdrawal_reason, 'unknown_legacy') IN "
        "('unknown_legacy', 'folder_removal', 'last_copy') "
        "AND EXISTS (SELECT 1 FROM cmap.mail_occurrence o "
        "  LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = o.tenant_id "
        "  AND f.mailbox = o.mailbox WHERE o.intake_item_id = i.id "
        "  AND o.removed_at IS NULL AND o.folder_state = 'present' "
        "  AND o.last_verified_at > i.retracted_at "
        "  AND COALESCE(f.state, 'fresh') <> 'denied') "
        "RETURNING i.thread_key"
    ).fetchall()
    for key in sorted({r[0] for r in rows}):
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'intake_ingest', %s "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'intake_ingest' "
            "AND state = 'queued' AND payload->>'thread_prefix' = %s "
            "AND payload->>'origin' = 'email')",
            (Json({"origin": "email", "thread_prefix": key}), key),
        )
    return len(rows)


# Mailboxes whose provider paging runs ahead in parallel during the re-read.
REREAD_WORKERS = 4


def run_mail_reread(settings: Settings | None = None) -> dict[str, Any]:
    """B1 one-time re-read (#768): record which mailboxes hold each message.

    Re-enumerates every roster mailbox over its backfill window under current
    permissions, recording copies; per-mailbox progress is committed so a
    restart resumes. Once all inventories succeed, remove missing tracked copies
    and withdraw unheld legacy messages inside the common re-read window.
    Counts only; no content.
    """
    from brain.intake import mail_copies
    from brain.intake.retract import quarantine_or_revoke_source, thread_source_ids

    report: dict[str, Any] = {
        "mailboxes": 0,
        "failed": 0,
        "skipped_done": 0,
        "quarantined": 0,
    }
    floor: datetime | None = None
    with get_pool(settings).connection() as conn:
        state = _states(conn).get("email")
        if state is None:
            return {**report, "skipped": "unconfigured"}
        now = datetime.now(UTC)
        if reason := _collectable(state, now):
            return {**report, "skipped": reason}
        cursor = state["cursor"]
        done = set()
        started_at = now
        if cursor.get("b1_reread_started_at"):
            started_at = datetime.fromisoformat(cursor["b1_reread_started_at"])
            done = set(cursor.get("b1_reread_done") or [])
        else:
            conn.execute(
                "UPDATE cmap.connector_state SET cursor = cursor || "
                "jsonb_build_object('b1_reread_started_at', %s::text, "
                "'b1_reread_done', '[]'::jsonb) WHERE origin = 'email'",
                (started_at.isoformat(),),
            )
            conn.commit()
        todo: deque[tuple[Person, datetime]] = deque()
        mailboxes: list[str] = []
        for person in _roster(conn):
            if "email" not in person.origins or not person.email:
                continue
            mailboxes.append(person.email)
            since = started_at - timedelta(days=person.backfill_days)
            floor = since if floor is None or since > floor else floor
            if person.employee_id in done:
                report["skipped_done"] += 1
                continue
            todo.append((person, since))

        # Graph paging dominates and is throttled per mailbox, so several
        # mailboxes are read ahead in threads; every database read and write
        # stays on this one connection, one mailbox at a time.
        def read_ahead(
            pool: ThreadPoolExecutor, person: Person, since: datetime
        ) -> Future:
            mailbox = str(person.email)
            baseline = _mail_baseline(conn, mailbox)
            conn.commit()
            return pool.submit(
                lambda: (baseline, _read_mail(mailbox, since, baseline[0], since))
            )

        with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=REREAD_WORKERS) as pool:
            ahead: dict[Future, tuple[Person, datetime]] = {}
            while todo or ahead:
                try:
                    if todo and len(ahead) < REREAD_WORKERS:
                        person, since = todo.popleft()
                        ahead[read_ahead(pool, person, since)] = (person, since)
                        continue
                    # A slow mailbox must not hold up another's access denial.
                    future = next(as_completed(ahead))
                    person, since = ahead.pop(future)
                    prefetched = future.result()
                    _fetch_mail(conn, person, since, prefetched=prefetched)
                    if prefetched[1][2].skipped.get("catch_up_deferred"):
                        # Unread mail would look absent below: read this
                        # mailbox again before anything is withdrawn (#2072).
                        conn.commit()
                        report["failed"] += 1
                        continue
                    conn.execute(
                        "UPDATE cmap.connector_state SET cursor = jsonb_set(cursor, "
                        "'{b1_reread_done}', COALESCE(cursor->'b1_reread_done', '[]'::jsonb) "
                        "|| to_jsonb(%s::text)) WHERE origin = 'email'",
                        (person.employee_id,),
                    )
                    conn.commit()
                    report["mailboxes"] += 1
                except Exception as exc:  # noqa: BLE001 - one mailbox never stops the rest
                    conn.rollback()
                    _record_mail_failure(conn, person, exc)
                    report["failed"] += 1
        if report["failed"]:
            raise RuntimeError(
                f"Mail reread incomplete: {report['failed']} mailbox failure(s)"
            )
        if floor is None:
            return report
        lock_intake_source_changes(conn)
        # Only compare copies from mailboxes this pass successfully inventoried.
        # A normal collection after a checkpoint can refresh a surviving copy.
        tenant = os.environ.get("AZURE_TENANT_ID") or "default"
        missing = conn.execute(
            "SELECT o.mailbox, o.provider_id FROM cmap.mail_occurrence o "
            "JOIN cmap.mailbox_freshness f USING (tenant_id, mailbox) "
            "WHERE o.tenant_id = %s AND o.mailbox = ANY(%s) AND o.removed_at IS NULL "
            "AND f.last_verified_at >= %s AND o.last_verified_at < f.last_verified_at",
            (tenant, mailboxes, started_at),
        ).fetchall()
        for mailbox, provider_id in missing:
            mail_copies.remove_occurrence(
                conn,
                tenant,
                mailbox,
                provider_id,
                reason="folder_removal",
                evidence={"proof": "absent_from_mailbox_inventory"},
            )
        report["restored"] = restore_false_withdrawals(conn)
        # Judged per source over ALL its thread rows (#768 B1 fix): a source is
        # quarantined only when it has in-window mail and no row anywhere keeps
        # a live copy or pre-window history. Per-row judging hid sources whose
        # other thread rows still had live copies.
        report["requeued_wrongly_quarantined"] = requeue_wrongly_quarantined(
            conn, floor
        )
        # Legacy mail has no mailbox attribution. An unread departed mailbox
        # could have held the only copy, so absence cannot justify quarantine.
        if conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.intake_roster r "
            "JOIN public.employees e ON e.id = r.employee_id "
            "JOIN cmap.connector_state cs ON cs.origin = 'email' "
            "WHERE r.active AND 'email' = ANY(r.origins) AND r.email <> '' "
            "AND e.disabled_at IS NOT NULL "
            "AND NOT COALESCE(cs.cursor->'b1_reread_done', '[]'::jsonb) ? r.employee_id::text)"
        ).fetchone()[0]:
            report["quarantine"] = "skipped_unread_departed_mailbox"
            return report
        # One-time job: the per-source judgment reads every email thread.
        conn.execute("SET LOCAL statement_timeout = '10min'")
        rows = conn.execute(
            "SELECT t0.thread_key FROM cmap.source s JOIN cmap.intake_thread t0 "
            "ON t0.source_id = s.id AND t0.origin = 'email' "
            "WHERE s.retracted_at IS NULL AND s.visibility_scope <> 'quarantined' "
            "AND EXISTS (SELECT 1 FROM cmap.intake_thread t JOIN cmap.intake_item i "
            "  ON i.origin = t.origin AND i.thread_key = t.thread_key "
            "  WHERE t.source_id = s.id AND t.origin = 'email' AND i.sent_at >= %s) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.intake_thread t JOIN cmap.intake_item i "
            "  ON i.origin = t.origin AND i.thread_key = t.thread_key "
            "  WHERE t.source_id = s.id AND t.origin = 'email' "
            "  AND i.retracted_at IS NULL "
            f"  AND (i.sent_at < %s OR ({_IMPORTED_MAIL_SQL}) "
            "  OR EXISTS (SELECT 1 FROM cmap.mail_occurrence o "
            "  LEFT JOIN cmap.mailbox_freshness f USING (tenant_id, mailbox) "
            "  WHERE o.intake_item_id = i.id AND o.removed_at IS NULL "
            "  AND COALESCE(f.state, 'fresh') <> 'denied')))",
            (floor, floor),
        ).fetchall()
        source_ids = {
            source_id
            for (thread_key,) in rows
            for source_id in thread_source_ids(conn, "email", thread_key)
        }
        unheld = conn.execute(
            "SELECT i.id::text FROM cmap.intake_item i "
            "WHERE i.origin = 'email' AND i.retracted_at IS NULL AND i.sent_at >= %s "
            "AND i.raw ? 'internetMessageId' "
            "AND NOT EXISTS (SELECT 1 FROM cmap.mail_occurrence o "
            "  LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = o.tenant_id "
            "  AND f.mailbox = o.mailbox WHERE o.intake_item_id = i.id "
            "  AND o.removed_at IS NULL AND COALESCE(f.state, 'fresh') <> 'denied')",
            (floor,),
        ).fetchall()
        if unheld:
            mail_copies.invalidate_items_sources(
                conn, [item_id for (item_id,) in unheld], explicit_revocation=False
            )
        for (item_id,) in unheld:
            mail_copies._withdraw(
                conn,
                item_id,
                "last_copy",
                "mail_reread",
                {"proof": "absent_from_mailbox_inventory"},
            )
        for source_id in sorted(source_ids):
            quarantine_or_revoke_source(conn, source_id, "b1_no_mailbox_copy")
            report["quarantined"] += 1
        conn.commit()
    return report


def run_mail_body_backfill(settings: Settings | None = None) -> dict[str, Any]:
    """B2 (#768): one bounded, checkpointed pass adding full bodies to old mail."""
    from brain.graph_ms import GRAPH, GraphAuth, item_unreadable
    from brain.intake import graph_mail, mail_copies

    with (
        get_pool(settings).connection() as conn,
        httpx.Client(
            auth=GraphAuth(),
            headers=graph_mail.TEXT_BODY,
            timeout=60,
        ) as client,
    ):

        def fetch(mailbox: str, provider_id: str) -> dict[str, Any] | None:
            try:
                return graph_mail._fetch_one(
                    client, f"{GRAPH}/users/{mailbox}/messages", provider_id
                )
            except Exception as exc:
                # An unreadable copy is counted. An outage stops the pass, so
                # its checkpoint never moves past mail nobody read (#1831).
                if not item_unreadable(exc):
                    raise
                return None

        report = mail_copies.backfill_bodies(conn, fetch)
    if not report["done"]:
        with get_pool(settings).connection() as conn:
            # insert_job sends non-LANE_KINDS to main, behind map rebuilds.
            conn.execute(
                "INSERT INTO cmap.job (kind, payload, lane) "
                "VALUES ('intake_collect', %s, %s)",
                (Json({"mode": "mail_body_backfill"}), INTAKE_BACKFILL_LANE),
            )
            conn.commit()
    return report


def _pass_started(job: dict[str, Any]) -> datetime | None:
    """When this delta job's first attempt began, stored once in its payload."""
    payload = job.get("payload") or {}
    if payload.get("pass_started"):
        return _parse(payload["pass_started"])
    if not job.get("id"):
        return None
    started = datetime.now(UTC)
    with get_pool(get_settings()).connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET payload = payload || jsonb_build_object('pass_started', %s::text) "
            "WHERE id = %s::uuid AND NOT payload ? 'pass_started'",
            (_iso(started), str(job["id"])),
        )
        conn.commit()
    return started


def handle_intake_collect(job: dict[str, Any]) -> None:
    payload = job.get("payload") or {}
    if payload.get("mode") == "mail_body_backfill":
        logger.info("intake_collect: %s", run_mail_body_backfill(get_settings()))
        return
    if payload.get("mode") == "mail_reread":
        logger.info("intake_collect: %s", run_mail_reread(get_settings()))
        return
    if payload.get("mode") == "rebuild_lookalike_retractions":
        with get_pool(get_settings()).connection() as conn:
            report = rebuild_lookalike_retractions(conn, int(payload.get("limit") or 200))
            conn.commit()
        logger.info("intake_collect: %s", report)
        return
    if payload.get("mode") == "clickup_restore_archived":
        from brain.intake.clickup_restore import run as restore_archived

        report = restore_archived(get_settings(), int(payload.get("limit") or 200))
        logger.info("intake_collect: %s", report)
        return
    if payload.get("mode") == "clickup_replies":
        from brain.intake.clickup_replies import run as read_replies

        report = read_replies(
            get_settings(), task_ids=payload.get("task_ids"), limit=payload.get("limit")
        )
        logger.info("intake_collect: %s", report)
        return
    if payload.get("mode") == "clickup_process":
        from brain.intake.clickup_projection import run as project_clickup

        logger.info("intake_collect: %s", project_clickup(get_settings()))
        return
    if payload.get("mode") == "clickup_process_tasks":
        from brain.intake.clickup_projection import run as project_clickup

        ids = payload.get("task_ids") or []
        logger.info("intake_collect: %s", project_clickup(get_settings(), ids))
        return
    if payload.get("mode") == "message_files":
        logger.info(
            "intake_collect: %s",
            run_message_files(
                get_settings(),
                recover_days=payload.get("recover_days"),
                limit=int(payload.get("limit") or FILES_PER_RUN),
            ),
        )
        return
    if payload.get("mode") == "file_access_check":
        # Count only (#2080): nothing queues this by itself and it changes no file.
        from brain.graph_ms import GraphAuth
        from brain.intake.message_files import count_file_access

        with httpx.Client(auth=GraphAuth(), timeout=30) as client:
            report = count_file_access(
                get_pool(get_settings()), client, limit=int(payload.get("limit") or 200)
            )
        logger.info("intake_collect: %s", report)
        return
    if payload.get("mode") in (
        "held_copy_release", "withdrawn_copy_release", "restore_undo",
        "missing_copy_lookup", "private_mark_count",
    ):
        # #2271: nothing queues these by itself, and they only count unless told to act.
        from brain.graph_ms import GraphAuth
        from brain.intake import held_copies

        mode = payload["mode"]
        act = payload.get("act") is True
        kw: dict[str, Any] = {"after": payload.get("after")}
        if payload.get("limit"):
            kw["limit"] = int(payload["limit"])
        skip = payload.get("skip") or []
        pool = get_pool(get_settings())
        with httpx.Client(auth=GraphAuth(), timeout=30) as client:
            if mode == "restore_undo":
                report = held_copies.undo_release(pool, act=act, ids=payload.get("ids"), **kw)
            elif mode == "missing_copy_lookup":
                report = held_copies.find_missing_copies(pool, client, skip=skip, **kw)
            elif mode == "private_mark_count":
                report = held_copies.count_marked_mail(pool, client)
            else:
                report = held_copies.release_held_copies(
                    pool, client, withdrawn=mode == "withdrawn_copy_release",
                    act=act, skip=skip, ids=payload.get("ids"), **kw,
                )
        logger.info("intake_collect: %s", report)
        return
    if payload.get("mode") == "numbers_back":
        # #520: nothing queues this by itself, and it only counts unless told to act.
        from brain.graph_ms import GraphAuth
        from brain.intake.numbers_back import put_numbers_back

        with httpx.Client(auth=GraphAuth(), timeout=30) as client:
            report = put_numbers_back(
                get_pool(get_settings()), client,
                ids=payload.get("ids") or [], act=payload.get("act") is True,
            )
        logger.info("intake_collect: %s", report)
        return
    if payload.get("mode") == "merge_email_conversations":
        logger.info(
            "intake_collect: %s",
            run_merge_email_conversations(
                get_settings(),
                limit=int(payload.get("limit") or 100),
            ),
        )
        return
    if payload.get("mode") == "clickup_paths":
        logger.info("intake_collect: %s", run_clickup_paths(get_settings()))
        return
    if payload.get("mode") == "clickup_workspace":
        logger.info(
            "intake_collect: %s",
            run_clickup_workspace(get_settings(), limit=payload.get("limit")),
        )
        return
    if payload.get("mode") == "clickup_docs":
        logger.info("intake_collect: %s", clickup_docs_daily.run(get_settings()))
        return
    if payload.get("mode") == "clickup_content":
        kw: dict[str, Any] = {}
        for k in (
            "workspace_id",
            "include_docs",
            "include_files",
            "include_fields_refresh",
            "assign_functions",
            "max_tasks",
            "max_attachments",
            "task_ids",
        ):
            if k in payload:
                kw[k] = payload[k]
        report = run_clickup_content(get_settings(), **kw)
        logger.info("intake_collect: %s", report)
        if report.get("interrupted"):
            # Fail the job so the worker retries it from the saved position.
            raise RuntimeError(f"clickup_content interrupted: {report['error']}")
        return
    history = payload.get("history_days")
    mode = payload.get("mode") or "delta"
    resume_after = _pass_started(job) if mode == "delta" else None
    report = run_collect(
        get_settings(),
        mode,
        payload.get("employee_id"),
        int(history) if history is not None else None,
        resume_after=resume_after,
    )
    logger.info("intake_collect: %s", report)
    if history is not None and (
        report["skipped_origins"] or report["partitions_failed"]
    ):
        # A history re-read that skipped mail (connector backoff) or failed a
        # mailbox read nothing: fail so the worker retries it later instead of
        # marking it done (#768 C3: 35 of 37 history jobs ended this way).
        raise RuntimeError(
            f"history re-read incomplete: skipped={report['skipped_origins']} "
            f"failed={report['partitions_failed']} "
            f"reasons={report.get('failure_reasons', [])[:5]}"
        )


def maybe_queue_intake_collect(settings: Settings | None = None) -> bool:
    """Queue the delta job on its cadence and one backfill per newly enabled employee.

    The delta cadence runs start to start (``created_at``), not from the last
    finish, so a 3-minute run no longer stretches 30 minutes to 34 (#768).

    No-op unless BRAIN_INTAKE_COLLECT_ENABLED and BRAIN_INTAKE_MAX_USD > 0.
    Delta and backfill jobs have independent existence checks, so neither
    ever waits on the other. Returns True when anything was queued.
    """
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_intake_collect_enabled or not (cfg.brain_intake_max_usd or 0) > 0:
        return False
    interval = max(
        60, min(int(cfg.brain_intake_collect_interval_seconds), MAX_INTERVAL_SECONDS)
    )
    queued = False
    with get_pool(cfg).connection() as conn:
        seed_roster_if_empty(conn, cfg)
        collectable = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.connector_state cs "
            "JOIN cmap.intake_roster r ON r.active AND cs.origin = ANY(r.origins) "
            "WHERE cs.status <> 'paused' "
            + _NOT_DEPARTED
            + "AND (cs.backoff_until IS NULL OR cs.backoff_until <= now()))"
        ).fetchone()[0]
        if collectable:
            row = conn.execute(
                "INSERT INTO cmap.job (kind, payload, lane) "
                "SELECT 'intake_collect', %s, %s WHERE NOT EXISTS ("
                "  SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
                "  AND payload->>'mode' = 'delta' "
                "  AND (state IN ('queued', 'running') "
                "       OR created_at > now() - make_interval(secs => %s))"
                ") RETURNING id",
                (Json({"mode": "delta"}), INTAKE_LANE, interval),
            ).fetchone()
            queued = queued or row is not None
        queued = clickup_docs_daily.queue_when_due(conn) or queued
        for (emp,) in conn.execute(
            "SELECT r.employee_id::text FROM cmap.intake_roster r "
            "WHERE r.active AND r.backfill_done_at IS NULL "
            + _NOT_DEPARTED
            + "AND EXISTS ("
            "  SELECT 1 FROM cmap.connector_state cs "
            "  WHERE cs.origin = ANY(r.origins) "
            "  AND cs.status <> 'paused' "
            "  AND (cs.backoff_until IS NULL OR cs.backoff_until <= now())) "
            "ORDER BY r.employee_id"
        ).fetchall():
            row = conn.execute(
                "INSERT INTO cmap.job (kind, payload, lane) "
                "SELECT 'intake_collect', %s, %s WHERE NOT EXISTS ("
                "  SELECT 1 FROM cmap.job WHERE kind = 'intake_collect' "
                "  AND payload->>'mode' = 'backfill' AND payload->>'employee_id' = %s "
                "  AND (state IN ('queued', 'running') "
                "       OR finished_at > now() - make_interval(secs => %s))"
                ") RETURNING id",
                (
                    Json({"mode": "backfill", "employee_id": emp}),
                    INTAKE_BACKFILL_LANE,
                    emp,
                    interval,
                ),
            ).fetchone()
            queued = queued or row is not None
        conn.commit()
    return queued
