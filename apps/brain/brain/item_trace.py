"""One item's idea-to-shipment journey, from Oracle's own records (#768).

Given an item number, collects every Oracle event tied to that item by an
identifier on the record itself:

* ClickUp tasks whose title names the item number (design side);
* DesignFlow licensing records whose DesignFlow item stores that item number
  (``licensor_submission`` → ``sku`` link);
* ERP sales order lines that request the item, the production order each line
  names, its milestones, pick tickets and invoices (links from the same rows).

Events are put in time order and grouped into journey stages; each change of
stage is a handoff and cites the Oracle source and verbatim quote of the event
that starts the new stage. Whatever the chain lacks is named as missing
evidence. Read-only; no model call; never joins two orders through a shared
vendor or SKU.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from brain.db import get_pool
from brain.item_candidates import find_candidates
from brain.visibility import source_visible_sql

ITEM_NUMBER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,40}$")
STAGES = ("Design", "Licensing approval", "Sampling", "Production", "Shipping", "Customer")
MAX_STEPS = 200

# ERP activities → stage.
ERP_STAGES = {
    "Sales order line entered": "Customer",
    "PO sent to factory": "Production",
    "Left factory port (ETD)": "Shipping",
    "Arrived port (ETA)": "Shipping",
    "Arrived warehouse": "Shipping",
    "Shipped": "Shipping",
    "Shipped to customer": "Shipping",
    "Invoiced": "Customer",
}
SAMPLE_STATUS = re.compile(r"pre-?pro (submitted|resubmitted|photos)|request pre-?pro", re.I)

# The trace answers any employee, so it reads only what every employee may see.
VISIBLE, _ = source_visible_sql("s")
# Title names the item number as a whole word.
TASKS_SQL = f"""
WITH t AS (
  -- A ClickUp task's source keeps the task id as its external_ref and the
  -- task name as its title.
  SELECT s.external_ref AS task_id, s.title AS name FROM cmap.source s
  WHERE s.origin = 'clickup' AND s.external_ref IS NOT NULL AND {VISIBLE}
  UNION
  SELECT task_id, context->>'name' FROM cmap.clickup_process_capture
  WHERE context IS NOT NULL AND NOT suppressed
)
SELECT DISTINCT task_id FROM t WHERE name ~* %(re)s
  -- A capture carries no permission of its own; the task's source does.
  AND NOT EXISTS (
    SELECT 1 FROM cmap.source s WHERE s.origin = 'clickup'
      AND s.external_ref = t.task_id AND s.retracted_at IS NULL AND NOT ({VISIBLE})
  )
ORDER BY task_id
"""
EVENTS_SQL = f"""
SELECT e.id::text, e.activity, e.occurred_at, e.origin, e.source_id::text, e.quote,
       e.attributes, eo.object_type, eo.object_key, p.canonical_name, r.canonical_name
