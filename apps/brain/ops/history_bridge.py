# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Idempotent, batched, zero-AI-cost bridge from retained cmap history into ops.

Copies eligible retained documents, business rules, spreadsheets, emails,
Teams chats, and ClickUp messages from Ashburn Postgres staging tables into
ops.evidence_item / ops.evidence_revision / ops.evidence_span /
ops.evidence_occurrence / ops.sheet_row while preserving every privacy scope,
allowed_employee_ids list, OPS-14 attachment gate, and multi-copy mailbox
revocation link.

Never calls an AI provider, never enqueues historical ops.job obligations,
and never copies incompatible legacy embeddings into ops.evidence_span.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Literal, cast
from uuid import UUID

import httpx
from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from brain.intake.clean import html_to_text
from brain.read.detect import read_kind
from ops import intake_bridge
from ops.db import connect
from ops.graph_store import lock_graph_writes
from ops.intake_adapter import (
    Message,
    _sanitize_message,
    compute_independence_key,
    sanitize_text,
)
from ops.privacy import Json
from ops.reply_split import Span, split_reply

logger = logging.getLogger(__name__)

StageName = Literal["rules", "sources", "sheets", "messages"]
ALL_STAGES: tuple[StageName, ...] = ("rules", "sources", "sheets", "messages")
_SHEET_RE = re.compile(r"\.(?:xlsx|csv|tsv)$", re.IGNORECASE)
_OPS14_READ = "explains_operations"


@dataclass
class BridgeCounts:
    rules_items: int = 0
    rules_spans: int = 0
    sources_items: int = 0
    sources_spans: int = 0
    sources_skipped: int = 0
    sheets_items: int = 0
    sheets_rows: int = 0
    sheets_failed: int = 0
    messages_items: int = 0
    messages_spans: int = 0
    messages_occurrences: int = 0
    messages_skipped: int = 0


def _source_origin(origin: str | None, provider_type: str | None, scope: str) -> str:
    if origin == "email":
        return "mail"
    if origin == "teams_chat":
        return "teams_file"
    if origin == "teams_meeting":
        return "teams_meeting"
    if origin == "clickup" and provider_type == "attachment" and scope == "workspace":
        return "clickup_private_file"
    if scope == "workspace":
        return "workspace_doc"
    return "clickup_doc_restricted" if origin == "clickup" else "uploaded_file_restricted"


def _effective_timestamp(effective_date: object, created_at: datetime | None) -> datetime | None:
    if isinstance(effective_date, datetime):
        return effective_date
    if hasattr(effective_date, "year") and hasattr(effective_date, "month") and hasattr(effective_date, "day"):
        return datetime.combine(effective_date, time.min, tzinfo=UTC)  # type: ignore[arg-type]
    return created_at


def _chunk_spans(
    chunks: Sequence[str],
    *,
    said_at: datetime | None,
) -> tuple[str, list[Span]]:
    """Build exact UTF-8 byte spans over sanitized retained chunks."""
    cleaned = [safe for chunk in chunks if chunk and (safe := sanitize_text(chunk)).strip()]
    if not cleaned:
        return "", []
    parts: list[str] = []
    spans: list[Span] = []
    offset = 0
    for idx, text in enumerate(cleaned):
        if idx > 0:
            parts.append("\n")
            offset += 1
        encoded = text.encode("utf-8")
        end = offset + len(encoded)
        parts.append(text)
        spans.append(Span(offset, end, text, None, None, said_at, False))
        offset = end
    return "".join(parts), spans


