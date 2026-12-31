"""A new reading never puts back what was taken out of the passages (#520). Synthetic text."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from conftest import TEST_TOKEN

from brain.corrections import record_correction, relation_key
from brain.intake.passwords import PASSWORD_REMOVED
from brain.read import pipeline
from brain.read.kept_marks import KEPT_MARKS_ERROR, puts_back

PW = "Garden2041x"
LINE = "The login for the sample portal is {} so keep it safe"
MARKED, WHOLE = LINE.format(PASSWORD_REMOVED), LINE.format(PW)


@pytest.mark.parametrize(
    ("old", "new", "back"),
    [
        ([MARKED], [WHOLE], True),
        ([MARKED], [f"Kim: hello\n{WHOLE}", "more"], True),
        ([MARKED], ["The login for the sample portal", f"is {PW} so keep it safe"], True),
        ([f"the sample portal opens with {PASSWORD_REMOVED}"], [f"the sample portal opens with {PW}"], True),
        ([MARKED.replace("password removed", "withheld: private")], [WHOLE], True),
        ([MARKED], [MARKED], False),
        ([MARKED], ["The portal closes on Friday"], False),
        ([WHOLE], [WHOLE], False),  # no mark: nothing was taken out
        ([MARKED, WHOLE], [MARKED, WHOLE], False),  # stood there without a mark before
        ([PASSWORD_REMOVED], [PW], False),  # nothing around it to know the place by
    ],
)
def test_a_mark_that_would_go_is_seen(old: list[str], new: list[str], back: bool) -> None:
    assert puts_back(old, new) is back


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
    assert _read(db, source_id) == (before, "failed", KEPT_MARKS_ERROR)
    assert kept() == others + 1

    # A number put back on purpose comes as a new version of the conversation: that one is read.
    [(_, text)], state, _ = _read(db, _source(db, storage, WHOLE, key)[0])
    assert text == f"Kim: {WHOLE}" and state != "failed"

    # Once its file is clean, the first one is read again too.
    _change(storage, path, PW, PASSWORD_REMOVED)
    [(_, text)], state, _ = _read(db, source_id)
    assert text == f"Kim: {MARKED}" and state != "failed" and kept() == others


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
