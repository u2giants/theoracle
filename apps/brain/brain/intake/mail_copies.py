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
import logging
import os
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from psycopg.types.json import Json

from brain.intake.graph_mail import snapshot_mail_copy
from brain.intake.passwords import PASSWORD_REMOVED, strip_passwords
from brain.intake.reopen import reopen_on_change
from brain.intake.retract import (
    _exists,
    _queue_project,
    lock_intake_source_changes,
    queue_thread_reassembly,
    retract_intake_item,
    thread_source_ids,
)
from brain.intake.screen import contains_secret, safe_title, screen_with_count
from ops import intake_bridge
from ops.intake_adapter import Message

ORIGIN = "email"
TEMPORARY = {
    "throttled", "timeout", "provider_outage",
    "collector_credential_expired", "collector_credential_revoked",
}
DENIAL = {
    "grant_lost",
    "item_denied",
    "reader_rights_unverifiable",
    "quarantine",
    "erasure",
}
# Tombstones that never auto-restore from a later copy.
STICKY = {"mandatory_erasure", "unknown_legacy"}


log = logging.getLogger(__name__)


def _publish_copy(conn: Any, item_id: str, tenant: str, box: str, provider_id: str) -> bool:
    from brain.intake.clean import html_to_text

    if freshness(conn, tenant, box)["state"] == "denied":
        return False
    row = conn.execute(
        "SELECT external_id, thread_key, author_ref, sent_at, body_text, "
        "raw->'body'->>'content', raw->'body'->>'contentType', "
        "raw->>'capture_gap', restricted_review OR suppress_recollect OR "
        "drop_reason IS NOT DISTINCT FROM 'secret' OR retracted_at IS NOT NULL "
        "FROM cmap.intake_item WHERE id = %s",
        (item_id,),
    ).fetchone()
    if row is None:
        return False
    external, thread, author, sent_at, reply, full, content_type, gap, blocked = row
    if blocked:
        intake_bridge.withdraw(conn, "mail", external)
        return False
    body = html_to_text(full) if full and content_type == "html" else full
    intake_bridge.publish(conn, Message(
        "mail", external, body or reply or "", f"{tenant}:{box}", provider_id,
        conversation_key=thread, author=author, sent_at=sent_at,
        raw_meta={"full_body": full is not None and not gap}, restore_copy=True,
    ))
    return True


def _publish_survivors(conn: Any, item_id: str) -> None:
    """Seed copies that predate the bridge before deciding the last copy is gone."""
    for tenant, box, pid in conn.execute(
        "SELECT o.tenant_id, o.mailbox, o.provider_id FROM cmap.mail_occurrence o "
        "LEFT JOIN cmap.mailbox_freshness f USING (tenant_id, mailbox) "
        "WHERE o.intake_item_id = %s AND o.removed_at IS NULL "
        "AND f.state IS DISTINCT FROM 'denied' ORDER BY o.tenant_id, o.mailbox, o.provider_id",
        (item_id,),
    ).fetchall():
        _publish_copy(conn, item_id, tenant, box, pid)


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


def advance_rights_version(
    conn: Any, *, map_change: bool = True, global_change: bool = True
) -> int:
    return conn.execute(
        "UPDATE cmap.rights_version SET version = version + 1, "
        "map_version = map_version + CASE WHEN %s THEN 1 ELSE 0 END, "
        "global_version = global_version + CASE WHEN %s THEN 1 ELSE 0 END, "
        "advanced_at = now() WHERE id = 1 RETURNING version",
        (bool(map_change or global_change), bool(global_change)),
    ).fetchone()[0]


def current_rights_version(conn: Any) -> int:
    return conn.execute(
        "SELECT version FROM cmap.rights_version WHERE id = 1"
    ).fetchone()[0]


class ReportInputsWithdrawn(RuntimeError):
    """A report's own sources changed while it was written; do not publish it."""


def current_map_rights_versions(conn: Any) -> tuple[int, int, int]:
    version, map_version, global_version = conn.execute(
        "SELECT version, map_version, global_version "
        "FROM cmap.rights_version WHERE id = 1"
    ).fetchone()
    return int(version), int(map_version), int(global_version)


def result_publishable(conn: Any, built_at_version: int) -> bool:
    """A derived result built under an older rights version is never published."""
    return built_at_version == current_rights_version(conn)


def require_current_report_inputs(conn: Any, built_at_version: int) -> None:
    """Hold the rights version through the report write's commit."""
    conn.execute("SET LOCAL lock_timeout = '5s'")
    version = conn.execute(
        "SELECT version FROM cmap.rights_version WHERE id = 1 FOR SHARE"
    ).fetchone()[0]
    if version != built_at_version:
        raise RuntimeError("mail permissions changed during report generation")


REPORT_LOCK_TIMEOUT = "5s"


