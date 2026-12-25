"""Order history → OCEL events and qualified object links (#768 Step 2.3 data).

Reads, read-only, the shared company database tables Oracle was granted on
2026-12-02 (popcre/shared-db#7378): sales order history lines and their
pick-ticket / invoice references, production orders and their lines,
milestone schedules and licensing status. Writes nothing there.

Every source row becomes one line of text in a stored ``cmap.source`` per
sales order, so each event and link carries a verbatim quote inside a real
``(chunk_id, source_id)`` pair. No LLM calls.

Links are only drawn from explicit identifiers on the same row:

* order line ``part_of`` order (same row);
* order line ``requests`` SKU (same row);
* shipment (pick ticket) ``fulfills`` order line (pick-ticket ref row points at
  exactly that line);
* invoice ``bills`` order line (invoice ref row points at that line);
* order line ``allocated_to`` production order, only when the line names the
  production order number itself (``prod_reference_no``) and that number is
  unique among live production orders. A customer PO plus SKU match is never
  enough: two orders can share a PO and SKU without sharing an allocation.
* customer ``placed`` order (same row);
* production order ``made_by`` vendor (the factory id on that production
  order; an id only, never a name).

Production-order milestones are events on the production order; they never
cross into another order through a shared vendor or SKU.
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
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

ORIGIN = "order_history"
SCOPE = "pop-erp"
FAMILY = "order_fulfillment"
MAPPING_VERSION = "order_history:v1"
WINDOW_DAYS = 365
SYNC_INTERVAL_SECONDS = 6 * 3600

# The source keeps one row per item of a pre-pack in every sync run, all under the same
# line number, and two items can share a line number. ``_current_lines`` puts them together.
LINES_SQL = """
SELECT id::text, company_code, sales_order_no, sales_order_line_no, master_item_no,
  customer_code, po_number, created_time, line_qty, prod_reference_no, fetched_at
FROM coldlion.order_history_line
WHERE created_time > now() - make_interval(days => %(days)s)
  AND (%(only)s::text[] IS NULL
       OR company_code::text || '-' || sales_order_no::text = ANY(%(only)s::text[]))
ORDER BY company_code, sales_order_no, sales_order_line_no, fetched_at DESC, id
"""
PICKS_SQL = (
    "SELECT line_id::text, pick_ticket_no FROM coldlion.order_history_pick_ticket_ref "
    "WHERE line_id = ANY(%(ids)s::uuid[]) AND btrim(pick_ticket_no) <> ''"
)
INVOICES_SQL = (
    "SELECT line_id::text, invoice_no, "
    "CASE WHEN date_alignment_proven THEN invoice_date END "
    "FROM coldlion.order_history_invoice_ref "
    "WHERE line_id = ANY(%(ids)s::uuid[]) AND btrim(invoice_no) <> '' "
)
# Quantities per item (#768 B4 dispatch). The component table carries no ship
# date or per-invoice quantity; use a dated invoice only on single-invoice lines.
COMPONENTS_SQL = (
    "SELECT line_id::text, btrim(coalesce(sub_item_no, '')), ship_qty, order_qty "
    "FROM coldlion.order_history_component WHERE line_id = ANY(%(ids)s::uuid[])"
)
PRODUCTION_SQL = """
SELECT po.production_order_number, po.factory_id::text, po.sent_po_date, po.etd, po.eta,
  po.warehouse_date, po.actual_ship_date
FROM plm.production_order po
WHERE po.voided_at IS NULL AND po.production_order_number = ANY(%(nums)s)
  AND (SELECT count(*) FROM plm.production_order p2
       WHERE p2.voided_at IS NULL
         AND p2.production_order_number = po.production_order_number) = 1
