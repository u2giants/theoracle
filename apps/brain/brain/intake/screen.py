"""Redact credential spans in a copy of the provider payload before storage."""

from __future__ import annotations

import hashlib
import html
import re
from typing import Any

SECRET = "secret"
REMOVED_MARKER = "[message removed]"
REDACTED_CREDENTIAL = "[credential redacted]"
EMPTY_HASH = hashlib.sha256(b"").hexdigest()

_AUTHORIZATION = r"(?:(?:x|proxy)[-_])?authorization"
_CREDENTIAL_NAME = (
    r"(?:x[-_])?(?:password|passwd|pwd|passcode|api[ _-]?key|"
    r"(?:client[ _-]?)?secret|(?:(?:access|refresh|auth)[ _-]?)?token)"
)
_NAMED = re.compile(rf"(?:{_AUTHORIZATION}|{_CREDENTIAL_NAME})", re.IGNORECASE)
_MARKER = re.escape(REDACTED_CREDENTIAL)
_LABEL = rf"""\b(?:{_AUTHORIZATION}|{_CREDENTIAL_NAME})\b["']?[ \t]*[:=]\s*"""
# Keep punctuation inside a password unless it introduces another labeled field.
_VALUE = rf'''"[^"\r\n]*"|'[^'\r\n]*'|(?:(?![,;]{_LABEL})[^\s<>"'])+'''
_CREDENTIAL_SPAN = re.compile(
    rf"{_MARKER}"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\b(?:sk|rk|pk)[-_](?:live|test|proj|or)?[-_]?[A-Za-z0-9_-]{20,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}"
    r"|\bxox[abpr]-[A-Za-z0-9-]{10,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    rf"|{_LABEL}"
    rf"(?:{_MARKER}|(?:(?:bearer|basic)[ \t]+)?(?:{_VALUE}))",
    re.IGNORECASE,
)


def _redact_text(text: str) -> tuple[str, int]:
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        if not match[0].endswith(REDACTED_CREDENTIAL):
            count += 1
        return REDACTED_CREDENTIAL

    # Graph can repeat the same message as both plain text and HTML.
    decoded = html.unescape(text)
    sanitized = _CREDENTIAL_SPAN.sub(replace, decoded)
    return (sanitized, count) if count else (text, 0)


def _redact_raw(raw: Any) -> tuple[Any, int]:
    if isinstance(raw, str):
        return _redact_text(raw)
    if isinstance(raw, (list, tuple)):
        parts = [_redact_raw(value) for value in raw]
        return [value for value, _ in parts], sum(count for _, count in parts)
    if not isinstance(raw, dict):
        return raw, 0
    name = raw.get("name")
    credential_header = isinstance(name, str) and _NAMED.fullmatch(name.strip())
    result: dict[str, Any] = {}
    count = 0
    for key, value in raw.items():
        safe_key, key_count = _redact_text(str(key))
        named = _NAMED.fullmatch(str(key).strip()) or (key == "value" and credential_header)
        if named and value not in (None, ""):
            safe_value, value_count = REDACTED_CREDENTIAL, int(value != REDACTED_CREDENTIAL)
        else:
            safe_value, value_count = _redact_raw(value)
        result[safe_key] = safe_value
        count += key_count + value_count
    return result, count


def contains_secret(body_text: str | None, raw: Any) -> bool:
    """Detect unscreened input without treating existing markers as secrets."""
    return bool(_redact_text(body_text or "")[1] or _redact_raw(raw)[1])


def safe_title(title: str | None) -> str | None:
    return None if contains_secret(title, None) else title


_ENVELOPE_ONLY_RAW_KEYS = frozenset(
    {
        "subject", "id", "conversationId", "parentFolderId", "receivedDateTime", "from",
        "sender", "internetMessageId", "sentDateTime", "isDraft", "toRecipients",
        "ccRecipients", "hasAttachments", "internetMessageHeaders", "@odata.etag", "changeKey",
    }
)


def _has_operational_raw(raw: Any) -> bool:
    if not raw:
        return False
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key in _ENVELOPE_ONLY_RAW_KEYS:
                continue
            if key in ("uniqueBody", "body") and isinstance(value, dict):
                content = str(value.get("content") or "").strip()
                if content in ("", REDACTED_CREDENTIAL):
                    continue
            return True
        return False
    return True


def screen_with_count(
    body_text: str | None, raw: Any, content_hash: str
) -> tuple[str, Any, str, str | None, int]:
    """Screen a message and count the credential spans removed from its stored fields."""
    body, body_count = _redact_text(body_text or "")
    clean_raw, raw_count = _redact_raw(raw)
    count = body_count + raw_count
    if body_count and body.strip() == REDACTED_CREDENTIAL and not _has_operational_raw(clean_raw):
        return "", {}, EMPTY_HASH, SECRET, count
    if count:
        content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return body, clean_raw, content_hash, None, count


def screen(
    body_text: str | None, raw: Any, content_hash: str
) -> tuple[str, Any, str, str | None]:
    """Return the screened body, raw payload, content hash and reason for dropping."""
    body, clean_raw, digest, drop, _ = screen_with_count(body_text, raw, content_hash)
    return body, clean_raw, digest, drop