def require_current_map_report_inputs(
    conn: Any,
    built_at_versions: tuple[int, int, int],
    *,
    source_ids: Sequence[str] | None = None,
    cleared: Sequence[str] = (),
) -> None:
    """Refuse a report only when a source it read is now withdrawn or closed.

    A moved version number on a source still open to the company is no reason
    (#1921). ``cleared``: closed sources the text read was asked about; one of
    those that changed since is refused, as it may now be closed for more.
    """
    built_version, built_map_version, built_global_version = built_at_versions
    conn.execute(f"SET LOCAL lock_timeout = '{REPORT_LOCK_TIMEOUT}'")
    version, map_version, global_version = conn.execute(
        "SELECT version, map_version, global_version "
        "FROM cmap.rights_version WHERE id = 1 FOR SHARE"
    ).fetchone()
    if int(global_version) != built_global_version:
        raise RuntimeError("mail permissions changed during report generation")
    if source_ids is None:
        if int(map_version) == built_map_version:
            return
        raise RuntimeError("mail permissions changed during report generation")
    unique_ids = sorted({str(sid) for sid in source_ids if sid})
    if not unique_ids:
        return
    # #1921: what each source is now decides. FOR SHARE makes a concurrent
    # retraction or closing wait for this commit, then clear what it wrote.
    valid = conn.execute(
        "SELECT s.id FROM cmap.source s "
        "WHERE s.id = ANY(%s::uuid[]) AND s.retracted_at IS NULL "
        "AND (s.visibility_scope = 'workspace' "
        "OR (s.id = ANY(%s::uuid[]) AND s.rights_version <= %s)) FOR SHARE",
        (unique_ids, sorted(cleared), built_version),
    ).fetchall()
    if len(valid) != len(unique_ids):
        raise ReportInputsWithdrawn(
            "mail permissions changed during report generation"
        )


def _recover_history(
    conn: Any, item_id: str, extra: dict[str, Any], count: int = 0
) -> bool:
    """Reconsider reply-only drops when the first screened history arrives."""
    captured = conn.execute(
        "UPDATE cmap.intake_item SET updated_at = now(), raw = (raw - 'capture_gap') || %s::jsonb, "
        "drop_reason = CASE WHEN drop_reason IN ('empty', 'duplicate', 'reaction') "
        "THEN NULL ELSE drop_reason END "
        "WHERE id = %s AND NOT raw ? 'body' AND NOT restricted_review "
        "AND drop_reason IS DISTINCT FROM 'secret' AND retracted_at IS NULL "
        "RETURNING thread_key",
        (Json(extra), item_id),
    ).fetchone()
    if captured:
        snapshot_mail_copy(conn, item_id, count)
        reopen_on_change(conn, ORIGIN, captured[0])
    return bool(captured)


LINKS = re.compile(r'https?://[^\s<>"]+', re.I)
# What a removed password may stand for: one run of characters, never a link.
_ONE_RUN = r"(?:(?!<link>)\S){4,200}?"


def same_text(a: str | None, b: str | None) -> bool:
    """True when two copies read the same, whatever address each link leads to.

    Only for copies of one email in several mailboxes. Bulk senders give every
    recipient their own tracking address for one link, sometimes on another host
    (#2271, measured), and holding those hid ordinary emails: do not compare the
    addresses again (#2395). A link that only one copy has is still a difference.
    A password already removed from one copy is not; one run of characters may
    stand for it, but never a link (#2875).
    """
    first, second = (" ".join(LINKS.sub("<link>", text or "").split()) for text in (a, b))
    return first == second or any(
        PASSWORD_REMOVED in cut
        and re.fullmatch(_ONE_RUN.join(map(re.escape, cut.split(PASSWORD_REMOVED))), whole)
        for cut, whole in ((first, second), (second, first))
    )


# A path part or field name that says a link opens one invoice, payment or document.
_DOCUMENT = re.compile(
    r"(?:e?invoices?|inv|payments?|pay|bills?|receipts?|statements?|checkout|"
    r"documents?|docs?|purchase_?orders?)(?:_?(?:id|no|num|number))?",
    re.I,
)


def _document(url: str) -> tuple[Any, ...] | None:
    """What a link says it opens, without the recipient's own fields; None if it does not say."""
    try:
        parts = urlsplit(url.rstrip(".,;:!?)]}'"))
        fields = parse_qsl(parts.query)
    except ValueError:
        return None
    path = [unquote(part) for part in parts.path.split("/") if part]
    named = sorted((k.lower(), v) for k, v in fields if _DOCUMENT.fullmatch(k.replace("-", "_")))
    if any(_DOCUMENT.fullmatch(part.replace("-", "_")) for part in path):
        # A bare id identifies the document here, but may track a recipient elsewhere.
        ids = sorted(v for k, v in fields if k.lower() == "id")
        return parts.hostname, tuple(path), named, ids
    if named:
        return parts.hostname, (), named
    # Only unwrap when the link itself names no document. A return_url
    # on an invoice says where to go afterwards.
    for _, value in fields:
        if re.match(r"https?://", value, re.I):
            return _document(value)
    return None


def other_document(a: str | None, b: str | None) -> bool:
    """True when a link of one copy names another invoice, payment or document (#2395).

    Such an email is held at intake. Counted first over 1,720 hidden emails: none met
    it. DO NOT widen ``_DOCUMENT`` or put this in ``same_text`` before a new count is on
    #2395: comparing addresses hid ordinary emails and was taken out twice
    (#2809, #2972).

    A tracking address names none, so it never counts. Texts with another number
    of links are for ``same_text`` to tell apart.
    """
    first, second = (LINKS.findall(text or "") for text in (a, b))
    return len(first) == len(second) and any(
        None not in (one := _document(x), two := _document(y)) and one != two
        for x, y in zip(first, second, strict=True)
    )


def _differs(a: str | None, b: str | None) -> bool:
    """True when two mailbox copies are not one email: other words, or another document."""
    return not same_text(a, b) or other_document(a, b)


