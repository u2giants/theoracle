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

from datetime import datetime
from typing import Any

from psycopg.types.json import Json

from brain.intake.clean import mail_content_hash, mail_reply
from brain.intake.retract import (
    _queue_project,
    lock_intake_source_changes,
    queue_thread_reassembly,
    retract_intake_item,
)
from brain.intake.screen import EMPTY_HASH, safe_title, screen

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
    return built_at_version == current_rights_version(conn)


def require_current_report_inputs(conn: Any, built_at_version: int) -> None:
    """Hold the rights version through the report write's commit."""
    version = conn.execute(
        "SELECT version FROM cmap.rights_version WHERE id = 1 FOR SHARE NOWAIT"
    ).fetchone()[0]
    if version != built_at_version:
        raise RuntimeError("mail permissions changed during report generation")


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
    lock_intake_source_changes(conn)
    external_id, basis = _identity(tenant_id, internet_id, mailbox, provider_id)
    # B2: screen credentials before anything is written.
    raw = raw if raw is not None else {"subject": safe_title(subject)}
    body_text, raw, digest, drop = screen(body_text, raw, mail_content_hash(body_text, raw))
    row = conn.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
        "sent_at, body_text, raw, content_hash, tenant_id, normalized_internet_id, "
        "identity_basis, drop_reason) VALUES ('email', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (origin, external_id) DO UPDATE SET collected_at = now(), "
        "tenant_id = COALESCE(cmap.intake_item.tenant_id, EXCLUDED.tenant_id), "
        "identity_basis = COALESCE(cmap.intake_item.identity_basis, EXCLUDED.identity_basis), "
        "normalized_internet_id = COALESCE(cmap.intake_item.normalized_internet_id, EXCLUDED.normalized_internet_id) "
        "RETURNING id::text, content_hash, author_ref, withdrawal_reason, "
        "body_text, raw, drop_reason",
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
    item_id, have_hash, have_sender, withdrawal, have_body, have_raw, have_drop = row
    if withdrawal in STICKY:
        return item_id
    prior = conn.execute(
        "SELECT removed_at IS NOT NULL, allowed_employee_ids::text[] FROM cmap.mail_occurrence "
        "WHERE tenant_id = %s AND mailbox = %s AND provider_id = %s AND intake_item_id = %s",
        (tenant_id, mailbox, provider_id, item_id),
    ).fetchone()
    # Recompute fingerprints for legacy rows using the captured reply, since
    # their stored hash may represent only that reply or its cleaned text.
    previous = have_hash
    if have_hash != digest:
        previous = (
            EMPTY_HASH if have_drop == "secret"
            else mail_content_hash(have_body or "", have_raw or {})
        )
    body_changed = previous != digest
    sender_changed = sender and have_sender and have_sender != sender.lower()
    refresh = False
    if body_changed and not sender_changed and not drop and have_drop != "secret":
        # A sole copy can refresh its own history. If another active copy
        # exists, differing content must continue through restricted review.
        same_copy = prior is not None or (have_raw or {}).get("id") == provider_id
        same_reply = mail_reply(have_raw or {}, have_body or "") == mail_reply(raw, body_text)
        if same_copy and same_reply:
            refresh = not conn.execute(
                "SELECT EXISTS (SELECT 1 FROM cmap.mail_occurrence "
                "WHERE intake_item_id = %s AND removed_at IS NULL "
                "AND (tenant_id, mailbox, provider_id) <> (%s, %s, %s))",
                (item_id, tenant_id, mailbox, provider_id),
            ).fetchone()[0]
    conflict = sender_changed or (body_changed and not refresh)
    if conflict:
        flagged = conn.execute(
            "UPDATE cmap.intake_item SET restricted_review = true "
            "WHERE id = %s AND NOT restricted_review RETURNING external_id",
            (item_id,),
        ).fetchone()
        if flagged:
            _invalidate_item_sources(conn, item_id)
            retract_intake_item(conn, ORIGIN, flagged[0])
    conn.execute(
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id, "
        "folder_id, allowed_employee_ids, first_seen_at, last_verified_at) "
        "VALUES (%s, %s, %s, %s, %s, %s::uuid[], %s, %s) "
        "ON CONFLICT (tenant_id, mailbox, provider_id) DO UPDATE SET "
        "intake_item_id = EXCLUDED.intake_item_id, "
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
    if prior is not None and not prior[0] and set(prior[1]) - set(allowed_employee_ids):
        _invalidate_item_sources(conn, item_id)
    if (
        withdrawal in {"last_copy", "permission_loss"}
        and not conflict
        and freshness(conn, tenant_id, mailbox)["state"] != "denied"
    ):
        restored = conn.execute(
            "UPDATE cmap.intake_item SET suppress_recollect = false, retracted_at = NULL, "
            "withdrawal_evidence = jsonb_build_object('restored_retractions', "
            "COALESCE(withdrawal_evidence->'restored_retractions', '[]'::jsonb) "
            "|| jsonb_build_array(retracted_at)), "
            "withdrawal_reason = NULL, withdrawal_scope = NULL, withdrawal_origin = NULL "
            "WHERE id = %s AND withdrawal_reason IN ('last_copy', 'permission_loss') "
            "AND NOT restricted_review RETURNING thread_key",
            (item_id,),
        ).fetchone()
        if restored:
            queue_thread_reassembly(conn, ORIGIN, restored[0])
    if not conflict and (refresh or (have_hash != digest and raw.get("body"))):
        updated = conn.execute(
            "UPDATE cmap.intake_item SET raw = %s, content_hash = %s, "
            "drop_reason = CASE WHEN drop_reason IN ('empty', 'reaction', 'duplicate') "
            "THEN NULL ELSE drop_reason END "
            "WHERE id = %s AND NOT restricted_review AND NOT suppress_recollect "
            "RETURNING thread_key",
            (Json(raw if refresh else have_raw), digest, item_id),
        ).fetchone()
        if updated:
            conn.execute(
                "UPDATE cmap.intake_thread SET verdict = 'pending', gate_scores = '{}'::jsonb, updated_at = now() "
                "WHERE origin = 'email' AND thread_key = %s",
                (updated[0],),
            )
            queue_thread_reassembly(conn, ORIGIN, updated[0])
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
        "WHERE tenant_id = %s AND mailbox = %s AND provider_id = %s "
        "AND (removed_at IS NULL OR (%s = 'mandatory_erasure' "
        "AND removal_reason IS DISTINCT FROM 'mandatory_erasure')) RETURNING intake_item_id::text",
        (reason, tenant_id, mailbox, provider_id, reason),
    ).fetchone()
    if row is None:
        return "unknown"
    item_id = row[0]
    _invalidate_item_sources(conn, item_id)
    live = usable_copies(conn, item_id)
    if live and reason != "mandatory_erasure":
        return "copy_removed"
    final_reason = "mandatory_erasure" if reason == "mandatory_erasure" else "last_copy"
    _withdraw(conn, item_id, final_reason, f"{tenant_id}:{mailbox}", evidence)
    return "last_copy_retracted"


