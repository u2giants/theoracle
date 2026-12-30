"""Matching names with a decision model: it picks one listed thing, or none (Q215).

The wording and the cuts are those of the test in
``evals/bakeoffs/2026-12-30-decision-models-matching.md``; changing them needs a
new test. The first calls of a day can go through Google's free channel
(``brain/google_free.py``); every other call is paid.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from brain import google_free
from brain.config import Settings
from brain.decisions import post_decision
from brain.llm import bare_model_id, strip_endpoint_prefix

STAGE = "resolve_match"
# A usual answer takes 0.2 seconds; a backup model is waiting for the slow ones.
TIMEOUT_SECONDS = 10.0

_INSTRUCTIONS = (
    "Which listed thing is the same real-world person, team, process, system or thing as NAME? "
    "Names may be in different languages. A similar sound across languages is not the same thing."
)
_NONE = (
    "None of the listed things is the same real-world thing as the name, or it cannot be told. "
    "Merely related, a different step, part, product, number, date or version is none."
)


@dataclass(frozen=True)
class MatchQuestion:
    """One name and the known things it may be, as every matching model gets them."""

    mention: dict[str, str]
    candidates: list[dict[str, Any]]


def is_match_decision_model(model: str | None) -> bool:
    """True for the decision models that were tested on matching names."""
    return bool(model) and bare_model_id(model or "").startswith("gemini-decision")


def request(question: MatchQuestion) -> tuple[str, dict[str, Any]]:
    """``(state, questions)`` of one call."""
    mention = question.mention
    state = (
        f"NAME: {mention['name']}\nTYPE: {mention['type']}\n"
        f"QUOTE: {mention['quote']}\nSOURCE: {mention['source_title']}"
    )
    criteria = {"none": _NONE}
    for number, item in enumerate(question.candidates, 1):
        quotes = " / ".join(quote[:300] for quote in item["sample_quotes"])
        criteria[f"c{number}"] = (
            f"{item['canonical_name']}: {item['description'][:600]} Quotes: {quotes}"
        )
    return state, {"same": {"type": "choice", "instructions": _INSTRUCTIONS, "criteria": criteria}}


def decide(
    question: MatchQuestion,
    model: str,
    settings: Settings,
    *,
    error_cls: type[Exception],
    backup: str | None = None,
) -> tuple[dict[str, Any], int]:
    """``(verdict, tokens)``; the verdict has the shape of the chat models' answer.

    Raises ``error_cls`` for any refusal, failure or unusable answer, so that the
    caller can ask the backup model.
    """
    state, questions = request(question)
    data = google_free.post(state, questions, model=model, settings=settings, stage=STAGE)
    verdict = _verdict(data, question, model, settings) if data else None
    if data is None or verdict is None:
        data = post_decision(
            state, questions, settings=settings, timeout=TIMEOUT_SECONDS, error_cls=error_cls,
            label=STAGE, model=strip_endpoint_prefix(model), backup_model=backup,
        )
        verdict = _verdict(data, question, model, settings)
    if verdict is None:
        raise error_cls(f"{STAGE}: the decision model gave no usable choice")
    usage = data.get("usage")
    tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    return verdict, tokens if isinstance(tokens, int) else 0


def _verdict(
    data: dict[str, Any], question: MatchQuestion, model: str, settings: Settings
) -> dict[str, Any] | None:
    answers = data.get("answers")
    answer = answers.get("same") if isinstance(answers, dict) else None
    chances = answer.get("probabilities") if isinstance(answer, dict) else None
    known = {f"c{number}": item["id"] for number, item in enumerate(question.candidates, 1)}
    if not isinstance(chances, dict) or not chances or not chances.keys() <= {"none", *known}:
        return None
    if not all(isinstance(chance, int | float) for chance in chances.values()):
        return None
    names = {f"c{n}": item["canonical_name"] for n, item in enumerate(question.candidates, 1)}
    best = max(chances, key=lambda key: chances[key])
    sure = float(chances[best])
    cutoff = settings.brain_match_min_confidence
    said = "none of these" if best == "none" else f"the same thing as {names[best]}"
    if best != "none" and sure < cutoff:
        # Kept in cmap.resolve_decision: these names can be found and asked again.
        said = f"unsure, perhaps {names[best]}"
    return {
        "same_as": known.get(best),
        "confidence": sure,
        "cutoff": cutoff,
        "reason": f"{bare_model_id(model)}: {said}, {sure:.0%} sure",
    }
