"""Typed event links (#768 C1): one business kind per observed activity.

Deterministic and zero-LLM. Each activity name maps to approval, rejection,
assignment, production, shipment, receipt or exception; anything else stays
``unknown`` rather than being guessed. Rejection is checked before approval so
"needs revision" or "approved with changes" never counts as a clean approval.
"""

from __future__ import annotations

import re

KINDS = (
    "approval",
    "rejection",
    "assignment",
    "production",
    "shipment",
    "receipt",
    "exception",
    "unknown",
)

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("exception", re.compile(r"\bexception|\boverride|\bcaveat|\bwaiv", re.I)),
    (
        "rejection",
        re.compile(
            r"needs? revision|revisions?\b|rejected|declined|with changes|"
            r"apprv comments|smpl revision",
            re.I,
        ),
    ),
    ("assignment", re.compile(r"assignee|\bassigned\b", re.I)),
    ("receipt", re.compile(r"recei?ve?d|\brecvd?\b|delivered|\bPOD\b", re.I)),
    (
        "shipment",
        re.compile(r"shipped|\bshipd\b|\bETD\b|left factory|sent to customer", re.I),
    ),
    (
        "production",
        re.compile(
            r"^production:|PO sent to factory|prod apprv|send out art for po", re.I
        ),
    ),
    ("approval", re.compile(r"appro?v|\bappr\b", re.I)),
)


def event_kind(activity: str | None) -> str:
    """The business kind of one activity name; ``unknown`` when none applies."""
    text = (activity or "").strip()
    if not text:
        return "unknown"
    # "Licensing approval: concp subm" is a submission: the stage name before
    # the colon never decides the kind, except the Production stage itself.
    tail = text.split(":", 1)[-1]
    # Keep independent evidence such as "with caveat, no exceptions".
    tail = re.sub(
        r"\b(?:for\s+approval|(?:no|not)\s+"
        r"(?:exceptions?|received|recvd?|shipped|shipd))\b",
        " ",
        tail,
        flags=re.I,
    )
    for kind, pattern in _RULES:
        if pattern.search(text if kind == "production" else tail):
            return kind
    return "unknown"