def _withdraw(conn: Any, item_id: str, reason: str, origin: str, evidence: dict[str, Any]) -> None:
    row = conn.execute(
        "UPDATE cmap.intake_item SET withdrawal_reason = %s, withdrawal_scope = 'message', "
        "withdrawal_origin = %s, withdrawal_evidence = "
        "jsonb_strip_nulls(jsonb_build_object('restored_retractions', "
        "withdrawal_evidence->'restored_retractions')) || %s::jsonb WHERE id = %s "
        "AND (retracted_at IS NULL OR %s = 'mandatory_erasure') RETURNING external_id",
        (reason, origin, Json(evidence), item_id, reason),
    ).fetchone()
    if row is None:
        return
    if reason == "mandatory_erasure":
        conn.execute(
            "UPDATE cmap.mail_occurrence SET removed_at = COALESCE(removed_at, now()), "
            "removal_reason = 'mandatory_erasure', allowed_employee_ids = '{}'::uuid[] "
            "WHERE intake_item_id = %s",
            (item_id,),
        )
    retract_intake_item(conn, ORIGIN, row[0])


def _invalidate_item_sources(conn: Any, item_id: str) -> None:
    invalidate_reports(conn)
    _stamp_item_sources(conn, item_id)


def invalidate_reports(conn: Any) -> None:
    """Withhold shared reports whose stored summaries lack complete mail lineage."""
    advance_rights_version(conn)
    conn.execute(
        "UPDATE cmap.community SET title = NULL, report_md = NULL, findings = NULL, "
        "content_hash = NULL, incomplete = true "
        "WHERE content_hash IS NOT NULL OR report_md IS NOT NULL OR findings IS NOT NULL"
    )
    conn.execute(
        "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
        "WHERE invalidated_at IS NULL"
    )
    _queue_project(conn, {})


def _stamp_item_sources(conn: Any, item_id: str) -> None:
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
    if kind in DENIAL:
        state = "denied"
    elif kind in TEMPORARY:
        state = "stale"
    else:
        state = "incomplete"
    lock_intake_source_changes(conn)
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
        items = conn.execute(
            "SELECT DISTINCT intake_item_id::text FROM cmap.mail_occurrence "
            "WHERE tenant_id = %s AND mailbox = %s AND removed_at IS NULL",
            (tenant_id, mailbox),
        ).fetchall()
        if items:
            invalidate_reports(conn)
        for (item_id,) in items:
            _stamp_item_sources(conn, item_id)
            if not usable_copies(conn, item_id):
                _withdraw(conn, item_id, "permission_loss", f"{tenant_id}:{mailbox}", {"kind": kind})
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