def _read_again(
    conn: Any,
    item_id: str,
    stored: dict[str, Any],
    body_text: str,
    raw: dict[str, Any],
    digest: str,
    count: int,
) -> None:
    """Take the later reading of one mailbox copy only when it adds text (#2271).

    Microsoft works out ``uniqueBody`` itself and may answer differently, or more
    fully, minutes after an email arrives. Oracle reads the reply and what is new
    in the whole text, so only the whole text decides.
    """
    from brain.intake.held_copies import compare  # noqa: PLC0415

    before, after = (
        str((m.get("body") or m.get("uniqueBody") or {}).get("content") or "")
        for m in (stored, raw)
    )
    first, second = (" ".join(text.split()) for text in (before, after))
    fuller = bool(stored) and first != second and (
        not first or f" {first} " in f" {second} "
    )
    if fuller:
        texts = {k: raw[k] for k in ("uniqueBody", "body", "capture_gap") if k in raw}
        changed = conn.execute(
            "UPDATE cmap.intake_item SET updated_at = now(), body_text = %s, content_hash = %s, "
            "raw = (raw - 'uniqueBody' - 'body' - 'capture_gap') || %s::jsonb, "
            "drop_reason = NULL WHERE id = %s AND NOT restricted_review "
            "AND retracted_at IS NULL AND (drop_reason IS NULL "
            "OR drop_reason IN ('empty', 'duplicate', 'reaction')) RETURNING thread_key",
            (body_text, digest, Json(texts), item_id),
        ).fetchone()
        fuller = changed is not None
        if changed:
            snapshot_mail_copy(conn, item_id, count)
            reopen_on_change(conn, ORIGIN, changed[0])
    log.info(
        "email %s read again from one mailbox: %s, %d then %d characters, %s kept",
        item_id,
        compare(before, after),
        len(before),
        len(after),
        "second" if fuller else "first",
    )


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
    body_text, raw, digest, drop, count = screen_with_count(
        body_text,
        raw if raw is not None else {"subject": safe_title(subject)},
        hashlib.sha256(body_text.encode("utf-8")).hexdigest(),
    )
    row = conn.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
        "sent_at, body_text, raw, content_hash, tenant_id, normalized_internet_id, "
        "identity_basis, drop_reason) VALUES ('email', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (origin, external_id) DO UPDATE SET collected_at = now(), "
        "tenant_id = COALESCE(cmap.intake_item.tenant_id, EXCLUDED.tenant_id), "
        "identity_basis = COALESCE(cmap.intake_item.identity_basis, EXCLUDED.identity_basis), "
        "normalized_internet_id = COALESCE(cmap.intake_item.normalized_internet_id, EXCLUDED.normalized_internet_id) "
        "RETURNING id::text, content_hash, author_ref, withdrawal_reason, "
        "jsonb_strip_nulls(jsonb_build_object("
        "'body', raw->'body', 'uniqueBody', raw->'uniqueBody'))",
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
    item_id, have_hash, have_sender, withdrawal, stored = row
    if withdrawal in STICKY:
        return item_id
    history = stored.get("body")
    original = (stored.get("uniqueBody") or {}).get("content")
    prior = conn.execute(
        "SELECT removed_at IS NOT NULL, allowed_employee_ids::text[], intake_item_id::text "
        "FROM cmap.mail_occurrence "
        "WHERE tenant_id = %s AND mailbox = %s AND provider_id = %s",
        (tenant_id, mailbox, provider_id),
    ).fetchone()
    # Contradictory sender or material body variant: keep, but restricted review.
    # Cleaning may have shortened body_text. Compare provider replies when available.
    different_text = (
        _differs(original, body_text) if original is not None else have_hash != digest
    )
    different_history = (
        history is not None
        and raw.get("body") is not None
        and _differs(history.get("content"), raw["body"].get("content"))
    )
    changed = different_history or different_text
    # One copy read twice is no contradiction between copies (#2271). A secret
    # found now, or another sender, still is.
    same_copy = prior is not None and not prior[0] and prior[2] == item_id and not drop
    conflict = (changed and not same_copy) or (
        sender and have_sender and have_sender != sender.lower()
    )
    if conflict:
        flagged = conn.execute(
            "UPDATE cmap.intake_item SET restricted_review = true "
            "WHERE id = %s AND NOT restricted_review RETURNING external_id",
            (item_id,),
        ).fetchone()
        if flagged:
            _invalidate_item_sources(conn, item_id, explicit_revocation=False)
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
        _invalidate_item_sources(conn, item_id, explicit_revocation=True)
    restored = None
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
    if not conflict:
        snapshot_mail_copy(conn, item_id, count, initial=True)
    # Add missing history after restoration, keeping the first captured body
    # and the reply text used to compare mailbox copies.
    if changed and not conflict:
        _read_again(conn, item_id, stored, body_text, raw, digest, count)
    elif not conflict and history is None and raw.get("body") is not None:
        extra = {"body": raw["body"]}
        if raw.get("capture_gap") is not None:
            extra["capture_gap"] = raw["capture_gap"]
        _recover_history(conn, item_id, extra, count)
    if restored:
        reopen_on_change(conn, ORIGIN, restored[0])
        queue_thread_reassembly(conn, ORIGIN, restored[0])
    if intake_bridge.available(conn):
        if prior is not None and prior[2] != item_id:
            old = conn.execute(
                "SELECT external_id FROM cmap.intake_item WHERE id = %s", (prior[2],)
            ).fetchone()
            if old:
                intake_bridge.withdraw(conn, "mail", old[0], f"{tenant_id}:{mailbox}", provider_id)
        _publish_copy(conn, item_id, tenant_id, mailbox, provider_id)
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
    if intake_bridge.available(conn):
        _publish_survivors(conn, item_id)
        external = conn.execute("SELECT external_id FROM cmap.intake_item WHERE id = %s", (item_id,)).fetchone()
        if external:
            intake_bridge.withdraw(conn, "mail", external[0], f"{tenant_id}:{mailbox}", provider_id)
    live = usable_copies(conn, item_id)
    if live and reason == "folder_removal":
        return "copy_removed"
    # #1921: a message found in Junk or Deleted Items takes its conversation off
    # before a version without it exists, so the reports wait for that version.
    # Lost access and erasure never wait.
    junked = reason == "folder_removal" and evidence.get("folder") == "junk_or_deleted"
    shared: frozenset[str] = frozenset()
    held_versions: frozenset[str] = frozenset()
    versions: list[tuple[str, bool]] = []
    hold_reports = False
    if not live:
        versions = _thread_versions(conn, item_id)
        if junked:
            shared = _shared_files(conn, item_id, [sid for sid, _ in versions])
            hold_reports = _exists(conn, "cmap.held_report") and _exists(conn, "cmap.community")
            if hold_reports:
                from brain.intake.private_reports import hold_removed  # noqa: PLC0415

                held_versions = frozenset(sid for sid, stands in versions if stands)
                hold_removed(conn, sorted(held_versions))
        else:
            _forget_waiting(conn, [sid for sid, _ in versions])
    _invalidate_item_sources(
        conn,
        item_id,
        explicit_revocation=(reason != "folder_removal"),
        keep_held=held_versions,
        spare=shared,
    )
    if live and reason != "mandatory_erasure":
        return "copy_removed"
    final_reason = "mandatory_erasure" if reason == "mandatory_erasure" else "last_copy"
    _withdraw(conn, item_id, final_reason, f"{tenant_id}:{mailbox}", evidence)
    if hold_reports and versions:
        from brain.intake.private_reports import queue_check  # noqa: PLC0415

        queue_check(conn, [sid for sid, _ in versions])
    return "last_copy_retracted"