def _upsert_prechunked_item(
    conn: Connection[TupleRow],
    *,
    origin: str,
    external_id: str,
    mailbox_or_channel: str,
    provider_copy_id: str,
    visibility_scope: str | None,
    allowed_employee_ids: tuple[UUID, ...] | None,
    body_text: str,
    spans: Sequence[Span],
    raw_meta: dict[str, Json] | None,
) -> tuple[int, bool, int]:
    """Insert an evidence item + revision + spans if not already bridged."""
    safe_ext = intake_bridge.safe_key(external_id)
    safe_channel = intake_bridge.safe_key(mailbox_or_channel)
    safe_copy = intake_bridge.safe_key(provider_copy_id)
    allowed = list(allowed_employee_ids) if allowed_employee_ids is not None else None
    existing = conn.execute(
        "SELECT id, retracted_at, erased_at, quarantined, visibility_scope, allowed_employee_ids "
        "FROM ops.evidence_item WHERE origin = %s AND external_id = %s",
        (origin, safe_ext),
    ).fetchone()
    if existing is not None:
        evidence_id = int(existing[0])
        if existing[1] is not None or existing[2] is not None or existing[3]:
            return evidence_id, False, 0
        perms_changed = (
            existing[4] != visibility_scope or existing[5] != allowed
        )
        if perms_changed:
            lock_graph_writes(conn)
            conn.execute(
                "UPDATE ops.evidence_item SET visibility_scope = %s, allowed_employee_ids = %s "
                "WHERE id = %s AND (visibility_scope IS DISTINCT FROM %s "
                "OR allowed_employee_ids IS DISTINCT FROM %s)",
                (visibility_scope, allowed, evidence_id, visibility_scope, allowed),
            )
        has_span = conn.execute(
            "SELECT 1 FROM ops.evidence_span WHERE evidence_id = %s LIMIT 1",
            (evidence_id,),
        ).fetchone()
        if has_span is not None:
            return evidence_id, False, 0

    digest = hashlib.sha256(body_text.encode("utf-8")).hexdigest()
    lock_graph_writes(conn)
    conn.execute(
        "INSERT INTO ops.evidence_item "
        "(origin, external_id, visibility_scope, allowed_employee_ids) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (origin, external_id) DO NOTHING",
        (origin, safe_ext, visibility_scope, allowed),
    )
    item = conn.execute(
        "SELECT id, erased_at, retracted_at, quarantined FROM ops.evidence_item "
        "WHERE origin = %s AND external_id = %s FOR UPDATE",
        (origin, safe_ext),
    ).fetchone()
    if item is None or item[1] is not None or item[2] is not None or item[3]:
        return int(item[0]) if item else 0, False, 0
    evidence_id = int(item[0])
    previous = conn.execute(
        "SELECT revision_no, content_hash, erased_at FROM ops.evidence_revision "
        "WHERE evidence_id = %s ORDER BY revision_no DESC LIMIT 1",
        (evidence_id,),
    ).fetchone()
    if previous is not None and previous[2] is not None:
        return evidence_id, False, 0
    spans_inserted = 0
    if previous is None or previous[1] != digest:
        rev_row = conn.execute(
            "INSERT INTO ops.evidence_revision "
            "(evidence_id, revision_no, content_hash, body_text, raw_meta) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (
                evidence_id,
                1 if previous is None else int(previous[0]) + 1,
                digest,
                body_text,
                Jsonb(raw_meta) if raw_meta is not None else None,
            ),
        ).fetchone()
        assert rev_row is not None
        revision_id = int(rev_row[0])
        if spans:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ops.evidence_span "
                    "(evidence_id, revision_id, span_index, byte_start, byte_end, "
                    "span_text, said_by, relayed_by, said_at, has_private_cut) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            evidence_id,
                            revision_id,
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
            spans_inserted = len(spans)
    conn.execute(
        "INSERT INTO ops.evidence_occurrence "
        "(evidence_id, mailbox_or_channel, provider_copy_id, independence_key) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (evidence_id, mailbox_or_channel, provider_copy_id) "
        "DO NOTHING",
        (
            evidence_id,
            safe_channel,
            safe_copy,
            compute_independence_key(origin, safe_ext),
        ),
    )
    return evidence_id, True, spans_inserted


def _rule_ref_index(conn: Connection[TupleRow]) -> dict[str, str]:
    """Map normalized docs/business-rules/<file>#<anchor> suffix to canonical source_ref."""
    mapping: dict[str, str] = {}
    for (source_ref,) in conn.execute(
        "SELECT DISTINCT source_ref FROM ops.expectation_version "
        "WHERE expectation_kind = 'business_rule' AND source_ref IS NOT NULL "
        "AND valid_from <= now() AND (valid_to IS NULL OR now() < valid_to)"
    ).fetchall():
        ref = str(source_ref)
        marker = "docs/business-rules/"
        pos = ref.find(marker)
        if pos >= 0:
            mapping[ref[pos:].lower()] = ref
    return mapping


