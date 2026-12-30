"""Shared representation of repeated spreadsheet rows (#2586)."""

import re

# Rendered cells one sheet or delimited file may produce (sparse-sheet guard).
MAX_TABLE_CELLS = 5_000_000
# Begins the line under a table row that stands several times in a row (#2586).
SAME_ROW_NOTE = "(The row above stands "

# The same row this many times in a row is stored once, with its count (#2586).
MIN_SAME_ROWS = 3

_ROW_COUNT = re.compile(
    re.escape(SAME_ROW_NOTE) + r"([0-9]{1,7}) times in all, in rows ([0-9]{1,10}) to ([0-9]{1,10})\.\)"
)


def row_count(note: str) -> int:
    """Only a complete note with a matching, contiguous range can repeat a row."""
    match = _ROW_COUNT.fullmatch(note)
    if match:
        count, first, last = map(int, match.groups())
        if first > 0 and count >= MIN_SAME_ROWS and last - first + 1 == count:
            return count
    return 1
