"""Check workbook statements against master identifiers and Item Descriptions."""

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.graph_store import lock_graph_writes
from ops.revocation import withdraw_sheet_support
from ops.sheets import RowStatus
from ops.spine.sync_designflow import ITEM_SKU

DECISION_HEADERS = {"final decision", "decision", "approved"}
UNDECIDED = {"", "pending", "proposed", "undecided", "tbd", "n/a", "unknown"}
IDENTIFIER_HEADERS = {
    "sku": ITEM_SKU, "item number": ITEM_SKU, "item code": ITEM_SKU,
    "sales order": "coldlion.sales_order",
    "production po": "coldlion.production_po",
    "customer po number": "coldlion.customer_po_number",
    "customer account": "coldlion.customer_account",
}
DESCRIPTION_HEADERS = ("item description", "description", "product title")


@dataclass(frozen=True)
class ValidationReport:
    workbook_item_id: int
    matched_rows: int
    disagreeing_rows: int
    stale_row_ids: tuple[int, ...]
    unmatched_row_ids: tuple[int, ...]
    quarantined: bool
    calc_run_id: int


def _header(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _consistent(left: str, right: str) -> bool:
    left_tokens = set(re.findall(r"\w+", _header(left)))
    right_tokens = set(re.findall(r"\w+", _header(right)))
    return bool(left_tokens and right_tokens and
                5 * len(left_tokens & right_tokens) >= 4 * len(left_tokens | right_tokens))


def _columns(headers: Mapping[str, object], cells: Mapping[str, object]) -> dict[str, object]:
    values: dict[str, object] = {}
    for index, heading in headers.items():
        if not isinstance(heading, str):
            continue
        name = _header(heading)
        if name in values and name in (*DECISION_HEADERS, *IDENTIFIER_HEADERS, *DESCRIPTION_HEADERS):
            raise ValueError(f"ambiguous repeated workbook column: {name}")
        values[name] = cells.get(index)
    return values


def _has_decision(value: object) -> bool:
    if isinstance(value, str):
        return _header(value) not in UNDECIDED
    return isinstance(value, (bool, int, float))


def validate_workbook(conn: Connection[TupleRow], workbook_item_id: int) -> ValidationReport:
    """Validate an entire workbook atomically. The owning connection sees private sheets."""
    with conn.transaction():
        lock_graph_writes(conn)
        evidence = conn.execute(
            "SELECT id FROM ops.evidence_item WHERE id = %s AND erased_at IS NULL FOR UPDATE",
            (workbook_item_id,),
        ).fetchone()
        if evidence is None:
            raise ValueError("workbook evidence is missing or erased")
        rows = list(conn.execute(
            """
            SELECT id, headers_json, typed_cells_json, as_of_date
            FROM ops.sheet_row WHERE workbook_item_id = %s ORDER BY id
            """,
            (workbook_item_id,),
        ))
        lookups = []
        comparisons: dict[int, str] = {}
        proposed: set[int] = set()
        for row_id, headers, cells, as_of_date in rows:
            columns = _columns(headers, cells)
            decisions = [value for name, value in columns.items() if name in DECISION_HEADERS]
            if decisions and not all(_has_decision(value) for value in decisions):
                proposed.add(row_id)
            for header, namespace in IDENTIFIER_HEADERS.items():
                if header not in columns:
                    continue
                code = columns[header]
                # Integer cells have no written leading zeros. Never cast floats or formulas.
                text = str(code).strip() if type(code) in (str, int) else None
                lookups.append({"row_id": row_id, "namespace": namespace, "code": text,
                                "export_date": as_of_date.isoformat() if as_of_date else None})
            for heading in DESCRIPTION_HEADERS:
                description = columns.get(heading)
                if isinstance(description, str) and description.strip():
                    comparisons[row_id] = description
                    break

        matches = list(conn.execute(
            """
            SELECT x.row_id, x.namespace, i.id, n.id, n.updated_at,
                   (n.updated_at AT TIME ZONE 'UTC')::date > x.export_date,
                   CASE WHEN n.kind = 'item' THEN
                       coalesce(n.attributes_json->>'item_description',
                                n.attributes_json->>'description', n.display_name)
                   END
            FROM jsonb_to_recordset(%s) AS x(row_id bigint, namespace text, code text, export_date date)
            LEFT JOIN ops.identifier i ON i.namespace = x.namespace AND i.raw_code = x.code
             AND i.valid_from <= coalesce(x.export_date::timestamp AT TIME ZONE 'UTC', now())
             AND coalesce(i.valid_to, 'infinity') >
                 coalesce(x.export_date::timestamp AT TIME ZONE 'UTC', now())
            LEFT JOIN ops.node n ON n.id = i.node_id
            ORDER BY x.row_id, x.namespace, x.code
            """,
            (Jsonb(lookups),),
        ))
        checked: set[int] = set()
        disagreements: set[int] = set()
        stale: set[int] = set()
        identified: set[int] = set()
        unmatched: set[int] = set()
        for row_id, namespace, identifier_id, _, _, is_stale, master_description in matches:
            if identifier_id is None:
                unmatched.add(row_id)
                continue
            identified.add(row_id)
            if is_stale:
                stale.add(row_id)
            if namespace == ITEM_SKU and row_id in comparisons and master_description:
                checked.add(row_id)
                if not _consistent(comparisons[row_id], master_description):
                    disagreements.add(row_id)

        quarantined = 5 * len(disagreements) > len(checked)
        statuses: list[tuple[RowStatus, int]] = []
        for row_id, _, _, _ in rows:
            status: RowStatus = "unverified"
            if quarantined:
                status = "mismatch"
            elif row_id in proposed:
                status = "proposed"
            elif (row_id in identified and row_id not in unmatched and row_id not in disagreements
                  and row_id not in stale and (row_id not in comparisons or row_id in checked)):
                status = "final"
            statuses.append((status, row_id))
        with conn.cursor() as cursor:
            cursor.executemany("UPDATE ops.sheet_row SET row_status = %s WHERE id = %s", statuses)
        withdraw_sheet_support(conn, workbook_item_id, refresh=False)
        digest = sha256(json.dumps(
            [rows, lookups, matches], default=str, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        report = {
            "matched_rows": len(checked), "disagreeing_rows": len(disagreements),
            "stale_row_ids": sorted(stale), "unmatched_row_ids": sorted(unmatched),
        }
        run = conn.execute(
            """
            INSERT INTO ops.calc_run
                (calc_kind, sql_version, params_json, cutoff_at, input_id_digest, coverage_summary_json)
            VALUES ('workbook_validation', 'workbook-validation-v1', %s, now(), %s, %s) RETURNING id
            """,
            (Jsonb({"workbook_item_id": workbook_item_id}), digest, Jsonb(report)),
        ).fetchone()
        assert run is not None
        run_id: int = run[0]
        if quarantined:
            conn.execute(
                """
                INSERT INTO ops.finding (calc_run_id, finding_kind, sample_size, summary, detail_json)
                VALUES (%s, 'workbook_mismatch', %s, %s, %s)
                """,
                (run_id, len(checked),
                 f"{len(disagreements)} of {len(checked)} Item Descriptions disagree with DesignFlow.",
                 Jsonb(report)),
            )
    return ValidationReport(
        workbook_item_id, len(checked), len(disagreements), tuple(sorted(stale)),
        tuple(sorted(unmatched)), quarantined, run_id,
    )