def bridge_business_rules(
    conn: Connection[TupleRow],
    *,
    dry_run: bool = False,
    limit: int | None = None,
) -> tuple[int, int]:
    """Bridge active POP Business Logic Library passages as origin='business_rule'."""
    ref_map = _rule_ref_index(conn)
    sql = (
        "SELECT s.id::text, s.title, s.external_ref, s.created_at, s.effective_date, "
        "c.ordinal, c.text, c.locator "
        "FROM cmap.source s "
        "JOIN cmap.chunk c ON c.source_id = s.id "
        "WHERE s.origin = 'business_rules' AND s.retracted_at IS NULL "
        "AND s.quarantine_reason IS NULL AND s.read_state IN ('read', 'partial') "
        "ORDER BY s.id, c.ordinal"
    )
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sql).fetchall()
    grouped: dict[str, tuple[str, str, str, str, str, datetime | None, list[str]]] = {}
    for sid, title, external_ref, created_at, eff_date, ordinal, text, locator in rows:
        if not isinstance(text, str) or not text.strip():
            continue
        loc = locator if isinstance(locator, dict) else {}
        permalink = str(loc.get("permalink") or "")
        topic = str(loc.get("topic") or external_ref or "")
        marker = "docs/business-rules/"
        matched_ref = None
        if permalink and (pos := permalink.find(marker)) >= 0:
            matched_ref = ref_map.get(permalink[pos:].lower())
        ext_id = matched_ref or permalink or f"source:{sid}:{ordinal}"
        heading_path = loc.get("heading_path")
        heading = (
            " > ".join(str(part) for part in heading_path)
            if isinstance(heading_path, list) and heading_path
            else str(title or topic)
        )
        if ext_id not in grouped:
            grouped[ext_id] = (
                str(title or heading),
                topic,
                heading,
                str(loc.get("rule_status") or ""),
                permalink,
                _effective_timestamp(eff_date, created_at),
                [],
            )
        grouped[ext_id][6].append(text)

    items = spans = 0
    for ext_id, (title_s, topic, heading, rule_status, permalink, said_at, texts) in grouped.items():
        body, chunk_spans = _chunk_spans(texts, said_at=said_at)
        if not body:
            continue
        meta: dict[str, Json] = {
            "title": sanitize_text(title_s),
            "topic": sanitize_text(topic),
            "heading": sanitize_text(heading),
            "rule_status": sanitize_text(rule_status),
            "permalink": sanitize_text(permalink),
            "bridged_from": "cmap.source",
        }
        if dry_run:
            items += 1
            spans += len(chunk_spans)
            continue
        with conn.transaction():
            _, written, added_spans = _upsert_prechunked_item(
                conn,
                origin="business_rule",
                external_id=ext_id,
                mailbox_or_channel="shared-db",
                provider_copy_id=ext_id,
                visibility_scope="workspace",
                allowed_employee_ids=None,
                body_text=body,
                spans=chunk_spans,
                raw_meta=meta,
            )
            if written:
                items += 1
                spans += added_spans
    return items, spans


_ELIGIBLE_SOURCE_PREDICATE = """
    s.retracted_at IS NULL
    AND s.quarantine_reason IS NULL
    AND s.read_state IN ('read', 'partial')
    AND s.visibility_scope <> 'quarantined'
    AND (s.origin IS NULL OR s.origin IN ('email', 'teams_chat', 'clickup', 'teams_meeting'))
    AND NOT (coalesce(s.origin, '') IN ('email', 'teams_chat', 'clickup') AND s.kind = 'transcript')
    AND (
        coalesce(s.origin, '') NOT IN ('email', 'teams_chat')
        OR EXISTS (
            SELECT 1 FROM cmap.source_parent_link l
            WHERE l.source_id = s.id
              AND l.retracted_at IS NULL
              AND l.locator->'acl'->>'scope' IS DISTINCT FROM 'quarantined'
              AND (
                  l.origin <> 'email'
                  OR (
                      l.locator->>'email_file_text' = 'explains_operations'
                      AND EXISTS (
                          SELECT 1 FROM cmap.intake_item i
                          JOIN cmap.mail_occurrence o
                            ON o.intake_item_id = i.id AND o.removed_at IS NULL
                          LEFT JOIN cmap.mailbox_freshness f
                            ON f.tenant_id = o.tenant_id AND f.mailbox = o.mailbox
                          WHERE i.origin = 'email'
                            AND i.external_id = l.parent_id
                            AND i.retracted_at IS NULL
                            AND NOT i.restricted_review
                            AND NOT i.suppress_recollect
                            AND i.drop_reason IS DISTINCT FROM 'secret'
                            AND f.state IS DISTINCT FROM 'denied'
                      )
                  )
              )
        )
    )
"""


