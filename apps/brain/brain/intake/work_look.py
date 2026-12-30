"""Is a conversation about the company's work? A decision model says yes or no (#3126).

Albert, December 30, 2026: a decision model does this filtering, with his question.
Only a clear no is dropped. The ``intake_gate`` seat still sorts the rest into
company knowledge and routine, and no longer drops any of it. The decision model
finds too little company knowledge to do that part. Test:
``evals/bakeoffs/2026-12-30-decision-model-about-the-work.md``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from typing import Any

from brain.config import Settings
from brain.decisions import decision_model, decisions_available, post_decision

# The cutoff belongs to the model it was tested with.
TESTED_MODELS = frozenset({"liquid/d1.3-ultra"})
DROP_BELOW = 0.1

QUESTION: dict[str, Any] = {
    "q": {
        "type": "choice",
        "instructions": (
            "Does this have to do with the operations of a wholesale importing company: "
            "sales, production, sourcing, logistics, design, licensing?"
        ),
        "criteria": {
            "yes": (
                "Any part has to do with the operations of a wholesale importing company: "
                "sales, customers, production, factories, sourcing, purchasing, logistics, "
                "design, artwork, samples, licensing, compliance, payments for goods, or the "
                "systems and people that do this work. Also a short message, file name, "
                "question, reminder or status note about such work."
            ),
            "no": (
                "Nothing in it has to do with that work: mass marketing, newsletters, cold "
                "sales pitches, automatic system notices without content about the work, "
                "private or social chatter, bare greetings, or an empty message."
            ),
        },
    }
}


def looker(settings: Settings) -> str | None:
    """The decision model that asks, or None when the seat decides alone."""
    model = decision_model(settings)
    return model if model in TESTED_MODELS and decisions_available(settings) else None


def question_hash(prompt_hash: str) -> str:
    """The hash of this question and the seat's prompt together."""
    asked = json.dumps([QUESTION, DROP_BELOW], sort_keys=True)
    return hashlib.sha256(f"{asked}{prompt_hash}".encode()).hexdigest()


def thread_text(header: dict[str, Any], sliced: Sequence[str]) -> str:
    """The conversation as a decision model is shown it."""
    body = "\n\n---\n\n".join(s for s in sliced if s.strip())
    return (
        f"ORIGIN: {header.get('origin')} | MIX: {header.get('sender_mix')} | "
        f"TITLE: {header.get('title') or ''}\n\n{body}"
    )


def about_work(
    header: dict[str, Any],
    sliced: Sequence[str],
    model: str,
    settings: Settings,
    before_send: Callable[[dict[str, Any]], None] | None = None,
) -> float:
    """The probability that the conversation is about the work. Raises without one."""
    raw = post_decision(
        thread_text(header, sliced),
        QUESTION,
        settings=settings,
        label="about the work",
        model=model,
        before_send=before_send,
    )
    said = raw["answers"]["q"]["probabilities"]["yes"]
    if isinstance(said, bool) or not isinstance(said, (int, float)) or not 0 <= said <= 1:
        raise ValueError("no probability")
    return float(said)


def dropped(said: float, header: dict[str, Any]) -> bool:
    """True for a clear no. A ClickUp task with filled fields is always kept."""
    task = header.get("origin") == "clickup" and header.get("has_structured_fields")
    return said < DROP_BELOW and not task


def no_answer(said: float) -> dict[str, Any]:
    """A clear no in the shape of the seat's answer."""
    return {
        "category": "drop_irrelevant_internal",
        "confidence": round(1 - said, 5),
        "has_process_rule_or_role": False,
        "has_operational_problem_or_decision": False,
        "is_automated_or_bulk_template": False,
        "employee_substantively_engaged": False,
        "reason": "not about the work",
    }