"""

# (activity, column) for production-order milestones with real dates.
PRODUCTION_MILESTONES = (
    ("PO sent to factory", "sent_po_date"),
    ("Left factory port (ETD)", "etd"),
    ("Arrived port (ETA)", "eta"),
    ("Arrived warehouse", "warehouse_date"),
    ("Shipped", "actual_ship_date"),
)


def _at(value: Any) -> datetime | None:
    """A UTC instant for a source date; None when missing or implausible."""
    if value is None or not (2000 <= getattr(value, "year", 0) <= 2100):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time(12), tzinfo=UTC)
    return None


@dataclass
class Order:
    """One sales order with its lines and the facts tied to each line."""

    key: str
    customer: str = ""
    lines: list[dict[str, Any]] = field(default_factory=list)
    picks: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    invoices: dict[str, list[tuple[str, Any]]] = field(
        default_factory=lambda: defaultdict(list)
    )


Parts = dict[str, list[tuple[str, Any, Any]]]  # row id -> (item, shipped, ordered)


def _current_lines(rows: list[tuple[Any, ...]], parts: Parts) -> list[list[tuple[Any, ...]]]:
    """The source rows that make up each order line now, one list per line and item.

    A pre-pack line has a row per item. A sync run can rewrite only the items that
    changed, so items missing from the newest run are taken from the runs before it,
    latest first, until the pack is exactly the line's quantity. If it never is, they
    were replaced.
    """
    copies: dict[tuple[Any, ...], list[tuple[Any, ...]]] = defaultdict(list)
    for row in rows:
        copies[row[1:4]].append(row)
    out = []
    for found in copies.values():
        newest = max(r[10] for r in found)
        for sku in dict.fromkeys(r[4] for r in found if r[10] == newest):
            same = sorted((r for r in found if r[4] == sku), key=lambda r: r[10], reverse=True)
            now = [r for r in same if r[10] == newest]
            seen = {item for r in now for item, _, _ in parts.get(r[0], [])}
            total = sum(n or 0 for r in now for _, _, n in parts.get(r[0], []))
            older: list[tuple[Any, ...]] = []
            for r in same[len(now):]:
                if total == now[0][8]:
                    break
                items = {item for item, _, _ in parts.get(r[0], [])}
                if items and not items & seen:
                    older.append(r)
                    seen |= items
                    total += sum(n or 0 for _, _, n in parts[r[0]])
            out.append(now + older if total == now[0][8] else now)
    return out


def _total(amounts: list[Any]) -> Any:
    """The sum, or None (not proved) when any item's quantity is missing."""
    return None if None in amounts else sum(amounts)


def fetch_orders(
    src: psycopg.Connection, days: int = WINDOW_DAYS, only: set[str] | None = None
) -> tuple[list[Order], dict[str, dict[str, Any]]]:
    """Read the granted tables and group them by sales order (``only`` these keys)."""
    keys = None if only is None else sorted(only)
    rows = src.execute(LINES_SQL, {"days": days, "only": keys}).fetchall()
    if not rows:
        return [], {}
    parts: Parts = defaultdict(list)
    try:
        for rid, *part in src.execute(COMPONENTS_SQL, {"ids": [r[0] for r in rows]}).fetchall():
            parts[rid].append(tuple(part))
    except psycopg.errors.InsufficientPrivilege:
        # Grant not yet in place (popcre/shared-db#7661): dispatch stays unproven.
        src.rollback()
    current = _current_lines(rows, parts)
    numbers = Counter(group[0][1:4] for group in current)
    orders: dict[str, Order] = {}
    by_id: dict[str, tuple[Order, dict[str, Any]]] = {}
    nums: set[str] = set()
    for group in current:
        rid, company, so, ln, sku, cust, po, created, qty, prod_ref, _ = group[0]
        key = f"{company}-{so}"
        order = orders.setdefault(key, Order(key=key))
        line = {
            "id": rid,
            "line_no": int(ln),
            # Items sharing one line number are told apart by the item.
            "ref": f"{int(ln)}:{str(sku or '').strip()}" if numbers[group[0][1:4]] > 1
            else str(int(ln)),
            "customer": str(cust or "").strip(),
            "sku": str(sku or "").strip(),
            "po": str(po or "").strip(),
            "created": created,
            "qty": qty,
            "prod_ref": str(prod_ref or "").strip(),
        }
        found = sorted((p for r in group for p in parts.get(r[0], [])), key=lambda p: p[0])
        if found:
            line["shipped"] = _total([p[1] for p in found])
            line["ordered"] = _total([p[2] for p in found])
            line["pack"] = [p for p in found if p[0]]
        order.lines.append(line)
        by_id.update({r[0]: (order, line) for r in group})
        if line["prod_ref"]:
            nums.add(line["prod_ref"])
    ids = list(by_id)
    for rid, ticket in src.execute(PICKS_SQL, {"ids": ids}).fetchall():
        order, line = by_id[rid]
        picks = order.picks[line["id"]]
        if (number := str(ticket).strip()) not in picks:  # every item of a pack names it
            picks.append(number)
    for rid, inv, when in src.execute(INVOICES_SQL, {"ids": ids}).fetchall():
        order, line = by_id[rid]
        bill = (str(inv).strip(), when if _at(when) else None)
        if bill not in order.invoices[line["id"]]:
            order.invoices[line["id"]].append(bill)
    production: dict[str, dict[str, Any]] = {}
    if nums:
        for row in src.execute(PRODUCTION_SQL, {"nums": sorted(nums)}).fetchall():
            production[row[0]] = dict(
                zip(
                    ("number", "factory", *[c for _, c in PRODUCTION_MILESTONES]),
                    row,
                    strict=True,
                )
            )
    return list(orders.values()), production