def bridge_sources(
    conn: Connection[TupleRow],
    *,
    batch_size: int = 200,
    dry_run: bool = False,
    limit: int | None = None,
) -> tuple[int, int, int]:
    """Bridge eligible retained non-transcript, non-spreadsheet cmap.source rows."""
    items = spans = skipped = 0
    last_id: UUID | None = None
    remaining = limit
    while True:
        page_limit = min(batch_size, remaining) if remaining is not None else batch_size
        if page_limit <= 0:
            break
        rows = conn.execute(
            f"""
            SELECT s.id, s.xmin::text, s.origin, s.kind, s.title, s.original_filename,
                   s.storage_path, s.visibility_scope, s.allowed_employee_ids,
                   s.provider_item_type, s.effective_date, s.created_at
            FROM cmap.source s
            WHERE {_ELIGIBLE_SOURCE_PREDICATE}
              AND NOT (s.kind IN ('xlsx', 'csv', 'tsv')
                       OR coalesce(s.storage_path, '') ~* '\\.(xlsx|csv|tsv)$')
              AND (%s::uuid IS NULL OR s.id > %s::uuid)
            ORDER BY s.id
            LIMIT %s
            """,
            (last_id, last_id, page_limit),
        ).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        if remaining is not None:
            remaining -= len(rows)

        source_ids = [row[0] for row in rows]
        chunk_map: dict[UUID, list[str]] = {sid: [] for sid in source_ids}
        for sid, text in conn.execute(
            "SELECT source_id, text FROM cmap.chunk "
            "WHERE source_id = ANY(%s) ORDER BY source_id, ordinal",
            (source_ids,),
        ).fetchall():
            if isinstance(text, str) and text.strip():
                chunk_map[sid].append(text)

        if dry_run:
            for row in rows:
                sid = row[0]
                if chunk_map[sid]:
                    items += 1
                    spans += len(chunk_map[sid])
                else:
                    skipped += 1
            continue

        for (
            sid,
            generation,
            origin,
            kind,
            title,
            filename,
            _path,
            scope,
            allowed,
            provider_type,
            eff_date,
            created_at,
        ) in rows:
            chunks = chunk_map[sid]
            if not chunks:
                skipped += 1
                continue
            resolved_origin = _source_origin(origin, provider_type, str(scope or "workspace"))
            ext_id = f"source:{sid}"
            body, chunk_spans = _chunk_spans(
                chunks,
                said_at=_effective_timestamp(eff_date, created_at),
            )
            if not body:
                skipped += 1
                continue
            meta: dict[str, Json] = {
                "source_generation": str(generation),
                "bridged_from": "cmap.source",
                "kind": sanitize_text(str(kind or "")),
            }
            if title:
                meta["title"] = sanitize_text(str(title))
            if filename:
                meta["filename"] = sanitize_text(str(filename))
            allowed_uuids = (
                tuple(UUID(str(value)) for value in allowed)
                if allowed is not None
                else None
            )
            with conn.transaction():
                _, written, added_spans = _upsert_prechunked_item(
                    conn,
                    origin=resolved_origin,
                    external_id=ext_id,
                    mailbox_or_channel=ext_id,
                    provider_copy_id=str(sid),
                    visibility_scope=str(scope) if scope is not None else None,
                    allowed_employee_ids=allowed_uuids,
                    body_text=body,
                    spans=chunk_spans,
                    raw_meta=meta,
                )
                if written:
                    items += 1
                    spans += added_spans
                else:
                    skipped += 1
                intake_bridge.receipt(
                    conn,
                    "source_read",
                    str(sid),
                    "read",
                    details={"generation": str(generation), "bridged": True},
                )
    return items, spans, skipped


