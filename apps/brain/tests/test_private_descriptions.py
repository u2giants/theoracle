"""The count of private content in Map descriptions. Synthetic items, no live model."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

import pytest

from brain import private_descriptions as pd
from brain.config import get_settings
from brain.extract.relations import _is_billing_error


def _chat(replies: list[str] | None = None) -> Any:
    """Mark every line that says SICK or OWES; ``replies`` override in turn."""

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        data = messages[0]["content"].split("<<<\n")[1]
        marks = [
            {"line": int(n), "kind": "health" if word == "SICK" else "tax_unnamed"}
            for n, word in re.findall(r"^\[(\d+)\] .*(SICK|OWES)", data, re.M)
        ]
        text = replies.pop(0) if replies else json.dumps({"private": marks})
        return {"choices": [{"message": {"content": text}}], "usage": {"cost": 0.5}}

    return chat


def _item(db: Any, description: str, origin: str | None) -> str:
    source, chunk, entity = (str(uuid4()) for _ in range(3))
    db.execute(
        "INSERT INTO cmap.source (id, kind, title, original_filename, storage_path, sha256, "
        "bytes, origin) VALUES (%s, 'transcript', 't', 't.txt', %s, %s, 1, %s)",
        (source, source, source, origin),
    )
    db.execute(
        "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, %s, 0, '{}', 'x', 1)",
        (chunk, source),
    )
    db.execute(
        "INSERT INTO cmap.entity (id, entity_type, canonical_name, description) "
        "VALUES (%s, 'Artifact', %s, %s)",
        (entity, entity, description),
    )
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_id, entity_type, surface_name, "
        "normalized_name, quote) VALUES (%s, %s, 'Artifact', 'x', 'x', 'x')",
        (chunk, entity),
    )
    return entity


def _run(db: Any, payload: dict[str, Any]) -> dict[str, Any]:
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES (%s, %s, 'running') RETURNING id",
        (pd.KIND, json.dumps(payload)),
    ).fetchone()[0]
    db.commit()
    pd.handle_count_private_descriptions({"id": job, "payload": payload})
    saved = db.execute("SELECT payload->'report' FROM cmap.job WHERE id = %s", (job,)).fetchone()
    db.commit()
    return dict(saved[0])


@pytest.fixture()
def items(db: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr(pd, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(pd, "stage_chat", _chat())
    made = {
        "sick": _item(db, "Somebody is SICK", "teams_chat"),
        "tax": _item(db, "OWES 100 on the return", "email"),
        "work": _item(db, "The line sheet\nis due", "email"),
        "elsewhere": _item(db, "SICK in an uploaded file", None),
        "empty": _item(db, "", "email"),
    }
    db.commit()
    return made


def test_only_email_and_teams_items_are_counted_and_none_changes(
    db: Any, items: dict[str, str]
) -> None:
    before = db.execute("SELECT id, description FROM cmap.entity ORDER BY id").fetchall()
    report = _run(db, {})
    assert report["marked"] == {items["sick"]: "health", items["tax"]: "tax_unnamed"}
    assert report["kinds"] == {"health": 1, "tax_unnamed": 1}
    assert (report["judged"], report["failed"], report["stopped"]) == (3, 0, "done")
    assert "SICK" not in json.dumps(report)
    assert db.execute("SELECT id, description FROM cmap.entity ORDER BY id").fetchall() == before
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 1


def test_a_run_out_of_time_queues_the_next_with_its_totals(
    db: Any, items: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pd, "PAGE", 1)
    ticks = iter([0.0, 0.0, pd.RUN_SECONDS])
    monkeypatch.setattr(pd.time, "monotonic", lambda: next(ticks))
    first = _run(db, {"max_usd": 9})
    assert (first["judged"], first["stopped"]) == (1, "time")
    queued = db.execute(
        "DELETE FROM cmap.job WHERE state = 'queued' RETURNING kind, payload"
    ).fetchall()
    db.commit()
    assert [row[0] for row in queued] == [pd.KIND]
    monkeypatch.setattr(pd.time, "monotonic", lambda: 0.0)
    last = _run(db, queued[0][1])
    assert (last["judged"], last["usd"], last["max_usd"]) == (3, 1.5, 9)
    assert set(last["marked"]) == {items["sick"], items["tax"]}


@pytest.mark.parametrize(
    ("payload", "reply", "stopped"),
    [({"max_usd": 0.5}, None, "money"), ({}, "no idea", "failures")],
)
def test_it_stops_for_good_on_money_or_failures(
    db: Any,
    items: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    reply: str | None,
    stopped: str,
) -> None:
    monkeypatch.setattr(pd, "PAGE", 1)
    monkeypatch.setattr(pd, "stage_chat", _chat([reply] if reply else None))
    report = _run(db, payload)
    assert (report["stopped"], report["judged"] + report["failed"]) == (stopped, 1)
    assert db.execute("SELECT count(*) FROM cmap.job WHERE state = 'queued'").fetchone()[0] == 0


def test_a_billing_refusal_keeps_the_place_and_fails_the_job(
    db: Any, items: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_a: Any, **_k: Any) -> dict[str, Any]:
        error = pd.PrivateCountError("refused")
        error.http_status = 402  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(pd, "stage_chat", refused)
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES (%s, %s, 'running') RETURNING id",
        (pd.KIND, json.dumps({"judged": 5})),
    ).fetchone()[0]
    db.commit()
    with pytest.raises(pd.PrivateCountRefusedError) as refusal:
        pd.handle_count_private_descriptions({"id": job, "payload": {"judged": 5}})
    assert _is_billing_error(refusal.value)
    saved = db.execute("SELECT payload FROM cmap.job WHERE id = %s", (job,)).fetchone()[0]
    db.commit()
    assert (saved["after"], saved["judged"], saved["failed"]) == (pd.FIRST, 5, 0)
    assert "report" not in saved


def test_a_reply_without_a_price_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = {"choices": [{"message": {"content": '{"private": []}'}}], "usage": {}}
    monkeypatch.setattr(pd, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(pd, "stage_chat", lambda *_a, **_k: reply)
    with pytest.raises(pd.PrivateCountError, match="no known price"):
        pd.judge(get_settings(), [("a", "text")])


def test_a_mark_outside_the_question_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = '{"private": [{"line": 7, "kind": "pay"}, {"line": 0, "kind": "odd"}]}'
    monkeypatch.setattr(pd, "stage_chat", _chat([reply]))
    assert pd.judge(get_settings(), [("a", "text")]) == ({"a": "other"}, 0.5)


def test_long_items_are_split_into_questions() -> None:
    items = [(str(n), "x" * 2000) for n in range(5)] + [("long", "y" * 9000)]
    groups = pd._groups(items)
    assert [len(group) for group in groups] == [2, 2, 1, 1]
    assert [item for group in groups for item in group] == items


def test_paid_repair_and_bad_reply_both_count(
    db: Any, items: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(*_a: Any, **_k: Any) -> None:
        observe = pd.reply_observer.get()
        assert observe is not None
        for cost in (0.25, 0.5):
            observe({"usage": {"cost": cost}}, "test-model")
        raise pd.PrivateCountError("bad repair")

    monkeypatch.setattr(pd, "stage_chat", failed)
    report = _run(db, {})
    assert (report["failed"], report["usd"], report["stopped"]) == (3, 0.75, "failures")


def test_missing_price_stops_before_another_group(
    db: Any, items: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pd, "THREADS", 1)
    monkeypatch.setattr(pd, "GROUP_CHARS", 1)
    monkeypatch.setattr(pd, "stage_chat", lambda *_a, **_k: {"usage": {}})
    report = _run(db, {"judged": 100})
    assert (report["stopped"], report["after"]) == ("unknown_price", pd.FIRST)


def test_money_stops_within_a_page(
    db: Any, items: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pd, "THREADS", 2)
    monkeypatch.setattr(pd, "GROUP_CHARS", 1)
    report = _run(db, {"max_usd": 1})
    assert (report["judged"], report["usd"], report["stopped"]) == (2, 1, "money")
    assert report["after"] == sorted(items[k] for k in ("sick", "tax", "work"))[1]
