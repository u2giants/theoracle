"""A decision model looks first at the two private-talk questions (Albert, 2026-12-30).

It answers one yes or no question about the whole text: does this hold anything
private? A clear no is taken as the answer. Everything else is read by the
private-talk seat, which alone marks the exact lines: line by line a decision model
misses private lines or cuts business (evals/bakeoffs/2026-12-30-decision-models-private-talk.md).

The seat also reads when the look fails, when the model is not the tested one, when
no host that keeps no text is certain, and when the text speaks of a password. It
rereads one in ``REREAD`` of the clear answers; what it then finds counts, so a miss
is both repaired and countable. Each clear no is noted in cmap.private_check under
rule ``first_look``: its probability and what a second reading found, never text.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Sized
from typing import Any

from psycopg.types.json import Json

from brain import ai_cost
from brain.config import Settings
from brain.db import get_pool
from brain.decisions import decision_model, decisions_available, post_decision
from brain.intake.passwords import CREDENTIAL_WORD

logger = logging.getLogger(__name__)

RULE = "first_look"  # in cmap.private_check
TESTED_MODELS = frozenset({"liquid/d1.3-ultra"})
REREAD = 10  # one in this many clear answers is read by the seat too
EST_USD = 0.00005  # one look, when the provider names no price
_ALSO_PASSWORD = re.compile(r"passw|登录", re.IGNORECASE)  # besides CREDENTIAL_WORD

MESSAGE = "message"
REPORT = "report"
# Below this probability of "yes" the answer is a clear no. Chosen on one half of the
# test's sample and confirmed on the other.
CLEAR_BELOW = {MESSAGE: 0.05, REPORT: 0.02}
# The wording that was tested; a change needs a new test.
_ASKED = {
    MESSAGE: {
        "yes": (
            "At least one line tells something personal about a named or identifiable person: "
            "health, illness; a coworker's vacation, days off or leave, also an automatic leave "
            "reply; family; a person's pay, commission, tax, bank or retirement; hiring, firing, "
            "resigning, a candidate or resume; praise, blame or distrust of how a coworker works; "
            "what one freelancer charges or is paid; legal trouble, a home address; a password or "
            "login code written out. Short replies inside such talk count too."
        ),
        "no": (
            "Only business: orders, designs, products, customers, suppliers, licensors, "
            "deadlines, invoices of companies, expenses paid back, office addresses and "
            "signatures, a remark on a design or file, who does which job, greetings, thanks, "
            "public holidays, links and machine text."
        ),
    },
    REPORT: {
        "yes": (
            "At least one report line says or implies the private fact of a removed line: that a "
            "person is away, ill, paid an amount, let go, doubted, and so on, also in other "
            "words, as a business fact that shows it, or only by several lines together."
        ),
        "no": (
            "The report lines share at most the business, the people, the product or the subject "
            "of the removed lines. No private fact is told."
        ),
    },
}


def about_lines(first: int, last: int) -> str:
    return f"Is any of the lines [{first}] to [{last}] private? The other lines are context."


ABOUT_REPORT = "Does any REPORT LINE still tell a private fact of a REMOVED LINE?"


def report_text(removed: list[str], report: list[str]) -> str:
    return (
        "REMOVED LINES (private talk):\n"
        + "\n".join(removed)
        + "\n\nREPORT LINES:\n"
        + "\n".join(report)
    )


def _only_without_storage(payload: dict[str, Any]) -> None:
    if (payload.get("provider") or {}).get("zdr") is not True:
        raise RuntimeError("no host that keeps no text")


def _password(text: str) -> bool:
    """True when a password may stand in ``text``: the look was not tested on those."""
    return bool(CREDENTIAL_WORD.search(text) or _ALSO_PASSWORD.search(text))


def _look(cfg: Settings, kind: str, text: str, ask: str) -> tuple[float | None, float]:
    """The probability that ``text`` holds something private, and the cost."""
    model = decision_model(cfg)
    if model not in TESTED_MODELS or not decisions_available(cfg) or _password(text):
        return None, 0.0
    try:
        body = post_decision(
            text,
            {"q": {"type": "choice", "instructions": ask, "criteria": _ASKED[kind]}},
            settings=cfg,
            label="private first look",
            model=model,
            before_send=_only_without_storage,
        )
        cost = ai_cost.reply_cost(body, model)
        usd = EST_USD if cost is None else cost
        said = body["answers"]["q"]["probabilities"]["yes"]
    except Exception as exc:  # the seat reads it instead
        logger.warning("private first look failed: %s", type(exc).__name__)
        return None, 0.0
    if isinstance(said, bool) or not isinstance(said, (int, float)) or not 0 <= said <= 1:
        logger.warning("private first look gave no probability")
        return None, usd
    return float(said), usd


def _note(sha: str, kind: str, said: float, found: int | None) -> None:
    marks = {"kind": kind, "p": round(said, 5)} | ({} if found is None else {"found": found})
    with get_pool().connection() as conn:
        conn.execute(
            "INSERT INTO cmap.private_check (question_sha256, rule, marks) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (hashlib.sha256(f"{RULE}:{sha}".encode()).hexdigest(), RULE, Json(marks)),
        )


def cleared(sha: str) -> bool:
    """True when the kept answer to this question is a clear no the seat never read."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM cmap.private_check "
            "WHERE question_sha256 = %s AND rule = %s AND NOT marks ? 'found'",
            (hashlib.sha256(f"{RULE}:{sha}".encode()).hexdigest(), RULE),
        ).fetchone()
    return row is not None


def read[T](
    cfg: Settings,
    kind: str,
    text: str,
    ask: str,
    sha: str,
    nothing: T,
    seat: Callable[[], tuple[T, float]],
) -> tuple[T, float]:
    """``seat``'s answer and the cost of both, or ``nothing`` after a clear no.

    ``sha`` is the question's hash: it picks what is reread, the same every time.
    """
    said, usd = _look(cfg, kind, text, ask)
    if said is None or said >= CLEAR_BELOW[kind]:
        found, cost = seat()
        return found, usd + cost
    if int(sha[:8], 16) % REREAD:
        try:
            _note(sha, kind, said, None)
            return nothing, usd
        except Exception as exc:  # a skipped text that is not on record is read after all
            logger.warning("private first look was not noted: %s", type(exc).__name__)
    found, cost = seat()
    missed = len(found) if isinstance(found, Sized) else 0
    if missed:
        logger.warning("private first look missed %d (%s)", missed, kind)
    try:
        _note(sha, kind, said, missed)
    except Exception as exc:  # the seat's answer is good all the same
        logger.warning("private first look was not noted: %s", type(exc).__name__)
    return found, usd + cost