def bridge_sheets(
    conn: Connection[TupleRow],
    *,
    batch_size: int = 50,
    dry_run: bool = False,
    limit: int | None = None,
) -> tuple[int, int, int]:
    """Bridge eligible retained spreadsheets from Spaces into ops.sheet_row."""
    from brain import storage
    from brain.read.office import OfficeReadError

    items = total_rows = failed = 0
    last_id: UUID | None = None
    remaining = limit
    while True:
        page_limit = min(batch_size, remaining) if remaining is not None else batch_size
        if page_limit <= 0:
            break
        rows = conn.execute(
            f"""
            SELECT s.id, s.xmin::text, s.origin, s.kind, s.title, s.original_filename,
                   s.storage_path, s.visibility_scope, s.allowed_employee_ids,
                   s.provider_item_type, s.effective_date, s.created_at
            FROM cmap.source s
            WHERE {_ELIGIBLE_SOURCE_PREDICATE}
              AND (s.kind IN ('xlsx', 'csv', 'tsv')
                   OR coalesce(s.storage_path, '') ~* '\\.(xlsx|csv|tsv)$')
              AND NOT EXISTS (
                  SELECT 1 FROM ops.evidence_item ei
                  JOIN ops.sheet_row sr ON sr.workbook_item_id = ei.id
                  WHERE ei.external_id = 'source:' || s.id::text
              )
              AND (%s::uuid IS NULL OR s.id > %s::uuid)
            ORDER BY s.id
            LIMIT %s
            """,
            (last_id, last_id, page_limit),
        ).fetchall()
        conn.commit()
        if not rows:
            break
        last_id = rows[-1][0]
        if remaining is not None:
            remaining -= len(rows)

        for (
            sid,
            generation,
            origin,
            kind,
            title,
            filename,
            path,
            scope,
            allowed,
            provider_type,
            eff_date,
            created_at,
        ) in rows:
            resolved_kind = read_kind(str(kind or ""), str(path or filename or ""))
            if resolved_kind not in ("xlsx", "csv", "tsv") or not path:
                continue
            if dry_run:
                items += 1
                continue
            sheet_links = conn.execute(
                """
                SELECT l.locator->'read_sheets' FROM cmap.source_parent_link l
                WHERE l.source_id = %s
                  AND l.retracted_at IS NULL
                  AND l.locator->'acl'->>'scope' IS DISTINCT FROM 'quarantined'
                  AND (
                      l.origin <> 'email'
                      OR (
                          l.locator->>'email_file_text' = %s
                          AND EXISTS (
                              SELECT 1 FROM cmap.intake_item i
                              JOIN cmap.mail_occurrence o
                                ON o.intake_item_id = i.id AND o.removed_at IS NULL
                              LEFT JOIN cmap.mailbox_freshness f
                                ON f.tenant_id = o.tenant_id AND f.mailbox = o.mailbox
                              WHERE i.origin = 'email'
                                AND i.external_id = l.parent_id
                                AND i.retracted_at IS NULL
                                AND NOT i.restricted_review
                                AND NOT i.suppress_recollect
                                AND i.drop_reason IS DISTINCT FROM 'secret'
                                AND f.state IS DISTINCT FROM 'denied'
                          )
                      )
                  )
                """,
                (sid, _OPS14_READ),
            ).fetchall()
            conn.commit()
            allowed_sheets = frozenset(
                str(name)
                for (sheets_val,) in sheet_links
                if isinstance(sheets_val, list)
                for name in sheets_val
                if isinstance(name, str) and name
            )
            try:
                data = storage.get_storage().download(str(path))
            except (storage.StorageError, httpx.HTTPError) as exc:
                logger.warning("history_bridge sheet download failed sid=%s: %s", sid, type(exc).__name__)
                failed += 1
                continue
            resolved_origin = _source_origin(origin, provider_type, str(scope or "workspace"))
            ext_id = f"source:{sid}"
            meta: dict[str, Json] = {
                "source_generation": str(generation),
                "bridged_from": "cmap.source",
                "kind": resolved_kind,
            }
            if title:
                meta["title"] = sanitize_text(str(title))
            if filename:
                meta["filename"] = sanitize_text(str(filename))
            msg = Message(
                resolved_origin,
                ext_id,
                "",
                ext_id,
                str(sid),
                sent_at=_effective_timestamp(eff_date, created_at),
                visibility_scope=str(scope) if scope is not None else None,
                allowed_employee_ids=(
                    tuple(UUID(str(value)) for value in allowed)
                    if allowed is not None
                    else None
                ),
                raw_meta=meta,
                restore_copy=True,
            )
            try:
                with conn.transaction():
                    row_count = intake_bridge.workbook(
                        conn,
                        msg,
                        data,
                        kind=cast(intake_bridge.SheetKind, resolved_kind),
                        allowed_sheets=allowed_sheets or None,
                    )
                    intake_bridge.receipt(
                        conn,
                        "source_read",
                        str(sid),
                        "read",
                        details={"generation": str(generation), "bridged": True, "rows": row_count},
                    )
                items += 1
                total_rows += row_count
            except (OfficeReadError, UnicodeError, ValueError) as exc:
                logger.warning("history_bridge sheet parse failed sid=%s: %s", sid, type(exc).__name__)
                failed += 1
    return items, total_rows, failed


def _extract_mail_body(reply: str | None, raw: object) -> str:
    if isinstance(raw, dict):
        body_obj = raw.get("body")
        if isinstance(body_obj, dict):
            content = body_obj.get("content")
            content_type = body_obj.get("contentType")
            if isinstance(content, str) and content.strip():
                if content_type == "html":
                    return html_to_text(content)
                return content
    return reply or ""


_MESSAGE_ORIGINS = ("email", "teams_chat", "clickup")
_MESSAGE_ELIGIBLE = """
i.retracted_at IS NULL
AND i.drop_reason IS NULL
AND NOT i.restricted_review
AND NOT i.suppress_recollect
AND NOT EXISTS (
    SELECT 1 FROM cmap.intake_thread t
    JOIN cmap.source s ON s.id = t.source_id
    WHERE t.origin = i.origin AND t.thread_key = i.thread_key
      AND (s.quarantine_reason IS NOT NULL OR s.visibility_scope = 'quarantined')
)
"""


def _validate_origins(origins: Sequence[str]) -> None:
    if not origins or any(origin not in _MESSAGE_ORIGINS for origin in origins):
        raise ValueError("Expected message origins from: " + ", ".join(_MESSAGE_ORIGINS))


