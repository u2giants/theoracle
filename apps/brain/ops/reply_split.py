# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Preserve original UTF-8 byte ranges and speaker attribution in message spans."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

_QUOTED = re.compile(r"On (.+),\s*(.+?) wrote:\s*$", re.IGNORECASE)
_FROM = re.compile(r"From:\s*(\S.*)$", re.IGNORECASE)
_SENT = re.compile(r"(?:Sent|Date):\s*(\S.*)$", re.IGNORECASE)
_BOUNDARY = re.compile(
    r"[-_ ]*(?:forwarded message|original message)[-_ :]*$", re.IGNORECASE
)
_NOTE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:\s*[–—]\s*|\s+-\s+)(?:(.{1,80}?):\s+)?")
_HEADER = re.compile(r"(?:to|cc|subject):", re.IGNORECASE)
_PRIVATE = re.compile(
    r"\[(?:private(?: content)? (?:removed|cut|withheld)|redacted|credential removed)\]",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Span:
    byte_start: int
    byte_end: int
    text: str
    said_by: str | None
    relayed_by: str | None
    said_at: datetime | None
    has_private_cut: bool


def _timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        for pattern in ("%a, %b %d, %Y at %I:%M %p", "%A, %B %d, %Y %I:%M %p"):
            try:
                return datetime.strptime(value, pattern).replace(tzinfo=UTC)
            except ValueError:
                continue
        try:
            parsed = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def split_reply(
    body: str, *, author: str | None = None, sent_at: datetime | None = None
) -> list[Span]:
    """Attribute recognized headers and leave unattributed quotes explicitly unknown."""
    spans: list[Span] = []
    lines: list[str] = []
    offset = start = 0
    speaker, relay, when = author, None, sent_at
    headers = quoted_lines = False

    def flush() -> None:
        text = "".join(lines)
        if text.strip():
            spans.append(
                Span(
                    start,
                    offset,
                    text,
                    speaker,
                    relay,
                    when,
                    bool(_PRIVATE.search(text)),
                )
            )
        lines.clear()

    for line in body.splitlines(keepends=True):
        stripped = line.strip()
        quoted = stripped.startswith(">")
        label = stripped.lstrip("> ").strip()
        end = offset + len(line.encode("utf-8"))
        if quoted_lines and not quoted and stripped:
            flush()
            speaker, relay, when = author, None, sent_at
            quoted_lines = False
        if match := _QUOTED.fullmatch(label):
            flush()
            speaker, relay, when = match[2], author, _timestamp(match[1])
            headers = False
        elif _BOUNDARY.fullmatch(label):
            flush()
            speaker, relay, when = None, author, None
            headers = True
        elif match := _FROM.fullmatch(label):
            flush()
            speaker, relay, when = match[1], author, None
            headers = True
        elif headers and (match := _SENT.fullmatch(label)):
            when = _timestamp(match[1])
        elif headers and (_HEADER.match(label) or not label):
            pass
        else:
            headers = False
            if match := _NOTE.match(label):
                flush()
                speaker, when = match[2] or author, _timestamp(match[1])
                relay = author if match[2] and match[2] != author else None
            elif quoted and relay is None and not quoted_lines:
                flush()
                speaker, relay, when = None, author, None
            if not lines:
                start = offset
            lines.append(line)
            quoted_lines = quoted
        offset = end
    flush()
    return spans
