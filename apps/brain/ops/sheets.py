# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Store typed workbook rows without generating text chunks."""

from collections.abc import Iterator
from datetime import date
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from brain.intake.screen import _NAMED, REDACTED_CREDENTIAL
from brain.read.office import SheetValue, iter_delimited_rows, iter_xlsx_rows
from ops.graph_store import lock_graph_writes
from ops.intake_adapter import sanitize_text
from ops.revocation import withdraw_sheet_support

type RowStatus = Literal["proposed", "final", "unverified", "mismatch"]


def _safe_cell(value: SheetValue) -> SheetValue:
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return {key: sanitize_text(part) for key, part in value.items()}
    return value


def _read_rows(
    data: bytes, kind: Literal["xlsx", "csv", "tsv"]
) -> Iterator[tuple[str, int, dict[int, SheetValue], dict[int, SheetValue]]]:
    if kind == "xlsx":
        rows = iter_xlsx_rows(data)
    elif kind in ("csv", "tsv"):
        rows = iter_delimited_rows(data.decode("utf-8-sig"), kind)
    else:
        raise ValueError("unsupported sheet format")
    headers: dict[str, dict[int, SheetValue]] = {}
    for sheet_name, number, cells in rows:
        if sheet_name not in headers:
            headers[sheet_name] = cells
            continue
        yield sheet_name, number, headers[sheet_name], cells


def store_sheet_rows(
    conn: Connection[TupleRow],
    workbook_item_id: int,
    data: bytes,
    *,
    kind: Literal["xlsx", "csv", "tsv"],
    origin_system: str | None = None,
    as_of_date: date | None = None,
    row_status: RowStatus = "unverified",
    allowed_sheets: frozenset[str] | None = None,
) -> int:
    """Replace the current workbook rows atomically, preserving sparse columns."""
    with conn.transaction(), conn.cursor() as cursor:
        lock_graph_writes(conn)
        item = cursor.execute(
            "SELECT id FROM ops.evidence_item WHERE id = %s AND erased_at IS NULL "
            "AND retracted_at IS NULL AND NOT quarantined FOR UPDATE",
            (workbook_item_id,),
        ).fetchone()
        if item is None:
            raise ValueError("workbook evidence is missing or erased")
        withdraw_sheet_support(conn, workbook_item_id, refresh=True)
        cursor.execute(
            "DELETE FROM ops.sheet_row WHERE workbook_item_id = %s", (workbook_item_id,)
        )
        count = 0
        for sheet_name, number, headers, cells in _read_rows(data, kind):
            if allowed_sheets is not None and sheet_name not in allowed_sheets:
                continue
            safe_cells = {
                col: REDACTED_CREDENTIAL
                if isinstance(label := headers.get(col), str) and _NAMED.fullmatch(label.strip())
                else _safe_cell(value)
                for col, value in cells.items()
            }
            cursor.execute(
                "INSERT INTO ops.sheet_row (workbook_item_id, sheet_name, row_num, headers_json, "
                "typed_cells_json, origin_system, as_of_date, row_status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    workbook_item_id,
                    sanitize_text(sheet_name),
                    number,
                    Jsonb({col: _safe_cell(value) for col, value in headers.items()}),
                    Jsonb(safe_cells),
                    origin_system,
                    as_of_date,
                    row_status,
                ),
            )
            count += 1
    return count
