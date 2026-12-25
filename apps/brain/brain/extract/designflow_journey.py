"""DesignFlow PLM design and licensing records → item-journey sources (#768).

Reads, read-only, DesignFlow's live ``dflow_prod`` tables: items, licensing
status, milestones and feedback replies (popcre/shared-db#8106) and RFQ costing.
The ``plm`` copies stopped in 2026 (RFQs 07-10, items and licensing 11-24); do
not read them. Writes nothing there.

For each journey stage DesignFlow covers (design, licensor concept approval,
licensor sample approval) it stores one ``cmap.source`` whose text is built
only from those rows: counts per status and a short list of example records,
each line naming the DesignFlow item and the date. The item journey then cites
these sources for those stages. No LLM calls.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import psycopg
from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import NETWORK_LIMITS, get_pool

logger = logging.getLogger(__name__)

ORIGIN = "designflow_plm"
WINDOW_DAYS = 365
SYNC_INTERVAL_SECONDS = 6 * 3600
MAX_EXAMPLES = 25

# Stage key → (title, licensing-status pattern or None for the design stage).
STAGE_SOURCES: dict[str, tuple[str, str | None]] = {
    "design": ("DesignFlow PLM design records", None),
    "costing": ("DesignFlow PLM RFQ costing records", None),
    "licensor_concept": (
        "DesignFlow PLM licensor concept approval records",
        r"concept|ready to submit|linesheet",
    ),
    "licensor_sample": (
        "DesignFlow PLM licensor sample / pre-production approval records",
        r"pre-?pro|pps|sample|final",
    ),
}

DESIGN_COUNTS_SQL = """
SELECT count(*),
       count(*) FILTER (WHERE nullif(btrim(ref_num), '') IS NOT NULL),
       count(*) FILTER (WHERE nullif(btrim(lic_licensorcode), '') IS NOT NULL)
FROM dflow_prod."itemHeader"
WHERE created_time_date > now() - make_interval(days => %(days)s)
"""
DESIGN_EXAMPLES_SQL = """
SELECT coalesce(nullif(btrim(item_num_id), ''), item_id_pk::text),
       created_time_date::date, nullif(btrim(ref_num), '')
FROM dflow_prod."itemHeader"
WHERE created_time_date > now() - make_interval(days => %(days)s)
ORDER BY created_time_date DESC
LIMIT %(n)s
"""
# DesignFlow stores the event date as text, ``M/D/YYYY, h:mm:ss AM`` or
# ``YYYY-MM-DD``. Compared as text so one malformed date cannot fail the read.
EVENT_DAY = """CASE
  WHEN l."date" ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}' THEN left(l."date", 10)
  WHEN l."date" ~ '^[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}' THEN
    left(split_part(l."date", '/', 3), 4) || '-' || lpad(split_part(l."date", '/', 1), 2, '0')
    || '-' || lpad(split_part(l."date", '/', 2), 2, '0')
END"""
STATUS_WHERE = f"""
WHERE {EVENT_DAY} > to_char(now() - make_interval(days => %(days)s), 'YYYY-MM-DD')
  AND l.status ~* %(re)s
"""
STATUS_COUNTS_SQL = f"""
SELECT l.status, count(*), count(DISTINCT l.itemheader_id_fk)
FROM dflow_prod."licensingStatus" l {STATUS_WHERE}
GROUP BY l.status ORDER BY count(*) DESC
"""
STATUS_EXAMPLES_SQL = f"""
SELECT coalesce(nullif(btrim(h.item_num_id), ''), l.itemheader_id_fk::text),
       l.status, l."date"
