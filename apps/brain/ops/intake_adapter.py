# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Write one message and its copies without reopening its conversation."""

import hashlib
import html
import re
from dataclasses import dataclass, replace
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from brain.intake.screen import (
    _CREDENTIAL_SPAN,
    _LABEL,
    REDACTED_CREDENTIAL,
    _redact_raw,
    _redact_text,
)
from ops.graph_store import lock_graph_writes
from ops.privacy import Json
from ops.reply_split import split_reply


@dataclass(frozen=True)
class Message:
    origin: str
    external_id: str
    body_text: str
    mailbox_or_channel: str
    provider_copy_id: str
    conversation_key: str | None = None
    author: str | None = None
    sent_at: datetime | None = None
    teams_message_key: str | None = None
    visibility_scope: str | None = None
    allowed_employee_ids: tuple[UUID, ...] | None = None
    raw_meta: dict[str, Json] | None = None
    restore_copy: bool = False


def sanitize_text(text: str) -> str:
    return _redact_text(text)[0].replace("\x00", "")


_LABEL_PREFIX = re.compile(_LABEL, re.IGNORECASE)
_AUTH_SCHEME = re.compile(r"^(bearer|basic)[ \t]+", re.IGNORECASE)


def _credential_values(text: str) -> set[str]:
    values = set()
    for span in _CREDENTIAL_SPAN.finditer(html.unescape(text)):
        matched = span[0]
        label = _LABEL_PREFIX.match(matched)
        value = matched[label.end():] if label else matched
        value = _AUTH_SCHEME.sub("", value).strip("\"'")
        if value and value != REDACTED_CREDENTIAL:
            values.add(value)
    return values


def _sanitize_message(message: Message) -> Message:
    known = _credential_values(message.body_text)
    repeats = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(value) for value in sorted(known, key=len, reverse=True)) + r")(?!\w)"
    ) if known else None

    def clean(value: str) -> str:
        safe = sanitize_text(value)
        return repeats.sub(REDACTED_CREDENTIAL, safe) if repeats is not None else safe

    def optional(value: str | None) -> str | None:
        return None if value is None else clean(value)

    def clean_meta(value: Json) -> Json:
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, dict):
            return {clean(key): clean_meta(part) for key, part in value.items()}
        if isinstance(value, list):
            return [clean_meta(part) for part in value]
        return value

    metadata, _ = _redact_raw(message.raw_meta)
    return replace(
        message,
        body_text=clean(message.body_text),
        author=optional(message.author),
        conversation_key=optional(message.conversation_key),
        raw_meta=cast(dict[str, Json] | None, clean_meta(cast(Json, metadata))),
    )


def compute_independence_key(
    origin: str, external_id: str, *, teams_message_key: str | None = None
) -> str:
    """Use the same canonical Teams message key for a chat and its notification."""
    if teams_message_key and origin in {"mail", "teams_chat"}:
        origin, external_id = "teams_chat", teams_message_key
    return f"{origin}:{external_id}"