def _withdraw(
    conn: Any,
    item_id: str,
    reason: str,
    origin: str,
    evidence: dict[str, Any],
    *,
    identical: bool = True,
) -> None:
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
    if reason in {"mandatory_erasure", "permission_loss"}:
        _forget_waiting(conn, [sid for sid, _ in _thread_versions(conn, item_id)])
    if reason == "mandatory_erasure":
        if intake_bridge.available(conn):
            intake_bridge.withdraw(conn, "mail", row[0])
        conn.execute(
            "UPDATE cmap.mail_occurrence SET removed_at = COALESCE(removed_at, now()), "
            "removal_reason = 'mandatory_erasure', allowed_employee_ids = '{}'::uuid[] "
            "WHERE intake_item_id = %s",
            (item_id,),
        )
    retract_intake_item(conn, ORIGIN, row[0])
    if reason == "mandatory_erasure" and identical:
        waiting = [item_id]
        while waiting:
            waiting += _erase_identical(conn, waiting.pop(), origin, evidence)


def _thread_versions(conn: Any, item_id: str) -> list[tuple[str, bool]]:
    """Every stored version of the message's conversation, and whether it still stands."""
    key = conn.execute(
        "SELECT thread_key FROM cmap.intake_item WHERE id = %s", (item_id,)
    ).fetchone()[0]
    return conn.execute(
        "SELECT id::text, retracted_at IS NULL FROM cmap.source WHERE id = ANY(%s::uuid[])",
        (thread_source_ids(conn, ORIGIN, key),),
    ).fetchall()


def _shared_files(conn: Any, item_id: str, versions: list[str]) -> frozenset[str]:
    """The message's files that another live message still carries (#1921).

    Deleting one email takes nothing from them, so reports resting on them stand.
    Live means strictly: not withdrawn, restricted or held as secret, for mail a
    usable copy, and a conversation other than this one, standing and open to the
    company. ``versions`` are this conversation's sources.
    """
    rows = conn.execute(
        "SELECT DISTINCT mine.source_id::text FROM cmap.intake_item i "
        "JOIN cmap.source_parent_link mine ON mine.parent_type = 'message' "
        "AND mine.origin = i.origin AND mine.parent_id = i.external_id "
        "JOIN cmap.source s ON s.id = mine.source_id AND s.retracted_at IS NULL "
        "AND s.visibility_scope = 'workspace' AND NOT s.id = ANY(%(versions)s::uuid[]) "
        "WHERE i.id = %(item)s AND EXISTS (SELECT 1 FROM cmap.source_parent_link l "
        "JOIN cmap.intake_item j ON j.origin = l.origin AND j.external_id = l.parent_id "
        "AND j.retracted_at IS NULL AND NOT j.restricted_review "
        "AND j.drop_reason IS DISTINCT FROM 'secret' "
        "JOIN cmap.intake_thread t ON t.origin = j.origin AND t.thread_key = j.thread_key "
        "JOIN cmap.source ts ON ts.id = t.source_id AND ts.retracted_at IS NULL "
        "AND ts.visibility_scope = 'workspace' AND NOT ts.id = ANY(%(versions)s::uuid[]) "
        "WHERE l.source_id = s.id AND l.parent_type = 'message' AND l.retracted_at IS NULL "
        "AND (j.origin, j.thread_key) IS DISTINCT FROM (i.origin, i.thread_key) "
        "AND (j.origin <> 'email' OR EXISTS (SELECT 1 FROM cmap.mail_occurrence o "
        "LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = o.tenant_id "
        "AND f.mailbox = o.mailbox WHERE o.intake_item_id = j.id AND o.removed_at IS NULL "
        "AND COALESCE(f.state, 'fresh') <> 'denied')))",
        {"item": item_id, "versions": versions},
    ).fetchall()
    return frozenset(r[0] for r in rows)


