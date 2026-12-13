"""Pre-storage credential screen (plan_oracle_evidence_refactor.md B2, #768).

Every collector calls :func:`screen` on each item *before* it is written to
``cmap.intake_item``. The check covers the body and every raw provider field
(subject, headers, HTML, filenames, nested attachment metadata), so a
credential never reaches the database, a queue, a log or a prompt. A screened
item keeps only its identity and time; text and raw fields are blanked and it
is stored with ``drop_reason = 'secret'``.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from brain.intake.clean import is_secret

SECRET = "secret"
EMPTY_HASH = hashlib.sha256(b"").hexdigest()


def _raw_text(raw: Any) -> str:
    try:
        return json.dumps(raw, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(raw)


def contains_secret(body_text: str | None, raw: Any) -> bool:
    """True when the body or any raw field holds a credential."""
    return is_secret(body_text or "") or is_secret(_raw_text(raw or {}))


def screen(
    body_text: str | None, raw: Any, content_hash: str
) -> tuple[str, dict[str, Any] | Any, str, str | None]:
    """Return ``(body_text, raw, content_hash, drop_reason)`` safe to persist."""
    if contains_secret(body_text, raw):
        return "", {}, EMPTY_HASH, SECRET
    return body_text or "", raw, content_hash, None
