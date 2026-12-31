"""Private talk stays out of Oracle (Q115). Synthetic calls, no live model."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.config import get_settings
from brain.mail_privacy import redact_mail
from brain.meetings import private

WORK = "Ann: The line sheet is due Friday. We need twelve canvases for the spring set."
MIXED = (
    f"{WORK}\n"
    "Bob: My knee hurts. I will send the art to the factory and copy the licensing team.\n"
    "Ann: Please add the item numbers and the case pack to every row before it goes out."
)
PRIVATE = "Ann: My knee hurts.\nBob: My knee hurts. Send the art."


def _judged(prompt: str) -> tuple[int, int]:
    match = re.search(r"Judge only lines (\d+) to (\d+)", prompt)
    assert match is not None
    return int(match[1]), int(match[2])


def _ask(prompt: str) -> str:
    """Mark every judged line that says the private sentence."""
    assert "Ann:" not in prompt  # the model never sees who spoke
    first, last = _judged(prompt)
    hits = [int(n) for n in re.findall(r"^\[(\d+)\] .*My knee hurts", prompt, re.M)]
    return json.dumps(
        {"private": [{"first": n, "last": n} for n in hits if first <= n <= last]}
    )


def test_private_sentences_go_and_the_rest_is_word_for_word() -> None:
    text, share = private.drop_private(MIXED, _ask)
    assert text == MIXED.replace("My knee hurts. ", "")
    assert 0 < share < private.MOSTLY_PRIVATE
    assert private.drop_private(WORK, _ask) == (WORK, 0.0)


def test_every_line_of_a_long_call_is_judged_with_context() -> None:
    asked: list[tuple[int, int, int]] = []

    def ask(prompt: str) -> str:
        first, last = _judged(prompt)
        asked.append((first, last, len(re.findall(r"^\[\d+\]", prompt, re.M))))
        return json.dumps({"private": [{"first": first, "last": last}] if first == 40 else []})

    text, _ = private.drop_private("\n".join(f"Ann: Line {n}." for n in range(90)), ask)
    assert sorted(asked) == [(0, 39, 46), (40, 79, 52), (80, 89, 16)]
    assert len(text.split("\n")) == 50
    assert "Line 39." in text and "Line 40." not in text and "Line 80." in text


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "nothing private",
        "{}",
        '{"private": null}',
        '{"private": {}}',
        '{"private": ""}',
        '{"private": [{"first": false, "last": 1}]}',
        '{"private": [{"first": 0, "last": 1.5}]}',
        '{"private": [{"first": "0", "last": 1}]}',
        '{"private": [{"first": -1, "last": 0}]}',
        '{"private": [{"first": 1, "last": 2}]}',
        '{"private": [{"first": 2, "last": 3}]}',
        '{"private": [{"first": 1}]}',
        '{"private": [{"first": 3, "last": 1}]}',
    ],
)
def test_an_unusable_reply_stops_the_call(reply: str) -> None:
    with pytest.raises(private.PrivateTalkError):
        private.drop_private(WORK, lambda _p: reply)


def test_a_stretch_that_runs_into_the_context_keeps_its_own_lines() -> None:
    marks = {"first": 39, "last": 40}

    def ask(prompt: str) -> str:
        first, _ = _judged(prompt)
        return json.dumps({"private": [marks] if first == 40 else []})

    call = "\n".join(f"Ann: Line {n}." for n in range(41))
    text, _ = private.drop_private(call, ask)
    assert "Line 39." in text and "Line 40." not in text
    marks["first"] = 33  # not among the lines shown: the numbers cannot be trusted
    with pytest.raises(private.PrivateTalkError):
        private.drop_private(call, ask)


def test_the_seat_on_pop_admin_chooses_among_tested_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner ruling #1363: POP Admin is the only place for models."""
    from brain import llm, route_guard, seats
    from brain.config import Settings

    seat = {"private_talk": "meta-direct/muse-ember-1.1", "flat": "z-ai/glm-5.3-flash"}
    sent: list[tuple[str, bool]] = []

    def send(payload: dict[str, Any], *, _allow_model_fallback: bool, **_kwargs: Any) -> dict[str, Any]:
        sent.append((payload["model"], _allow_model_fallback))
        return {"choices": [{"message": {"content": '{"private": []}'}}]}

    monkeypatch.setattr(seats, "_effective_seats", lambda _s: dict(seat))
    monkeypatch.setattr(seats, "_shared_ai_seats", lambda _s: dict(seat))
    monkeypatch.setattr(route_guard, "active_guard", lambda *_a: None)
    monkeypatch.setattr(llm, "post_chat_json_body", send)
    ask = private._asker(Settings(openrouter_api_key="k", brain_meta_api_key="m", straitly_api_key="s"))
    ask("prompt")
    assert sent == [("meta-direct/muse-ember-1.1", False)], "no untested backup"
    seat["private_talk"] = "z-ai/glm-5.3-flash"
    with pytest.raises(private.PrivateTalkError, match="not tested"):
        ask("prompt")
    assert len(sent) == 1, "an untested model is never asked"
    monkeypatch.setattr(private, "TESTED_MODELS", private.TESTED_MODELS | {"glm-5.3-flash"})
    ask("prompt")
    # Ember is the backup of GLM and is tested too, so here it may take over.
    assert sent[1:] == [("z-ai/glm-5.3-flash", True)]