def _ref(line: dict[str, Any]) -> str:
    return str(line.get("ref", line["line_no"]))


def _line_text(order: Order, line: dict[str, Any]) -> str:
    created = _at(line.get("created"))
    entered = created.date().isoformat() if created else "-"
    text = (
        f"Sales order {order.key} line {_ref(line)}: item {line['sku'] or '-'}, "
        f"customer {line.get('customer', order.customer) or '-'}, customer PO {line['po'] or '-'}, "
        f"qty {line['qty']}, entered {entered}, "
        f"production order {line['prod_ref'] or '-'}"
    )
    if line.get("shipped") is not None:
        text += f", shipped {line['shipped']}, component ordered qty {line.get('ordered')}"
        if len({inv for inv, _ in order.invoices.get(line["id"], [])}) > 1:
            text += ", multiple invoices"
    if line.get("pack"):
        text += ", pre-pack of " + "; ".join(
            f"{item} ordered {ordered} shipped {shipped}"
            for item, shipped, ordered in line["pack"]
        )
    return text


def _invoice_text(inv: str, at: datetime | None, order_key: str, line_no: str) -> str:
    dated = f" dated {at:%Y-%m-%d}" if at is not None else ""
    return f"Invoice {inv}{dated} for sales order {order_key} line {line_no}"


def order_document(order: Order, production: dict[str, dict[str, Any]]) -> str:
    """The exact text Oracle stores for one sales order (one row per line)."""
    out: list[str] = []
    for line in sorted(order.lines, key=lambda ln: (ln["line_no"], _ref(ln))):
        out.append(_line_text(order, line))
        for ticket in sorted(order.picks.get(line["id"], [])):
            out.append(
                f"Pick ticket {ticket} for sales order {order.key} line {_ref(line)}"
            )
        for inv, when in sorted(order.invoices.get(line["id"], []), key=str):
            out.append(_invoice_text(inv, _at(when), order.key, _ref(line)))
    for num in sorted(
        {ln["prod_ref"] for ln in order.lines if ln["prod_ref"] in production}
    ):
        po = production[num]
        if po.get("factory"):
            out.append(f"Production order {num} made by factory {po['factory']}")
        for activity, col in PRODUCTION_MILESTONES:
            if _at(po.get(col)) is not None:
                out.append(f"Production order {num}: {activity} on {po[col]:%Y-%m-%d}")
    return "\n".join(out)


