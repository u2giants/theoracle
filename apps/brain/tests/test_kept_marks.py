"""A new reading never puts back what was taken out of the passages (#520). Synthetic text."""

from __future__ import annotations

import json
import time
from typing import Any
from uuid import uuid4

import pytest
from conftest import TEST_TOKEN

from brain.corrections import record_correction, relation_key
from brain.extract.decisions import function_sources
from brain.intake.passwords import PASSWORD_REMOVED
from brain.read import pipeline
from brain.read.kept_marks import puts_back
from brain.read.state import KEPT_MARKS_ERROR, finish_source
from brain.versions import skip_if_replaced

PW = "Garden2041x"
LINE = "The login for the sample portal is {} so keep it safe"
TWO = f"{PASSWORD_REMOVED} [withheld: private]"
MARKED, WHOLE = LINE.format(PASSWORD_REMOVED), LINE.format(PW)


@pytest.mark.parametrize(
    ("old", "new", "back"),
    [
        ([MARKED], [WHOLE], True),
        ([MARKED], [f"Kim: hello\n{WHOLE}", "more"], True),
        ([MARKED], ["The login for the sample portal", f"is {PW} so keep it safe"], True),
        ([f"the sample portal opens with {PASSWORD_REMOVED}"], [f"the sample portal opens with {PW}"], True),
        ([MARKED.replace("password removed", "withheld: private")], [WHOLE], True),
        # A passage that begins with the mark, and the mark between two others.
        ([f"{PASSWORD_REMOVED} opens the sample portal"], [f"Kim: {PW} opens the sample portal"], True),
        ([f"{PASSWORD_REMOVED} opens the sample portal"], [f"Kim: {PASSWORD_REMOVED} opens the sample portal"], False),
        ([f"user {PASSWORD_REMOVED} sample portal {PASSWORD_REMOVED} thanks"], [f"user kim sample portal {PASSWORD_REMOVED} thanks"], True),
        ([MARKED], [MARKED], False),
        ([MARKED], ["The portal closes on Friday"], False),
        ([WHOLE], [WHOLE], False),  # no mark: nothing was taken out
        ([MARKED, WHOLE], [MARKED, WHOLE], False),  # stood there without a mark before
        # Too few words to know the place by: the short text must still stand there.
        ([PASSWORD_REMOVED], [PW], True),
        ([f"Kim: {PASSWORD_REMOVED}"], [f"Kim: {PW}"], True),
        ([f"Kim: {PASSWORD_REMOVED}"], [f"Lee: hello\nKim: {PASSWORD_REMOVED}"], False),
        # Marks side by side: both come back, or one of them.
        ([f"Kim: {TWO}"], [f"Kim: {PW} {PW}"], True),
        ([f"the sample portal opens with {TWO}"], [f"the sample portal opens with {PW} {PW}"], True),
        ([f"the sample portal opens with {TWO}"], [f"the sample portal opens with {PASSWORD_REMOVED} {PW}"], True),
        ([f"{TWO} opens the sample portal"], [f"{PW} {PASSWORD_REMOVED} opens the sample portal"], True),
        ([f"the sample portal {PASSWORD_REMOVED}: [withheld: private]"], [f"the sample portal {PW}: {PW}"], True),
        ([f"the sample portal opens with {TWO}"], [f"the sample portal opens with {TWO}"], False),
    ],
)
def test_a_mark_that_would_go_is_seen(old: list[str], new: list[str], back: bool) -> None:
    assert puts_back(old, new) is back


def test_a_long_file_with_many_marks_is_compared_fast() -> None:
    filler = "The box holds twelve frames and the label is on the left side. " * 320
    old = [
        f"{PASSWORD_REMOVED} opens portal {n} for us. {filler}" if n % 2 else f"Portal {n} opens with {PASSWORD_REMOVED} today. {filler}"
        for n in range(50)
    ]
    assert sum(map(len, old)) > 1_000_000
    began = time.perf_counter()
    assert not puts_back(old, old)
    assert puts_back(old, [*old[:49], old[49].replace(PASSWORD_REMOVED, PW)])
    assert time.perf_counter() - began < 2  # two comparisons


@pytest.fixture(autouse=True)
def no_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "embed_and_store", lambda *_a, **_k: None)
    monkeypatch.setattr(pipeline.function_assign_mod, "assign_sources_functions", lambda *_a, **_k: None)


def _source(db: Any, storage: Any, text: str, key: str) -> tuple[str, str]:
    path = f"cmap/{uuid4()}/thread.json"
    message = {"speaker": "Kim", "text": text, "timestamp": "2026-12-01T10:00:00+00:00"}
    storage.upload(path, json.dumps([message]).encode(), "application/json")
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, origin, "
        "external_ref) VALUES ('transcript', 'Portal', 'thread.json', %s, %s, 40, 'email', %s) "
        "RETURNING id::text",
        (path, path, key),
    ).fetchone()[0]
    db.commit()
    return source_id, path


