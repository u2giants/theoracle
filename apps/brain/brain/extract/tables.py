"""Which passages of a large table the map reads with a model (#1922).

Read row by row, one sales report or lookup tab took thousands of paid calls
and gave the map the same few names again and again. Only two kinds of long
sheet are sampled: sales-style sheets (an item or order column beside a
quantity or price), whose items, orders and customers are then taken from
every row without a model, and sheets of ``LOOKUP_SHEET`` passages or more.
Every other sheet, such as a contact or rulings list, is read in full.

Nothing here touches the stored text: every row stays searchable.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from psycopg.types.json import Json

from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.extract.structured import _TABLE_CELL_SPLIT, MODEL, parse_markdown_table

SHORT_SHEET = 20
FIRST_PASSAGES = 5
SPREAD_PASSAGES = 15
# The longest list of unique facts found on 2026-12-24 had 628 passages; the
# lookup tabs that filled the job limit had 850 to 11,725.
LOOKUP_SHEET = 800
# Without order or item columns nothing is taken from the rows left out, and such a
# sheet may begin with a real form: one customs form filled passages 5 to 40 (#2586).
LOOKUP_FIRST_PASSAGES = 40
HEADER_SEARCH_ROWS = 10

KEY_COLUMNS = "auto:key-columns"
# How the note of a name taken from a key column begins.
COLUMN_NOTE = "Listed under "
KEY_COLUMNS_HASH = hashlib.sha256(f"{MODEL}:{KEY_COLUMNS}:v1".encode()).hexdigest()

_CELL_ERROR = re.compile(r"#(?:N/A|VALUE!|REF!|DIV/0!|NAME\?|NUM!|NULL!)")
_WORD = re.compile(r"[^\W\d_]{2}|[\u3400-\u9fff]")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T][\d:.]+)?$|\d{1,2}/\d{1,2}/\d{2,4}$")
_ITEM = re.compile(
    r"(?:(?:master|sub|prime|vendor|pack) )*(?:item|style|sku)"
    r"(?: (?:no|nos|nbr|number|numbers|sku))?|vendor stock id|pre ?pack"
)
_ITEM_NAME = re.compile(
    r"(?:(?:item|sku|product)(?: \w+)? )?(?:desc|description)|all links item description"
    r"|(?:item|sku|product) name"
)
_ORDER = re.compile(r"(?:(?:import|sales) )?(?:po|order)(?: (?:no|nos|number|numbers))|po")
_CUSTOMER = re.compile(r"customer(?: ?desc| name)?|retailer")
_LICENSOR = re.compile(r"licensor")  # a property is not the company that licenses it
_AMOUNT = re.compile(r"\b(?:qty|lineqty|quantity|units?|price|amount|amt|totalamt|sales|cost)\b")
_COLUMN_TYPES = (
    (_ITEM, "Product"),
    (_ITEM_NAME, "Product"),
    (_ORDER, "Artifact"),
    (_CUSTOMER, "Customer"),
    (_LICENSOR, "Licensor"),
)


@dataclass(frozen=True)
class KeyValue:
    chunk_id: str
    entity_type: str
    name: str
    column: str
    quote: str


@dataclass
class TablePlan:
    """What a model does not read, and what the key columns give instead."""

    skip: set[str] = field(default_factory=set)
    keys: list[KeyValue] = field(default_factory=list)
    wordless: int = 0
    sampled_sheets: list[dict[str, Any]] = field(default_factory=list)

    def notes(self) -> dict[str, Any]:
        return {
            "not_read_by_model": len(self.skip),
            "wordless_passages": self.wordless,
            "sampled_sheets": self.sampled_sheets,
            "key_column_names": len(self.keys),
        }


def _label(cell: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", cell.casefold().replace("_", " ")).split())


def noted_as_order_or_item(note: str | None) -> bool:
    """Whether a mention's note says it was taken from an order or item column."""
    if not note or not note.startswith(COLUMN_NOTE):
        return False
    column = _label(note.removeprefix(COLUMN_NOTE))
    return bool(_ORDER.fullmatch(column) or _ITEM.fullmatch(column))