def _forget_waiting(conn: Any, source_ids: list[str]) -> None:
    """A report waiting on a deleted message does not outlive losing access or erasure."""
    if source_ids and _exists(conn, "cmap.held_report"):
        conn.execute("DELETE FROM cmap.held_report WHERE removed && %s::uuid[]", (source_ids,))


def _erase_identical(
    conn: Any, item_id: str, origin: str, evidence: dict[str, Any]
) -> list[str]:
    """Erase the same message in conversations that ever shared a source with this one.

    Their own copy repeats the erased text, so it must not stay, come back or
    return beside a later reply. Their other messages are kept (#2330, #2371),
    the same words sent at another time too. Returns the ids it erased.
    """
    thread_key = conn.execute(
        "SELECT thread_key FROM cmap.intake_item WHERE id = %s", (item_id,)
    ).fetchone()[0]
    twins = conn.execute(
        "SELECT i.id::text FROM cmap.intake_item e JOIN cmap.intake_item i "
        "ON i.origin = e.origin AND i.thread_key <> e.thread_key "
        "AND COALESCE(i.sent_at = e.sent_at, true) "
        # Imported mail has no sender address.
        "AND COALESCE(i.author_ref = e.author_ref, true) AND (i.body_text = e.body_text "
        "OR i.raw->'uniqueBody'->>'content' = e.raw->'uniqueBody'->>'content') "
        "WHERE e.id = %(e)s AND e.body_text <> '' "
        "AND i.withdrawal_reason IS DISTINCT FROM 'mandatory_erasure' AND i.thread_key IN ("
        "SELECT external_ref FROM cmap.source WHERE id = ANY(%(s)s::uuid[]) "
        "UNION SELECT thread_key FROM cmap.intake_thread "
        "WHERE origin = %(o)s AND source_id = ANY(%(s)s::uuid[]) "
        "UNION SELECT n.external_ref FROM cmap.source_version v "
        "JOIN cmap.source n ON n.id = v.source_id "
        "WHERE v.supersedes_source_id = ANY(%(s)s::uuid[]) AND v.origin = 'intake_update')",
        {"e": item_id, "o": ORIGIN, "s": thread_source_ids(conn, ORIGIN, thread_key)},
    ).fetchall()
    for (twin,) in twins:
        _invalidate_item_sources(conn, twin, explicit_revocation=True)
        _withdraw(conn, twin, "mandatory_erasure", origin, evidence, identical=False)
    return [twin for (twin,) in twins]


def _clear_reports(
    conn: Any,
    where: str,
    params: tuple[Any, ...] = (),
    *,
    reason: str = "withdrawn",
    sources: Sequence[str] = (),
) -> int:
    """Blank the matching reports and their translations; return the count.

    One log line says why, with ids and counts only, so blankings can be counted.
    ``source`` is the first of ``sources``.
    """
    if not _exists(conn, "cmap.community"):
        return 0
    ids = [
        str(row[0])
        for row in conn.execute(
            "UPDATE cmap.community SET title = NULL, report_md = NULL, findings = NULL, "
            "content_hash = NULL, input_key = NULL, incomplete = true, "
            "rewrite_sources = NULL "
            "WHERE (content_hash IS NOT NULL OR report_md IS NOT NULL "
            f"OR findings IS NOT NULL){where} RETURNING id::text",
            params,
        ).fetchall()
    ]
    if ids:
        conn.execute(
            "DELETE FROM cmap.translation WHERE kind = 'community' "
            "AND ref_id::text = ANY(%s::text[])",
            (ids,),
        )
        log.info(
            "reports blanked: reason=%s source=%s sources=%d reports=%d",
            reason,
            str(sources[0]) if sources else "none",
            len(sources),
            len(ids),
        )
    return len(ids)


def _refill_reports(conn: Any, withdrawn: Sequence[str] = ()) -> None:
    """#1921: a withdrawal must not leave a department or the company empty."""
    from brain.graph.communities import compose_fallbacks  # noqa: PLC0415

    compose_fallbacks(conn, frozenset(str(sid) for sid in withdrawn))


# A report rests on what it cites and, while it waits to be rewritten, on what
# its text was first written from.
_RESTS_ON = "source_ids && %s::uuid[] OR rewrite_sources && %s::uuid[]"


