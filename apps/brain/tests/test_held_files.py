"""#2047, owner ruling Q151: a very long file of the older mail waits before the map step."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from test_mail_files import _message, _reset  # noqa: F401
from test_private_papers import _stored

from brain.chain import run_ensure_chain
from brain.extract import flat
from brain.intake import email_files, held_files, private_papers
from brain.read import pipeline
from brain.read.chunk import Chunk
from brain.visibility import upsert_parent_link

BEFORE = datetime(2026, 10, 23, 12, tzinfo=UTC)
OLD = datetime(2026, 11, 23, 12, tzinfo=UTC)
NEW = datetime(2026, 11, 24, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_jobs(db: Any) -> None:
    db.execute("DELETE FROM cmap.job")
    db.commit()


def _file(db: Any, passages: int, *sent: datetime, **cols: Any) -> str:
    row = {"read_state": "extracting", "file_check": "passed", **cols}
    sid = _stored(db, None, **row)
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT %s::uuid, n, '{}'::jsonb, 'mug ' || n, 2 FROM generate_series(1, %s) n",
        (sid, passages),
    )
    for n, at in enumerate(sent):
        _, message = _message(db, f"held-{n}", f"held-{n}", at)
        _link(db, sid, "email", message[2])
    db.commit()
    return sid


def _link(db: Any, sid: str, origin: str, parent: str) -> None:
    upsert_parent_link(
        db,
        source_id=sid,
        origin=origin,
        workspace_id="graph",
        parent_type="message",
        parent_id=parent,
        surface="attachment",
        locator={email_files.VERDICT: email_files.READ},
    )


def _state(db: Any, sid: str) -> tuple[Any, ...]:
    return db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s::uuid", (sid,)
    ).fetchone()


def _map_jobs(db: Any, sid: str) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind IN ('classify_extract', 'relations') "
        "AND payload->>'source_id' = %s",
        (sid,),
    ).fetchone()[0]


def test_a_very_long_old_file_is_held_and_no_later_job_maps_it(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = _file(db, 601, OLD)
    monkeypatch.setattr(flat, "_load_chunks", lambda *a: pytest.fail("started the map step"))
    job = {"payload": {"source_id": sid}}

    flat.handle_classify_extract(job)
    db.commit()
    assert _state(db, sid) == ("read", held_files.HELD)
    assert held_files.held(db) == [(sid, 601, held_files.HELD)]
    db.commit()

    run_ensure_chain()  # the hourly catch-up
    db.commit()
    assert _map_jobs(db, sid) == 0
    flat.handle_classify_extract(job, should_pause=lambda: False)  # a job queued again
    db.commit()
    assert _state(db, sid) == ("read", held_files.HELD)
    assert _map_jobs(db, sid) == 0


@pytest.mark.parametrize(
    ("passages", "sent"),
    [(600, (OLD,)), (601, (NEW,)), (601, (BEFORE,)), (601, (OLD, NEW)), (601, ())],
)
def test_shorter_and_other_files_are_not_held(
    db: Any, passages: int, sent: tuple[datetime, ...]
) -> None:
    sid = _file(db, passages, *sent)
    assert not held_files.hold(sid)
    assert _state(db, sid) == ("extracting", None)


def test_a_file_a_chat_carries_too_is_not_held(db: Any) -> None:
    sid = _file(db, 601, OLD)
    _link(db, sid, "teams_chat", "chat-message")
    db.commit()
    assert not held_files.hold(sid)


def test_one_file_can_be_released_and_stays_released(db: Any) -> None:
    sid = _file(db, 601, OLD)
    assert not held_files.release(sid)  # not held yet
    assert held_files.hold(sid)
    assert held_files.release(sid)
    assert _state(db, sid) == ("extracting", None)
    assert _map_jobs(db, sid) == 1
    assert not held_files.hold(sid)
    assert held_files.held(db) == []
    assert not held_files.release(sid)


FIRST_NAMES = ["| Name | Week | Total |", "| Jane | 7/5 | 1,250.00 |", "| Omar | 7/5 | 980 |"]
FREELANCERS = ["| Artist | Artwork | Fee |", "| Sample Studio | Snowman mug | $75 |"]
ACROSS = ["| | Jane | Omar |", "| 3/1 - 3/14 | 2,398.58 | 1,100.00 |"]
SALES = [
    ["| Salesperson | Customer | Sales |", "| Jane Sample | Example Stores | 1,250.00 |"],
    ["| Customer | Buyer | Units | Amount |", "| Example Stores | Jane | 1200 | 5,400.00 |"],
    ["| Licensor | Handled by | Royalty |", "| Example Brand | Omar | 310.55 |"],
]


def _long_sheet(rows: list[str]) -> list[Chunk]:
    """600 rows of a business sheet with ``rows`` deep inside it."""
    lines = [f"| M{n} | Blue mug | {n}.50 |" for n in range(600)]
    lines[440:440] = rows
    chunks = [Chunk({"sheet": "A"}, line, 5) for line in lines]
    return [Chunk({"sheet": "A"}, "| Item | Name | Price |", 5), *chunks]


@pytest.mark.parametrize(
    ("sent", "rows", "stored"),
    [
        *((OLD, rows, False) for rows in (FIRST_NAMES, FREELANCERS, ACROSS)),
        *((OLD, rows, True) for rows in SALES),
        (NEW, FIRST_NAMES, True),
    ],
)
def test_names_beside_amounts_deep_in_a_long_sheet_are_judged(
    db: Any,
    storage: Any,
    monkeypatch: pytest.MonkeyPatch,
    sent: datetime,
    rows: list[str],
    stored: bool,
) -> None:
    """The first check does not show these rows to the model; the second one does."""
    shown: list[str] = []

    def ask(text: str, criteria: dict[str, str], *_: Any) -> str:
        if criteria is private_papers.NAMES_CRITERIA:
            shown.append(text)
        pay = any("\n".join(r) in text for r in (FIRST_NAMES, FREELANCERS, ACROSS))
        return private_papers.PAY if pay else private_papers.BUSINESS

    monkeypatch.setattr(private_papers, "_ask", ask)
    monkeypatch.setattr(pipeline, "embed_and_store", lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline.function_assign_mod, "assign_sources_functions", lambda *a, **k: None
    )
    chunks = _long_sheet(rows)
    assert rows[-1] not in private_papers.excerpt([c.text for c in chunks])
    monkeypatch.setattr(pipeline, "read_chunks", lambda *a, **k: chunks)
    storage.upload("s/long.txt", b"x", "text/plain")
    sid = _file(db, 0, sent, kind="text", storage_path="s/long.txt", original_filename="a.txt")
    db.execute("UPDATE cmap.source SET file_check = NULL WHERE id = %s::uuid", (sid,))
    db.commit()

    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()

    assert _passages(db, sid) == (len(chunks) if stored else 0)
    assert _map_jobs(db, sid) == int(stored)
    if sent == OLD:  # with the headings, and without the 600 ordinary rows
        assert len(shown) == 1 and "\n".join(rows) in shown[0] and len(shown[0]) < 1000
    if stored:
        return
    # Held and listed, not refused: a person looks at it and it is read after all.
    assert _state(db, sid) == ("skipped", held_files.MAY_BE_PAY)
    assert held_files.held(db) == [(sid, 0, held_files.MAY_BE_PAY)]
    db.commit()
    assert not held_files.release(sid)
    assert held_files.pass_by_hand(sid)
    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()
    assert _passages(db, sid) == len(chunks)


def _passages(db: Any, sid: str) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.chunk WHERE source_id = %s::uuid", (sid,)
    ).fetchone()[0]


def test_a_sheet_with_too_many_names_is_held_without_asking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(private_papers, "MAX_PARTS", 1)
    monkeypatch.setattr(private_papers, "_ask", lambda *a: pytest.fail("asked"))
    rows = [f"| {chr(97 + n % 26)}{chr(97 + n // 26)} sample | 1.50 |" for n in range(600)]
    assert private_papers.may_hide_pay([rows])


def _workbook(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, **cols: Any
) -> tuple[str, list[list[str]]]:
    """A workbook with a summary, raw data and a pay sheet; and what the check was shown."""
    shown: list[list[str]] = []

    def check(papers: list[list[str]], name: str) -> str:
        shown.extend(papers)
        pay = any("Jane" in text for texts in papers for text in texts)
        return private_papers.PAY if pay else private_papers.PASSED

    monkeypatch.setattr(private_papers, "verdict_on", check)
    monkeypatch.setattr(pipeline, "embed_and_store", lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline.function_assign_mod, "assign_sources_functions", lambda *a, **k: None
    )
    chunks = [
        Chunk({"sheet": "Summary"}, "| Week | Units |", 5),
        Chunk({"sheet": "Raw"}, "| Store | Units |", 5),
        Chunk({"sheet": "Staff"}, "| Jane | 1,250.00 |", 5),
    ]
    monkeypatch.setattr(pipeline, "read_chunks", lambda *a, **k: chunks)
    storage.upload("s/book.xlsx", b"x", "application/octet-stream")
    sid = _file(db, 0, NEW, kind="xlsx", storage_path="s/book.xlsx", **cols)
    return sid, shown


def _sheets(db: Any, sid: str) -> list[str]:
    return [
        row[0]
        for row in db.execute(
            "SELECT locator->>'sheet' FROM cmap.chunk WHERE source_id = %s::uuid ORDER BY ordinal",
            (sid,),
        ).fetchall()
    ]


def test_only_the_chosen_sheets_are_read_also_after_another_look_at_the_email(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid, shown = _workbook(db, storage, monkeypatch)
    assert held_files.choose_sheets(sid, ["Summary"])
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'read_source' AND payload->>'source_id' = %s",
        (sid,),
    ).fetchone() == (1,)
    parent = db.execute(
        "SELECT parent_id FROM cmap.source_parent_link WHERE source_id = %s::uuid", (sid,)
    ).fetchone()[0]
    _link(db, sid, "email", parent)  # the same email is looked at again
    db.commit()

    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()

    assert _sheets(db, sid) == ["Summary"]
    assert shown == [["| Week | Units |"]]


def test_a_chosen_private_sheet_is_still_refused(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid, shown = _workbook(db, storage, monkeypatch)
    assert held_files.choose_sheets(sid, ["Summary"])
    db.execute(
        "UPDATE cmap.source SET file_check = 'passed', file_check_version = 'hand' "
        "WHERE id = %s::uuid", (sid,),
    )
    db.commit()
    assert held_files.choose_sheets(sid, ["Summary"])
    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    assert not shown  # the same selection keeps its manual pass
    assert _sheets(db, sid) == ["Summary"]

    assert held_files.choose_sheets(sid, ["Summary", "Staff"])
    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()
    assert any("Jane" in text for paper in shown for text in paper)
    assert _sheets(db, sid) == []
    assert db.execute(
        "SELECT file_check FROM cmap.source WHERE id = %s::uuid", (sid,)
    ).fetchone() == ("private",)


def test_a_workbook_closed_as_private_stays_closed_after_the_reading(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = {
        "file_check": "private",
        "file_check_version": "hand",
        "visibility_scope": "restricted",
        "quarantine_reason": "private_paper",
    }
    sid, _ = _workbook(db, storage, monkeypatch, **closed)
    assert held_files.choose_sheets(sid, ["Summary"])
    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()
    assert _sheets(db, sid) == ["Summary"]
    assert db.execute(
        "SELECT file_check, file_check_version, visibility_scope, quarantine_reason "
        "FROM cmap.source WHERE id = %s::uuid",
        (sid,),
    ).fetchone() == ("private", "hand", "restricted", "private_paper")


def test_a_sheet_name_that_is_not_there_reads_nothing(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid, _ = _workbook(db, storage, monkeypatch)
    assert held_files.choose_sheets(sid, ["Raw"])
    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    assert _sheets(db, sid) == ["Raw"]
    assert held_files.choose_sheets(sid, ["Sumary"])
    assert _sheets(db, sid) == []
    with pytest.raises(ValueError, match="not found"):
        pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()
    assert _sheets(db, sid) == []


def test_only_an_attached_workbook_can_have_chosen_sheets(db: Any) -> None:
    sid = _file(db, 1, NEW)  # a PDF
    assert not held_files.choose_sheets(sid, ["Summary"])
    assert _state(db, sid) == ("extracting", None)