FROM cmap.process_event_object eo
JOIN cmap.process_event e ON e.id = eo.event_id AND e.retracted_at IS NULL
JOIN cmap.source s ON s.id = e.source_id AND {VISIBLE}
LEFT JOIN cmap.entity p ON p.id = e.actor_person_entity_id
LEFT JOIN cmap.entity r ON r.id = e.actor_role_entity_id
WHERE eo.qualifier = 'subject' AND eo.object_type = %(type)s AND eo.object_key = ANY(%(keys)s)
ORDER BY e.occurred_at, e.id
"""
LINKS_SQL = """
SELECT from_type, from_key, to_type, to_key, qualifier, source_id::text, quote
FROM cmap.process_object_link
WHERE retracted_at IS NULL AND {where}
ORDER BY from_key, to_key
"""


def item_pattern(number: str) -> str:
    return rf"(^|[^A-Za-z0-9]){re.escape(number)}([^A-Za-z0-9]|$)"


def _links(conn: Any, where: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    cur = conn.execute(LINKS_SQL.format(where=where), params)
    names = [d.name for d in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def _events(conn: Any, object_type: str, keys: list[str]) -> list[dict[str, Any]]:
    if not keys:
        return []
    out = []
    for row in conn.execute(EVENTS_SQL, {"type": object_type, "keys": keys}).fetchall():
        eid, activity, at, origin, source_id, quote, attrs, otype, okey, person, role = row
        out.append(
            {
                "event_id": eid,
                "activity": activity,
                "at": at,
                "origin": origin,
                "source_id": source_id,
                "quote": quote,
                "attributes": attrs or {},
                "object": f"{otype}:{okey}",
                "who": person,
                "role": role,
            }
        )
    return out


def _stage(event: dict[str, Any]) -> str | None:
    attrs = event["attributes"]
    activity = event["activity"]
    if event["object"].startswith("task:"):
        if activity == "Task created":
            return "Design"
        return attrs.get("journey_stage")
    if event["object"].startswith("licensor_submission:"):
        return "Sampling" if SAMPLE_STATUS.search(attrs.get("status") or activity) else (
            "Licensing approval"
        )
    return ERP_STAGES.get(activity)


def _partner(event: dict[str, Any]) -> str | None:
    """Who acted, from the record itself (DesignFlow names POP or the licensor)."""
    by = event["attributes"].get("acted_by")
    if by:
        return "POP" if str(by).strip().upper() == "POP" else f"Licensor ({by})"
    return None


def collect(conn: Any, number: str, tasks: list[str] | None = None) -> dict[str, Any]:
    """Everything Oracle holds for one item number, grouped by origin.

    ``tasks`` lets a bulk caller pass the ClickUp tasks it already matched by
    the same whole-word title rule.
    """
    if tasks is None:
        tasks = [
            r[0] for r in conn.execute(TASKS_SQL, {"re": item_pattern(number)}).fetchall()
        ]
    submissions = _links(
        conn,
        "from_type = 'licensor_submission' AND to_type = 'sku' AND upper(to_key) = upper(%(n)s)",
        {"n": number},
    )
    lines = _links(
        conn,
        "from_type = 'order_line' AND qualifier = 'requests' AND to_type = 'sku' "
        "AND upper(to_key) = upper(%(n)s)",
        {"n": number},
    )
    line_keys = sorted({r["from_key"] for r in lines})
    line_links = (
        _links(
            conn,
            "((from_type = 'order_line' AND from_key = ANY(%(k)s)) "
            "OR (to_type = 'order_line' AND to_key = ANY(%(k)s)))",
            {"k": line_keys},
        )
        if line_keys
        else []
    )
    productions = sorted(
        {r["to_key"] for r in line_links if r["qualifier"] == "allocated_to"}
    )
    factories = (
        _links(
            conn,
            "from_type = 'other' AND from_key = ANY(%(k)s) AND qualifier = 'made_by'",
            {"k": productions},
        )
        if productions
        else []
    )
    events = (
        _events(conn, "task", tasks)
        + _events(conn, "licensor_submission", sorted({r["from_key"] for r in submissions}))
        + _events(conn, "order_line", line_keys)
    )
    return {
        "tasks": tasks,
        "submissions": submissions,
        "lines": lines,
        "line_links": line_links,
        "productions": productions,
        "factories": factories,
        "events": events,
    }


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def build_item_trace(
    number: str, conn: Any | None = None, *, tasks: list[str] | None = None
) -> dict[str, Any]:
    """The journey for one item number: steps, cited handoffs, missing evidence."""
    number = (number or "").strip()
    if not ITEM_NUMBER.match(number):
        raise ValueError("item number must be 3-41 letters, digits, '.', '_' or '-'")
    if conn is None:
        with get_pool().connection() as own:
            return build_item_trace(number, own, tasks=tasks)
    data = collect(conn, number, tasks)
    data["candidates"] = find_candidates(conn, number, data)
    steps: list[dict[str, Any]] = []
    unstaged_status = 0
    staged = [(event, _stage(event)) for event in data["events"]]
    staged.sort(
        key=lambda pair: (
            pair[0]["at"],
            STAGES.index(pair[1]) if pair[1] else len(STAGES),
            pair[0]["event_id"],
        )
    )
    for event, stage in staged:
        if stage is None:
            if event["attributes"].get("field") == "status":
                unstaged_status += 1
            continue
        steps.append(
            {
                "at": _iso(event["at"]),
                "stage": stage,
                "activity": event["activity"],
                "who": event["who"] or _partner(event),
                "role": event["role"],
                "record": event["object"],
                "citation": {
                    "event_id": event["event_id"],
                    "source_id": event["source_id"],
                    "quote": event["quote"],
                    "system": event["origin"],
                },
            }
        )
    handoffs: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for step in steps:
        if previous is None or step["stage"] != previous["stage"]:
            handoffs.append(
                {
                    "from_stage": previous["stage"] if previous else None,
                    "to_stage": step["stage"],
                    "at": step["at"],
                    "activity": step["activity"],
                    "who": step["who"],
                    "role": step["role"],
                    "citation": step["citation"],
                }
            )
        previous = step
    reached = {s["stage"] for s in steps}
    activities = {e["activity"] for e in data["events"]}
    quals = {r["qualifier"] for r in data["line_links"]}
    lines = line_results(data)
    has_receipt = any(line["receipts"] for line in lines)
    has_pod = any(line["delivery_status"] == POD_BY_BILLING for line in lines)
    delivery_status = "receipt_recorded" if has_receipt else POD_BY_BILLING if has_pod else "unknown"
    delivery_lines = {
        line["order_line"] for line in lines if line["delivery_status"] == delivery_status
    }
    delivery_qualifier = RECEIPT if has_receipt else "bills" if has_pod else None
    delivery_sources = sorted({
        link["source_id"]
        for link in data["line_links"]
        if link["qualifier"] == delivery_qualifier and link.get("source_id")
        and (link["to_key"] if link["to_type"] == "order_line" else link["from_key"])
        in delivery_lines
    })
    missing: list[str] = []
    if not data["tasks"]:
        missing.append("No ClickUp design task names this item number in its title.")
    elif "Design" not in reached:
        missing.append("The ClickUp task has no design-stage step in Oracle.")
    if unstaged_status:
        missing.append(
            f"{unstaged_status} ClickUp status changes have no known journey stage."
        )
    if not data["submissions"]:
        missing.append("No DesignFlow licensing records are tied to this item number.")
    else:
        subs = " ".join(r["quote"] for r in data["submissions"])
        if "match ambiguous" in subs or "match unmatched" in subs:
            missing.append(
                "DesignFlow ties this item to the ERP only by item number, and marks "
                "that match uncertain (no canonical item id)."
            )
    if not data["lines"]:
        missing.append("No customer sales order line for this item is in Oracle.")
    else:
        if "allocated_to" not in quals:
            missing.append("No order line names its production order.")
        if data["productions"] and not data["factories"]:
            missing.append("The production order does not name the factory.")
        if "PO sent to factory" not in activities and data["productions"]:
            missing.append("No date the PO was sent to the factory.")
        if not {"Left factory port (ETD)", "Shipped", "Shipped to customer"} & activities:
            missing.append("No ship or port-departure date.")
        if not {"Arrived port (ETA)", "Arrived warehouse"} & activities:
            missing.append("No port-arrival, warehouse-arrival or delivery date.")
        if "fulfills" not in quals:
            missing.append("No pick ticket (shipment) for the order line.")
        if "bills" not in quals:
            missing.append("No invoice for the order line.")
        if not has_receipt:
            missing.append(
                "No customer-receipt record for any order line; the quantity "
                "delivered remains unverified."
            )
        if {"allocated_to", "fulfills", "bills"} <= quals and not any(
            line["production_orders"] and line["pick_tickets"] and line["invoices"]
            for line in lines
        ):
            missing.append(
                "No single order line has its own production order, pick ticket "
                "and invoice; those records are split across lines."
            )
    missing.append(
        "No sample-room records are connected; DesignFlow RFQ costing has no key linking RFQ style numbers to item numbers before the Item Details quoting stage."
    )
    for stage in STAGES:
        if stage not in reached:
            missing.append(f"No Oracle record shows the '{stage}' stage for this item.")
    return {
        "item_number": number,
        "end_to_end": False,
        "delivery_status": delivery_status,
        "delivery_source_ids": delivery_sources,
        "delivery_basis": (
            (
                "Oracle holds a customer receipt record for at least one order line. "
                "Full delivery quantities are unverified."
            )
            if has_receipt
            else (
                "A Coldlion invoice is aligned to at least one order line, and Coldlion "
                "bills only after proof of delivery arrives, so delivery happened for "
                "the billed quantity. Full received quantities are unverified."
            )
            if has_pod
            else (
                "Oracle holds no customer receipt record. The linked invoices cannot "
                "prove delivery because the net shipped quantity is zero or negative."
            )
            if any(line["invoices"] for line in lines)
            else "Oracle holds no customer receipt record and no order line has a "
            "qualifying Coldlion invoice; pick tickets, warehouse arrival and port dates "
            "never prove delivery."
        ),
        "lines": lines,
        "stage_proof": stage_proof(data, lines=lines),
        "stages_reached": [s for s in STAGES if s in reached],
        "handoffs": handoffs,
        "steps": steps[:MAX_STEPS],
        "steps_total": len(steps),
        "records": {
            "clickup_tasks": data["tasks"],
            "designflow_items": sorted({r["from_key"] for r in data["submissions"]}),
            "order_lines": sorted({r["from_key"] for r in data["lines"]}),
            "production_orders": data["productions"],
        },
        "missing_evidence": missing,
    }


def public_trace(trace: dict[str, Any]) -> dict[str, Any]:
    """The trace for users: non-raw references only, never source text or links.

    Owner ruling 2026-12-13: users interact with the Brain, never with
    mailboxes or individual emails.
    """
    def ref(row: dict[str, Any]) -> dict[str, Any]:
        cite = row.get("citation") or {}
        clean = {k: v for k, v in row.items() if k != "citation"}
        clean["reference"] = {
            "event_id": cite.get("event_id"),
            "date": row.get("at"),
            "system": cite.get("system"),
            "party_role": row.get("role"),
            "established": row.get("activity"),
        }
        return clean

    out = dict(trace)
    out.pop("delivery_source_ids", None)
    out["steps"] = [ref(s) for s in trace["steps"]]
    out["handoffs"] = [ref(h) for h in trace["handoffs"]]
    # Older screens read citation.event_id. Keep only that non-raw identifier.
    for handoff in out["handoffs"]:
        handoff["citation"] = {"event_id": handoff["reference"]["event_id"]}
    return out


RECEIPT = "received_by"


# OPS-3 (Settled, Albert 2026-12-13 10:01 PM EST): "Coldlion bills customers
# only after proof of delivery arrives." An invoice aligned to the line shows
# proof of delivery arrived; the billed quantity is not proof of full receipt.
POD_BY_BILLING = "pod_received"


def _line_delivery(row: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    if row["receipts"]:
        return "receipt_recorded", None
    if not row["invoices"]:
        return "unknown", None
    dispatch = row["dispatch"] if isinstance(row["dispatch"], dict) else {}
    # Net of reversals: an invoiced line that shipped nothing is not POD evidence.
    if row.get("net_shipped_qty") is not None and row["net_shipped_qty"] <= 0:
        return "unknown", None
    return POD_BY_BILLING, {
        "basis": "coldlion_bills_only_after_proof_of_delivery",
        "invoice_ids": sorted(row["invoices"]),
        "billed_qty": None,
        "ordered_qty": dispatch.get("ordered_qty"),
        "received_qty_verified": False,
    }


def line_results(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Per order line: its own production orders, pick tickets and invoices."""
    out: dict[str, dict[str, Any]] = {
        r["from_key"]: {"order_line": r["from_key"], "production_orders": [],
                        "pick_tickets": [], "invoices": [], "receipts": []}
        for r in data.get("lines", [])
    }
    field = {"allocated_to": "production_orders", "fulfills": "pick_tickets",
             "bills": "invoices", RECEIPT: "receipts"}
    for r in data.get("line_links", []):
        name = field.get(r["qualifier"])
        if name is None:
            continue
        if r.get("from_type") == "order_line" and r["from_key"] in out:
            out[r["from_key"]][name].append(r["to_key"])
        elif r.get("to_type") == "order_line" and r["to_key"] in out:
            out[r["to_key"]][name].append(r["from_key"])
    # Dispatch: the line's shipped quantity, dated by its aligned invoice.
    shipped: dict[str, dict[str, Any]] = {}
    for e in data.get("events", []):
        attrs = e.get("attributes") or {}
        if e.get("activity") == "Shipped to customer" and e.get("object", "").startswith(
            "order_line:"
        ):
            got, want = attrs.get("ship_qty") or 0, attrs.get("ordered_qty") or 0
            shipped[e["object"].split(":", 1)[1]] = {
                "status": "full" if want and got >= want else "partial",
                "shipped_qty": got, "ordered_qty": want,
                "event_id": e.get("event_id"), "date_basis": attrs.get("date_basis"),
            }
    for e in data.get("events", []):
        attrs = e.get("attributes") or {}
        key = e.get("object", "")
        if (
            e.get("activity") in {"Invoiced", "Sales order line entered"}
            and key.startswith("order_line:")
            and attrs.get("line_shipped_qty") is not None
            and key.split(":", 1)[1] in out
        ):
            out[key.split(":", 1)[1]]["net_shipped_qty"] = attrs["line_shipped_qty"]
    for row in out.values():
        # Dispatch alone cannot establish a complete chain.
        row["chain_complete"] = False
        # The ERP links production orders to whole orders with several factory
        # lines, so allocation of this line is not proven at line level.
        row["production_allocation"] = (
            "order_level_unproven_for_line" if row["production_orders"] else "none"
        )
        row["dispatch"] = shipped.get(row["order_line"], "unproven")
        row["delivery_status"], row["delivery"] = _line_delivery(row)
    return [out[k] for k in sorted(out)]


