"""Fit answer and recommendation context to the model budget."""

from __future__ import annotations

import functools
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from pathlib import Path
from typing import Any

import tiktoken

from brain.resolve.resolve import _Frontier

logger = logging.getLogger(__name__)


PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


SUMMARISE_PROMPT_PATH = PROMPTS_DIR / "context_summary.md"


MAX_CONTEXT_TOKENS = 60_000


MAX_SUMMARY_ROUNDS = 4


REPORT_WORKERS = 32


EDGE_KIND_WEIGHTS = {"PRECEDES": 2.0, "HANDS_OFF_TO": 2.0, "MENTIONS": 0.1}


def _cosine(first: list[float], second: list[float]) -> float:
    """Cosine similarity of two embedding vectors."""
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    norm_first = math.sqrt(sum(value * value for value in first))
    norm_second = math.sqrt(sum(value * value for value in second))
    if norm_first == 0.0 or norm_second == 0.0:
        return 0.0
    return dot / (norm_first * norm_second)


@functools.lru_cache(maxsize=1)
def _encoder() -> tiktoken.Encoding:
    """Cached cl100k_base tokenizer (get_encoding takes a lock/filesystem check otherwise)."""
    return tiktoken.get_encoding("cl100k_base")


def _tokens(text: str) -> int:
    """Approximate token count with the cl100k tokenizer."""
    return len(_encoder().encode(text, disallowed_special=()))