def test_only_a_checked_call_is_read(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    db.execute("DELETE FROM cmap.transcript_candidate")
    when = datetime(2026, 12, 10, 2, 0, tzinfo=UTC)
    # This run's own wording, so no earlier source has the same text.
    good = f"{MIXED} Ref {uuid4()}."
    for ref, cleaned, state in (
        ("good", good, "new"),
        ("twin", good, "new"),
        ("private", PRIVATE, "new"),
        ("down", "Ann: Boom.", "new"),
        ("waiting", None, "new"),
        ("old", WORK, "ingested"),
    ):
        db.execute(
            "INSERT INTO cmap.transcript_candidate "
            "(external_ref, source_kind, raw_text, cleaned_text, state, meeting_at) "
            "VALUES (%s, 'graph', %s, %s, %s, %s)",
            (ref, cleaned or "Ann: Raw.", cleaned, state, when),
        )
    db.commit()
    files: dict[str, bytes] = {}

    class Storage:
        def upload(self, path: str, data: bytes, _kind: str) -> None:
            files[path] = data

    def ask(prompt: str) -> str:
        if "Boom" in prompt:
            raise private.PrivateTalkError("provider down")
        return _ask(prompt)

    monkeypatch.setattr(private, "stage_model", lambda *_a: "some-model")
    monkeypatch.setattr(private, "_asker", lambda _cfg: ask)
    monkeypatch.setattr(private.storage_mod, "get_storage", Storage)
    assert private.read_pending(get_settings()) == {"read": 1, "left_out": 2, "read_failed": 1}
    # Only the call that could not be judged is tried again, and it stays unread.
    assert private.read_pending(get_settings()) == {"read": 0, "left_out": 0, "read_failed": 1}

    rows = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT external_ref, state, error, private_error, source_id::text "
            "FROM cmap.transcript_candidate"
        ).fetchall()
    }
    assert rows["private"] == ("skipped", private.LEFT_OUT, None, None)
    assert rows["down"] == ("new", None, "provider down", None)
    assert rows["waiting"] == ("new", None, None, None)
    assert rows["old"] == ("ingested", None, None, None)
    assert {rows["good"][0], rows["twin"][0]} == {"ingested", "skipped"}
    (source_id,) = {rows["good"][3], rows["twin"][3]} - {None}
    source = db.execute(
        "SELECT title, origin, effective_date::text, visibility_scope "
        "FROM cmap.source WHERE id = %s",
        (source_id,),
    ).fetchone()
    assert source == ("Teams meeting", private.ORIGIN, "2026-12-09", "workspace")
    (stored,) = files.values()
    assert "knee" not in stored.decode() and "line sheet" in stored.decode()
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'read_source' AND payload->>'source_id' = %s",
        (source_id,),
    ).fetchone() == (1,)

    # Nobody can open it: the text and the title are withheld.
    shown = redact_mail(
        db, {"source_id": source_id, "title": "Teams meeting", "quote": "line sheet"}
    )
    assert shown == {
        "source_id": source_id,
        "reference": {"system": private.ORIGIN},
        "raw_withheld": True,
    }
    db.execute("DELETE FROM cmap.job WHERE payload->>'source_id' = %s", (source_id,))
    db.execute("DELETE FROM cmap.transcript_candidate")
    db.execute("DELETE FROM cmap.source WHERE id = %s", (source_id,))
    db.commit()


