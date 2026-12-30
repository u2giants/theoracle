"""Fluff removal from meeting transcripts (no live model calls)."""

from __future__ import annotations

import threading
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
    assert sorted(asked, key=lambda key: int(key[1:])) == [f"L{n}" for n in range(23)]


def test_drop_fluff_runs_windows_in_parallel_with_exact_parity() -> None:
    lines: list[str] = []
    fluff_lines: set[int] = set()
    for i in range(95):
        if i == 9:
            lines.append("Ann: Should we keep this?")
        elif i == 10:
            lines.append("Bob: Yeah.")
            fluff_lines.add(i)
        elif i == 19:
            lines.append("Ann: Please delete the old file.")
        elif i == 20:
            lines.append("Bob: Okay.")
            fluff_lines.add(i)
        elif i == 29:
            lines.append("Ann: Wait a minute.")
            fluff_lines.add(i)
        elif i == 30:
            lines.append("Bob: Okay.")
            fluff_lines.add(i)
        elif i == 40:
            lines.append("Ann: 7217.")
            fluff_lines.add(i)
        elif i == 50:
            lines.append("Bob: No.")
            fluff_lines.add(i)
        elif i % 3 == 0:
            lines.append("Ann: Um.")
            fluff_lines.add(i)
        else:
            speaker = "Ann" if i % 2 == 0 else "Bob"
            lines.append(f"{speaker}: Work update line.")
    raw = "\n".join(lines)

    seq_calls: dict[tuple[str, ...], str] = {}

    def seq_ask(state: str, questions: dict[str, Any]) -> dict[str, Any]:
        seq_calls[tuple(questions)] = state
        return {
            key: {"probabilities": {"fluff": 0.95 if int(key[1:]) in fluff_lines else 0.89}}
            for key in questions
        }

    # Compute the exact sequential reference using the same rules and windows.
    parsed_lines: list[str] = []
    parsed_seps: list[str] = []
    parsed_speakers: list[str] = []
    turns: list[tuple[str, range]] = []
    for turn in raw.split("\n"):
        match = clean._SPEAKER.match(turn)
        speaker, said = match.groups() if match else ("", turn)
        start = len(parsed_lines)
        for sentence, separator in clean.sentence_slices(said):
            parsed_lines.append(sentence)
            parsed_seps.append(separator)
            parsed_speakers.append(speaker)
        prefix = speaker + said[: len(said) - len(said.lstrip())]
        turns.append((prefix, range(start, len(parsed_lines))))
    expected_fluff: set[int] = set()
    for start in range(0, len(parsed_lines), clean.LINES_PER_CALL):
        end = min(start + clean.LINES_PER_CALL, len(parsed_lines))
        shown = range(max(0, start - 5), min(len(parsed_lines), end + 4))
        answers = seq_ask(
            "\n".join(f"[{i}] {parsed_lines[i]}" for i in shown),
            {
                f"L{i}": {
                    "type": "choice",
                    "instructions": f'{clean.RULE} Judge only line [{i}]: "{parsed_lines[i]}"',
                    "criteria": clean.CRITERIA,
                }
                for i in range(start, end)
            },
        )
        for i in range(start, end):
            chance = ((answers.get(f"L{i}") or {}).get("probabilities") or {}).get("fluff")
            if (
                chance is not None
                and float(chance) >= clean.FLUFF_CUTOFF
                and not clean._always_kept(parsed_lines, parsed_speakers, expected_fluff, i)
            ):
                expected_fluff.add(i)
    expected_turns = []
    for prefix, ids in turns:
        remaining = [i for i in ids if i not in expected_fluff]
        if not ids:
            expected_turns.append(prefix)
        elif remaining:
            body = "".join(parsed_lines[i] + parsed_seps[i] for i in remaining[:-1])
            expected_turns.append(
                prefix + body + parsed_lines[remaining[-1]] + parsed_seps[ids[-1]]
            )
    expected = "\n".join(expected_turns)

    lock = threading.Lock()
    barrier = threading.Barrier(clean.THREADS, timeout=5.0)
    entered = 0
    active = 0
    max_active = 0
    par_calls: dict[tuple[str, ...], str] = {}

    def par_ask(state: str, questions: dict[str, Any]) -> dict[str, Any]:
        nonlocal entered, active, max_active
        with lock:
            call_num = entered
            entered += 1
            active += 1
            max_active = max(max_active, active)
            par_calls[tuple(questions)] = state
        try:
            if call_num < clean.THREADS:
                barrier.wait()
            return {
                key: {"probabilities": {"fluff": 0.95 if int(key[1:]) in fluff_lines else 0.89}}
                for key in questions
            }
        finally:
            with lock:
                active -= 1

    assert clean.drop_fluff(raw, par_ask) == expected
    assert par_calls == seq_calls
    assert max_active >= clean.THREADS
    assert 10 not in expected_fluff
    assert 20 not in expected_fluff
    assert 30 in expected_fluff


def test_drop_fluff_preserves_contextvars_in_worker_threads() -> None:
    from brain import llm

    raw = "\n".join(f"Ann: Line {n}." for n in range(23))
    seen: list[bool] = []
    lock = threading.Lock()
    barrier = threading.Barrier(3, timeout=5.0)

    def ask(_state: str, _questions: dict[str, Any]) -> dict[str, Any]:
        barrier.wait()
        with lock:
            seen.append(llm.is_background())
        return {}

    assert llm.is_background() is False
    with llm.background_pricing():
        clean.drop_fluff(raw, ask)
    assert seen == [True, True, True]
    assert llm.is_background() is False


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
