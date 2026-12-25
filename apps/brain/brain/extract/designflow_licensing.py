"""DesignFlow per-item licensing records → OCEL events and SKU links (#768 gap 6).

Reads, read-only, DesignFlow's live ``dflow_prod`` licensing records and items
(popcre/shared-db#8106); the ``plm.licensing_status`` copy stopped on 2026-11-24.
Only the item match note still comes from ``plm.designflow_item``. Writes nothing
there.

Each DesignFlow item with licensing records becomes one ``cmap.source``. Its
text has one header line naming the DesignFlow item and its item number, and
one line per licensing record (status, date, who acted, packaging or product).
Every record is a ``licensor_submission`` event quoting its own line, and the
item is linked to the ERP SKU only through the item number DesignFlow itself
stores on that item, and only when that number is unique across DesignFlow
items. No LLM calls; no inference across items that merely look alike.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import NETWORK_LIMITS, get_pool
from brain.extract.events import (
    EVENTS_VERSION,
    add_object_link,
    refresh_coverage,
    upsert_event,
)

logger = logging.getLogger(__name__)

ORIGIN = "designflow_licensing"
TAG_BATCH = 500
LICENSING_FUNCTION_KEY = "licensing"
SCOPE = "pop-erp"  # same namespace as the ERP SKUs it links to
FAMILY = "licensing"
MAPPING_VERSION = "designflow_licensing:v1"
SYNC_INTERVAL_SECONDS = 6 * 3600
# DesignFlow stores the event time as local text with no zone; bound it.
ZONE_SLACK = timedelta(hours=14)
EVENT_DATE_FORMATS = ("%m/%d/%Y, %I:%M:%S %p", "%Y-%m-%d", "%m/%d/%Y")

RECORDS_SQL = """
SELECT l.id::text, l.itemheader_id_fk, l.status, l."date", l."from", l.package
FROM dflow_prod."licensingStatus" l
WHERE l.itemheader_id_fk IS NOT NULL AND nullif(btrim(l.status), '') IS NOT NULL
ORDER BY l.itemheader_id_fk, l.id
"""
ITEMS_SQL = """
WITH n AS (
  SELECT btrim(item_num_id) AS number, count(*) AS same
  FROM dflow_prod."itemHeader" WHERE nullif(btrim(item_num_id), '') IS NOT NULL
  GROUP BY 1
)
SELECT h.item_id_pk, nullif(btrim(h.item_num_id), ''), d.match_disposition,
       nullif(btrim(coalesce(h.item_descr_name, '')), ''), coalesce(n.same, 0)
FROM dflow_prod."itemHeader" h
LEFT JOIN n ON n.number = btrim(h.item_num_id)
LEFT JOIN plm.designflow_item d ON d.legacy_item_id = h.item_id_pk
WHERE h.item_id_pk = ANY(%(ids)s)
"""


@dataclass
class Item:
    """One DesignFlow item and its licensing records."""

    legacy_id: int
    number: str | None = None
    number_unique: bool = False
    match: str | None = None
    description: str | None = None
    records: list[dict[str, Any]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"designflow_item:{self.legacy_id}"

    @property
    def label(self) -> str:
        return f"DesignFlow item {self.legacy_id}"


def parse_event_date(value: Any) -> datetime | None:
    """DesignFlow's ``M/D/YYYY, h:mm:ss AM`` (or a bare date) text; None if unreadable."""
    if not isinstance(value, str) or not value.strip():
        return None
    for fmt in EVENT_DATE_FORMATS:
        try:
            at = datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
        if "%H" not in fmt and "%I" not in fmt:
            at = at.replace(hour=12)  # a calendar date: noon, like the ERP dates
        break
    else:
        return None
    if not 2000 <= at.year <= 2100:
        return None
    return at.replace(tzinfo=UTC)


def fetch_items(src: psycopg.Connection) -> list[Item]:
    """Read the granted tables and group licensing records by DesignFlow item."""
    items: dict[int, Item] = {}
    for rid, item_id, status, when, by, package in src.execute(RECORDS_SQL).fetchall():
        item = items.setdefault(item_id, Item(item_id))
        item.records.append(
            {"id": rid, "status": status.strip(), "when": when, "by": by, "package": package}
        )
    if items:
        for legacy, number, match, descr, same in src.execute(
            ITEMS_SQL, {"ids": list(items)}
        ).fetchall():
            item = items[legacy]
            item.number, item.match, item.description = number, match, descr
            item.number_unique = bool(number) and same == 1
    return [items[k] for k in sorted(items)]


def header_line(item: Item) -> str:
    number = item.number or "-"
    out = f"{item.label}: item number {number}"
    if item.match:
        out += f" (DesignFlow match {item.match})"
    if item.description:
        out += f", {' '.join(item.description.split())[:160]}"
    return out


def record_line(item: Item, rec: dict[str, Any]) -> str:
    kind = "packaging" if rec["package"] else "product"
    when = (rec["when"] or "").strip() or "no date"
    by = (rec["by"] or "").strip() or "unknown"
    return (
        f"{item.label} (item {item.number or '-'}) licensing record {rec['id']}: "
        f"{rec['status']} on {when}, by {by}, {kind}"
    )