def _active_mail_copies(
    conn: Connection[TupleRow], item_ids: list[UUID]
) -> dict[UUID, list[tuple[str, str]]]:
    mail_occ_by_item: dict[UUID, list[tuple[str, str]]] = {}
    for iid, tenant, mailbox, provider_id in conn.execute(
        """
        SELECT o.intake_item_id, o.tenant_id, o.mailbox, o.provider_id
        FROM cmap.mail_occurrence o
        LEFT JOIN cmap.mailbox_freshness f
          ON f.tenant_id = o.tenant_id AND f.mailbox = o.mailbox
        WHERE o.intake_item_id = ANY(%s)
          AND o.removed_at IS NULL
          AND f.state IS DISTINCT FROM 'denied'
        ORDER BY o.intake_item_id, o.tenant_id, o.mailbox, o.provider_id
        """,
        (item_ids,),
    ).fetchall():
        mail_occ_by_item.setdefault(iid, []).append(
            (
                intake_bridge.safe_key(f"{tenant}:{mailbox}"),
                intake_bridge.safe_key(str(provider_id)),
            )
        )
    return mail_occ_by_item


def _bridge_message_batch(
    conn: Connection[TupleRow],
    intake_origin: str,
    records: Sequence[tuple[UUID, Message, list[tuple[str, str]]]],
) -> tuple[int, int, int, int]:
    """Insert a batch of historical messages + occurrences in one transaction.

    Skips creating duplicate revisions for already-present items while still
    ensuring all active provider copies are registered in ops.evidence_occurrence.
    """
    if not records:
        return 0, 0, 0, 0
    prepared: list[tuple[UUID, Message, str, list[Span], list[tuple[str, str]]]] = []
    skipped = 0
    for iid, msg, copies in records:
        safe_msg = _sanitize_message(msg)
        digest = hashlib.sha256(safe_msg.body_text.encode("utf-8")).hexdigest()
        spans = split_reply(
            safe_msg.body_text, author=safe_msg.author, sent_at=safe_msg.sent_at
        )
        if not spans:
            skipped += 1
            continue
        prepared.append((iid, safe_msg, digest, spans, copies))
    if not prepared:
        return 0, 0, 0, skipped

    items_added = spans_added = occ_added = 0
    with conn.transaction():
        lock_graph_writes(conn)
        # Withdrawals can commit while we sanitize or wait for the graph lock.
        eligible = [
            row[0] for row in conn.execute(
                f"SELECT i.id FROM cmap.intake_item i WHERE i.origin = %s "
                f"AND i.id = ANY(%s) AND {_MESSAGE_ELIGIBLE}",
                (intake_origin, [record[0] for record in prepared]),
            ).fetchall()
        ]
        if not eligible:
            return 0, 0, 0, skipped + len(prepared)
        active = _active_mail_copies(conn, eligible) if intake_origin == "email" else {}
        keys = [(msg.origin, msg.external_id) for _, msg, _, _, _ in prepared]
        existing_map: dict[tuple[str, str], tuple[int, bool]] = {}
        for origin, ext, eid, blocked in conn.execute(
            "SELECT origin, external_id, id, "
            "(retracted_at IS NOT NULL OR erased_at IS NOT NULL OR quarantined) "
            "FROM ops.evidence_item "
            "WHERE (origin, external_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            ([k[0] for k in keys], [k[1] for k in keys]),
        ).fetchall():
            existing_map[(str(origin), str(ext))] = (int(eid), bool(blocked))

        occ_rows: list[tuple[int, str, str, str]] = []
        for iid, safe_msg, digest, spans, copies in prepared:
            if iid not in eligible or (intake_origin == "email" and iid not in active):
                skipped += 1
                continue
            if intake_origin == "email":
                copies = active[iid]
            existing = existing_map.get((safe_msg.origin, safe_msg.external_id))
            if existing is not None:
                eid, blocked = existing
                skipped += 1
                if not blocked:
                    ind_key = compute_independence_key(
                        safe_msg.origin, safe_msg.external_id, teams_message_key=safe_msg.teams_message_key
                    )
                    for channel, copy_id in copies:
                        occ_rows.append((eid, channel, copy_id, ind_key))
                continue

            item_row = conn.execute(
                "INSERT INTO ops.evidence_item "
                "(origin, external_id, conversation_key, visibility_scope, allowed_employee_ids) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (origin, external_id) DO NOTHING RETURNING id",
                (
                    safe_msg.origin,
                    safe_msg.external_id,
                    safe_msg.conversation_key,
                    safe_msg.visibility_scope,
                    list(safe_msg.allowed_employee_ids)
                    if safe_msg.allowed_employee_ids is not None
                    else None,
                ),
            ).fetchone()
            if item_row is None:
                skipped += 1
                continue
            eid = int(item_row[0])
            existing_map[(safe_msg.origin, safe_msg.external_id)] = (eid, False)
            rev_row = conn.execute(
                "INSERT INTO ops.evidence_revision "
                "(evidence_id, revision_no, content_hash, body_text, raw_meta) "
                "VALUES (%s, 1, %s, %s, %s) RETURNING id",
                (
                    eid,
                    digest,
                    safe_msg.body_text,
                    Jsonb(safe_msg.raw_meta) if safe_msg.raw_meta is not None else None,
                ),
            ).fetchone()
            assert rev_row is not None
            rev_id = int(rev_row[0])
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ops.evidence_span "
                    "(evidence_id, revision_id, span_index, byte_start, byte_end, "
                    "span_text, said_by, relayed_by, said_at, has_private_cut) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            eid,
                            rev_id,
                            idx,
                            span.byte_start,
                            span.byte_end,
                            span.text,
                            span.said_by,
                            span.relayed_by,
                            span.said_at,
                            span.has_private_cut,
                        )
                        for idx, span in enumerate(spans)
                    ],
                )
            items_added += 1
            spans_added += len(spans)
            ind_key = compute_independence_key(
                safe_msg.origin,
                safe_msg.external_id,
                teams_message_key=safe_msg.teams_message_key,
            )
            for channel, copy_id in copies:
                occ_rows.append((eid, channel, copy_id, ind_key))

        if occ_rows:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ops.evidence_occurrence "
                    "(evidence_id, mailbox_or_channel, provider_copy_id, independence_key) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (evidence_id, mailbox_or_channel, provider_copy_id) DO NOTHING",
                    occ_rows,
                )
            occ_added = len(occ_rows)
    return items_added, spans_added, occ_added, skipped


