"""Which email attachments may be read: the email's own text decides (#2047).

Owner ruling Q66 (2026-12-24): "oracle can only read email attachments if the
body/text of the email indicates that the attachment contains something that will
help The Brain understand something about the company's operations or business
process."

It covers every file on an email: attachments, linked files and pasted pictures.
The cheap Decisions seat judges the text before any bytes are fetched. File names
are not evidence, and an empty or uninformative text is a no. ClickUp and Teams
files are not covered.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from brain.intake.clean import _NOISE_LINE, _is_header
from brain.intake.screen import contains_secret

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 4000
READ = "explains_operations"
NO_TEXT = "no_text"

_FORWARD = re.compile(r"^\s*((re|aw)\s*:\s*)*(fw|fwd|转发|轉寄)\s*[:：]", re.IGNORECASE)
_LINK = re.compile(
    r"\[(?:cid|image)[^\]]*\]|<?(?:https?|mailto):[^\s>]+>?", re.IGNORECASE
)

QUESTION = (
    "This is the text of a company email that has files attached. Oracle may read the "
    "files only if the body/text of the email indicates that the attachment contains "
    "something that will help Oracle understand something about the company's operations "
    "or business process. Judge only what the text says about the attachment. Do not "
    "guess what the attachment might hold."
)
CRITERIA: dict[str, str] = {
    READ: (
        "The text says or clearly shows that the attachment explains how the company or "
        "its partners work: a procedure, guide, instructions, checklist, policy, rules, "
        "requirements, standards, contract or program terms, a template or layout "
        "others must follow, examples of how work is done, a process or system "
        "explanation, a schedule or lead times, a plan, forecast or performance report, "
        "or an account of a problem, its cause or a decision. Examples: 'see the attached "
        "booking guide, pages 4 and 6'; 'attached are the retailer's new carton marking "
        "requirements'; 'please use the attached template from now on'; 'the 2027 forecast by licensor is attached'."
    ),
    "routine_item": (
        "The attachment is one ordinary business document, picture or design for one "
        "order, shipment, payment, product or sample, or a catalog or sales deck of "
        "products, and the text does not say it "
        "explains how anything works. Examples: 'attached is the packing list'; 'please "
        "see the revised invoice'; 'here is our current deck'; 'here are the sample photos'; 'please approve the "
        "attached artwork'; 'new PO attached, please confirm the delivery date'."
    ),
    "no_indication": (
        "The text does not say what the attachment is or what it is for. Examples: "
        "'see attached'; 'thanks'; 'can someone fix please'; 'FYI'; text that never "
        "mentions a file; only a signature."
    ),
    "not_operations": (
        "The attachment is unrelated to how the company works: personal matters, a job "
        "applicant's resume, advertising, a newsletter or an event invitation."
    ),
}


def email_text(body_text: str | None, raw: dict[str, Any] | None) -> str:
    """What the sender wrote, without quoted history, links, pictures or contact lines.

    A forwarded email's attachments came with the forwarded message, so that
    message's text counts too.
    """
    raw = raw or {}
    text = body_text or str((raw.get("uniqueBody") or {}).get("content") or "")
    forwarded = bool(_FORWARD.match(str(raw.get("subject") or "")))
    if forwarded:
        text = str((raw.get("body") or {}).get("content") or "") or text
    lines: list[str] = []
    for line in html.unescape(text).replace("\r\n", "\n").split("\n"):
        if _is_header(line):
            if not forwarded:
                break  # quoted history: another email, judged with its own files
            continue
        line = _LINK.sub(" ", line).strip(" \t>")
        if line and not _NOISE_LINE.fullmatch(line):
            lines.append(" ".join(line.split()))
    return "\n".join(lines)[:MAX_TEXT_CHARS]


def judge(text: str) -> tuple[bool, str] | None:
    """``(read, reason)``, or ``None`` when the cheap model is unavailable."""
    if not re.search(r"\w", text):
        return False, NO_TEXT
    if contains_secret(text, None):
        return False, "secret_in_text"
    from brain.config import get_settings  # noqa: PLC0415
    from brain.decisions import decisions_available, post_decision  # noqa: PLC0415

    settings = get_settings()
    if not decisions_available(settings):
        return None
    try:
        answer = post_decision(
            f"EMAIL TEXT:\n{text}",
            {
                "attachment": {
                    "type": "choice",
                    "instructions": QUESTION,
                    "criteria": CRITERIA,
                }
            },
            settings=settings,
            timeout=30.0,
            label="email attachment check",
        )
    except Exception as exc:  # noqa: BLE001 - unjudged files are retried, never read
        logger.warning("email attachment check: %s", type(exc).__name__)
        return None
    choice = str(
        ((answer.get("answers") or {}).get("attachment") or {}).get("choice") or ""
    )
    return (choice == READ, choice) if choice in CRITERIA else None


__all__ = ["CRITERIA", "QUESTION", "READ", "email_text", "judge"]