def keep_replaced_reports(
    conn: Any, replaced_by: Mapping[str, str], *, only: str | None = None
) -> None:
    """A replaced source's reports keep their text and wait to be rewritten (#1921).

    They cite the new copy, so withdrawing it blanks them, and remember the old
    one, so erasing that still does. A report with unknown lineage is blanked.
    A report waiting for the private-line check follows too: naming a withdrawn
    source, it could never come back (#520). ``only`` limits this to one report
    on the map.
    """
    if not replaced_by or not _exists(conn, "cmap.community"):
        return
    update_held = only is None and _exists(conn, "cmap.held_report")
    for old, new in replaced_by.items():
        conn.execute(
            "UPDATE cmap.community SET "
            "source_ids = array_append(array_remove(array_remove("
            "source_ids, %(new)s::uuid), %(old)s::uuid), %(new)s::uuid), "
            "rewrite_sources = ARRAY(SELECT DISTINCT x FROM unnest("
            "COALESCE(rewrite_sources, '{}') || ARRAY[%(old)s, %(new)s]::uuid[]) x), "
            "findings = replace(findings::text, %(old_id)s, %(new_id)s)::jsonb "
            "WHERE source_ids IS NOT NULL AND (%(old)s::uuid = ANY(source_ids) "
            "OR %(old)s::uuid = ANY(rewrite_sources)) "
            "AND (%(only)s::uuid IS NULL OR id = %(only)s::uuid)",
            {"old": old, "new": new, "old_id": old, "new_id": new, "only": only},
        )
        if not update_held:
            continue
        # An old copy that was itself the cut version hands that on to the new one.
        # One already listed as cut keeps its place, so its lines are still asked about.
        conn.execute(
            "UPDATE cmap.held_report SET "
            "source_ids = array_append(array_remove(array_remove("
            "source_ids, %(new)s::uuid), %(old)s::uuid), %(new)s::uuid), "
            "rewrite_sources = ARRAY(SELECT DISTINCT x FROM unnest("
            "COALESCE(rewrite_sources, '{}') || ARRAY[%(old)s, %(new)s]::uuid[]) x), "
            "findings = replace(findings::text, %(old_id)s, %(new_id)s)::jsonb, "
            "replaced = CASE WHEN %(old_id)s IN (SELECT value FROM jsonb_each_text(replaced)) "
            "THEN replaced || jsonb_build_object(%(old_id)s::text, %(new_id)s::text) "
            "ELSE replaced END "
            "WHERE NOT jsonb_exists(replaced, %(old_id)s) AND (%(old)s::uuid = ANY(source_ids) "
            "OR %(old)s::uuid = ANY(rewrite_sources) "
            "OR %(old_id)s IN (SELECT value FROM jsonb_each_text(replaced)))",
            {"old": old, "new": new, "old_id": old, "new_id": new},
        )
    if _clear_reports(
        conn,
        " AND source_ids IS NULL",
        reason="unknown_lineage",
        sources=list(replaced_by),
    ):
        _refill_reports(conn, list(replaced_by))


def drop_reports_for_sources(
    conn: Any, source_ids: Sequence[str], *, reason: str = "withdrawn"
) -> int:
    """Remove retracted sources from every report, whatever their origin.

    Affected reports are blanked and, for departments and the company, rebuilt
    in the same transaction from reports that never used those sources.
    """
    ids = sorted({str(sid) for sid in source_ids if sid})
    if not ids:
        return 0
    cleared = _clear_reports(
        conn,
        f" AND (source_ids IS NULL OR {_RESTS_ON})",
        (ids, ids),
        reason=reason,
        sources=ids,
    )
    if cleared:
        _refill_reports(conn, ids)
    return cleared


def invalidate_reports(
    conn: Any,
    *,
    source_ids: Sequence[str] | None = None,
    map_eligible: bool = True,
    force_global: bool = False,
    clear_legacy_communities: bool = False,
    keep_held: frozenset[str] = frozenset(),
) -> None:
    """Invalidate shared reports globally or only where source lineage overlaps.

    ``keep_held`` exempts only conversation versions awaiting a rebuild.
    """
    if source_ids is None or force_global:
        advance_rights_version(conn, map_change=True, global_change=True)
        _clear_reports(conn, "", reason="all_reports")
        if _exists(conn, "cmap.held_report"):
            conn.execute("DELETE FROM cmap.held_report")
        conn.execute(
            "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
            "WHERE invalidated_at IS NULL"
        )
        if _exists(conn, "cmap.relation"):
            _queue_project(conn, {})
        return

    scoped_ids = sorted({str(sid) for sid in source_ids if sid})
    # A report waiting on the private-line check does not come back past this.
    withdrawn = [sid for sid in scoped_ids if sid not in keep_held]
    if withdrawn and _exists(conn, "cmap.held_report"):
        conn.execute(
            "DELETE FROM cmap.held_report "
            "WHERE source_ids && %s::uuid[] OR rewrite_sources && %s::uuid[]",
            (withdrawn, withdrawn),
        )
    advance_rights_version(
        conn, map_change=bool(map_eligible and scoped_ids), global_change=False
    )
    cleared_communities = False
    if map_eligible and scoped_ids:
        cleared_communities = bool(
            _clear_reports(
                conn,
                f" AND (source_ids IS NULL OR {_RESTS_ON})",
                (scoped_ids, scoped_ids),
                reason="rights_changed",
                sources=scoped_ids,
            )
        )
    else:
        # Outside the map, but a disagreement or flow in a report may rest on it.
        if scoped_ids:
            cleared_communities = bool(
                _clear_reports(
                    conn,
                    f" AND ({_RESTS_ON})",
                    (scoped_ids, scoped_ids),
                    reason="rights_changed",
                    sources=scoped_ids,
                )
            )
        if clear_legacy_communities:
            cleared_communities |= bool(
                _clear_reports(
                    conn, " AND source_ids IS NULL", reason="unknown_lineage"
                )
            )
    if cleared_communities:
        _refill_reports(conn, scoped_ids)

    if scoped_ids:
        conn.execute(
            "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
            "WHERE invalidated_at IS NULL AND EXISTS ("
            "SELECT 1 FROM cmap.process_event WHERE source_id = ANY(%s::uuid[]))",
            (scoped_ids,),
        )
    elif clear_legacy_communities:
        conn.execute(
            "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
            "WHERE invalidated_at IS NULL AND EXISTS ("
            "SELECT 1 FROM cmap.process_event WHERE origin = 'email')"
        )
    if cleared_communities:
        _queue_project(conn, {})


