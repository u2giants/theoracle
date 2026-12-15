"""Relevance gate for files linked in Teams chats (#768, owner approval 2026-12-14).

Albert approved reading SharePoint/OneDrive files that staff share by pasting a
link into a Teams chat, read-only, and only when the chat makes the file look
like company business. This module decides that cheaply before any bytes are
read:

1. A deterministic screen on the file name rejects obviously personal files.
2. The cheap Decisions seat (the same one the thread gate uses) judges the
   surrounding chat text plus the file name.

Every skip carries a short reason that ``message_files`` records on
``cmap.message_file.gap_reason`` as ``not_relevant:<reason>``. When the model
cannot be reached the link is left unjudged and retried; it is never read
unjudged.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from brain.intake.screen import contains_secret

logger = logging.getLogger(__name__)

MAX_CONTEXT_CHARS = 3000
CONTEXT_MESSAGES = 4

_PERSONAL_NAME = re.compile(
    r"(?i)\b(resume|r[ée]sum[ée]|curriculum[ _-]?vitae|\bcv\b|"
    r"(?:wedding|honeymoon|vacation|birthday|baby[ _-]?shower|"
    r"(?:bar|bat)[ _-]?mitzvah)[ _-]?photos?|"
    r"tax[ _-]?return|1040|w-?2|paystub|pay[ _-]?slip|medical|doctor|prescription|"
    r"lab[ _-]?results|insurance[ _-]?card|passport|driver'?s?[ _-]?licen[cs]e|"
    r"bank[ _-]?statement|mortgage|lease[ _-]?agreement|recipe|family[ _-]?photos?)"
)

RELEVANCE_CRITERIA: dict[str, str] = {
    "company_operations": (
        "The file is shared for company work: products, designs, artwork, licensors, "
        "customers, vendors, factories, orders, pricing, costing, shipping, samples, "
        "approvals, schedules, procedures, reports or any other business task."
    ),
    "personal": (
        "The file is personal or social: family, health, personal finance, job "
        "applications, private events, jokes, or anything unrelated to the company."
    ),
    "unclear": "The chat and name give no sign either way.",
}


def _redact_urls(text: str) -> str:
    return re.sub(r"https?://\S+", "[link]", text, flags=re.IGNORECASE)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def chat_context(conn: Any, item_id: str, thread_key: str, raw: dict[str, Any]) -> str:
    """This message plus a few earlier ones in the same chat thread (screened text only)."""
    rows = conn.execute(
        "SELECT body_text FROM cmap.intake_item WHERE origin = 'teams_chat' "
        "AND thread_key = %s AND retracted_at IS NULL AND drop_reason IS NULL "
        "AND id <> %s::uuid AND sent_at <= (SELECT sent_at FROM cmap.intake_item "
        "WHERE id = %s::uuid) ORDER BY sent_at DESC LIMIT %s",
        (thread_key, item_id, item_id, CONTEXT_MESSAGES),
    ).fetchall()
    own = conn.execute(
        "SELECT body_text FROM cmap.intake_item WHERE id = %s::uuid", (item_id,)
    ).fetchone()
    own_text = (own[0] if own else None) or _clean(
        ((raw.get("body") or {}).get("content")) or ""
    )
    earlier = [_clean(r[0]) for r in reversed(rows) if r[0]]
    text = "\n".join([*earlier, f"[message with the link] {_clean(own_text)}"])
    return _redact_urls(html.unescape(text))[-MAX_CONTEXT_CHARS:]


def name_screen(name: str) -> str | None:
    """Deterministic personal-file screen; returns a skip reason or None."""
    if name and _PERSONAL_NAME.search(name):
        return "personal_name"
    return None


def judge_relevance(context: str, name: str) -> tuple[bool, str] | None:
    """``(relevant, reason)``, or ``None`` when the cheap model is unavailable."""
    reason = name_screen(name)
    if reason:
        return False, reason
    if contains_secret(context, None) or contains_secret(name, None):
        return False, "secret_in_context"
    from brain.config import get_settings  # noqa: PLC0415
    from brain.decisions import decisions_available, post_decision  # noqa: PLC0415

    settings = get_settings()
    if not decisions_available(settings):
        return None
    context = _redact_urls(context)
    state = f"FILE NAME: {name or '(not shown)'}\n\nTEAMS CHAT:\n{context}"
    questions = {
        "purpose": {
            "type": "choice",
            "instructions": (
                "A coworker shared a file link in this workplace chat. Why was the "
                "file shared?"
            ),
            "criteria": RELEVANCE_CRITERIA,
        }
    }
    try:
        raw = post_decision(
            state,
            questions,
            settings=settings,
            timeout=30.0,
            label="teams link relevance",
        )
    except Exception as exc:  # noqa: BLE001 - unjudged links are retried, never read
        logger.warning("teams link relevance: %s", type(exc).__name__)
        return None
    ans = (raw.get("answers") or {}).get("purpose") or {}
    choice = str(ans.get("choice") or "").strip()
    if choice == "company_operations":
        return True, "company_operations"
    if choice in ("personal", "unclear"):
        return False, choice
    return None
