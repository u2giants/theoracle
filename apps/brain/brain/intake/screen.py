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
import re
from typing import Any

from brain.intake.clean import is_secret

SECRET = "secret"
REMOVED_MARKER = "[message removed]"
_CREDENTIAL_NAME = re.compile(
    r"(?:x[-_])?(?:authorization|proxy-authorization|password|passwd|pwd|"
    r"passcode|api[ _-]?key|secret|(?:access[ _-]?)?token)",
    re.IGNORECASE,
)
EMPTY_HASH = hashlib.sha256(b"").hexdigest()


def _raw_text(raw: Any) -> str:
    try:
        return json.dumps(raw, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(raw)


def _has_named_credential(raw: Any) -> bool:
    if isinstance(raw, dict):
        name, value = raw.get("name"), raw.get("value")
        if isinstance(name, str) and _CREDENTIAL_NAME.fullmatch(name.strip()) and value:
            return True
        return any(
            bool(value) and bool(_CREDENTIAL_NAME.fullmatch(str(key).strip()))
            or _has_named_credential(value)
            for key, value in raw.items()
        )
    if isinstance(raw, (list, tuple)):
        return any(_has_named_credential(value) for value in raw)
    return False


def _strings(raw: Any) -> Any:
    """Every string leaf, unescaped (JSON escapes hide line-start credentials)."""
    if isinstance(raw, str):
        yield raw
    elif isinstance(raw, dict):
        for k, v in raw.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(raw, (list, tuple)):
        for v in raw:
            yield from _strings(v)


def contains_secret(body_text: str | None, raw: Any) -> bool:
    """True when the body or any raw field holds a credential."""
    return (
        is_secret(body_text or "")
        or _has_named_credential(raw)
        or is_secret(_raw_text(raw or {}))
        or any(is_secret(t) for t in _strings(raw or {}))
    )


def safe_title(title: str | None) -> str | None:
    return None if contains_secret(title, None) else title


def screen(
    body_text: str | None, raw: Any, content_hash: str
) -> tuple[str, dict[str, Any] | Any, str, str | None]:
    """Return ``(body_text, raw, content_hash, drop_reason)`` safe to persist."""
    if contains_secret(body_text, raw):
        return "", {}, EMPTY_HASH, SECRET
    return body_text or "", raw, content_hash, None
