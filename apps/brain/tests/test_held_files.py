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
    assert held_files.held(db) == [(sid, 601)]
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


@pytest.mark.parametrize(
    ("sent", "row", "stored"),
    [
        (OLD, "| Jane Sample | 7/5 | 1,250.00 |", False),
        (OLD, "| Jane Sample | sold mugs | 1,250.00 |", True),
        (OLD, "| Blue mug | 7/5 | 1,250.00 |", True),
        (NEW, "| Jane Sample | 7/5 | 1,250.00 |", True),
    ],
)
def test_every_row_is_searched_for_staff_pay_before_the_file_is_stored(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, sent: datetime, row: str, stored: bool
) -> None:
    """A row deep in a long sheet, which the first check does not show to the model."""

    def ask(text: str, *_: Any) -> str:
        return private_papers.PAY if "| Jane Sample | 7/5 |" in text else private_papers.BUSINESS

    monkeypatch.setattr(private_papers, "_ask", ask)
    monkeypatch.setattr(pipeline, "embed_and_store", lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline.function_assign_mod, "assign_sources_functions", lambda *a, **k: None
    )
    chunks = [Chunk({"sheet": "A"}, f"| Mug number {n} | blue and white |", 5) for n in range(601)]
    chunks[333] = Chunk({"sheet": "A"}, row, 5)
    monkeypatch.setattr(pipeline, "read_chunks", lambda *a, **k: chunks)
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, active) "
        "VALUES (gen_random_uuid(), 'jane@example.com', 'Jane Sample', '{email}', true)"
    )
    storage.upload("s/long.txt", b"x", "text/plain")
    sid = _file(db, 0, sent, kind="text", storage_path="s/long.txt", original_filename="a.txt")

    pipeline.handle_read_source({"id": None, "payload": {"source_id": sid}})
    db.commit()

    count = db.execute(
        "SELECT count(*) FROM cmap.chunk WHERE source_id = %s::uuid", (sid,)
    ).fetchone()[0]
    assert count == (601 if stored else 0)
    assert _map_jobs(db, sid) == int(stored)
