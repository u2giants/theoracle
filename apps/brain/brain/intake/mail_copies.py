"""B1 mail copies, privacy and continuity (plan_oracle_evidence_refactor.md, #768).

One logical message (``cmap.intake_item``) has one occurrence per
(tenant, mailbox, stable provider id). Readers are the union of the rights of
the active occurrences, plus the explicit company-wide grant list (empty by
default). Visibility is never inferred from collection privilege.

Access is removed per copy at commit and advances the rights version; the
logical message is retracted only on last-copy loss or mandatory erasure.
Outages keep the last verified snapshot but mark it stale; grant loss and
item denial exclude copies immediately. Incomplete pages never delete.
The caller commits.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from psycopg.types.json import Json

from brain.intake.retract import lock_intake_source_changes, retract_intake_item
from brain.intake.screen import safe_title, screen

ORIGIN = "email"
TEMPORARY = {"throttled", "timeout", "provider_outage", "collector_credential_expired"}
DENIAL = {
    "grant_lost",
    "item_denied",
    "reader_rights_unverifiable",
    "quarantine",
    "erasure",
}
AMBIGUOUS = {"incomplete_page", "ambiguous"}
# Tombstones that never auto-restore from a later copy.
STICKY = {"mandatory_erasure", "unknown_legacy"}


def normalized_internet_id(value: str | None) -> str | None:
    if not value:
        return None
    return value.strip().strip("<>").strip().lower() or None


def _identity(
    tenant_id: str, internet_id: str | None, mailbox: str, provider_id: str
) -> tuple[str, str]:
    """Same key as graph_mail._item, so existing rows stay one logical message.

    Single-tenant deployment: the tenant is recorded on the row and occurrence.
    """
    del tenant_id, mailbox
    if internet_id and internet_id.strip():
        return internet_id, "internet_id"
    return provider_id, "provider_id"


def advance_rights_version(conn: Any) -> int:
    return conn.execute(
        "UPDATE cmap.rights_version SET version = version + 1, advanced_at = now() "
        "WHERE id = 1 RETURNING version"
    ).fetchone()[0]


def current_rights_version(conn: Any) -> int:
    return conn.execute(
        "SELECT version FROM cmap.rights_version WHERE id = 1"
    ).fetchone()[0]


def result_publishable(conn: Any, built_at_version: int) -> bool:
    """A derived result built under an older rights version is never published."""
    return built_at_version >= current_rights_version(conn)


def record_occurrence(
    conn: Any,
    *,
    tenant_id: str,
    mailbox: str,
    provider_id: str,
    internet_id: str | None,
    thread_key: str,
    sender: str | None,
    subject: str | None,
    sent_at: datetime,
    body_text: str,
    folder_id: str | None,
    allowed_employee_ids: list[str],
    observed_at: datetime,
    raw: dict[str, Any] | None = None,
) -> str:
    """Store the logical message and this mailbox's copy atomically; return item id."""
    external_id, basis = _identity(tenant_id, internet_id, mailbox, provider_id)
    # B2: screen credentials before anything is written.
    body_text, raw, digest, drop = screen(
        body_text,
        raw if raw is not None else {"subject": safe_title(subject)},
        hashlib.sha256(body_text.encode("utf-8")).hexdigest(),
    )
    lock_intake_source_changes(conn)
    row = conn.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
        "sent_at, body_text, raw, content_hash, tenant_id, normalized_internet_id, "
        "identity_basis, drop_reason) VALUES ('email', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (origin, external_id) DO UPDATE SET collected_at = now() "
        "RETURNING id::text, content_hash, author_ref",
        (
            external_id,
            thread_key,
            sender.lower() if sender else None,
            sent_at,
            body_text,
            Json(raw),
            digest,
            tenant_id,
            normalized_internet_id(internet_id),
            basis,
            drop,
        ),
    ).fetchone()
    item_id, have_hash, have_sender = row
    # Contradictory sender or material body variant: keep, but restricted review.
    if (have_hash != digest) or (
        sender and have_sender and have_sender != sender.lower()
    ):
        conn.execute(
            "UPDATE cmap.intake_item SET restricted_review = true WHERE id = %s",
            (item_id,),
        )
    prior = conn.execute(
        "SELECT removed_at IS NOT NULL, allowed_employee_ids::text[] FROM cmap.mail_occurrence "
        "WHERE tenant_id = %s AND mailbox = %s AND provider_id = %s",
        (tenant_id, mailbox, provider_id),
    ).fetchone()
    conn.execute(
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id, "
        "folder_id, allowed_employee_ids, first_seen_at, last_verified_at) "
        "VALUES (%s, %s, %s, %s, %s, %s::uuid[], %s, %s) "
        "ON CONFLICT (tenant_id, mailbox, provider_id) DO UPDATE SET "
        "folder_id = EXCLUDED.folder_id, folder_state = 'present', "
        "allowed_employee_ids = EXCLUDED.allowed_employee_ids, "
        "last_verified_at = EXCLUDED.last_verified_at, removed_at = NULL, "
        "removal_reason = NULL, revision = cmap.mail_occurrence.revision + 1",
        (
            tenant_id,
            mailbox,
            provider_id,
            item_id,
            folder_id,
            allowed_employee_ids,
            observed_at,
            observed_at,
        ),
    )
    if prior is not None and (
        prior[0] or sorted(prior[1]) != sorted(allowed_employee_ids)
    ):
        advance_rights_version(conn)
    return item_id