def _item_sources(conn: Any, item_ids: Sequence[str]) -> list[tuple[str, bool, bool]]:
    if not item_ids:
        return []
    def _item_sources_sql() -> str:
        return (
            "WITH RECURSIVE linked(source_id) AS ("
            "SELECT t.source_id FROM cmap.intake_item i "
            "JOIN cmap.intake_thread t ON t.origin = i.origin AND t.thread_key = i.thread_key "
            "WHERE i.id = ANY(%s::uuid[]) AND t.source_id IS NOT NULL "
            "UNION SELECT spl.source_id FROM cmap.intake_item i "
            "JOIN cmap.source_parent_link spl ON spl.parent_type = 'message' "
            "AND spl.origin = i.origin AND spl.parent_id = i.external_id "
            "WHERE i.id = ANY(%s::uuid[]) "
            "), related(source_id) AS ("
            "SELECT source_id FROM linked UNION "
            "SELECT sv.supersedes_source_id FROM cmap.source_version sv "
            "JOIN related r ON sv.source_id = r.source_id "
            # Own versions only, never look-alike guesses (#2030).
            "WHERE sv.origin = 'intake_update' "
            ") SELECT DISTINCT s.id::text, "
            "(s.map_eligible AND s.visibility_scope = 'workspace') AS is_map_eligible, "
            "(s.retracted_at IS NULL) AS is_live "
            "FROM cmap.source s JOIN related r ON r.source_id = s.id"
        )

    return [
        (str(source_id), bool(is_map_eligible), bool(is_live))
        for source_id, is_map_eligible, is_live in conn.execute(
            _item_sources_sql(),
            (list(item_ids), list(item_ids)),
        ).fetchall()
    ]


def invalidate_items_sources(
    conn: Any,
    item_ids: Sequence[str],
    *,
    explicit_revocation: bool = False,
    keep_held: frozenset[str] = frozenset(),
    spare: frozenset[str] = frozenset(),
) -> bool:
    rows = _item_sources(conn, item_ids)
    live_rows = [(sid, is_map) for sid, is_map, is_live in rows if is_live and sid not in spare]
    if not live_rows and not explicit_revocation:
        return False
    live_all_ids = sorted({sid for sid, _ in live_rows})
    live_map_ids = sorted({sid for sid, is_map in live_rows if is_map})
    invalidate_reports(
        conn,
        source_ids=live_all_ids,
        map_eligible=bool(live_map_ids),
        force_global=False,
        clear_legacy_communities=explicit_revocation,
        keep_held=keep_held,
    )
    if live_all_ids:
        conn.execute(
            "UPDATE cmap.source SET rights_version = ("
            "SELECT version FROM cmap.rights_version WHERE id = 1) "
            "WHERE id = ANY(%s::uuid[])",
            (live_all_ids,),
        )
    return True


def _invalidate_item_sources(
    conn: Any,
    item_id: str,
    *,
    explicit_revocation: bool = False,
    keep_held: frozenset[str] = frozenset(),
    spare: frozenset[str] = frozenset(),
) -> bool:
    return invalidate_items_sources(
        conn,
        [item_id],
        explicit_revocation=explicit_revocation,
        keep_held=keep_held,
        spare=spare,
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
    conn: Any,
    tenant_id: str,
    mailbox: str,
    *,
    kind: str,
    at: datetime,
    detail: str | None = None,
) -> str:
    """Classify a mailbox failure by scope, never by HTTP code alone. Returns the new state.

    ``detail`` is the provider's error code (letters only), kept beside the kind.
    """
    if kind in DENIAL:
        state = "denied"
    elif kind in TEMPORARY:
        state = "stale"
    else:
        state = "incomplete"
    current = None
    if state == "denied":
        lock_intake_source_changes(conn)
        current = conn.execute(
            "SELECT state FROM cmap.mailbox_freshness WHERE tenant_id = %s AND mailbox = %s",
            (tenant_id, mailbox),
        ).fetchone()
    # A freshness-only change can proceed while another mailbox holds the
    # intake lock. Preserve an existing denial atomically with the upsert.
    written = conn.execute(
        "INSERT INTO cmap.mailbox_freshness AS f (tenant_id, mailbox, state, safe_reason, updated_at) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, mailbox) DO UPDATE SET "
        "state = EXCLUDED.state, safe_reason = EXCLUDED.safe_reason, updated_at = EXCLUDED.updated_at "
        "WHERE f.state <> 'denied' OR EXCLUDED.state = 'denied' RETURNING state",
        (tenant_id, mailbox, state, f"{kind}:{detail}" if detail else kind, at),
    ).fetchone()
    if written is None:
        return "denied"
    if state == "denied" and (current is None or current[0] != "denied"):
        if intake_bridge.available(conn):
            for item_id, external, provider_id in conn.execute(
                "SELECT i.id, i.external_id, o.provider_id FROM cmap.mail_occurrence o "
                "JOIN cmap.intake_item i ON i.id = o.intake_item_id "
                "WHERE o.tenant_id = %s AND o.mailbox = %s AND o.removed_at IS NULL",
                (tenant_id, mailbox),
            ).fetchall():
                _publish_survivors(conn, item_id)
                intake_bridge.withdraw(conn, "mail", external, f"{tenant_id}:{mailbox}", provider_id)
        items = conn.execute(
            "SELECT DISTINCT intake_item_id::text FROM cmap.mail_occurrence "
            "WHERE tenant_id = %s AND mailbox = %s AND removed_at IS NULL",
            (tenant_id, mailbox),
        ).fetchall()
        if items:
            invalidate_items_sources(
                conn, [item_id for (item_id,) in items], explicit_revocation=True
            )
        for (item_id,) in items:
            if not usable_copies(conn, item_id):
                _withdraw(
                    conn,
                    item_id,
                    "permission_loss",
                    f"{tenant_id}:{mailbox}",
                    {"kind": kind},
                )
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


STALE_AFTER_HOURS = 2