def ingest_message(conn: Connection[TupleRow], message: Message) -> int:
    """Append changed content once; a retry adds only missing provider copies."""
    message = _sanitize_message(message)
    digest = hashlib.sha256(message.body_text.encode("utf-8")).hexdigest()
    allowed = list(message.allowed_employee_ids) if message.allowed_employee_ids is not None else None
    with conn.transaction():
        lock_graph_writes(conn)
        conn.execute(
            "INSERT INTO ops.evidence_item "
            "(origin, external_id, conversation_key, visibility_scope, allowed_employee_ids) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (origin, external_id) DO NOTHING",
            (
                message.origin,
                message.external_id,
                message.conversation_key,
                message.visibility_scope,
                allowed,
            ),
        )
        item = conn.execute(
            "SELECT id, erased_at, retracted_at, quarantined FROM ops.evidence_item "
            "WHERE origin = %s AND external_id = %s "
            "FOR UPDATE",
            (message.origin, message.external_id),
        ).fetchone()
        if item is None or item[1] is not None:
            raise ValueError("evidence item missing or erased")
        evidence_id = int(item[0])
        if item[2] is not None and not message.restore_copy:
            return evidence_id
        if item[3]:
            return evidence_id
        conn.execute(
            "UPDATE ops.evidence_item SET retracted_at = NULL, visibility_scope = %s, "
            "allowed_employee_ids = %s WHERE id = %s AND "
            "(retracted_at IS NOT NULL OR visibility_scope IS DISTINCT FROM %s "
            "OR allowed_employee_ids IS DISTINCT FROM %s)",
            (message.visibility_scope, allowed, evidence_id, message.visibility_scope, allowed),
        )
        previous = conn.execute(
            "SELECT revision_no, content_hash, erased_at, raw_meta FROM ops.evidence_revision "
            "WHERE evidence_id = %s ORDER BY revision_no DESC LIMIT 1",
            (evidence_id,),
        ).fetchone()
        if previous is not None and previous[2] is not None:
            raise ValueError("evidence revision erased")
        if previous is None or previous[1] != digest or previous[3] != message.raw_meta:
            revision = conn.execute(
                "INSERT INTO ops.evidence_revision (evidence_id, revision_no, content_hash, "
                "body_text, raw_meta) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (
                    evidence_id,
                    1 if previous is None else int(previous[0]) + 1,
                    digest,
                    message.body_text,
                    Jsonb(message.raw_meta) if message.raw_meta is not None else None,
                ),
            ).fetchone()
            assert revision is not None
            spans = split_reply(
                message.body_text, author=message.author, sent_at=message.sent_at
            )
            with conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO ops.evidence_span (evidence_id, revision_id, span_index, "
                    "byte_start, byte_end, span_text, said_by, relayed_by, said_at, has_private_cut) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            evidence_id,
                            revision[0],
                            index,
                            span.byte_start,
                            span.byte_end,
                            span.text,
                            span.said_by,
                            span.relayed_by,
                            span.said_at,
                            span.has_private_cut,
                        )
                        for index, span in enumerate(spans)
                    ],
                )
        conn.execute(
            "INSERT INTO ops.evidence_occurrence (evidence_id, mailbox_or_channel, "
            "provider_copy_id, independence_key) VALUES (%s, %s, %s, %s) ON CONFLICT "
            "(evidence_id, mailbox_or_channel, provider_copy_id) DO UPDATE SET "
            "usable = true, revoked_at = NULL WHERE %s AND NOT ops.evidence_occurrence.usable",
            (
                evidence_id,
                message.mailbox_or_channel,
                message.provider_copy_id,
                compute_independence_key(
                    message.origin,
                    message.external_id,
                    teams_message_key=message.teams_message_key,
                ),
                message.restore_copy,
            ),
        )
    return evidence_id


def revoke_occurrence(
    conn: Connection[TupleRow],
    evidence_id: int,
    mailbox_or_channel: str,
    provider_copy_id: str,
) -> bool:
    """Revoke a copy once and bump the version in the same transaction."""
    return (
        conn.execute(
            "UPDATE ops.evidence_occurrence SET usable = false, revoked_at = now() "
            "WHERE evidence_id = %s AND mailbox_or_channel = %s AND provider_copy_id = %s "
            "AND revoked_at IS NULL",
            (evidence_id, mailbox_or_channel, provider_copy_id),
        ).rowcount
        == 1
    )


def record_coverage_window(
    conn: Connection[TupleRow],
    *,
    connector: str,
    scope_key: str,
    window_start: datetime,
    window_end: datetime,
    upstream_count: int | None,
    held_count: int,
) -> None:
    """Record an observed count or unknown upstream coverage for an exact window."""
    conn.execute(
        "INSERT INTO ops.coverage_window (connector, scope_key, window_start, window_end, "
        "upstream_count, held_count) VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (connector, scope_key, window_start, window_end) DO UPDATE SET "
        "upstream_count = EXCLUDED.upstream_count, held_count = EXCLUDED.held_count, measured_at = now()",
        (connector, scope_key, window_start, window_end, upstream_count, held_count),
    )