def test_a_call_added_by_hand_is_hidden_then_checked_like_the_others(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from flow_seed import entity, mention, source

    db.execute("DELETE FROM cmap.transcript_candidate")
    old = {ref: source(db, ref, "transcript", "2026-11-24") for ref in ("kept", "private")}
    owner = str(uuid4())
    db.execute(
        "UPDATE cmap.source SET uploaded_by = %s, source_role = 'ideal_policy', "
        "authority_tier = 'authoritative' WHERE id = ANY(%s::uuid[])",
        (owner, list(old.values())),
    )
    for ref, text in (("kept", MIXED), ("private", PRIVATE)):
        db.execute(
            "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, raw_text, "
            "cleaned_text, state, source_id, summary, summarized_at) "
            "VALUES (%s, 'graph', %s, %s, 'ingested', %s, 'Bob has a bad knee.', now())",
            (ref, text, text, old[ref]),
        )
    knee = entity(db, "send the art", "process")
    mention(db, old["kept"], knee, "send the art", "process", "My knee hurts.")
    db.execute("UPDATE cmap.entity SET description = 'Bob has a bad knee.' WHERE id = %s", (knee,))
    setup = Path(private.__file__).parents[1] / "sql" / "145_calls_before_the_private_check.sql"
    db.execute(setup.read_text(encoding="utf-8"))
    db.commit()
    assert db.execute(
        "SELECT DISTINCT t.state, t.summary, s.origin FROM cmap.transcript_candidate t "
        "JOIN cmap.source s ON s.id = t.source_id"
    ).fetchall() == [("new", None, private.ORIGIN)]

    class Storage:
        def upload(self, *_a: Any) -> None: ...

    monkeypatch.setattr(private, "stage_model", lambda *_a: "some-model")
    monkeypatch.setattr(private, "_asker", lambda _cfg: _ask)
    monkeypatch.setattr(private.storage_mod, "get_storage", Storage)
    assert private.read_pending(get_settings()) == {"read": 1, "left_out": 1, "read_failed": 0}
    # What was written from the private talk goes at once, not at the next rewrite.
    assert db.execute("SELECT description FROM cmap.entity WHERE id = %s", (knee,)).fetchone() == (
        None,
    )
    # Both unfiltered copies are withdrawn, not deleted.
    assert db.execute(
        "SELECT count(*) FROM cmap.source WHERE id = ANY(%s::uuid[]) AND retracted_at IS NOT NULL",
        (list(old.values()),),
    ).fetchone() == (2,)
    assert db.execute(
        "SELECT s.id::text <> %s, s.uploaded_by::text, s.source_role, s.authority_tier, "
        "s.effective_date::text, s.origin FROM cmap.transcript_candidate t "
        "JOIN cmap.source s ON s.id = t.source_id WHERE t.external_ref = 'kept'",
        (old["kept"],),
    ).fetchone() == (True, owner, "ideal_policy", "authoritative", "2026-11-24", private.ORIGIN)
    # The setup file runs at every start and leaves a checked call alone.
    db.execute(setup.read_text(encoding="utf-8"))
    db.commit()
    assert db.execute(
        "SELECT state FROM cmap.transcript_candidate ORDER BY external_ref"
    ).fetchall() == [("ingested",), ("skipped",)]