def usable_copies(conn: Any, item_id: str) -> list[str]:
    """Mailboxes whose copy still lets the Brain use this message (never a user read).

    Owner ruling 2026-12-13: no user reads raw mail. Copies govern only whether
    the Brain may still USE the message.
    """
    row = conn.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.intake_item WHERE id = %s",
        (item_id,),
    ).fetchone()
    if row is None or row[0]:
        return []
    rows = conn.execute(
        "SELECT o.mailbox FROM cmap.mail_occurrence o "
        "LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = o.tenant_id "
        "AND f.mailbox = o.mailbox WHERE o.intake_item_id = %s AND o.removed_at IS NULL "
        "AND COALESCE(f.state, 'fresh') <> 'denied' ORDER BY o.mailbox",
        (item_id,),
    ).fetchall()
    return [r[0] for r in rows]


def remove_occurrence(
    conn: Any,
    tenant_id: str,
    mailbox: str,
    provider_id: str,
    *,
    reason: str,
    evidence: dict[str, Any],
) -> str:
    """Remove one copy at commit. Returns 'unknown', 'copy_removed' or 'last_copy_retracted'."""
    lock_intake_source_changes(conn)
    row = conn.execute(
        "UPDATE cmap.mail_occurrence SET removed_at = now(), removal_reason = %s, "
        "folder_state = 'removed', allowed_employee_ids = '{}'::uuid[], revision = revision + 1 "
        "WHERE tenant_id = %s AND mailbox = %s AND provider_id = %s AND removed_at IS NULL "
        "RETURNING intake_item_id::text",
        (reason, tenant_id, mailbox, provider_id),
    ).fetchone()
    if row is None:
        return "unknown"
    item_id = row[0]
    advance_rights_version(conn)
    live = conn.execute(
        "SELECT count(*) FROM cmap.mail_occurrence WHERE intake_item_id = %s AND removed_at IS NULL",
        (item_id,),
    ).fetchone()[0]
    if live and reason != "mandatory_erasure":
        _invalidate_item_sources(conn, item_id)
        return "copy_removed"
    final_reason = "mandatory_erasure" if reason == "mandatory_erasure" else "last_copy"
    ext = conn.execute(
        "UPDATE cmap.intake_item SET withdrawal_reason = %s, withdrawal_scope = 'message', "
        "withdrawal_origin = %s, withdrawal_evidence = %s WHERE id = %s RETURNING external_id",
        (final_reason, f"{tenant_id}:{mailbox}", Json(evidence), item_id),
    ).fetchone()[0]
    if final_reason == "mandatory_erasure":
        conn.execute(
            "UPDATE cmap.mail_occurrence SET removed_at = COALESCE(removed_at, now()), "
            "removal_reason = 'mandatory_erasure', allowed_employee_ids = '{}'::uuid[] "
            "WHERE intake_item_id = %s",
            (item_id,),
        )
    retract_intake_item(conn, ORIGIN, ext)
    return "last_copy_retracted"


def _invalidate_item_sources(conn: Any, item_id: str) -> None:
    """Narrower grant on a still-active message: stamp its sources with the new version."""
    conn.execute(
        "UPDATE cmap.source s SET rights_version = (SELECT version FROM cmap.rights_version) "
        "FROM cmap.intake_thread t JOIN cmap.intake_item i "
        "ON i.origin = t.origin AND i.thread_key = t.thread_key "
        "WHERE i.id = %s AND s.id = t.source_id",
        (item_id,),
    )


def mark_verified(conn: Any, tenant_id: str, mailbox: str, at: datetime) -> None:
    conn.execute(
        "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state, last_verified_at, "
        "safe_reason) VALUES (%s, %s, 'fresh', %s, NULL) ON CONFLICT (tenant_id, mailbox) "
        "DO UPDATE SET state = 'fresh', last_verified_at = EXCLUDED.last_verified_at, "
        "safe_reason = NULL, updated_at = now()",
        (tenant_id, mailbox, at),
    )


def record_failure(
    conn: Any, tenant_id: str, mailbox: str, *, kind: str, at: datetime
) -> str:
    """Classify a mailbox failure by scope, never by HTTP code alone. Returns the new state."""
    lock_intake_source_changes(conn)
    if kind in DENIAL:
        state = "denied"
    elif kind in TEMPORARY:
        state = "stale"
    else:
        state = "incomplete"
    current = conn.execute(
        "SELECT state FROM cmap.mailbox_freshness WHERE tenant_id = %s AND mailbox = %s",
        (tenant_id, mailbox),
    ).fetchone()
    # Denial dominates until rights are re-verified.
    if current and current[0] == "denied" and state != "denied":
        state = "denied"
    conn.execute(
        "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state, safe_reason, updated_at) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, mailbox) DO UPDATE SET "
        "state = EXCLUDED.state, safe_reason = EXCLUDED.safe_reason, updated_at = EXCLUDED.updated_at",
        (tenant_id, mailbox, state, kind, at),
    )
    if state == "denied" and (current is None or current[0] != "denied"):
        advance_rights_version(conn)
        for (item_id,) in conn.execute(
            "SELECT DISTINCT intake_item_id::text FROM cmap.mail_occurrence "
            "WHERE tenant_id = %s AND mailbox = %s AND removed_at IS NULL",
            (tenant_id, mailbox),
        ).fetchall():
            _invalidate_item_sources(conn, item_id)
    return state


def freshness(conn: Any, tenant_id: str, mailbox: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT state, last_verified_at, safe_reason FROM cmap.mailbox_freshness "
        "WHERE tenant_id = %s AND mailbox = %s",
        (tenant_id, mailbox),
    ).fetchone()
    if row is None:
        return {
            "state": "incomplete",
            "last_verified_at": None,
            "safe_reason": "never_verified",
        }
    return {"state": row[0], "last_verified_at": row[1], "safe_reason": row[2]}
