"""Remove the fluff from a meeting transcript by deleting whole sentences.

The decision seat judges each sentence. Nothing is rewritten, so a quote taken
from the cleaned text is still in the raw transcript. The model and the cutoff
come from evals/bakeoffs/2026-12-24-meeting-fluff.md.
"""

from __future__ import annotations

import contextvars
import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from brain.config import Settings
from brain.db import get_pool
from brain.decisions import decisions_available, post_decision
from brain.text_util import sentence_slices

logger = logging.getLogger(__name__)

# At 0.8 the same model also deleted lines about the work.
FLUFF_CUTOFF = 0.9
LINES_PER_CALL = 10
MAX_CLEANED_PER_RUN = 10
THREADS = 8
RULE = (
    "Each numbered line is one sentence of a work meeting transcript at a wall-decor and "
    "home-goods company. FLUFF is a line that loses nothing if deleted: greetings, goodbyes, "
    "thanks, filler, 'yeah' or 'okay' that only shows listening, broken fragments with no "
    "content, jokes, small talk, and talk about the call itself such as sharing a screen or "
    "being on mute. KEEP every line that says or helps explain anything about the work: a "
    "system, document, product, brand, customer, supplier, person's job, rule, step, number, "
    "date, problem, reason, request, decision, or a real answer to a work question, however "
    "casually it is said. When unsure, KEEP."
)
CRITERIA = {
    "keep": "The line says or helps explain something about the work.",
    "fluff": "Deleting the line loses nothing about the work.",
}
_NO = re.compile(r"\W*no\b", re.I)
_AGREED = re.compile(
    r"\W*(yes|yeah|yep|ok|okay|sure|all ?right|right|correct|exactly|perfect|got it|"
    r"sounds good|agreed|i agree|i totally agree|definitely|absolutely|of course|fine|"
    r"will do|i will)\b",
    re.I,
)
_SPEAKER = re.compile(r"^([^:]{2,60}: )(.*)$", re.S)

# Takes the shown lines and one question per judged line; returns the answers.
Ask = Callable[[str, dict[str, Any]], dict[str, Any]]


def _always_kept(lines: list[str], speakers: list[str], fluff: set[int], i: int) -> bool:
    """Lines the model may not delete: numbers, a "no", an answer, and an agreement.

    A bare number can be an item or a date. "Okay." after another person's
    sentence can be the promise: "Yeah, delete it." "Okay."
    """
    after_question = i > 0 and lines[i - 1].rstrip().endswith(("?", "？"))
    agreed = (
        i > 0
        and speakers[i] != speakers[i - 1]
        and i - 1 not in fluff
        and len(lines[i - 1].split()) >= 3
        and _AGREED.match(lines[i]) is not None
    )
    return (
        after_question
        or agreed
        or _NO.match(lines[i]) is not None
        or any(ch.isdigit() for ch in lines[i])
    )


def drop_fluff(text: str, ask: Ask) -> str:
    """Return ``text`` without its fluff sentences; a turn left empty disappears."""
    turns: list[tuple[str, range]] = []
    lines: list[str] = []
    separators: list[str] = []
    speakers: list[str] = []
    for turn in text.split("\n"):
        match = _SPEAKER.match(turn)
        speaker, said = match.groups() if match else ("", turn)
        start = len(lines)
        for sentence, separator in sentence_slices(said):
            lines.append(sentence)
            separators.append(separator)
            speakers.append(speaker)
        prefix = speaker + said[: len(said) - len(said.lstrip())]
        turns.append((prefix, range(start, len(lines))))

    windows: list[tuple[int, int, str, dict[str, Any]]] = []
    for start in range(0, len(lines), LINES_PER_CALL):
        end = min(start + LINES_PER_CALL, len(lines))
        # A few lines either side tell an answer from an empty "yeah".
        shown = range(max(0, start - 5), min(len(lines), end + 4))
        windows.append(
            (
                start,
                end,
                "\n".join(f"[{i}] {lines[i]}" for i in shown),
                {
                    f"L{i}": {
                        "type": "choice",
                        "instructions": f'{RULE} Judge only line [{i}]: "{lines[i]}"',
                        "criteria": CRITERIA,
                    }
                    for i in range(start, end)
                },
            )
        )

    if len(windows) <= 1:
        results = [ask(w[2], w[3]) for w in windows]
    else:
        with ThreadPoolExecutor(max_workers=min(THREADS, len(windows))) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, ask, w[2], w[3])
                for w in windows
            ]
            results = [future.result() for future in futures]

    # Populate fluff strictly sequentially so cross-window _always_kept checks stay exact.
    fluff: set[int] = set()
    for (start, end, _state, _questions), answers in zip(windows, results, strict=True):
        for i in range(start, end):
            answer = answers.get(f"L{i}") or {}
            chance = (answer.get("probabilities") or {}).get("fluff")
            if (
                chance is not None
                and float(chance) >= FLUFF_CUTOFF
                and not _always_kept(lines, speakers, fluff, i)
            ):
                fluff.add(i)

    kept = []
    for prefix, ids in turns:
        remaining = [i for i in ids if i not in fluff]
        if not ids:
            kept.append(prefix)
        elif remaining:
            # Keep original separators between sentences and the turn's trailing whitespace.
            body = "".join(lines[i] + separators[i] for i in remaining[:-1])
            kept.append(prefix + body + lines[remaining[-1]] + separators[ids[-1]])
    return "\n".join(kept)


def clean_pending(cfg: Settings) -> dict[str, int]:
    """Clean the listed transcripts that have no cleaned text yet; ``raw_text`` stays."""
    done = failed = 0
    if not decisions_available(cfg):
        return {"cleaned": 0, "clean_failed": 0}

    def ask(state: str, questions: dict[str, Any]) -> dict[str, Any]:
        answers: dict[str, Any] = post_decision(
            state, questions, settings=cfg, label="meeting_clean"
        )["answers"]
        return answers

    pool = get_pool(cfg)
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, raw_text FROM cmap.transcript_candidate WHERE cleaned_text IS NULL "
            "AND state <> 'failed' AND length(raw_text) > 0 "
            # One that failed is tried again at the next sweep, after the untried ones.
            "ORDER BY clean_tried_at NULLS FIRST, meeting_at DESC NULLS LAST LIMIT %s",
            (MAX_CLEANED_PER_RUN,),
        ).fetchall()
    for row_id, raw in rows:
        cleaned: str | None = None
        error: str | None = None
        try:
            cleaned = drop_fluff(raw, ask)
            done += 1
        except Exception as exc:  # one bad row must not stop the rest
            error = str(exc)[:500]
            failed += 1
            logger.warning("meeting transcript %s not cleaned: %s", row_id, error)
        with pool.connection() as conn:
            conn.execute(
                "UPDATE cmap.transcript_candidate SET cleaned_text = %s, clean_error = %s, "
                "clean_tried_at = now(), updated_at = now() WHERE id = %s",
                (cleaned, error, row_id),
            )
            conn.commit()
    return {"cleaned": done, "clean_failed": failed}