FROM dflow_prod."licensingStatus" l
LEFT JOIN dflow_prod."itemHeader" h ON h.item_id_pk = l.itemheader_id_fk {STATUS_WHERE}
ORDER BY {EVENT_DAY} DESC, l.id DESC
LIMIT %(n)s
"""
FEEDBACK_SQL = """
SELECT count(id), count(DISTINCT licensing_status_id_fk)
FROM dflow_prod."licensingFeedbackReply"
"""
MILESTONE_SQL = """
SELECT btrim(stage), count(id)
FROM dflow_prod."licensingMilestone"
WHERE nullif(btrim(stage), '') IS NOT NULL
GROUP BY 1 ORDER BY 2 DESC, 1
"""
COSTING_COUNTS_SQL = '''
SELECT count(*),
       count(*) FILTER (WHERE "rfqItem_fob_cost" IS NOT NULL),
       count(*) FILTER (WHERE "rfqItem_choosen_vendor" IS NOT NULL)
FROM dflow_prod."RFQItem"
'''
COSTING_QUOTES_SQL = """
SELECT count(*), count(*) FILTER (WHERE req_status = 2)
FROM dflow_prod."RFQVendor"
"""
COSTING_EXAMPLES_SQL = '''
SELECT nullif(btrim(r."rfqItem_style_number"), ''),
       r."rfqItem_fob_cost",
       r."rfqItem_choosen_vendor",
       max(v.quote_date)::date AS latest_quote
FROM dflow_prod."RFQItem" r
LEFT JOIN dflow_prod."RFQVendor" v
  ON v."RFQitem_id_fk" = r."rfqItem_id"
 AND v.vendor_id_fk = r."rfqItem_choosen_vendor"
GROUP BY r."rfqItem_id", r."rfqItem_style_number", r."rfqItem_fob_cost",
         r."rfqItem_choosen_vendor", r."rfqItem_date_modified"
ORDER BY max(v.quote_date) DESC NULLS LAST, r."rfqItem_date_modified" DESC NULLS LAST, r."rfqItem_id" DESC
LIMIT %(n)s
'''


def stage_documents(src: Any, days: int = WINDOW_DAYS) -> dict[str, str]:
    """One plain-text record summary per covered stage (empty stages left out)."""
    docs: dict[str, str] = {}
    total, with_ref, with_lic = src.execute(DESIGN_COUNTS_SQL, {"days": days}).fetchone()
    if total:
        lines = [
            f"DesignFlow PLM items created in the last {days} days: {total} "
            f"({with_ref} with a design reference, {with_lic} with a licensor code).",
            "Recent DesignFlow items:",
        ]
        for item, created, ref in src.execute(
            DESIGN_EXAMPLES_SQL, {"days": days, "n": MAX_EXAMPLES}
        ).fetchall():
            lines.append(f"- Item {item} created {created}" + (f", design ref {ref}" if ref else ""))
        docs["design"] = "\n".join(lines)
    fb_rows, fb_statuses = src.execute(FEEDBACK_SQL).fetchone()
    milestones = src.execute(MILESTONE_SQL).fetchall()
    for key, (_title, pattern) in STAGE_SOURCES.items():
        if pattern is None:
            continue
        counts = src.execute(STATUS_COUNTS_SQL, {"days": days, "re": pattern}).fetchall()
        if not counts:
            continue
        lines = [f"DesignFlow PLM licensing status records, last {days} days, by status:"]
        lines += [f"- {status}: {n} records across {items} items" for status, n, items in counts]
        if key == "licensor_concept" and fb_rows:
            lines.append(f"Licensor feedback notes on file: {fb_rows} across {fb_statuses} statuses.")
        if key == "licensor_concept" and milestones:
            lines.append(
                "Licensing milestones: "
                + ", ".join(f"{stage} {n}" for stage, n in milestones)
                + "."
            )
        lines.append("Recent records:")
        for item, status, when in src.execute(
            STATUS_EXAMPLES_SQL, {"days": days, "re": pattern, "n": MAX_EXAMPLES}
        ).fetchall():
            lines.append(f"- Item {item}: {status}" + (f" on {when}" if when else ""))
        docs[key] = "\n".join(lines)
    try:
        rfq_total, with_fob, with_vendor = src.execute(COSTING_COUNTS_SQL).fetchone()
        quote_total, quoted = src.execute(COSTING_QUOTES_SQL).fetchone()
        if rfq_total:
            lines = [
                f"DesignFlow PLM RFQ costing records: {rfq_total} RFQ items ({with_fob} with FOB cost, {with_vendor} with a chosen vendor); {quote_total} vendor quote rows ({quoted} quoted).",
                "RFQ style numbers are not DesignFlow item numbers; no key links RFQ records to item numbers before the Item Details quoting stage.",
                "Recent RFQ costing records:",
            ]
            for style, fob, vendor, latest_quote in src.execute(
                COSTING_EXAMPLES_SQL, {"n": MAX_EXAMPLES}
            ).fetchall():
                line = f"- RFQ {style or 'unknown'}"
                if fob is not None:
                    line += f", FOB {fob}"
                if vendor is not None:
                    line += f", vendor {vendor}"
                if latest_quote is not None:
                    line += f", quoted {latest_quote}"
                lines.append(line)
            docs["costing"] = "\n".join(lines)
    except psycopg.errors.InsufficientPrivilege:
        src.rollback()
    return docs


def _store(conn: Any, key: str, title: str, text: str) -> str | None:
    """Store the stage source; None when the text is unchanged."""
    data = text.encode()
    digest = hashlib.sha256(data).hexdigest()
    if conn.execute("SELECT 1 FROM cmap.source WHERE sha256 = %s", (digest,)).fetchone():
        return None
    old = conn.execute(
        "SELECT id::text FROM cmap.source WHERE origin = %s AND external_ref = %s "
        "AND retracted_at IS NULL",
        (ORIGIN, key),
    ).fetchall()
    if old:
        from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

        retract_or_delete_source_data(conn, [r[0] for r in old])
    source_id = conn.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref, read_state, ingest_tier, map_eligible, source_role, date_origin) "
        "VALUES ('text', %s, %s, %s, %s, %s, %s, 'read', 'rag_only', false, "
        "'observed_practice', 'message_record') RETURNING id::text",
        (title, f"db/{ORIGIN}/{key}", digest, len(data), ORIGIN, key),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, %s, %s, %s)",
        (source_id, Json({"origin": ORIGIN, "stage": key}), text, len(text) // 4),
    )
    return source_id


def stage_source_ids(conn: Any) -> dict[str, str]:
    """Live DesignFlow source per journey stage key."""
    rows = conn.execute(
        "SELECT external_ref, id::text FROM cmap.source "
        "WHERE origin = %s AND retracted_at IS NULL",
        (ORIGIN,),
    ).fetchall()
    return {key: sid for key, sid in rows}


def run_designflow_journey_sync(settings: Settings | None = None) -> dict[str, Any]:
    """Read the granted DesignFlow tables and refresh the stage sources."""
    cfg = settings if settings is not None else get_settings()
    result: dict[str, Any] = {"enabled": False, "stages": 0, "changed": 0}
    url = cfg.order_history_database_url or cfg.dflow_directory_database_url
    if not cfg.designflow_journey_sync_enabled or not url:
        logger.info("designflow_journey_sync skipped: not enabled or no database URL")
        return result
    result["enabled"] = True
    with psycopg.connect(url, connect_timeout=10, **NETWORK_LIMITS) as src:
        src.read_only = True
        docs = stage_documents(src)
    with get_pool(cfg).connection() as conn:
        for key, text in docs.items():
            result["stages"] += 1
            if _store(conn, key, STAGE_SOURCES[key][0], text):
                result["changed"] += 1
        conn.commit()
    return result


def handle_designflow_journey_sync(job: dict[str, Any]) -> None:
    """Worker handler for ``designflow_journey_sync`` jobs (counts only in logs)."""
    logger.info("designflow_journey_sync %s: %s", job.get("id"), run_designflow_journey_sync())


def maybe_queue_designflow_journey_sync(settings: Settings | None = None) -> bool:
    """Queue one sync when the last finished over six hours ago."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.designflow_journey_sync_enabled:
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'designflow_journey_sync', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'designflow_journey_sync' "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (SYNC_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None
