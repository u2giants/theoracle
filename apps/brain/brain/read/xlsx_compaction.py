"""Project formatting-only rows out of a bounded, oversized worksheet."""

from __future__ import annotations

import re
from typing import BinaryIO
from xml.parsers import expat

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_ROOT = _NS + "worksheet"
_SHEET_DATA = _NS + "sheetData"
_ROW = _NS + "row"
_CELL = _NS + "c"
_LAYOUT_ROW_ATTRIBUTES = {
    "r",
    "spans",
    "http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac}dyDescent",
}
_LAYOUT_CELL_ATTRIBUTES = {"r", "s", "t"}
_ROW_NUMBER = re.compile(r"[1-9][0-9]{0,6}\Z")
_CELL_REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
_CLOSING_ROW = re.compile(rb"</(?:[^<>:\s]+:)?row\s*>")
_BLOCK_BYTES = 64 * 1024
_MAX_ROW_BYTES = 1024 * 1024
_MAX_CELLS = 8_000_000
_MAX_ROW = 1_048_576
_MAX_COLUMN = 16_384


class WorksheetCompactionError(ValueError):
    """The worksheet cannot be safely compacted under the current limits."""


def compact_worksheet(  # noqa: C901 - over the limit before the check existed
    source: BinaryIO,
    destination: BinaryIO,
    *,
    input_bytes: int,
    output_limit: int,
    max_depth: int,
) -> None:
    """Copy the original XML bytes except for complete rows of empty styled cells.

    Every retained row, formula, coordinate, and XML element outside sheetData
    is copied verbatim. Scan to EOF before the caller can read the output.
    """
    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator="}")
    stack: list[str] = []
    pending = bytearray()
    cuts: list[tuple[int, int]] = []
    consumed = offset = written = cells = row_number = 0
    row_start: int | None = None
    discard_row = False

    def reject_declaration(*_args: object) -> None:
        raise WorksheetCompactionError(
            "worksheet XML declarations with entities denied"
        )

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal row_start, row_number, discard_row, cells
        stack.append(tag)
        if len(stack) > max_depth or (len(stack) == 1 and tag != _ROOT):
            raise WorksheetCompactionError("worksheet XML structure unsupported")
        if stack == [_ROOT, _SHEET_DATA, _ROW]:
            number = attrs.get("r", "")
            if (
                not _ROW_NUMBER.fullmatch(number)
                or not row_number < int(number) <= _MAX_ROW
            ):
                raise WorksheetCompactionError("worksheet row coordinates unsupported")
            row_number = int(number)
            row_start = parser.CurrentByteIndex
            discard_row = not (attrs.keys() - _LAYOUT_ROW_ATTRIBUTES)
        elif row_start is not None:
            if len(stack) == 4 and tag == _CELL:
                cells += 1
                if cells > _MAX_CELLS:
                    raise WorksheetCompactionError("worksheet cell limit exceeded")
                if discard_row:
                    ref = _CELL_REF.fullmatch(attrs.get("r", ""))
                    if (
                        not ref
                        or int(ref[2]) != row_number
                        or ref[1].rjust(3, "@") > "XFD"
                    ):
                        raise WorksheetCompactionError(
                            "worksheet cell coordinates unsupported"
                        )
                    discard_row = (
                        attrs.get("t", "n") == "n"
                        and not (attrs.keys() - _LAYOUT_CELL_ATTRIBUTES)
                    )
            else:
                # A value, formula, inline string, or other payload keeps the row.
                discard_row = False

    def text(value: str) -> None:
        nonlocal discard_row
        if row_start is not None and value.strip():
            discard_row = False

    def keep_row(*_args: object) -> None:
        nonlocal discard_row
        discard_row = False

    def end(tag: str) -> None:
        nonlocal row_start
        if row_start is not None and len(stack) == 3 and tag == _ROW:
            end_at = parser.CurrentByteIndex
            # Expat points to the closing tag of a normal row, or to the
            # following byte for a self-closing row.
            closing = _CLOSING_ROW.match(pending, end_at - offset)
            if closing:
                end_at = offset + closing.end()
            if not 0 < end_at - row_start <= _MAX_ROW_BYTES:
                raise WorksheetCompactionError("worksheet row byte limit exceeded")
            if discard_row:
                cuts.append((row_start, end_at))
            row_start = None
        stack.pop()

    parser.StartDoctypeDeclHandler = reject_declaration
    parser.EntityDeclHandler = reject_declaration
    parser.ExternalEntityRefHandler = reject_declaration
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.CommentHandler = keep_row
    parser.ProcessingInstructionHandler = keep_row

    def emit(start_at: int, end_at: int) -> None:
        nonlocal written
        written += end_at - start_at
        if written > output_limit:
            raise WorksheetCompactionError(
                "compacted worksheet exceeds reader byte limit"
            )
        destination.write(pending[start_at - offset : end_at - offset])

    try:
        while block := source.read(_BLOCK_BYTES):
            consumed += len(block)
            if consumed > input_bytes or b"\0" in block:
                raise WorksheetCompactionError(
                    "worksheet bytes or encoding unsupported"
                )
            pending.extend(block)
            parser.Parse(block, False)
            through = parser.CurrentByteIndex
            if row_start is not None:
                through = min(through, row_start)
            if not offset <= through <= consumed or consumed - through > _MAX_ROW_BYTES:
                raise WorksheetCompactionError("worksheet XML buffer limit exceeded")
            cursor = offset
            for lo, hi in cuts:
                if not cursor <= lo < hi <= through:
                    raise WorksheetCompactionError("worksheet row XML offsets unsupported")
                emit(cursor, lo)
                cursor = hi
            emit(cursor, through)
            cuts.clear()
            del pending[: through - offset]
            offset = through
        parser.Parse(b"", True)
    except expat.ExpatError as exc:
        raise WorksheetCompactionError("malformed worksheet XML") from exc
    if consumed != input_bytes or pending:
        raise WorksheetCompactionError("worksheet input ended before a complete scan")
