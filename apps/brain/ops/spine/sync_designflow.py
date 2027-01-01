"""DesignFlow PLM projections, including exact item and dated MG identifiers."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.events_sync import RecordedEvent, StagePhase, StageTransition, reconcile_events
from ops.spine import (
    Identifier,
    MasterRecord,
    source_rows,
    sync_identifiers,
    sync_nodes,
)

ITEM_SKU = "designflow.sku"
type ItemRow = tuple[str, str | None, str | None, bool, str | None, str | None]

CONCEPT_PHASE: dict[str, StagePhase] = {
    "concept submitted": "started",
    "concept resubmitted": "started",
    "concept approved": "completed",
    "concept approved with changes": "completed",
    "concept needs revisions": "cancelled",
    "concept not approved at all": "cancelled",
}


@dataclass(frozen=True)
class DesignFlowIdentifier:
    kind: str
    source_id: str
    namespace: str
    code: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None


def sync_designflow(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
    identifiers: Iterable[DesignFlowIdentifier] | Callable[[], Iterable[DesignFlowIdentifier]] = (),
) -> dict[tuple[str, str], int]:
    """Load master records and source-scoped SKU/MG codes in the same transaction."""
    with conn.transaction():
        nodes = sync_nodes(conn, "designflow", source_rows(rows))
        sync_identifiers(conn, (
            Identifier(row.namespace, row.code, nodes[row.kind, row.source_id],
                       row.valid_from, row.valid_to)
            for row in source_rows(identifiers)
        ))
    return nodes


def stage_scope(stage_id: int, kind: str, value: str) -> str:
    return f"{stage_id}:{kind}:{value}"


def source_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        for pattern in ("%m/%d/%Y, %I:%M:%S %p", "%m/%d/%Y"):
            try:
                parsed = datetime.strptime(value.strip(), pattern)
                break
            except ValueError:
                continue
        else:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo("America/New_York"))


def sync_live_designflow(
    conn: Connection[TupleRow], source: Connection[TupleRow], observed_at: datetime,
) -> dict[str, int]:
    """Project the live PLM, using exact source identities and explicit source dates."""
    items: list[ItemRow] = source.execute("""
        SELECT i.item_id_pk::text, nullif(btrim(i.item_num_id), ''), i.item_descr_name,
               upper(coalesce(i.item_active_status, '')) = 'Y', m.mg_desc, nullif(btrim(i.lic_licensorcode), '')
        FROM dflow_prod."itemHeader" i
        LEFT JOIN dflow_prod."merchGroup" m ON m.mg_id = i.udf_merchgroup01_id
        """).fetchall()
    groups = source.execute("""
        SELECT mg_id::text, btrim(mg_code), mg_desc, "mgTypeCode", "divisionCode_fk", is_active,
               CASE "mgTypeCode" WHEN '05' THEN 'licensor' ELSE 'property' END
        FROM dflow_prod."merchGroup" WHERE nullif(btrim(mg_code), '') IS NOT NULL
          AND "mgTypeCode" IN ('05', '06') AND "divisionCode_fk" IN ('CW001', 'SP001')
        """).fetchall()
    customers = source.execute("""
        SELECT customers_id::text, customers_name, customers_status = 'ACTIVE'
        FROM dflow_prod.customers
        """).fetchall()
    po_rows = source.execute("""
        SELECT h."prodOrderNo", h."prodOrderDate", h."companyCode",
               coalesce(array_agg(DISTINCT btrim(d."itemNo") ORDER BY btrim(d."itemNo"))
                        FILTER (WHERE btrim(d."itemNo") <> ''), '{}'),
               coalesce(array_agg(DISTINCT btrim(v."vendorCode") ORDER BY btrim(v."vendorCode"))
                        FILTER (WHERE btrim(v."vendorCode") <> ''), '{}')
        FROM dflow_prod."ProdOrderHeader" h
        LEFT JOIN dflow_prod."ProdOrderDetail" d ON d."prodOrderNo" = h."prodOrderNo"
          AND d."CompanyCode" IS NOT DISTINCT FROM h."companyCode"
        LEFT JOIN dflow_prod."externalVendor" v ON btrim(v."vendorCode") = btrim(h."vendorCode")
        GROUP BY h."prodOrderNo", h."prodOrderDate", h."companyCode"
        """).fetchall()
    factories = source.execute("""
        SELECT btrim("vendorCode"), min(nullif(btrim("vendorDesc"), ''))
        FROM dflow_prod."externalVendor" WHERE nullif(btrim("vendorCode"), '') IS NOT NULL
        GROUP BY 1
        """).fetchall()
    records = [
        MasterRecord("item", key, sku or key, {"description": description, "product_type": product_type}, active)
        for key, sku, description, active, product_type, _ in items
    ]
    records.extend(MasterRecord(kind, f"mg:{key}", "Paramount" if kind == "licensor" and code == "VM" else name or code,
                                {"merchandise_group": level, "division_code": division}, active is True)
                   for key, code, name, level, division, active, kind in groups)
    records.extend(MasterRecord("customer_account", key, name or key, active=active is True)
                   for key, name, active in customers)
    records.extend(MasterRecord("vendor_factory", code, name or code) for code, name in factories)
    records.extend(MasterRecord("production_po", number, number,
                                {"company": company, "sku_codes": skus, "factory_codes": codes})
                   for number, _, company, skus, codes in po_rows)
    ids = [(ITEM_SKU, sku, "item", key) for key, sku, _, active, _, _ in items if sku and active]
    ids.extend((f"designflow.mg:{division}:{level}", code, kind, f"mg:{key}")
               for key, code, _, level, division, active, kind in groups if active)
    with conn.transaction():
        nodes = sync_designflow(conn, records)
        _refresh_codes(conn, [(space, code, nodes[kind, key]) for space, code, kind, key in ids], observed_at)
        conn.execute("""
            UPDATE ops.node n SET active = false, updated_at = clock_timestamp()
            FROM ops.identifier i WHERE i.node_id = n.id
              AND i.namespace IN ('designflow.customer_account', 'designflow.item', 'designflow.licensor',
                                  'designflow.property', 'designflow.production_po', 'designflow.vendor_factory')
              AND n.active AND NOT (n.id = ANY(%s::bigint[]))
            """, (list(nodes.values()),))
        counts = {"designflow_nodes": len(nodes)}
        counts["production_pos"] = len(reconcile_events(conn, "designflow", "production_pos", (
            (RecordedEvent(number, "Production PO recorded", at, nodes["production_po", number],
                           provenance={"table": "dflow_prod.ProdOrderHeader", "factory_codes": codes},
                           related_subjects=tuple((nodes["vendor_factory", code], "factory") for code in codes)),
             True)
            for number, stamp, _, _, codes in po_rows if (at := source_date(stamp)) is not None
        )))
        licensors: dict[str, set[str]] = {}
        for _, code, name, _, _, active, kind in groups:
            if active and kind == "licensor" and name:
                licensors.setdefault(code.casefold(), set()).add(name.casefold())
        counts.update(_sync_status(conn, source, nodes, items, licensors))
    return counts


def _refresh_codes(
    conn: Connection[TupleRow], codes: list[tuple[str, str, int]], observed_at: datetime,
) -> None:
    candidates: dict[tuple[str, str], set[int]] = {}
    for space, code, node in codes:
        candidates.setdefault((space, code), set()).add(node)
    desired = {key: next(iter(nodes)) for key, nodes in candidates.items() if len(nodes) == 1}
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.identifiers'))")
    existing = {
        (space, code): (node, key)
        for space, code, node, key in conn.execute("""
            SELECT namespace, raw_code, node_id, id FROM ops.identifier
            WHERE (namespace = 'designflow.sku' OR namespace LIKE 'designflow.mg:%') AND valid_to IS NULL
            """)
    }
    with conn.cursor() as cursor:
        cursor.executemany("UPDATE ops.identifier SET valid_to = %s WHERE id = %s", [
            (observed_at, key) for code, (node, key) in existing.items() if desired.get(code) != node
        ])
    sync_identifiers(conn, (
        Identifier(space, code, node, observed_at)
        for (space, code), node in desired.items() if existing.get((space, code), (None, None))[0] != node
    ))


def _sync_status(
    conn: Connection[TupleRow], source: Connection[TupleRow], nodes: dict[tuple[str, str], int],
    items: list[ItemRow], licensor_names: dict[str, set[str]],
) -> dict[str, int]:
    item_info = {key: (active, product_type, licensor) for key, _, _, active, product_type, licensor in items}
    sku_items: dict[str, list[str]] = {}
    for key, sku, _, _, _, _ in items:
        if sku:
            sku_items.setdefault(sku, []).append(key)
    rfq = source.execute("""
        SELECT r."rfqItem_id"::text, btrim(r."rfqItem_style_number"),
               r."rfqItem_customer"::text,
               coalesce(r."rfqItem_date_modified" AT TIME ZONE 'America/New_York', r."rfqItem_created_date"),
               (r."rfqItem_archive" IS NULL AND r."rfqItem_active" = 1 AND c.customers_status = 'ACTIVE')
        FROM dflow_prod."RFQItem" r
        LEFT JOIN dflow_prod.customers c ON c.customers_id = r."rfqItem_customer"
        """).fetchall()
    rfqs = []
    for key, sku, customer, at, active in rfq:
        matches = sku_items.get(sku, [])
        if at is None or len(matches) != 1:
            continue
        item = matches[0]
        rfqs.append((RecordedEvent(
            key, "RFQ recorded", at, nodes["item", item],
            provenance={"table": "dflow_prod.RFQItem", "customer_id": nodes.get(("customer_account", customer))},
        ), bool(active and item_info[item][0])))
    count_rfq = len(reconcile_events(conn, "designflow", "rfq", rfqs))

    tracker = source.execute("""
        SELECT id::text, btrim(sku), row_data->>'request_pre_production_sample'
        FROM public.style_tracker_rows
        WHERE nullif(btrim(row_data->>'request_pre_production_sample'), '') IS NOT NULL
        """).fetchall()
    count_tracker = len(reconcile_events(conn, "designflow", "style_tracker", (
        (RecordedEvent(key, "Prepro sample requested", at, nodes["item", matches[0]],
                       provenance={"table": "public.style_tracker_rows", "field": "request_pre_production_sample"}),
         item_info[matches[0]][0])
        for key, sku, stamp in tracker if len(matches := sku_items.get(sku, [])) == 1
        and (at := source_date(stamp)) is not None
    )))

    licensing: list[tuple[datetime, int, str, str, bool]] = []
    for key, item, status, stamp, package in source.execute("""
        SELECT id::text, itemheader_id_fk::text, status, date, package IS TRUE
        FROM dflow_prod."licensingStatus" WHERE nullif(btrim(status), '') IS NOT NULL
        """):
        if item in item_info and (at := source_date(stamp)) is not None:
            licensing.append((at, int(key), item, status.strip(), package))
    latest: dict[tuple[str, bool], int] = {}
    for _, status_id, item, _, package in sorted(licensing):
        latest[item, package] = status_id
    status_events = [
        (RecordedEvent(str(key), "Licensing status recorded", at, nodes["item", item],
                       provenance={"table": "dflow_prod.licensingStatus", "status": status, "package": package}),
         bool(item_info[item][0] and latest[item, package] == key))
        for at, key, item, status, package in licensing
    ]
    count_status = len(reconcile_events(conn, "designflow", "licensing_status", status_events))

    budget_scopes = {
        (stage, str(value).casefold()): stage_scope(stage_id, kind, value)
        for stage_id, stage, kind, value in source.execute("""
            SELECT s.id, s.name, d.scope_kind, d.scope_value
            FROM plm.stage_duration d JOIN plm.stage s ON s.id = d.stage_id
            JOIN plm.stage_list l ON l.id = s.list_id
            WHERE l.key = 'licensing' AND s.active AND d.scope_kind = 'licensor'
            """)
    }
    attempts: dict[str, StageTransition] = {}
    transitions = []
    for at, status_id, item, status, package in sorted(licensing):
        phase = CONCEPT_PHASE.get(status.casefold())
        if package or phase is None:
            continue
        if phase == "started":
            stage = "Re-Submission (1 Time)" if status.casefold() == "concept resubmitted" else "Submission"
            code = (item_info[item][2] or "").casefold()
            names = licensor_names.get(code, set()) | {code}
            scopes = {budget_scopes[stage, name] for name in names if (stage, name) in budget_scopes}
            previous = attempts.pop(item, None)
            if previous:
                transitions.append((RecordedEvent(
                    f"{status_id}:replaced", "Licensing transition", at, nodes["item", item],
                    stage=replace(previous, phase="cancelled"),
                ), True))
            if len(scopes) == 1:
                attempts[item] = StageTransition(
                    "concept approval", str(status_id), phase, next(iter(scopes)), item_info[item][1],
                )
        transition = attempts.get(item)
        if transition:
            transitions.append((RecordedEvent(
                str(status_id), "Licensing transition", at, nodes["item", item],
                stage=replace(transition, phase=phase),
            ), True))
            if phase != "started":
                del attempts[item]
    return {"rfq": count_rfq, "style_tracker": count_tracker, "licensing_status": count_status,
            "licensing_transitions": len(reconcile_events(conn, "designflow", "licensing_transitions", transitions))}
