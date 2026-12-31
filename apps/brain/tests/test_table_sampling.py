"""Large tables: what the map reads with a model and what it takes from columns (#1922)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from psycopg.types.json import Json

from brain import worker
from brain.config import get_settings
from brain.extract import flat, tables
from brain.extract.relations import _load_chunks
from brain.read.state import finish_source, record_chunk_failure

SALES = ["Customer", "PO Number", "Item #", "Item Desc", "Order Qty", "Line Price"]


def _table(header: list[str], *rows: list[str]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def _sale(n: int) -> list[str]:
    return ["ROSS", f"PO{n // 10:05d}", f"VSZ14DY{n:04d}", f"Canvas number {n}", "12", "3.5"]


def _grid(sheet: str, texts: list[str]) -> list[tuple[str, str, dict[str, Any]]]:
    return [(f"{sheet}-{n}", text, {"sheet": sheet, "range": "A1:F2"}) for n, text in enumerate(texts)]


def test_sales_sheet_is_sampled_and_every_item_is_kept() -> None:
    plan = tables.plan_table(_grid("Sales", [_table(SALES, _sale(n)) for n in range(200)]))
    read = [n for n in range(200) if f"Sales-{n}" not in plan.skip]
    assert len(read) == 20
    assert read[:5] == [0, 1, 2, 3, 4]
    assert max(b - a for a, b in zip(read[4:], [*read[5:], 199], strict=True)) <= 14
    names = {(k.entity_type, k.name) for k in plan.keys}
    assert {("Product", f"VSZ14DY{n:04d}") for n in range(200)} <= names
    assert {("Artifact", "PO00000"), ("Artifact", "PO00019"), ("Customer", "ROSS")} <= names
    assert len(plan.keys) == 200 + 200 + 20 + 1, "each name is stored once"


def test_numeric_rows_and_two_letter_names_keep_their_keys() -> None:
    header = ["Customer", "Item No", "Property", "Qty"]
    texts = [_table(header, ["", f"84357{n:04d}", "", "12"]) for n in range(30)]
    texts += [_table(header, ["\u6c83\u5c14", "843579999", "Snoopy", "1"])]
    plan = tables.plan_table(_grid("POS", texts))
    assert plan.wordless == 29
    assert {k.name for k in plan.keys} == {
        *(f"84357{n:04d}" for n in range(30)), "843579999", "\u6c83\u5c14"
    }, "every item and the two-character customer; a property is not a licensor"


def test_labels_under_a_title_row_are_found() -> None:
    blank = ["Weekly sales"] + [""] * 5
    texts = [_table(blank, SALES, _sale(0))] + [_table(blank, _sale(n)) for n in range(1, 30)]
    plan = tables.plan_table(_grid("Data", texts))
    assert len(plan.skip) == 10
    assert "VSZ14DY0029" in {k.name for k in plan.keys}


@pytest.mark.parametrize(
    "header,row",
    [
        (["Customer", "Buyer", "Email", "Department"], ["Ross", "A Buyer {n}", "b{n}@x.com", "Wall"]),
        (["item no", "description", "ruling"], ["AB{n}", "thing {n}", "say wall art, not print"]),
        (["Retailer", "Country"], ["Shop {n}", "Peru"]),
    ],
)
def test_a_list_of_unique_facts_is_read_in_full(header: list[str], row: list[str]) -> None:
    texts = [_table(header, [cell.format(n=n) for cell in row]) for n in range(365)]
    assert tables.plan_table(_grid("List", texts)).skip == set()


def test_a_giant_lookup_sheet_is_sampled() -> None:
    texts = [_table(["Code", "Name"], [str(n), "Tariff line"]) for n in range(tables.LOOKUP_SHEET)]
    plan = tables.plan_table(_grid("Codes", texts))
    read = [n for n in range(len(texts)) if f"Codes-{n}" not in plan.skip]
    assert read[:40] == list(range(40)), "a form at the top of such a sheet is read whole"
    assert len(read) == 55
    assert max(b - a for a, b in zip(read[39:], [*read[40:], 799], strict=True)) <= 51
    assert plan.keys == []


def test_short_sheets_wordless_rows_and_conversations() -> None:
    short = _grid("Short", [_table(SALES, _sale(n)) for n in range(20)])
    empty = _grid("Empty", [_table(SALES, ["", "", "#N/A", "#N/A", "0", "#DIV/0!"]) for _ in range(4)])
    chinese = _grid("CN", [_table(["编码", "名称"], ["1", "马"]) for _ in range(3)])
    talk = [(f"t{n}", "12", {"turn": n}) for n in range(900)]
    plan = tables.plan_table([*short, *empty, *chinese, *talk])
    assert plan.skip == {"Empty-1", "Empty-2", "Empty-3"}
    assert plan.wordless == 3
    assert plan.sampled_sheets == []


def _seed(db: Any, texts: list[str], tag: str) -> str:
    source_id = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state) "
            "VALUES ('xlsx', %s, %s, %s, 1, 'extracting') RETURNING id",
            (tag, f"test/{tag}.xlsx", hashlib.sha256(tag.encode()).hexdigest()),
        ).fetchone()[0]
    )
    for n, text in enumerate(texts):
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, 10)",
            (source_id, n, Json({"sheet": "S", "range": "A1:F2"}), text),
        )
    db.commit()
    return source_id


def test_table_job_reads_the_sample_and_the_source_ends_read(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = [_table(SALES, _sale(n)) for n in range(60)]
    texts[30:34] = [_table(SALES, ["", "", "", "#N/A", "0", "0"])] * 4
    source_id = _seed(db, texts, "sales-sample")
    ids = [
        str(row[0])
        for row in db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (source_id,)
        ).fetchall()
    ]
    db.commit()
    for chunk_id in ids[30:34]:
        record_chunk_failure(chunk_id, "flat", "no message content")
    read: list[str] = []

    def process(chunk_id: str, _text: str, _counters: Any, _done: Any) -> flat.ChunkOutcome:
        read.append(chunk_id)
        return flat.ChunkOutcome(chunk_id=chunk_id, extract_done=True)

    monkeypatch.setattr(flat, "_process_chunk", process)
    job_id = worker.insert_job(db, "classify_extract", {"source_id": source_id})
    db.commit()
    for _ in range(2):  # a repeat adds nothing
        claimed = worker.claim_next_job(kinds=("classify_extract",))
        assert worker.record_result(job_id, None, worker.run_handler(claimed)) == "done"
        db.execute(
            "UPDATE cmap.job SET state = 'queued', run_after = now() WHERE id = %s", (job_id,)
        )
        db.commit()
    assert len(set(read)) == 20
    stored = db.execute(
        "SELECT count(*), count(DISTINCT surface_name) FROM cmap.mention m "
        "JOIN cmap.chunk c ON c.id = m.chunk_id WHERE c.source_id = %s "
        "AND m.surface_name LIKE 'VSZ14DY%%'",
        (source_id,),
    ).fetchone()
    assert stored == (56, 56), "every item once, whether or not a model read its row"
    notes = db.execute(
        "SELECT read_notes->'table_sample' FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()[0]
    assert (notes["not_read_by_model"], notes["wordless_passages"]) == (40, 4)
    assert notes["sampled_sheets"][0]["read"] == 20
    db.commit()
    assert {row[0] for row in _load_chunks(source_id)[1]} == set(read), "connections use the same sample"
    assert finish_source(source_id) == "read", "a wordless passage counts as handled"
    assert db.execute(
        "SELECT count(*) FROM cmap.chunk WHERE source_id = %s", (source_id,)
    ).fetchone() == (60,)


def test_refused_calls_do_not_use_up_the_job_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any) -> Any:
        raise flat.FlatError("HTTP 402: billing_not_configured")

    settings = get_settings().model_copy(update={"brain_max_frontier_calls_per_job": 2})
    counters = flat._CallCounters(settings)
    monkeypatch.setattr(flat, "_post_chat", refuse)
    for _ in range(5):
        with pytest.raises(flat.FlatError, match="billing_not_configured"):
            flat._frontier_flat("text", counters)
    monkeypatch.setattr(flat, "_post_chat", lambda *_a: {"choices": [{"message": {"content": "{}"}}]})
    flat._frontier_flat("text", counters)
    flat._frontier_flat("text", counters)
    with pytest.raises(flat.FlatCapReached):
        flat._frontier_flat("text", counters)


def test_the_model_never_sees_columns_that_say_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """60 cells with three filled in made the model think until it had no room to answer (#2324)."""
    header, first, second = ([""] * 60 for _ in range(3))
    header[0], header[1] = "Vendor Name:", "OAK PRINTS"
    first[20], first[21], first[40] = "0", "#DIV/0!", "Wall \\| Art"
    second[1], second[21] = "#N/A", "#DIV/0!"
    text = "Sheet: Quote\n" + _table(header, first, second)
    assert tables.without_blank_columns(text) == (
        "Sheet: Quote\n| Vendor Name: | OAK PRINTS |  |  |\n| --- | --- | --- | --- |\n"
        "|  |  | 0 | Wall \\| Art |\n|  | #N/A |  |  |"
    ), "every other cell keeps its column and its exact text"

    sent: list[str] = []

    def answer(messages: list[dict[str, Any]], _settings: Any) -> dict[str, Any]:
        sent.append(messages[0]["content"])
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(flat, "_post_chat", answer)
    flat._frontier_flat(text, flat._CallCounters(get_settings()))
    assert "|  |  | 0 | Wall \\| Art |" in sent[0] and "#DIV/0!" not in sent[0]


def test_compacted_name_keeps_its_original_row(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "Sheet: Staff\n" + _table(
        ["Task", "", "Name"], ["First", "#N/A", "Ann."], ["Second", "", "Ann."]
    )
    start = tables.without_blank_columns(text).rindex("Ann")
    entity = {"type": "Person", "text": "Ann", "start": start, "end": start + 3, "confidence": 1}
    content = json.dumps({"entities": [entity]})
    reply = {"choices": [{"message": {"content": content}}]}
    monkeypatch.setattr(flat, "_post_chat", lambda *_: reply)
    payload = flat._frontier_flat(text, flat._CallCounters(get_settings()))
    saved = payload["entities"][0]
    assert (saved["start"], saved["end"]) == (text.rindex("Ann"), text.rindex("Ann") + 3)
    (mention,) = flat.mentions_from_entities(text, [saved])
    assert "Second |  | Ann." in mention.quote and "First" not in mention.quote


@pytest.mark.parametrize(
    "text",
    [
        "no table here",
        _table(["Name", "Role"], ["Ann", ""]),
        _table(["", ""], ["", "#N/A"]),
        "| a |  |\n| --- | --- |\n| b |",
        "| a |  |\n| --- | --- |\n| b | first line\nsecond line |",
    ],
    ids=["prose", "nothing blank", "all blank", "other width", "broken row"],
)
def test_text_that_cannot_be_lined_up_is_sent_as_it_is(text: str) -> None:
    assert tables.without_blank_columns(text) == text