def item_document(item: Item) -> str:
    lines = [header_line(item)]
    lines += [record_line(item, rec) for rec in item.records]
    return "\n".join(lines)


def _store(conn: Any, item: Item, text: str) -> tuple[str, str] | None:
    """Store the item's source and single chunk; None when unchanged."""
    # Another item can take or release this number without changing our text.
    if conn.execute(
        "SELECT 1 FROM cmap.source s JOIN cmap.chunk c ON c.source_id = s.id "
        "WHERE s.origin = %s AND s.external_ref = %s AND s.retracted_at IS NULL "
        "AND c.ordinal = 0 AND c.text = %s "
        "AND EXISTS (SELECT 1 FROM cmap.process_object_link l "
        "WHERE l.source_id = s.id AND l.chunk_id = c.id AND l.retracted_at IS NULL "
        "AND l.qualifier = 'submitted_for' AND l.to_type = 'sku') = %s",
        (ORIGIN, item.key, text, bool(item.number) and item.number_unique),
    ).fetchone():
        return None
    old = conn.execute(
        "SELECT id::text FROM cmap.source WHERE origin = %s AND external_ref = %s "
        "AND retracted_at IS NULL",
        (ORIGIN, item.key),
    ).fetchall()
    if old:
        from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

        retract_or_delete_source_data(conn, [r[0] for r in old])
    data = text.encode()
    digest = hashlib.sha256(f"{ORIGIN}:{item.key}:{uuid4()}:".encode() + data).hexdigest()
    source_id = conn.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref, read_state, ingest_tier, map_eligible, source_role, date_origin) "
        "VALUES ('text', %s, %s, %s, %s, %s, %s, 'read', 'rag_only', false, "
        "'observed_practice', 'message_record') RETURNING id::text",
        (
            f"DesignFlow licensing records: {item.label}"
            + (f" (item {item.number})" if item.number else ""),
            f"db/{ORIGIN}/{item.legacy_id}",
            digest,
            len(data),
            ORIGIN,
            item.key,
        ),
    ).fetchone()[0]
    chunk_id = conn.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, %s, %s, %s) RETURNING id::text",
        (source_id, Json({"origin": ORIGIN, "item": item.key}), text, len(text) // 4),
    ).fetchone()[0]
    return source_id, chunk_id


def ingest_item(conn: Any, item: Item, function_id: str | None = None) -> dict[str, int]:
    """Write one item's events, SKU link and coverage. Does not commit."""
    counts = {"events": 0, "links": 0, "skipped": 0, "undated": 0}
    stored = _store(conn, item, item_document(item))
    if stored is None:
        counts["skipped"] = 1
        return counts
    source_id, chunk_id = stored
    for rec in item.records:
        at = parse_event_date(rec["when"])
        if at is None:
            counts["undated"] += 1
            continue
        upsert_event(
            conn,
            origin=ORIGIN,
            scope=SCOPE,
            external_event_key=f"licensing:{rec['id']}",
            activity=f"Licensing: {rec['status']}",
            occurred_at=at,
            lower=at - ZONE_SLACK,
            upper=at + ZONE_SLACK,
            source_id=source_id,
            chunk_id=chunk_id,
            quote=record_line(item, rec),
            objects=[("licensor_submission", item.key, "subject")],
            attributes={
                "mapping": MAPPING_VERSION,
                "timestamp_semantics": "local_time_zone_unknown",
                "status": rec["status"],
                "acted_by": rec["by"],
                "packaging": bool(rec["package"]),
                "designflow_item_id": item.legacy_id,
                "item_number": item.number,
            },
            function_id=function_id,
        )
        counts["events"] += 1
    if item.number and item.number_unique:
        header = header_line(item)
        if add_object_link(
            conn,
            scope=SCOPE,
            from_type="licensor_submission",
            from_key=item.key,
            from_raw=item.label,
            to_type="sku",
            to_key=item.number,
            to_raw=f"item number {item.number}",
            qualifier="submitted_for",
            source_row_key=f"{MAPPING_VERSION}:{item.key}:sku",
            source_id=source_id,
            chunk_id=chunk_id,
            quote=header,
        ):
            counts["links"] += 1
    refresh_coverage(
        conn,
        scope=SCOPE,
        object_type="licensor_submission",
        object_key=item.key,
        activity_family=FAMILY,
        origin=ORIGIN,
        completeness_kind="partial_snapshot",
        function_id=function_id,
        assumptions={
            "event_log_assumptions": {
                "version": EVENTS_VERSION,
                "mapping": MAPPING_VERSION,
                "id_normalization": (
                    "DesignFlow item id; linked to the ERP SKU only by the item "
                    "number DesignFlow stores on the item, when that number is unique"
                ),
                "timestamp_semantics": (
                    "DesignFlow local event time with no zone, bounded by 14 hours"
                ),
            }
        },
    )
    return counts