def bridge_messages(
    conn: Connection[TupleRow],
    *,
    batch_size: int = 50,
    dry_run: bool = False,
    limit: int | None = None,
    origins: Sequence[str] = _MESSAGE_ORIGINS,
) -> tuple[int, int, int, int]:
    """Bridge eligible retained email, Teams chat, and ClickUp messages."""
    _validate_origins(origins)
    total_items = total_spans = total_occ = total_skipped = 0
    remaining = limit

    for intake_origin in origins:
        last_id: UUID | None = None
        while True:
            page_limit = min(batch_size, remaining) if remaining is not None else batch_size
            if page_limit <= 0:
                break
            rows = conn.execute(
                f"""
                SELECT i.id, i.external_id, i.thread_key, i.author_ref, i.sent_at,
                       i.body_text, i.raw
                FROM cmap.intake_item i
                WHERE i.origin = %s
                  AND {_MESSAGE_ELIGIBLE}
                  AND (%s::uuid IS NULL OR i.id > %s::uuid)
                ORDER BY i.id
                LIMIT %s
                """,
                (intake_origin, last_id, last_id, page_limit),
            ).fetchall()
            if not rows:
                break
            last_id = rows[-1][0]
            if remaining is not None:
                remaining -= len(rows)

            mail_occ_by_item = (
                _active_mail_copies(conn, [row[0] for row in rows]) if intake_origin == "email" else {}
            )

            batch: list[tuple[UUID, Message, list[tuple[str, str]]]] = []
            for iid, external_id, thread_key, author_ref, sent_at, body_text, raw in rows:
                if intake_origin == "email":
                    copies = mail_occ_by_item.get(iid, [])
                    if not copies:
                        total_skipped += 1
                        continue
                    body = _extract_mail_body(body_text, raw)
                    if not body.strip():
                        total_skipped += 1
                        continue
                    safe_ext = intake_bridge.safe_key(str(external_id))
                    gap = bool(raw.get("capture_gap")) if isinstance(raw, dict) else False
                    has_full = (
                        isinstance(raw, dict)
                        and isinstance(raw.get("body"), dict)
                        and raw["body"].get("content") is not None
                    )
                    msg = Message(
                        "mail",
                        safe_ext,
                        body,
                        copies[0][0],
                        copies[0][1],
                        conversation_key=thread_key,
                        author=author_ref,
                        sent_at=sent_at,
                        raw_meta={
                            "full_body": has_full and not gap,
                            "bridged_from": "cmap.intake_item",
                        },
                    )
                    batch.append((iid, msg, copies))
                elif intake_origin == "teams_chat":
                    body = body_text or ""
                    if not body.strip():
                        total_skipped += 1
                        continue
                    safe_ext = intake_bridge.safe_key(str(external_id))
                    chat_id = (
                        str(thread_key).split(":", 1)[0]
                        if isinstance(thread_key, str) and ":" in thread_key
                        else str(thread_key or "teams_chat")
                    )
                    channel = intake_bridge.safe_key(chat_id)
                    msg = Message(
                        "teams_chat",
                        safe_ext,
                        body,
                        channel,
                        safe_ext,
                        conversation_key=thread_key,
                        author=author_ref,
                        sent_at=sent_at,
                        teams_message_key=safe_ext,
                        raw_meta={"bridged_from": "cmap.intake_item"},
                    )
                    batch.append((iid, msg, [(channel, safe_ext)]))
                else:
                    body = body_text or ""
                    if not body.strip():
                        total_skipped += 1
                        continue
                    safe_ext = intake_bridge.safe_key(str(external_id))
                    team_id = (
                        str(raw.get("team_id") or "clickup")
                        if isinstance(raw, dict)
                        else "clickup"
                    )
                    channel = intake_bridge.safe_key(team_id)
                    msg = Message(
                        "clickup_private_task",
                        safe_ext,
                        body,
                        channel,
                        safe_ext,
                        conversation_key=thread_key,
                        author=author_ref,
                        sent_at=sent_at,
                        raw_meta={"bridged_from": "cmap.intake_item"},
                    )
                    batch.append((iid, msg, [(channel, safe_ext)]))

            if dry_run:
                total_items += len(batch)
                total_occ += sum(len(copies) for _, _, copies in batch)
                continue

            added_i, added_s, added_o, added_skip = _bridge_message_batch(conn, intake_origin, batch)
            total_items += added_i
            total_spans += added_s
            total_occ += added_o
            total_skipped += added_skip
            if (total_items + total_skipped) % 2500 < batch_size:
                logger.info(
                    "history_bridge messages[%s] progress: items=%d spans=%d occ=%d skipped=%d",
                    intake_origin,
                    total_items,
                    total_spans,
                    total_occ,
                    total_skipped,
                )
    return total_items, total_spans, total_occ, total_skipped