UNKNOWN_FRESHNESS = {"checked_through": None, "behind": True, "behind_since": None}


def safe_mail_freshness() -> dict[str, Any]:
    """Freshness for a response; a lookup failure shows mail as behind.

    Never lets the freshness lookup fail an answer or a trace (#768 C2).
    """
    from brain.db import get_pool  # noqa: PLC0415

    try:
        with get_pool().connection(timeout=5) as conn:
            return mail_freshness_summary(conn)
    except Exception:  # noqa: BLE001
        log.warning("mail freshness lookup failed; showing mail as behind")
        return dict(UNKNOWN_FRESHNESS)


def mail_freshness_summary(conn: Any, tenant_id: str | None = None) -> dict[str, Any]:
    """C2: company-level mail freshness for answer screens (#768).

    Never names a mailbox or counts mailboxes: users see the Brain only.
    Denied mailboxes (unlicensed or departed) are excluded from coverage
    already, so they do not make mail look behind. ``checked_through`` is
    the oldest last-verified time among mailboxes Oracle reads; ``behind``
    is true when any read mailbox is incomplete or older than
    STALE_AFTER_HOURS, with ``behind_since`` its oldest verified time.
    Both cutoffs are unknown when any covered mailbox has never been verified.
    """
    from brain.intake.collect import _roster  # noqa: PLC0415

    tenant = tenant_id if tenant_id is not None else os.environ.get("AZURE_TENANT_ID") or "default"
    mailboxes = [p.email for p in _roster(conn) if p.email and ORIGIN in p.origins]
    row = conn.execute(
        "SELECT min(last_verified_at), "
        "  bool_or(last_verified_at IS NULL OR state <> 'fresh' "
        f"    OR last_verified_at < now() - interval '{STALE_AFTER_HOURS} hours'), "
        "  min(last_verified_at) FILTER (WHERE state <> 'fresh' "
        f"    OR last_verified_at < now() - interval '{STALE_AFTER_HOURS} hours'), "
        "  bool_or(last_verified_at IS NULL) "
        "FROM unnest(%s::text[]) AS roster(mailbox) "
        "LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = %s AND f.mailbox = roster.mailbox "
        "WHERE f.state IS DISTINCT FROM 'denied'",
        (mailboxes, tenant),
    ).fetchone()
    if row is None or row[1] is None or row[3]:
        return dict(UNKNOWN_FRESHNESS)
    return {
        "checked_through": row[0].isoformat() if row[0] else None,
        "behind": bool(row[1]),
        "behind_since": row[2].isoformat() if row[2] else None,
    }


BODY_BACKFILL_KEY = "b2_body_backfill_after"


def backfill_bodies(
    conn: Any,
    fetch: Any,
    *,
    limit: int = 2000,
    page: int = 100,
) -> dict[str, int]:
    """B2: add the full body to mail stored before capture (#768).

    Walks email rows in id order from a checkpoint kept in the email
    connector cursor; each page commits, so a restart resumes. ``fetch``
    returns the provider message for (mailbox, provider id) or ``None``.
    The full body passes the same credential screen as new mail; identity
    text and hash never change, and blanked or retracted rows are skipped.
    """
    from brain.intake.clean import capture_body

    report = {"checked": 0, "added": 0, "unreadable": 0, "screened": 0, "done": 0}
    row = conn.execute(
        "SELECT cursor->>%s FROM cmap.connector_state WHERE origin = 'email'",
        (BODY_BACKFILL_KEY,),
    ).fetchone()
    after = (row and row[0]) or "00000000-0000-0000-0000-000000000000"
    while report["checked"] < limit:
        started = datetime.now(UTC)
        rows = conn.execute(
            "SELECT i.id::text, o.mailbox, o.provider_id, i.body_text FROM cmap.intake_item i "
            "JOIN LATERAL (SELECT mailbox, provider_id FROM cmap.mail_occurrence "
            "WHERE intake_item_id = i.id AND removed_at IS NULL ORDER BY mailbox LIMIT 1) o "
            "ON true WHERE i.origin = 'email' AND i.id > %s::uuid "
            "AND i.drop_reason IS DISTINCT FROM 'secret' AND i.retracted_at IS NULL "
            "AND NOT i.raw ? 'body' ORDER BY i.id LIMIT %s",
            (after, min(page, limit - report["checked"])),
        ).fetchall()
        if not rows:
            report["done"] = 1
            break
        conn.commit()
        reads = [(row, fetch(row[1], row[2])) for row in rows]
        before = report["added"]
        for (item_id, _mailbox, _provider_id, body_text), m in reads:
            report["checked"] += 1
            after = item_id
            if not isinstance(m, dict):
                report["unreadable"] += 1
                continue
            capture_body(m)
            if "body" not in m:
                continue
            extra = {k: m[k] for k in ("body", "capture_gap") if k in m}
            if contains_secret(body_text, extra):
                report["screened"] += 1
                continue
            strip_passwords([extra])
            if _recover_history(conn, item_id, extra):
                report["added"] += 1
                if intake_bridge.available(conn):
                    _publish_survivors(conn, item_id)
        if intake_bridge.available(conn):
            collected = sum(isinstance(msg, dict) and "body" in msg for _, msg in reads)
            intake_bridge.coverage(
                conn, "mail_body_backfill", "batch", started,
                intake_bridge.Coverage(len(rows), collected, report["added"] - before),
            )
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = cursor || jsonb_build_object(%s::text, %s::text) "
            "WHERE origin = 'email'",
            (BODY_BACKFILL_KEY, after),
        )
        conn.commit()
    return report
