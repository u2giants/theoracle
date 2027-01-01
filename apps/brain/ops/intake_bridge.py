# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Translate verified collector observations into the operational ledger.

The collector owns the connection and commit. Provider calls must finish before
entering the write transaction. Receipts carry dispositions and counts only.
"""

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
from ops.revocation import revoke_by_external_id
from ops.sheets import store_sheet_rows

type SheetKind = Literal["xlsx", "csv", "tsv"]


def available(conn: Connection[TupleRow]) -> bool:
    """Legacy-only installations may run before the ops migrations are installed."""
    cursor = conn.execute("SELECT to_regclass('ops.coverage_window') IS NOT NULL", ())
    return cursor is not None and cursor.fetchone() == (True,)


def safe_key(value: str) -> str:
    return value if sanitize_text(value) == value else sha256(value.encode()).hexdigest()


def publish(conn: Connection[TupleRow], message: Message) -> int:
    return ingest_message(conn, replace(
        message,
        external_id=safe_key(message.external_id),
        mailbox_or_channel=safe_key(message.mailbox_or_channel),
        provider_copy_id=safe_key(message.provider_copy_id),
        teams_message_key=safe_key(message.teams_message_key) if message.teams_message_key else None,
    ))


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