def key_columns(labels: Sequence[str]) -> dict[int, str]:
    """Column number → entity type, when the labels are a sales-style header."""
    names = [_label(cell) for cell in labels]
    if not any(_ITEM.fullmatch(name) or _ORDER.fullmatch(name) for name in names):
        return {}
    if not any(_AMOUNT.search(name) for name in names):
        return {}
    return {
        index: entity_type
        for index, name in enumerate(names)
        for pattern, entity_type in _COLUMN_TYPES
        if pattern.fullmatch(name)
    }


def is_wordless(text: str) -> bool:
    """True when no data row holds a word: blanks, numbers and formula errors."""
    header, rows = parse_markdown_table(text)
    return bool(header) and not any(
        _WORD.search(_CELL_ERROR.sub("", line)) for line, _cells in rows
    )


def without_blank_columns(text: str, source_positions: list[int] | None = None) -> str:
    """``text`` as a model should see it: no table column that says nothing (#2324).

    A template row of 60 cells with three filled in made Muse Ember spend all its
    tokens on hidden reasoning and answer nothing. A column goes only when every
    row, the header included, is blank or a formula error there, so the other
    cells keep their column and their exact text. On compaction, record each
    output character's original position if requested.
    """
    lines = text.split("\n")
    rows = {
        at: _TABLE_CELL_SPLIT.split(line.strip()[1:-1])
        for at, line in enumerate(lines)
        if line.strip().startswith("|")
    }
    # A row broken over two lines, or of another width, cannot be lined up.
    if len({len(row) for row in rows.values()}) != 1 or not all(
        lines[at].strip().endswith("|") for at in rows
    ):
        return text
    width = len(next(iter(rows.values())))
    keep = [
        at
        for at in range(width)
        if any(_CELL_ERROR.sub("", row[at]).strip(" :-") for row in rows.values())
    ]
    if not keep or len(keep) == width:
        return text
    offset = 0
    for at, line in enumerate(lines):
        row = rows.get(at)
        if source_positions is not None:
            if at:
                source_positions.append(offset - 1)  # newline
            if row is None:
                source_positions.extend(range(offset, offset + len(line)))
            else:
                pipes = [offset + line.index("|")]
                for cell in row:
                    pipes.append(pipes[-1] + len(cell) + 1)
                source_positions.append(pipes[0])
                for column in keep:
                    # Keep the cell and its following pipe.
                    source_positions.extend(range(pipes[column] + 1, pipes[column + 1] + 1))
        if row is not None:
            lines[at] = "|" + "|".join(row[column] for column in keep) + "|"
        offset += len(line) + 1
    return "\n".join(lines)


def _spread(count: int, first: int) -> set[int]:
    """The first passages of a long sheet and an even spread over the rest."""
    rest = count - first
    return set(range(first)) | {
        first + (2 * step + 1) * rest // (2 * SPREAD_PASSAGES)
        for step in range(SPREAD_PASSAGES)
    }


def _header(sheet: list[tuple[str, str]]) -> tuple[list[str], dict[int, str]]:
    """The sheet's column labels, which may sit under a title row."""
    header, rows = parse_markdown_table(sheet[0][1])
    best: tuple[list[str], dict[int, str]] = ([], {})
    for cells in [header, *(c for _line, c in rows[:HEADER_SEARCH_ROWS] if c)]:
        found = key_columns(cells)
        if len(found) > len(best[1]):
            best = (cells, found)
    return best


def _key_values(
    sheet: list[tuple[str, str]], labels: list[str], columns: dict[int, str]
) -> list[KeyValue]:
    """Each distinct item, order and customer of the sheet, at its first row."""
    seen: set[tuple[str, str]] = set()
    values: list[KeyValue] = []
    for chunk_id, text in sheet:
        _header_cells, rows = parse_markdown_table(text)
        for line, cells in rows:
            if not cells or len(cells) != len(labels) or cells == labels:
                continue
            for index, entity_type in columns.items():
                name = cells[index]
                if len(name) < (3 if name.isdigit() else 2) or _CELL_ERROR.search(name) or _DATE.match(name):
                    continue
                identity = (entity_type, normalize_name(name, entity_type))
                if not identity[1] or identity in seen:
                    continue
                seen.add(identity)
                values.append(KeyValue(chunk_id, entity_type, name, labels[index], line))
    return values


