"""#2586: a row that stands many times in a row is stored once, with its count."""

from __future__ import annotations

from brain.extract.structured import parse_markdown_table
from brain.extract.tables import is_wordless
from brain.intake.private_papers import PART_CHARS, named_amounts
from brain.read.office import read_delimited


def _csv(rows: list[str]) -> list:
    return read_delimited("\n".join(rows), "csv")


def test_a_form_filled_down_empty_lines_is_one_passage() -> None:
    chunks = _csv(["Item,Qty,Check", "MUG-1,5,ok", *([",0,#N/A"] * 2500), "MUG-2,7,ok"])
    assert len(chunks) == 1
    assert chunks[0].text.split("\n")[2:] == [
        "| MUG-1 | 5 | ok |",
        "|  | 0 | #N/A |",
        "(The row above stands 2500 times in all, in rows 3 to 2502.)",
        "| MUG-2 | 7 | ok |",
    ]
    assert chunks[0].locator["range"] == "A1:C2503"


def test_equal_order_lines_can_still_be_added_up() -> None:
    chunks = _csv(["PO,Item,Qty", *(["9,MUG-1,24"] * 2), *(["9,MUG-2,12"] * 4)])
    _, rows = parse_markdown_table(chunks[0].text)
    assert len(rows) == 6
    assert sum(int(cells[2]) for _, cells in rows if cells) == 96
    body = chunks[0].text.split("\n")[2:]
    assert body.count("| 9 | MUG-1 | 24 |") == 2
    assert body[2:] == [
        "| 9 | MUG-2 | 12 |",
        "(The row above stands 4 times in all, in rows 4 to 7.)",
    ]


def test_rows_that_are_not_next_to_each_other_all_stay() -> None:
    rows = ["PO,Item,Qty", *(["9,MUG-1,24", "9,MUG-2,12"] * 3)]
    assert len(_csv(rows)[0].text.split("\n")[2:]) == 6


def test_blank_separators_keep_short_runs_separate() -> None:
    (chunk,) = _csv(["Item,Qty", "MUG,2", "MUG,2", "", "MUG,2", "MUG,2"])
    assert chunk.text.splitlines()[2:] == ["| MUG | 2 |"] * 4
    assert chunk.locator["range"] == "A1:B6"


def test_inconsistent_repetition_note_is_ignored() -> None:
    text = "| Qty |\n| --- |\n| 2 |\n(The row above stands 4 times in all, in rows 2 to 6.)"
    assert parse_markdown_table(text)[1] == [("| 2 |", ["2"])]


def test_ranges_and_blank_lines_follow_the_file() -> None:
    long = "x" * 700
    chunks = _csv(["A,B", *([f"{long},1"] * 3), "", *([f"{long},1"] * 2), "last,2"])
    assert any("stands 3 times in all, in rows 2 to 4.)" in c.text for c in chunks)
    assert all("stands 5 times" not in c.text for c in chunks)
    assert chunks[0].locator["range"].startswith("A1:B")
    assert chunks[-1].locator["range"].endswith(":B8")


def test_a_long_row_split_over_passages_keeps_its_note_and_rows() -> None:
    words = " ".join(f"word{n}" for n in range(900))
    chunks = _csv(["A,B", *([f"{words},1"] * 6)])
    assert "stands 6 times in all" in chunks[-1].text
    assert {c.locator["range"] for c in chunks} == {"A1:B7"}


def test_the_note_is_no_word_for_the_map() -> None:
    chunks = _csv(["Item,Qty", *([",0"] * 900)])
    assert is_wordless(chunks[0].text)


def test_repeated_pay_rows_are_still_seen_by_the_private_check() -> None:
    filler = [f"shelf {n},,{n}" for n in range(PART_CHARS // 10)]
    rows = _csv(["Name,Note,Amount", *filler, *(["Sam Doe,,1250.00"] * 3), "end,,1"])
    found = named_amounts([chunk.text for chunk in rows])
    assert "| Sam Doe |  | 1250.00 |" in found