def _change(storage: Any, path: str, old: str, new: str) -> None:
    storage.upload(path, storage.download(path).replace(old.encode(), new.encode()), "application/json")


def _read(db: Any, source_id: str) -> tuple[list[Any], str, str | None]:
    pipeline.handle_read_source({"payload": {"source_id": source_id}})
    state, error = db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    return _passages(db, source_id), state, error


def _passages(db: Any, source_id: str) -> list[Any]:
    return db.execute("SELECT id, text FROM cmap.chunk WHERE source_id = %s", (source_id,)).fetchall()


def test_a_reading_that_would_put_a_password_back_changes_nothing(
    db: Any, storage: Any, client: Any
) -> None:
    def kept() -> int:
        return client.get("/sources/kept-passages", headers={"x-brain-token": TEST_TOKEN}).json()["kept"]

    assert client.get("/sources/kept-passages").status_code == 401
    key, others = str(uuid4()), kept()
    source_id, path = _source(db, storage, WHOLE, key)
    _read(db, source_id)
    db.execute("UPDATE cmap.chunk SET text = %s WHERE source_id = %s", (f"Kim: {MARKED}", source_id))
    db.commit()
    before = _passages(db, source_id)
    # Its passages were never extracted, so that goes on, and the reason stays to the end.
    assert _read(db, source_id) == (before, "extracting", KEPT_MARKS_ERROR)
    assert _jobs(db, source_id) == 2
    assert finish_source(source_id) == "read" and kept() == others + 1

    # A number put back on purpose comes as a new version of the conversation: that one is read.
    [(_, text)], state, _ = _read(db, _source(db, storage, WHOLE, key)[0])
    assert text == f"Kim: {WHOLE}" and state != "failed"

    # Once its file is clean, the first one is read again too.
    _change(storage, path, PW, PASSWORD_REMOVED)
    [(_, text)], state, _ = _read(db, source_id)
    assert text == f"Kim: {MARKED}" and state != "failed" and kept() == others


def test_a_cut_made_during_a_reading_stays(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id, _ = _source(db, storage, WHOLE, str(uuid4()))
    _read(db, source_id)
    compare = pipeline.puts_back

    def cut_after_the_first_look(old: Any, new: Any) -> bool:
        monkeypatch.setattr(pipeline, "puts_back", compare)
        seen = compare(old, new)
        db.execute(
            "UPDATE cmap.chunk SET text = %s WHERE source_id = %s", (f"Kim: {MARKED}", source_id)
        )
        db.commit()
        return seen

    monkeypatch.setattr(pipeline, "puts_back", cut_after_the_first_look)
    [(_, text)], _, error = _read(db, source_id)
    assert text == f"Kim: {MARKED}" and error == KEPT_MARKS_ERROR


def _jobs(db: Any, source_id: str) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'classify_extract' AND payload->>'source_id' = %s",
        (source_id,),
    ).fetchone()[0]


def test_a_stopped_version_still_counts(db: Any, storage: Any) -> None:
    key = str(uuid4())
    older, newest = (_source(db, storage, text, key)[0] for text in ("An older text", WHOLE))
    _read(db, newest)
    db.execute("UPDATE cmap.chunk SET text = %s WHERE source_id = %s", (f"Kim: {MARKED}", newest))
    db.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "SELECT id, 'flat', 'x', 'x', '{}' FROM cmap.chunk WHERE source_id = %s", (newest,)
    )
    db.execute("DELETE FROM cmap.job WHERE payload->>'source_id' = %s", (newest,))
    db.execute(
        "INSERT INTO cmap.job (kind, state, payload) "
        "VALUES ('relations', 'done', jsonb_build_object('source_id', %s::text))", (newest,)
    )
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now())", (newest, older)
    )
    function = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('portals-test', 'Portals') RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.source_function (source_id, function_id, weight) VALUES (%s, %s, 1)",
        (newest, function),
    )
    db.commit()
    before = _passages(db, newest)
    assert _read(db, newest) == (before, "read", KEPT_MARKS_ERROR) and _jobs(db, newest) == 0
    assert skip_if_replaced(older)
    assert newest in function_sources(db, function, 1000)


def test_a_correction_by_staff_stops_no_reading(db: Any, storage: Any) -> None:
    source_id, path = _source(db, storage, f"{MARKED}\nThe portal closes on Friday", str(uuid4()))
    _read(db, source_id)
    correction = record_correction(
        db,
        target_kind="relation",
        target_key=relation_key("Jessica Smith", "Person", "PERFORMS", "approval step", "Step"),
        action="reject",
        reason="She does not do this",
        by="test-admin",
    )
    db.commit()
    [(_, text)], state, _ = _read(db, source_id)
    assert MARKED in text and state != "failed"
    assert db.execute(
        "SELECT active FROM cmap.correction WHERE id = %s", (correction["id"],)
    ).fetchone() == (True,)
    # Nor does a corrected word elsewhere in the text.
    _change(storage, path, "Friday", "Monday")
    [(_, text)], state, _ = _read(db, source_id)
    assert MARKED in text and "Monday" in text and state != "failed"
