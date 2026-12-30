"""The backup of the answer's sentence check: a decision model (owner, 2026-12-30, Q168).

It is asked only when the model of the ``flat`` stage cannot be reached. The
wording and the cutoff are those of the test in
``evals/bakeoffs/2026-12-30-answer-check-drex-savant.md``; changing them needs a
new test. It is on when POP Admin holds the key ``nace``.

``ask`` never raises: any refusal, failure or unusable reply gives None, and the
caller goes on to the stage's usual backup.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from brain.config import Settings, nace_api_key
from brain.llm import NACE_BASE_URL, classify_call_error, log_openrouter_call
from brain.seats import SUPPORT_CHECK_BACKUP

logger = logging.getLogger(__name__)

URL = f"{NACE_BASE_URL}/systemone"
# A usual answer takes 0.2 seconds, and another backup is waiting.
TIMEOUT_SECONDS = 5.0
MIN_CONFIDENCE = 0.7

_QUESTION = {
    "support": {
        "type": "choice",
        "instructions": (
            "Judge the SENTENCE only against the EVIDENCE, never your own knowledge. "
            "The text may be Chinese, Spanish or English."
        ),
        "criteria": {
            "supported": (
                "The evidence states every factual claim in the sentence: names, numbers, steps, "
                "step order, relations, negations, and scope or qualifiers."
            ),
            "partly": (
                "The evidence backs some claims but not all, or the sentence drops a scope "
                "qualifier the evidence has and states it generally."
            ),
            "not": (
                "The evidence does not back the sentence: it adds, changes, reverses order, "
                "or contradicts."
            ),
        },
    }
}


def available(settings: Settings) -> bool:
    return bool(nace_api_key(settings))


def ask(
    sentence: str, quotes: list[str], settings: Settings, *, time_left: float
) -> tuple[str | None, int]:
    """``(verdict, tokens)`` for one sentence; verdict None when it gave no answer."""
    key = nace_api_key(settings)
    if not key or time_left <= 0:
        return None, 0
    evidence = "\n\n".join(quote for quote in quotes if quote)
    body = {
        "model": SUPPORT_CHECK_BACKUP.partition("/")[2],
        "state": f"SENTENCE:\n{sentence}\n\nEVIDENCE:\n{evidence}",
        "questions": _QUESTION,
    }
    started = time.monotonic()
    response: httpx.Response | None = None
    data: dict[str, Any] | None = None
    verdict: str | None = None
    error: str | None = None
    try:
        response = httpx.post(
            URL,
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=min(TIMEOUT_SECONDS, time_left),
        )
        if response.status_code == 200:
            reply = response.json()
            data = reply if isinstance(reply, dict) else None
            verdict = _verdict(data)
            error = None if verdict else "invalid_json"
        else:
            error = classify_call_error(None, response.status_code)
    except httpx.HTTPError as exc:
        error = classify_call_error(exc, None)
    except ValueError:
        error = "invalid_json"
    log_openrouter_call(
        model=SUPPORT_CHECK_BACKUP,
        caller="flat",
        started=started,
        response=response,
        data=data,
        error_class=error,
        base_url=NACE_BASE_URL,
    )
    if error:
        logger.warning("the sentence check's backup gave no answer: %s", error)
    return verdict, _tokens(data)


def _verdict(data: dict[str, Any] | None) -> str | None:
    answers = (data or {}).get("answers")
    answer = answers.get("support") if isinstance(answers, dict) else None
    if not isinstance(answer, dict) or answer.get("choice") not in ("supported", "partly", "not"):
        return None
    choice = str(answer["choice"])
    if choice != "supported":
        return choice
    chances = answer.get("probabilities")
    sure = chances.get("supported") if isinstance(chances, dict) else None
    if not isinstance(sure, int | float):
        return None
    # Not sure enough to let the sentence through as it stands.
    return "supported" if sure >= MIN_CONFIDENCE else "partly"


def _tokens(data: dict[str, Any] | None) -> int:
    usage = (data or {}).get("usage")
    if not isinstance(usage, dict):
        return 0
    for name in ("total_tokens", "total_input_tokens", "input_tokens", "prompt_tokens"):
        if isinstance(usage.get(name), int):
            return int(usage[name])
    return 0