def _store(conn: Any, order: Order, text: str) -> tuple[str, str] | None:
    """Store (or reuse) the order's source and chunk; third item False if unchanged."""
    data = text.encode()
    existing = conn.execute(
        "SELECT s.id::text, c.id::text FROM cmap.source s JOIN cmap.chunk c "
        "ON c.source_id = s.id WHERE s.origin = %s AND s.external_ref = %s "
        "AND s.retracted_at IS NULL AND c.ordinal = 0 AND c.text = %s",
        (ORIGIN, order.key, text),
    ).fetchone()
    if existing:
        return (existing[0], existing[1], False)
    old = conn.execute(
        "SELECT id::text FROM cmap.source WHERE origin = %s AND external_ref = %s "
        "AND retracted_at IS NULL",
        (ORIGIN, order.key),
    ).fetchall()
    if old:
        from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

        retract_or_delete_source_data(conn, [r[0] for r in old])
    # Source hashes are globally unique, including retracted revisions. Give
    # each new order revision its own identity even if its text reappears.
    revision = f"{ORIGIN}:{order.key}:{uuid4()}:".encode()
    digest = hashlib.sha256(revision + data).hexdigest()
    source_id = conn.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref, read_state, ingest_tier, map_eligible, source_role, date_origin) "
        "VALUES ('text', %s, %s, %s, %s, %s, %s, 'read', 'rag_only', false, "
        "'observed_practice', 'message_record') RETURNING id::text",
        (
            f"Sales order {order.key}",
            f"db/{ORIGIN}/{order.key}",
            digest,
            len(data),
            ORIGIN,
            order.key,
        ),
    ).fetchone()[0]
    chunk_id = conn.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, %s, %s, %s) RETURNING id::text",
        (source_id, Json({"origin": ORIGIN, "order": order.key}), text, len(text) // 4),
    ).fetchone()[0]
    return source_id, chunk_id