def _fit(lines: list[str], frontier: _Frontier, _round: int = 0) -> tuple[str, bool]:
    """Join context lines under the token budget by map-reduce, never truncation.

    An over-budget context is split into batches, each batch is summarised by
    the frontier seat (``prompts/context_summary.md``) and the summaries are
    combined; a still-over-budget combination is summarised again, up to
    ``MAX_SUMMARY_ROUNDS`` rounds. Every input line reaches a model call — the
    old behaviour silently dropped lines from the end and marked the damage
    "context truncated" (audit C2).

    Repair #586: the reduce passes are bounded and deterministic — when the
    budget still cannot be met after ``MAX_SUMMARY_ROUNDS`` rounds, the hard
    fallback ``_fit_sentences`` fits the combined summaries under the budget
    at sentence boundaries with a visible cut marker, and the caller stores
    the report ``incomplete`` so the next run regenerates it, instead of
    raising and failing the job. Returns ``(text, incomplete)``.
    """
    text = "\n".join(lines)
    if _tokens(text) <= MAX_CONTEXT_TOKENS:
        return text, False
    if _round >= MAX_SUMMARY_ROUNDS:
        fitted, cut = _fit_sentences(text, MAX_CONTEXT_TOKENS)
        logger.warning(
            "context map-reduce did not converge in %d rounds; hard-fitted "
            "the context under the token budget at a sentence boundary "
            "(cut=%s)",
            MAX_SUMMARY_ROUNDS,
            cut,
        )
        return fitted, cut
    batches = _batch_lines(lines, max(64, MAX_CONTEXT_TOKENS // 2))
    if len(batches) <= 1:
        summaries = [_ask_summary(frontier, "\n".join(batch)) for batch in batches]
    else:
        summaries = [""] * len(batches)
        with ThreadPoolExecutor(max_workers=min(REPORT_WORKERS, len(batches))) as pool:
            futures = {
                pool.submit(copy_context().run, _ask_summary, frontier, "\n".join(batch)): index
                for index, batch in enumerate(batches)
            }
            for future in as_completed(futures):
                summaries[futures[future]] = future.result()
    combined = [
        "COMBINED SUMMARIES (the full DATA below was summarised in batches; "
        "nothing was dropped):"
    ]
    combined.extend(summaries)
    return _fit(combined, frontier, _round + 1)


CONTEXT_CUT_MARKER = (
    "[CONTEXT INCOMPLETE: bounded map-reduce rounds could not fit every "
    "summary under the token budget; the rest was cut at a sentence boundary "
    "and the saved report says so (#586).]"
)


_SENTENCE_END = re.compile(r"(?<=[.!?。！？…])\s+")


def _sentence_units(text: str) -> list[str]:
    """Content units in order: sentence ends inside each line, CJK included."""
    units: list[str] = []
    for line in text.split("\n"):
        units.extend(unit for unit in _SENTENCE_END.split(line) if unit.strip())
    return units


def _word_fit(text: str, room_tokens: int) -> str:
    """Cut ``text`` at word boundaries into ``room_tokens`` tokens.

    A single word larger than the room (a CJK run without spaces) is trimmed
    character by character — the budget is a hard guarantee.
    """
    if room_tokens <= 0:
        return ""
    piece: list[str] = []
    for word in text.split(" "):
        candidate = [*piece, word]
        if _tokens(" ".join(candidate)) > room_tokens:
            break
        piece = candidate
    if piece:
        return " ".join(piece)
    cut = max(1, int(len(text) * room_tokens / max(1, _tokens(text))))
    while cut > 1 and _tokens(text[:cut]) > room_tokens:
        cut -= 1
    return text[:cut].rstrip()


def _fit_sentences(text: str, budget_tokens: int) -> tuple[str, bool]:
    """Hard-fit ``text`` under ``budget_tokens`` at sentence boundaries (#586).

    The map-reduce fallback of last resort: whole sentences are kept in order
    while they fit; the first sentence that does not fit is cut at word
    boundaries inside itself so one pathological sentence cannot empty the
    context; the visible ``CONTEXT_CUT_MARKER`` closes the result. Returns
    the fitted text and whether anything was dropped.
    """
    units = _sentence_units(text)
    plain = "\n".join(units)
    if _tokens(plain) <= budget_tokens:
        return plain, False
    room = budget_tokens - _tokens(CONTEXT_CUT_MARKER) - 2
    kept: list[str] = []
    for unit in units:
        if _tokens("\n".join([*kept, unit])) <= room:
            kept.append(unit)
            continue
        if not kept:
            kept.append(_word_fit(unit, room))
        break
    fitted = "\n".join([*kept, "", CONTEXT_CUT_MARKER])
    # Defensive trim: the budget is a hard guarantee, not an approximation.
    while _tokens(fitted) > budget_tokens and len(kept) > 1:
        kept.pop()
        fitted = "\n".join([*kept, "", CONTEXT_CUT_MARKER])
    while _tokens(fitted) > budget_tokens and kept and len(kept[-1]) > 1:
        kept[-1] = kept[-1][:-1].rstrip()
        fitted = "\n".join([*kept, "", CONTEXT_CUT_MARKER])
    return fitted, True


def _batch_lines(lines: list[str], budget_tokens: int) -> list[list[str]]:
    """Pack whole lines into batches under the token budget.

    A single line larger than the budget (a long report body) is hard-split so
    one oversized line can never wedge the batching.
    """
    batches: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0
    for line in lines:
        line_tokens = _tokens(line)
        if line_tokens > budget_tokens:
            if current:
                batches.append(current)
                current, current_tokens = [], 0
            chunk = max(64, budget_tokens * 3)
            for start in range(0, len(line), chunk):
                batches.append([line[start : start + chunk]])
            continue
        if current and current_tokens + line_tokens > budget_tokens:
            batches.append(current)
            current, current_tokens = [], 0
        current.append(line)
        current_tokens += line_tokens
    if current:
        batches.append(current)
    return batches


def _ask_summary(frontier: _Frontier, batch_text: str) -> str:
    """One batch summary from the frontier seat; an empty answer is a failure."""
    template = SUMMARISE_PROMPT_PATH.read_text(encoding="utf-8")
    prompt = template.replace("{{context}}", batch_text)
    for _attempt in range(2):
        result = frontier.ask(prompt)
        summary = str(result.get("summary") or "").strip()
        if summary:
            return summary
        logger.warning("context summarisation returned an empty summary")
    raise RuntimeError("context summarisation returned no summary")


def edge_rank(edge: dict[str, Any]) -> tuple[float, float]:
    """Edge-cap ranking key (repair E4): kind weight x authority-weighted score.

    Sequence and hand-off kinds carry the flow of work; ``score`` blends
    source authority, recency and confidence while falling back to integer
    ``weight`` when absent. Ties go to the higher kind weight.
    Used by this module's edge caps and by ``answer/answer.py``'s
    graph-neighbourhood cap.
    """
    kind_weight = EDGE_KIND_WEIGHTS.get(str(edge.get("rel_type") or ""), 1.0)
    raw = edge.get("score")
    base = float(raw) if raw is not None else float(edge.get("weight") or 0.0)
    return (kind_weight * base, kind_weight)
