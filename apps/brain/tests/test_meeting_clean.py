"""Fluff removal from meeting transcripts (no live model calls)."""

from __future__ import annotations

from typing import Any

import pytest

from brain.config import get_settings
from brain.meetings import clean

RAW = (
    "Ann: Hi everyone. Ok so, uh, we kill the SKU then?\n"
    "Bob: Yeah.\n"
    "Ann: 7217.\n"
    "Bob: Okay.\n"
    "Bob: No.\n"
    "Bob: Thanks all, have a good weekend."
)
CLEANED = "Ann: Ok so, uh, we kill the SKU then?\nBob: Yeah.\nAnn: 7217.\nBob: No."
FLUFF = ("Hi everyone.", "Yeah.", "7217.", "Okay.", "No.", "Thanks all, have a good weekend.")


def _ask(chance: float = 0.95) -> clean.Ask:
    def ask(_state: str, questions: dict[str, Any]) -> dict[str, Any]:
        def is_fluff(question: dict[str, Any]) -> bool:
            return any(question["instructions"].endswith(f'"{line}"') for line in FLUFF)

        return {
            key: {"probabilities": {"fluff": chance if is_fluff(q) else 0.1}}
            for key, q in questions.items()
        }

    return ask


def test_greetings_go_and_a_casual_decision_stays() -> None:
    # The answer, the number and the "no" stay though the model called them fluff.
    assert clean.drop_fluff(RAW, _ask()) == CLEANED


def test_an_agreement_stays_but_an_empty_okay_goes() -> None:
    def ask(state: str, questions: dict[str, Any]) -> dict[str, Any]:
        return {
            key: {"probabilities": {"fluff": 0.0 if "delete the old code" in line else 0.99}}
            for key in questions
            for line in state.split("\n")
            if line.startswith(f"[{key[1:]}] ")
        }

    raw = "Ann: Please delete the old code. Um.\nBob: Okay.\nAnn: Please delete the old code.\nBob: Okay. Okay."
    # The first "Okay." follows filler; the second accepts the request; the third repeats it.
    assert clean.drop_fluff(raw, ask) == (
        "Ann: Please delete the old code.\nAnn: Please delete the old code.\nBob: Okay."
    )


def test_kept_sentences_are_word_for_word() -> None:
    for turn in clean.drop_fluff(RAW, _ask()).split("\n"):
        assert turn.split(": ", 1)[1] in RAW


def test_original_spacing_survives_cleaning() -> None:
    raw = "Ann:  确认。明天发货。  Ship it.\t  Call first.  \n\n"
    assert clean.drop_fluff(raw, _ask()) == raw
    assert clean.drop_fluff("Ann: Hi everyone. 确认。明天发货。  Ship it.", _ask()) == (
        "Ann: 确认。明天发货。  Ship it."
    )


def test_unsure_or_unanswered_lines_are_kept() -> None:
    assert clean.drop_fluff(RAW, _ask(0.89)) == RAW
    assert clean.drop_fluff(RAW, lambda _s, _q: {}) == RAW


def test_every_line_of_a_long_meeting_is_asked_once() -> None:
    asked: list[str] = []

    def ask(state: str, questions: dict[str, Any]) -> dict[str, Any]:
        asked.extend(questions)
        assert all(f"[{key[1:]}] " in state for key in questions)
        return {}

    clean.drop_fluff("\n".join(f"Ann: Line {n}." for n in range(23)), ask)
    assert asked == [f"L{n}" for n in range(23)]


def test_clean_pending_keeps_raw_text_and_survives_a_bad_row(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute("DELETE FROM cmap.transcript_candidate")
    rows = (("good", RAW, "new"), ("bad", "Ann: Boom.", "new"), ("lost", "", "failed"))
    for row in rows:
        db.execute(
            "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, raw_text, state) "
            "VALUES (%s, 'graph', %s, %s)",
            row,
        )
    db.commit()

    def post(state: str, questions: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if "Boom" in state:
            raise RuntimeError("provider down")
        return {"answers": _ask()(state, questions)}

    monkeypatch.setattr(clean, "decisions_available", lambda _cfg: True)
    monkeypatch.setattr(clean, "post_decision", post)
    assert clean.clean_pending(get_settings()) == {"cleaned": 1, "clean_failed": 1}
    stored = {
        ref: (raw, cleaned, error)
        for ref, raw, cleaned, error in db.execute(
            "SELECT external_ref, raw_text, cleaned_text, clean_error "
            "FROM cmap.transcript_candidate"
        ).fetchall()
    }
    assert stored == {
        "good": (RAW, CLEANED, None),
        "bad": ("Ann: Boom.", None, "provider down"),
        "lost": ("", None, None),
    }
    # Only the bad row is tried again, at the next sweep.
    assert clean.clean_pending(get_settings()) == {"cleaned": 0, "clean_failed": 1}
    # Even enough new calls to fill the batch cannot crowd out the retry.
    monkeypatch.setattr(clean, "MAX_CLEANED_PER_RUN", 2)
    for ref in ("next", "another"):
        db.execute(
            "INSERT INTO cmap.transcript_candidate (external_ref, source_kind, raw_text, state) "
            "VALUES (%s, 'graph', %s, 'new')",
            (ref, RAW),
        )
    db.commit()
    assert clean.clean_pending(get_settings()) == {"cleaned": 1, "clean_failed": 1}
    db.execute("DELETE FROM cmap.transcript_candidate")
    db.commit()


def test_no_decision_model_means_no_cleaning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clean, "decisions_available", lambda _cfg: False)
    assert clean.clean_pending(get_settings()) == {"cleaned": 0, "clean_failed": 0}