def tag_licensing_function(conn: Any, function_id: str | None) -> int:
    """Tag every live licensing chunk and source with the Licensing function.

    The records are Licensing by construction, so no model call is needed.
    Function-routed answers filter on ``chunk_function``; untagged records
    never reach a licensing question. Idempotent, and it also backfills
    records stored before tagging existed. Existing rows (admin or auto) are
    preserved except for unsupported automatic company-wide fallbacks.
    Returns the number of chunk rows added. Does not commit.
    """
    if function_id is None:
        return 0
    ids = [
        row[0]
        for row in conn.execute(
            "SELECT id FROM cmap.source WHERE origin = %s AND retracted_at IS NULL "
            "ORDER BY id",
            (ORIGIN,),
        ).fetchall()
    ]
    added = 0
    # #1921: one statement for every record passed the 2-minute limit under load.
    for start in range(0, len(ids), TAG_BATCH):
        batch = ids[start : start + TAG_BATCH]
        added += conn.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "SELECT c.id, %s, 1.0, 'auto' FROM cmap.chunk c "
            "JOIN cmap.source s ON s.id = c.source_id "
            "WHERE s.id = ANY(%s) AND s.retracted_at IS NULL "
            "ON CONFLICT (chunk_id, function_id) DO NOTHING",
            (function_id, batch),
        ).rowcount
        conn.execute(
            "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
            "SELECT s.id, %s, 1.0, 'auto' FROM cmap.source s "
            "WHERE s.id = ANY(%s) AND s.retracted_at IS NULL "
            "ON CONFLICT (source_id, function_id) DO NOTHING",
            (function_id, batch),
        )
        # The rollup may have committed a fallback while these tags were pending.
        # Keep admin assignments and genuine company-wide chunk evidence.
        conn.execute(
            "DELETE FROM cmap.source_function sf USING cmap.source s, cmap.function f "
            "WHERE s.id = sf.source_id AND s.id = ANY(%s) AND s.retracted_at IS NULL "
            "AND sf.origin = 'auto' AND f.id = sf.function_id "
            "AND f.key = 'executive-company-wide' "
            "AND EXISTS (SELECT 1 FROM cmap.source_function tag "
            "  WHERE tag.source_id = s.id AND tag.function_id = %s) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.chunk c JOIN cmap.chunk_function cf "
            "  ON cf.chunk_id = c.id "
            "  WHERE c.source_id = s.id AND cf.function_id = sf.function_id)",
            (batch, function_id),
        )
    return added


def _function_id(conn: Any) -> str | None:
    row = conn.execute(
        "SELECT id::text FROM cmap.function WHERE key = %s AND active",
        (LICENSING_FUNCTION_KEY,),
    ).fetchone()
    return row[0] if row else None


def run_designflow_licensing_sync(settings: Settings | None = None) -> dict[str, Any]:
    """Read the granted tables and write per-item licensing events; return counts."""
    cfg = settings if settings is not None else get_settings()
    result: dict[str, Any] = {
        "enabled": False, "items": 0, "events": 0, "links": 0, "unchanged": 0, "undated": 0,
    }
    url = cfg.order_history_database_url or cfg.dflow_directory_database_url
    if not cfg.designflow_journey_sync_enabled or not url:
        logger.info("designflow_licensing_sync skipped: not enabled or no database URL")
        return result
    result["enabled"] = True
    with psycopg.connect(url, connect_timeout=10, **NETWORK_LIMITS) as src:
        src.read_only = True
        items = fetch_items(src)
    with get_pool(cfg).connection() as conn:
        fn = _function_id(conn)
        for item in items:
            counts = ingest_item(conn, item, fn)
            result["items"] += 1
            result["events"] += counts["events"]
            result["links"] += counts["links"]
            result["unchanged"] += counts["skipped"]
            result["undated"] += counts["undated"]
            conn.commit()
        result["tagged"] = tag_licensing_function(conn, fn)
        conn.commit()
    return result


def handle_designflow_licensing_sync(job: dict[str, Any]) -> None:
    """Worker handler for ``designflow_licensing_sync`` jobs (counts only in logs)."""
    logger.info(
        "designflow_licensing_sync %s: %s", job.get("id"), run_designflow_licensing_sync()
    )


def maybe_queue_designflow_licensing_sync(settings: Settings | None = None) -> bool:
    """Queue one sync when the last finished over six hours ago."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.designflow_journey_sync_enabled or not (
        cfg.order_history_database_url or cfg.dflow_directory_database_url
    ):
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'designflow_licensing_sync', "
            "'{}'::jsonb WHERE NOT EXISTS (SELECT 1 FROM cmap.job "
            "WHERE kind = 'designflow_licensing_sync' AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (SYNC_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None


__all__ = [
    "Item",
    "fetch_items",
    "handle_designflow_licensing_sync",
    "ingest_item",
    "item_document",
    "maybe_queue_designflow_licensing_sync",
    "parse_event_date",
    "run_designflow_licensing_sync",
]