def ingest_order(
    conn: Any,
    order: Order,
    production: dict[str, dict[str, Any]],
    function_id: str | None = None,
    force: bool = False,
) -> dict[str, int]:
    """Write one order's events, links and coverage. Does not commit."""
    counts = {"events": 0, "links": 0, "skipped": 0}
    text = order_document(order, production)
    source_id, chunk_id, *changed = _store(conn, order, text)
    if changed == [False] and not force:
        # Older snapshots already quote the quantity but lack it on the events.
        # Refresh affected orders once, including lines with undated invoices.
        keys = []
        for line in order.lines:
            invoices = order.invoices.get(line["id"])
            if not invoices or line.get("shipped") is None or line["shipped"] > 0:
                continue
            prefix = f"{order.key}#{_ref(line)}"
            keys.append(f"{prefix}:entered")
            keys.extend(f"{prefix}:invoice:{inv}" for inv, _ in invoices)
        if not keys or not conn.execute(
            "SELECT 1 FROM cmap.process_event WHERE source_id = %s "
            "AND external_event_key = ANY(%s) AND retracted_at IS NULL "
            "AND attributes->>'line_shipped_qty' IS NULL LIMIT 1",
            (source_id, keys),
        ).fetchone():
            counts["skipped"] = 1
            return counts
    touched: set[tuple[str, str]] = set()

    def event(
        key: str,
        activity: str,
        when: datetime,
        quote: str,
        objects: list[tuple[str, str, str]],
        extra: dict[str, Any] | None = None,
    ) -> None:
        upsert_event(
            conn,
            origin=ORIGIN,
            scope=SCOPE,
            external_event_key=key,
            activity=activity,
            occurred_at=when,
            source_id=source_id,
            chunk_id=chunk_id,
            quote=quote,
            objects=objects,
            attributes={"mapping": MAPPING_VERSION, "timestamp_semantics": "date",
                        **(extra or {})},
            function_id=function_id,
        )
        counts["events"] += 1
        touched.update((t, k) for t, k, _ in objects)

    def link(
        frm: tuple[str, str, str],
        to: tuple[str, str, str],
        qualifier: str,
        row_key: str,
        quote: str,
        when: datetime | None,
    ) -> None:
        if add_object_link(
            conn,
            scope=SCOPE,
            from_type=frm[0],
            from_key=frm[1],
            from_raw=frm[2],
            to_type=to[0],
            to_key=to[1],
            to_raw=to[2],
            qualifier=qualifier,
            source_row_key=f"{MAPPING_VERSION}:{row_key}",
            source_id=source_id,
            chunk_id=chunk_id,
            quote=quote,
            valid_from=when,
        ):
            counts["links"] += 1

    linked_factories: set[str] = set()
    order_obj = ("order", order.key, order.key)
    for line in sorted(order.lines, key=lambda ln: (ln["line_no"], _ref(ln))):
        ln = _ref(line)
        line_key = f"{order.key}#{ln}"
        line_obj = ("order_line", line_key, f"{order.key} line {ln}")
        quote = _line_text(order, line)
        created = _at(line.get("created"))
        objs = [("order", order.key, "subject"), ("order_line", line_key, "subject")]
        if line["sku"]:
            objs.append(("sku", line["sku"], "requested"))
        shipped = line.get("shipped")
        if created is not None:
            event(
                f"{line_key}:entered", "Sales order line entered", created, quote, objs,
                {"line_shipped_qty": float(shipped)} if shipped is not None else None,
            )
        link(line_obj, order_obj, "part_of", f"{line_key}:order", quote, created)
        if line["sku"]:
            link(
                line_obj,
                ("sku", line["sku"], f"item {line['sku']}"),
                "requests",
                f"{line_key}:sku",
                quote,
                created,
            )
        customer = line.get("customer", order.customer)
        if customer:
            link(
                ("customer", customer, f"customer {customer}"),
                order_obj,
                "placed",
                f"{line_key}:customer",
                quote,
                created,
            )
        if line["prod_ref"] in production:
            num = line["prod_ref"]
            link(
                line_obj,
                ("other", f"production_order:{num}", f"production order {num}"),
                "allocated_to",
                f"{line_key}:production",
                quote,
                created,
            )
            po = production[num]
            if po.get("factory") and num not in linked_factories:
                linked_factories.add(num)
                fq = f"Production order {num} made by factory {po['factory']}"
                link(
                    ("other", f"production_order:{num}", f"Production order {num}"),
                    ("vendor", f"factory:{po['factory']}", f"factory {po['factory']}"),
                    "made_by",
                    f"po:{num}:factory",
                    fq,
                    created,
                )
            for activity, col in PRODUCTION_MILESTONES:
                when = _at(po.get(col))
                if when is None:
                    continue
                pq = f"Production order {num}: {activity} on {po[col]:%Y-%m-%d}"
                event(
                    f"{line_key}:po:{col}",
                    activity,
                    when,
                    pq,
                    [
                        ("order_line", line_key, "subject"),
                        ("other", f"production_order:{num}", "production_order"),
                    ],
                )
        for ticket in sorted(order.picks.get(line["id"], [])):
            tq = f"Pick ticket {ticket} for sales order {order.key} line {ln}"
            link(
                ("shipment", f"pick:{ticket}", f"Pick ticket {ticket}"),
                line_obj,
                "fulfills",
                f"{line_key}:pick:{ticket}",
                tq,
                None,
            )
        invoices = order.invoices.get(line["id"], [])
        dated = {d for _, w in invoices if (d := _at(w))}
        if shipped and len(dated) == 1 and len({inv for inv, _ in invoices}) == 1:
            ordered = line.get("ordered")
            event(
                f"{line_key}:shipped",
                "Shipped to customer",
                next(iter(dated)),
                # Verbatim line text (it names the shipped quantity): a quote
                # must occur in the chunk.
                quote,
                [("order", order.key, "subject"), ("order_line", line_key, "subject")],
                {"ship_qty": float(shipped),
                 "ordered_qty": float((line["qty"] if ordered is None else ordered) or 0),
                 "date_basis": "aligned_invoice_date"},
            )
        for inv, when in sorted(order.invoices.get(line["id"], []), key=str):
            invoice_at = _at(when)
            iq = _invoice_text(inv, invoice_at, order.key, ln)
            if invoice_at is not None:
                event(
                    f"{line_key}:invoice:{inv}",
                    "Invoiced",
                    invoice_at,
                    iq,
                    [
                        ("order", order.key, "subject"),
                        ("order_line", line_key, "subject"),
                        ("other", f"invoice:{inv}", "invoice"),
                    ],
                    # Net quantity the line shipped: zero means the invoice is not
                    # proof of delivery (reversed or nothing billed; #768 B4).
                    {"line_shipped_qty": float(shipped)} if shipped is not None else None,
                )
            link(
                ("other", f"invoice:{inv}", f"Invoice {inv}"),
                line_obj,
                "bills",
                f"{line_key}:invoice:{inv}",
                iq,
                invoice_at,
            )
    assumptions = {
        "event_log_assumptions": {
            "version": EVENTS_VERSION,
            "mapping": MAPPING_VERSION,
            "preprocessing_window": f"sales order lines entered in the last {WINDOW_DAYS} days",
            "id_normalization": (
                "latest sync snapshot per (company, order, line), all pre-pack items "
                "together; order lines keyed within their order; production order joined only by the number the "
                "line itself names, and only when that number is unique"
            ),
            "timestamp_semantics": "calendar dates from the ERP and PLM (noon UTC)",
        }
    }
    for object_type, key in sorted(touched):
        if object_type not in ("order", "order_line"):
            continue
        refresh_coverage(
            conn,
            scope=SCOPE,
            object_type=object_type,
            object_key=key,
            activity_family=FAMILY,
            origin=ORIGIN,
            completeness_kind="partial_snapshot",
            function_id=function_id,
            assumptions=assumptions,
        )
    return counts