def plan_table(passages: Sequence[tuple[str, str, dict[str, Any] | None]]) -> TablePlan:
    """Plan one source from its ``(chunk_id, text, locator)`` rows in order.

    Only grid passages (a sheet or a delimited file) are ever skipped, and the
    first passage of a sheet never is, so its header always reaches the map.
    """
    sheets: dict[str, list[tuple[str, str]]] = {}
    for chunk_id, text, locator in passages:
        if locator and "range" in locator:
            sheets.setdefault(str(locator.get("sheet") or ""), []).append((chunk_id, text))
    plan = TablePlan()
    for name, sheet in sheets.items():
        worded = [sheet[0]]
        for passage in sheet[1:]:
            if is_wordless(passage[1]):
                plan.skip.add(passage[0])
                plan.wordless += 1
            else:
                worded.append(passage)
        labels, columns = _header(worded)
        sampled = len(worded) > (SHORT_SHEET if columns else LOOKUP_SHEET - 1)
        # A wordless row can still hold a numeric order or item number.
        if columns and (sampled or len(worded) < len(sheet)):
            plan.keys += _key_values(sheet, labels, columns)
        if not sampled:
            continue
        kept = _spread(len(worded), FIRST_PASSAGES if columns else LOOKUP_FIRST_PASSAGES)
        plan.skip.update(cid for at, (cid, _t) in enumerate(worded) if at not in kept)
        plan.sampled_sheets.append(
            {"sheet": name, "passages": len(sheet), "read": len(kept),
             "key_columns": [labels[index] for index in columns]}
        )
    return plan


@lru_cache(maxsize=16)
def source_plan(source_id: str, generation: str | None) -> TablePlan | None:
    """The plan of one read of a source; None when it holds no table.

    ``generation`` is the first passage's id, so a reread is planned afresh.
    """
    with get_pool().connection() as conn:
        if generation is None or not conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.chunk WHERE source_id = %s AND locator ? 'range')",
            (source_id,),
        ).fetchone()[0]:
            return None
        rows = conn.execute(
            "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
            (source_id,),
        ).fetchall()
    return plan_table(rows)


def save_plan(source_id: str, plan: TablePlan) -> None:
    """Store the key-column names, count skipped passages as handled, note it.

    Safe to repeat: a passage whose names are already stored is left alone.
    """
    if not plan.skip and not plan.keys:
        return
    by_chunk: dict[str, list[KeyValue]] = {}
    for value in plan.keys:
        by_chunk.setdefault(value.chunk_id, []).append(value)
    with get_pool().connection() as conn:
        done = {
            row[0]
            for row in conn.execute(
                "SELECT chunk_id::text FROM cmap.extraction WHERE stage = 'flat' "
                "AND prompt_hash = %s AND chunk_id = ANY(%s::uuid[])",
                (KEY_COLUMNS_HASH, list(by_chunk)),
            ).fetchall()
        }
        for chunk_id, values in by_chunk.items():
            if chunk_id in done:
                continue
            mention_ids = [
                str(
                    conn.execute(
                        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
                        "normalized_name, description, quote) "
                        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                        (chunk_id, value.entity_type, value.name,
                         normalize_name(value.name, value.entity_type),
                         f"{COLUMN_NOTE}{value.column}.", value.quote),
                    ).fetchone()[0]
                )
                for value in values
            ]
            conn.execute(
                "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
                "VALUES (%s, 'flat', %s, %s, %s)",
                (chunk_id, KEY_COLUMNS_HASH, MODEL,
                 Json({"mapping": KEY_COLUMNS, "mention_ids": mention_ids,
                       "relation_ids": [], "counts": {"mentions": len(mention_ids)}})),
            )
        # An earlier full reading may have failed on them; they need no reading.
        conn.execute(
            "DELETE FROM cmap.extraction WHERE error IS NOT NULL AND chunk_id = ANY(%s::uuid[])",
            (list(plan.skip),),
        )
        conn.execute(
            "UPDATE cmap.source SET read_notes = jsonb_set(COALESCE(read_notes, '{}'::jsonb), "
            "'{table_sample}', %s::jsonb) WHERE id = %s",
            (Json(plan.notes()), source_id),
        )
        conn.commit()