def run_bridge(
    dsn: str | None = None,
    *,
    stages: Sequence[StageName] = ALL_STAGES,
    batch_size: int = 50,
    dry_run: bool = False,
    limit: int | None = None,
    message_origins: Sequence[str] = _MESSAGE_ORIGINS,
) -> BridgeCounts:
    """Run selected historical bridge stages idempotently at $0 AI cost."""
    _validate_origins(message_origins)
    counts = BridgeCounts()
    with connect(dsn) as conn:
        # Ensure each batch's `with conn.transaction():` commits at top level
        # instead of nesting inside an implicit psycopg3 SELECT transaction.
        conn.autocommit = True
        if "rules" in stages:
            counts.rules_items, counts.rules_spans = bridge_business_rules(
                conn, dry_run=dry_run, limit=limit
            )
            logger.info(
                "history_bridge rules: items=%d spans=%d",
                counts.rules_items,
                counts.rules_spans,
            )
        if "sources" in stages:
            counts.sources_items, counts.sources_spans, counts.sources_skipped = bridge_sources(
                conn, batch_size=batch_size, dry_run=dry_run, limit=limit
            )
            logger.info(
                "history_bridge sources: items=%d spans=%d skipped=%d",
                counts.sources_items,
                counts.sources_spans,
                counts.sources_skipped,
            )
        if "sheets" in stages:
            counts.sheets_items, counts.sheets_rows, counts.sheets_failed = bridge_sheets(
                conn, batch_size=min(batch_size, 50), dry_run=dry_run, limit=limit
            )
            logger.info(
                "history_bridge sheets: items=%d rows=%d failed=%d",
                counts.sheets_items,
                counts.sheets_rows,
                counts.sheets_failed,
            )
        if "messages" in stages:
            (
                counts.messages_items,
                counts.messages_spans,
                counts.messages_occurrences,
                counts.messages_skipped,
            ) = bridge_messages(
                conn,
                batch_size=batch_size,
                dry_run=dry_run,
                limit=limit,
                origins=message_origins,
            )
            logger.info(
                "history_bridge messages: items=%d spans=%d occurrences=%d skipped=%d",
                counts.messages_items,
                counts.messages_spans,
                counts.messages_occurrences,
                counts.messages_skipped,
            )
    return counts


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Zero-AI-cost 6-month history bridge into ops.")
    parser.add_argument(
        "--stages",
        default=",".join(ALL_STAGES),
        help="Comma-separated stages: rules,sources,sheets,messages",
    )
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--origins",
        default=",".join(_MESSAGE_ORIGINS),
        help="Comma-separated message origins: email,teams_chat,clickup",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    selected = tuple(
        cast(StageName, stage.strip())
        for stage in args.stages.split(",")
        if stage.strip() in ALL_STAGES
    )
    selected_origins = tuple(origin.strip() for origin in args.origins.split(","))
    try:
        _validate_origins(selected_origins)
    except ValueError as exc:
        parser.error(str(exc))
    counts = run_bridge(
        stages=selected or ALL_STAGES,
        batch_size=max(1, args.batch_size),
        dry_run=args.dry_run,
        limit=args.limit,
        message_origins=selected_origins,
    )
    print(counts)


if __name__ == "__main__":
    main()