def _function_id(conn: Any, name: str = "Sales & Customer Accounts") -> str | None:
    row = conn.execute(
        "SELECT id::text FROM cmap.function WHERE name = %s", (name,)
    ).fetchone()
    return row[0] if row else None


def run_order_history_sync(
    settings: Settings | None = None,
    force: bool = False,
    only: set[str] | None = None,
) -> dict[str, Any]:
    """Read the granted tables and write the order process log; return counts."""
    cfg = settings if settings is not None else get_settings()
    result: dict[str, Any] = {
        "enabled": False,
        "orders": 0,
        "events": 0,
        "links": 0,
        "unchanged": 0,
    }
    url = cfg.order_history_database_url or cfg.dflow_directory_database_url
    if not cfg.order_history_sync_enabled or not url:
        logger.info("order_history_sync skipped: not enabled or no database URL")
        return result
    result["enabled"] = True
    if only is not None and not only:
        return result
    with psycopg.connect(url, connect_timeout=10, **NETWORK_LIMITS) as src:
        src.read_only = True
        orders, production = fetch_orders(src, only=only)
    if only is not None and not orders:
        return result
    with get_pool(cfg).connection() as conn:
        if only is None:
            # Full syncs also correct older coverage for unchanged and aged-out orders.
            conn.execute(
                "UPDATE cmap.process_coverage SET completeness_kind = 'partial_snapshot' "
                "WHERE origin = %s AND scope_key = %s AND activity_family = %s "
                "AND completeness_kind = 'full_export'",
                (ORIGIN, SCOPE, FAMILY),
            )
            conn.commit()
        fn = _function_id(conn)
        for order in orders:
            counts = ingest_order(conn, order, production, fn, force=force)
            result["orders"] += 1
            result["events"] += counts["events"]
            result["links"] += counts["links"]
            result["unchanged"] += counts["skipped"]
            conn.commit()
    return result


def handle_order_history_sync(job: dict[str, Any]) -> None:
    """Worker handler for ``order_history_sync`` jobs (counts only in logs)."""
    # payload {"force": true} re-writes events of unchanged orders (new attributes).
    # payload {"orders": [...]} limits the run to those order keys.
    payload = job.get("payload") or {}
    force = bool(payload.get("force"))
    only = None
    if "orders" in payload:
        orders = payload["orders"]
        if not isinstance(orders, list) or any(
            not isinstance(key, str) or not key.strip() for key in orders
        ):
            raise ValueError("order_history_sync orders must be a list of nonblank strings")
        only = set(orders)
    logger.info(
        "order_history_sync %s: %s",
        job.get("id"),
        run_order_history_sync(force=force, only=only),
    )


def maybe_queue_order_history_sync(settings: Settings | None = None) -> bool:
    """Queue a full sync when none is active or finished in the last six hours."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.order_history_sync_enabled or not (
        cfg.order_history_database_url or cfg.dflow_directory_database_url
    ):
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'order_history_sync', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'order_history_sync' "
            "AND NOT (payload ? 'orders') "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (SYNC_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None