def item_numbers(text: str) -> list[str]:
    """Candidate item numbers in a question (letters and digits, 8+ chars, mixed)."""
    found = re.findall(r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{8,20}\b", text or "")
    return list(dict.fromkeys(found))[:3]


def trace_lines(trace: dict[str, Any]) -> list[str]:
    """Plain lines for an answer prompt: each handoff with its source."""
    out = [f"## Journey of item {trace['item_number']} (Oracle records, time order)"]
    for h in trace["handoffs"]:
        who = f" by {h['who']}" if h["who"] else ""
        out.append(
            f"- {h['at'][:10] if h['at'] else '?'}: {h['from_stage'] or 'start'} → "
            f"{h['to_stage']}: {h['activity']}{who} (source {h['citation']['source_id']})"
        )
    out.append("MISSING EVIDENCE: " + " ".join(trace["missing_evidence"]))
    return out


# #768 B4: the twelve journey stages (brain.item_journey.STAGES keys) proved
# per item from authoritative records only. Stage names, text matches and
# template order never prove a stage or a transition.
CONCEPT_STATUS = re.compile(r"(?<!packaging )concept (submitted|approved|resubmitted)", re.I)
# Licensor approval of the packaging design (owner, 2026-12-13): DesignFlow licensing.
PACKAGING_APPROVED = re.compile(r"packaging concept approved", re.I)
PREPRO_APPROVED = re.compile(r"pre-?pro(duction)? approved", re.I)
# ClickUp status steps on the item's own task (activity "<group>: <status>").
CLICKUP_STATUS = [
    ("idea", re.compile(r"^(design|status): (idea|new prod frmt idea|ideas\b)", re.I)),
    ("design", re.compile(r"^(design|status): (dsn |design (in prog|complete|(?:- ?)?done))", re.I)),
    ("licensor_concept", re.compile(r"^(licensing approval|status): concp (subm|apprv)", re.I)),
    ("customer_selection", re.compile(
        r"^(customer|status): (buyer approv|approved for future orders)", re.I)),
    ("costing", re.compile(r"^(sampling|status): (costing sheet|creating rfq)", re.I)),
    ("sampling", re.compile(r"^(sampling|status): smpl (req|sent|recvd?\b)", re.I)),
    ("licensor_sample", re.compile(r"^(licensing approval|status): prepro apprvd", re.I)),
]
NO_SOURCE = {
    "idea": "The item's ClickUp task has no idea step.",
    "customer_selection": (
        "The item's ClickUp task has no buyer-approval step; mail and Teams name "
        "products by description, not item number."
    ),
    "costing": "No ClickUp costing step; DesignFlow RFQ costing records have no key linking RFQ style numbers to item numbers before the Item Details quoting stage.",
    "packaging": "No licensor packaging-design approval in DesignFlow licensing.",
    "qc": "No inspection or QC-release record is held in Oracle.",
}


def _stage_events(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}

    def add(key: str, event: dict[str, Any]) -> None:
        found.setdefault(key, []).append(event)

    for event in data.get("events", []):
        obj = event.get("object", "")
        activity = event.get("activity", "")
        status = (event.get("attributes") or {}).get("status") or activity
        if obj.startswith("task:"):
            if activity == "Task created":
                add("design", event)
            for key, pattern in CLICKUP_STATUS:
                if pattern.search(activity):
                    add(key, event)
        elif obj.startswith("licensor_submission:"):
            if CONCEPT_STATUS.search(status):
                add("licensor_concept", event)
            if SAMPLE_STATUS.search(status):
                add("sampling", event)
            if PREPRO_APPROVED.search(status):
                add("licensor_sample", event)
            if PACKAGING_APPROVED.search(status):
                add("packaging", event)
        elif obj.startswith("order_line:"):
            if activity == "Sales order line entered":
                add("purchase_order", event)
            elif activity == "PO sent to factory":
                add("production", event)
    return found


def stage_proof(
    data: dict[str, Any], *, lines: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Twelve stage results: evidence ids, precision, party and link to the next."""
    from brain.item_journey import STAGES as JOURNEY  # noqa: PLC0415

    found = _stage_events(data)
    receipts = [r for r in data.get("line_links", []) if r["qualifier"] == RECEIPT]
    invoices = {
        invoice
        for line in (line_results(data) if lines is None else lines)
        if line["delivery_status"] == POD_BY_BILLING
        for invoice in line["invoices"]
    }
    out: list[dict[str, Any]] = []
    for stage in JOURNEY:
        events = found.get(stage.key, [])
        row: dict[str, Any] = {"stage": stage.key, "name": stage.name}
        if stage.key == "handover":
            if receipts:
                row["status"] = "evidenced"
                row["evidence_ids"] = [f"{r['from_key']}" for r in receipts]
                row["missing"] = None
            elif invoices:
                # OPS-3: Coldlion bills only after proof of delivery arrives.
                row["status"] = POD_BY_BILLING
                row["evidence_ids"] = sorted(invoices)
                row["missing"] = (
                    "Proof of delivery arrived (Coldlion billed the line); the "
                    "received quantity is not verified by a receipt record."
                )
            else:
                row["status"] = "unknown"
                row["evidence_ids"] = []
                row["missing"] = (
                    "No customer-receipt record and no qualifying Coldlion invoice; "
                    "pick tickets and warehouse or port dates never prove handover."
                )
        elif events:
            row["status"] = "evidenced"
            row["evidence_ids"] = sorted({str(e["event_id"]) for e in events})
            # ClickUp snapshots and receipt times date the observation only.
            row["time_precision"] = "unknown" if any(
                e["activity"].lower().startswith("status: ")
                or (e.get("attributes") or {}).get("timestamp_semantics") == "receipt_time"
                for e in events
            ) else "day"
            row["party_role"] = next((e.get("role") for e in events if e.get("role")), None)
            row["missing"] = None
        else:
            row["status"] = "unknown"
            row["evidence_ids"] = []
            row["missing"] = NO_SOURCE.get(
                stage.key, f"No authoritative record for '{stage.name}' on this item."
            )
            candidates = data.get("candidates", {}).get(stage.key)
            if candidates:
                # Named by description only: never proof, never evidence.
                row["candidate_links"] = candidates
        out.append(row)
    for row, nxt in zip(out, out[1:], strict=False):
        if any(
            r["status"] != "evidenced" and not r.get("candidate_links")
            for r in (row, nxt)
        ):
            # A candidate on one side bridges nothing when the other side is empty.
            row["link_to_next"] = "missing"
        elif row.get("candidate_links") or nxt.get("candidate_links"):
            row["link_to_next"] = "candidate_by_description"
        elif row["stage"] == "purchase_order" and nxt["stage"] == "production":
            # Same order line, but the ERP allocates whole orders to factory POs.
            row["link_to_next"] = "order_level_unproven_for_line"
        else:
            # Joined only by item number: a candidate, never a verified bridge.
            row["link_to_next"] = "candidate_by_item_number"
    if out:
        out[-1]["link_to_next"] = None
    return out
