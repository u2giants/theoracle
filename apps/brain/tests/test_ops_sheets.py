"""Sheet rows retain types and formula literals, with no prose generation."""

import csv
import io
from typing import Any
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain.read import office
from ops.sheets import store_sheet_rows


def workbook_id(conn: Any) -> int:
    return int(
        conn.execute(
            "INSERT INTO ops.evidence_item (origin, external_id) VALUES ('workspace_doc', %s) RETURNING id",
            (uuid4().hex,),
        ).fetchone()[0]
    )


def xlsx(worksheet: str) -> bytes:
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as book:
        book.writestr(
            "[Content_Types].xml",
            """
            <Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
              <Override PartName="/xl/workbook.xml"
                ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
            </Types>""",
        )
        book.writestr(
            "xl/workbook.xml",
            f"""
            <workbook xmlns="{office.NS["s"]}" xmlns:r="{office.NS["r"]}">
              <sheets><sheet name="Costs" sheetId="1" r:id="rId1"/></sheets>
            </workbook>""",
        )
        book.writestr(
            "xl/_rels/workbook.xml.rels",
            f"""
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Type="{office.NS["r"]}/worksheet" Target="worksheets/sheet1.xml"/>
            </Relationships>""",
        )
        book.writestr(
            "xl/worksheets/sheet1.xml",
            f"""
            <worksheet xmlns="{office.NS["s"]}"><sheetData>{worksheet}</sheetData></worksheet>
        """,
        )
    return data.getvalue()


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_cost_sheet_84_typed_rows_and_zero_prose(
    ops_db: Any, monkeypatch: pytest.MonkeyPatch, kind: Any
) -> None:
    def no_prose(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("typed intake rendered prose")

    monkeypatch.setattr(office, "_grid_chunks", no_prose)
    item = workbook_id(ops_db)
    if kind == "xlsx":
        data = xlsx(
            '<row r="1"><c r="A1" t="inlineStr"><is><t>SKU</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Quantity</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>Cost</t></is></c>'
            '<c r="D1" t="inlineStr"><is><t>Checked</t></is></c>'
            '<c r="E1" t="inlineStr"><is><t>As of</t></is></c></row>'
            + "".join(
                f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>SKU-{i:03}</t></is></c>'
                f'<c r="B{i}"><v>{i}</v></c><c r="C{i}"><v>1.25</v></c>'
                f'<c r="D{i}" t="b"><v>1</v></c><c r="E{i}" t="d"><v>2026-01-01</v></c></row>'
                for i in range(2, 86)
            )
        )
    else:
        content = io.StringIO(newline="")
        writer = csv.writer(content)
        writer.writerow(("SKU", "Quantity", "Cost", "Checked", "As of"))
        for i in range(2, 86):
            writer.writerow((f"SKU-{i:03}", i, 1.25, True, "2026-01-01"))
        data = content.getvalue().encode()
    assert store_sheet_rows(ops_db, item, data, kind=kind) == 84
    rows = ops_db.execute(
        "SELECT row_num, typed_cells_json, row_status FROM ops.sheet_row "
        "WHERE workbook_item_id = %s ORDER BY row_num",
        (item,),
    ).fetchall()
    assert len(rows) == 84
    assert rows[0] == (
        2,
        {
            "1": "SKU-002",
            "2": 2,
            "3": 1.25,
            "4": True,
            "5": {"type": "date", "value": "2026-01-01"},
        },
        "unverified",
    )
    assert rows[-1][0] == 85
    assert ops_db.execute(
        "SELECT count(*) FROM ops.evidence_span WHERE evidence_id = %s",
        (item,),
    ).fetchone() == (0,)


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_formula_remains_inert(ops_db: Any, kind: Any) -> None:
    formula = '=HYPERLINK("https://example.invalid","label")'
    item = workbook_id(ops_db)
    if kind == "xlsx":
        data = xlsx(
            '<row r="1"><c t="inlineStr"><is><t>Cost</t></is></c></row>'
            f'<row r="2"><c><f>{formula[1:]}</f><v>0</v></c></row>'
        )
    else:
        content = io.StringIO(newline="")
        writer = csv.writer(content)
        writer.writerow(["Cost"])
        writer.writerow([formula])
        data = content.getvalue().encode()
    assert store_sheet_rows(ops_db, item, data, kind=kind) == 1
    assert ops_db.execute(
        "SELECT typed_cells_json FROM ops.sheet_row WHERE workbook_item_id = %s",
        (item,),
    ).fetchone() == ({"1": {"type": "formula", "value": formula}},)


def test_oversized_xlsx_refused_before_any_entry_is_opened(
    ops_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = workbook_id(ops_db)
    assert store_sheet_rows(ops_db, item, b"SKU\nprevious\n", kind="csv") == 1
    data = xlsx(" " * 8192)
    monkeypatch.setattr(office, "MAX_EXPANDED_BYTES", 4096)

    def no_open(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("opened an entry in an oversized ZIP package")

    monkeypatch.setattr(ZipFile, "open", no_open)
    with pytest.raises(office.OfficeReadError, match="expansion limit exceeded"):
        store_sheet_rows(ops_db, item, data, kind="xlsx")
    assert ops_db.execute(
        "SELECT typed_cells_json FROM ops.sheet_row WHERE workbook_item_id = %s",
        (item,),
    ).fetchone() == ({"1": "previous"},)
