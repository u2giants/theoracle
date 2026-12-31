"""Oversized XLSX admission can be exercised without a database."""

import io
import zipfile
from pathlib import Path

import pytest

from brain.read import detect, office


@pytest.mark.parametrize(
    "case", ["accepted", "invalid index", "expanded text", "chunk output"]
)
def test_oversized_xlsx_validates_repeated_shared_strings(monkeypatch, case):
    last_index = int(case == "invalid index")
    fixture = Path(__file__).parent / "fixtures" / "open-po-exceptions.xlsx"
    sheet = "xl/worksheets/sheet1.xml"
    with zipfile.ZipFile(fixture) as source:
        entries = {name: source.read(name) for name in source.namelist()}
    entries["xl/sharedStrings.xml"] = (
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b"<si><t>" + b"Long description " * 1024 + b"</t></si>"
        # Equal rows are stored once, so the output test needs rows that differ.
        + (b"<si><t>" + b"Other description" * 1024 + b"</t></si>") * (case == "chunk output")
        + b"</sst>"
    )
    indexes = [0, 1] * 32 if case == "chunk output" else [0] * 63 + [last_index]
    shared_rows = b"".join(
        f'<row r="{row}"><c r="A{row}" t="s"><v>{index}</v></c></row>'.encode()
        for row, index in enumerate(indexes, start=20)
    )
    entries[sheet] = entries[sheet].replace(
        b"</sheetData>", shared_rows + b"</sheetData>"
    )
    budget = sum(map(len, entries.values())) + 512
    monkeypatch.setattr(detect, "MAX_OFFICE_UNCOMPRESSED_BYTES", budget)
    monkeypatch.setattr(office, "MAX_EXPANDED_BYTES", budget)

    empty_rows = b"".join(f'<row r="{row}"/>'.encode() for row in range(100, 4000))
    entries[sheet] = entries[sheet].replace(b"</sheetData>", empty_rows + b"</sheetData>")
    assert len(entries[sheet]) > budget
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)

    if case == "invalid index":
        with pytest.raises(detect.DetectError, match="invalid shared string index"):
            detect.verify_office_zip(stream, detect.KIND_XLSX)
    elif case in {"expanded text", "chunk output"}:
        # The 64 shared values and table padding fit at 1.15M characters.
        # Repeating headers and overlapping the split rows exceeds that limit.
        limit = 100_000 if case == "expanded text" else 1_150_000
        monkeypatch.setattr(office, "MAX_COMPACTED_XLSX_TEXT_CHARS", limit)
        with pytest.raises(detect.DetectError, match="compacted workbook text exceeds"):
            detect.verify_office_zip(stream, detect.KIND_XLSX)
        with pytest.raises(office.OfficeReadError, match="compacted workbook text exceeds"):
            office.read_xlsx(stream.getvalue())
    else:
        detect.verify_office_zip(stream, detect.KIND_XLSX)
        assert stream.tell() == 0


def test_xlsx_repeated_headers_count_toward_chunk_budget(monkeypatch):
    monkeypatch.setattr(office, "MAX_COMPACTED_XLSX_TEXT_CHARS", 1_000)
    units = ["short row"] * 150
    header = "heading " * 45
    with pytest.raises(office.OfficeReadError, match="compacted workbook text exceeds"):
        office._pack_with_headers(
            units,
            [header] * len(units),
            lambda first, last: {"range": f"A{first}:A{last}"},
            office._XlsxTextBudget(),
        )
