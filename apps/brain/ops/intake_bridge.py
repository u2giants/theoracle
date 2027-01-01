# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Translate verified collector observations into the operational ledger.

The collector owns the connection and commit. Provider calls must finish before
entering the write transaction. Receipts carry dispositions and counts only.
"""

import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.intake_adapter import (
    Message,
    ingest_message,
    record_coverage_window,
    sanitize_text,
)
from ops.privacy import Json
from ops.queue import enqueue_on_conn
from ops.revocation import revoke_by_external_id
from ops.sheets import store_sheet_rows

type SheetKind = Literal["xlsx", "csv", "tsv"]
_OBLIGATION_ORIGINS = frozenset({"mail", "teams_chat", "clickup_private_task"})
_LIVE_OBLIGATION_TIER = 10


def _forward_cutoff() -> datetime:
    """Reject historical re-syncs from entering the live LLM obligation queue."""
    floor = datetime.now(UTC) - timedelta(days=2)
    raw = os.getenv("OPS_OBLIGATION_FORWARD_SINCE", "").strip()
    if raw:
        try:
            configured = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if configured.tzinfo is None:
                configured = configured.replace(tzinfo=UTC)
            return max(floor, configured)
        except ValueError:
            pass
    return floor


def available(conn: Connection[TupleRow]) -> bool:
    """Legacy-only installations may run before the ops migrations are installed."""
    cursor = conn.execute("SELECT to_regclass('ops.coverage_window') IS NOT NULL", ())
    return cursor is not None and cursor.fetchone() == (True,)


def safe_key(value: str) -> str:
    return value if sanitize_text(value) == value else sha256(value.encode()).hexdigest()


def enqueue_live_obligation(
    conn: Connection[TupleRow],
    evidence_id: int,
    origin: str,
    *,
    sent_at: datetime | None,
) -> int | None:
    """Enqueue a newly arriving message for forward-only triage and obligation tracking."""
    if origin not in _OBLIGATION_ORIGINS:
        return None
    if sent_at is not None:
        aware = sent_at if sent_at.tzinfo is not None else sent_at.replace(tzinfo=UTC)
        if aware < _forward_cutoff():
            return None
    if conn.execute("SELECT to_regclass('ops.job') IS NOT NULL").fetchone() != (True,):
        return None
    rev = conn.execute(
        "SELECT id, content_hash, body_text FROM ops.evidence_revision "
        "WHERE evidence_id = %s AND erased_at IS NULL ORDER BY revision_no DESC LIMIT 1",
        (evidence_id,),
    ).fetchone()
    if rev is None or not isinstance(rev[2], str) or not rev[2].strip():
        return None
    revision_id = int(rev[0])
    has_dated_span = conn.execute(
        "SELECT 1 FROM ops.evidence_span WHERE revision_id = %s AND said_at IS NOT NULL LIMIT 1",
        (revision_id,),
    ).fetchone()
    if has_dated_span is None:
        return None
    work_piece_key = f"{origin}:{evidence_id}"
    fingerprint = sha256(f"{evidence_id}:{revision_id}:{rev[1]}".encode()).hexdigest()
    return enqueue_on_conn(
        conn,
        work_piece_key,
        "observations",
        fingerprint,
        {"evidence_id": evidence_id, "revision_id": revision_id, "mode": "live"},
        priority_tier=_LIVE_OBLIGATION_TIER,
    )


def publish(
    conn: Connection[TupleRow],
    message: Message,
    *,
    track_obligations: bool = False,
) -> int:
    evidence_id = ingest_message(conn, replace(
        message,
        external_id=safe_key(message.external_id),
        mailbox_or_channel=safe_key(message.mailbox_or_channel),
        provider_copy_id=safe_key(message.provider_copy_id),
        teams_message_key=safe_key(message.teams_message_key) if message.teams_message_key else None,
    ))
    if track_obligations:
        enqueue_live_obligation(conn, evidence_id, message.origin, sent_at=message.sent_at)
    return evidence_id


def withdraw(
    conn: Connection[TupleRow],
    origin: str,
    external_id: str,
    channel: str | None = None,
    copy_id: str | None = None,
) -> None:
    revoke_by_external_id(
        conn, origin, safe_key(external_id),
        mailbox_or_channel=safe_key(channel) if channel is not None else None,
        provider_copy_id=safe_key(copy_id) if copy_id is not None else None,
    )


def withdraw_source(conn: Connection[TupleRow], source_id: str) -> None:
    """A retained reader changed an existing source's eligibility or audience."""
    external = f"source:{source_id}"
    for (origin,) in conn.execute(
        "SELECT origin FROM ops.evidence_item WHERE external_id = %s AND retracted_at IS NULL",
        (external,),
    ).fetchall():
        withdraw(conn, str(origin), external)


def receipt(
    conn: Connection[TupleRow], surface: str, subject: str, disposition: str,
    *, details: dict[str, Json] | None = None,
) -> None:
    publish(conn, Message(
        "intake_receipt", f"{surface}:{subject}", "", surface, "receipt",
        raw_meta={"disposition": disposition, **(details or {})},
    ))


@dataclass(frozen=True)
class Coverage:
    expected: int | None
    collected: int
    searchable: int


def coverage(
    conn: Connection[TupleRow], connector: str, scope: str, start: datetime,
    counts: Coverage, *, end: datetime | None = None,
) -> None:
    end = max(end or datetime.now(UTC), start + timedelta(microseconds=1))
    for metric, count in ((connector, counts.searchable), (f"{connector}:collected", counts.collected)):
        record_coverage_window(
            conn, connector=metric, scope_key=safe_key(scope), window_start=start,
            window_end=end, upstream_count=counts.expected, held_count=count,
        )


def workbook(
    conn: Connection[TupleRow], message: Message, data: bytes, *, kind: SheetKind,
    allowed_sheets: frozenset[str] | None = None,
) -> int:
    with conn.transaction():
        item = publish(conn, message)
        return store_sheet_rows(
            conn, item, data, kind=kind, origin_system=message.origin, allowed_sheets=allowed_sheets,
        )
