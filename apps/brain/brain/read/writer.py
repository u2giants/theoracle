"""Who wrote a quote, as far as its passage shows for certain (#2764).

A passage stores one speaker and one time: those of its first message. It can
also hold messages, forwarded mail and dated notes by other people. Where the
messages of the conversation are stored (#3159), each has its own sender and time.
A name that is not certain is left out; no other name is guessed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from hashlib import sha256
from typing import Any, NamedTuple

from brain.intake.passwords import PASSWORD_REMOVED
from brain.visibility import source_visible_sql


class Messages(NamedTuple):
    """The messages of one conversation, and the passages they were counted on."""

    senders: Sequence[Sequence[Any]]  # sender, time, number of lines; in order
    passages: frozenset[str]


# What the collector writes for a sender without a name (deleted, or a system), and
# what stands where a password was.
_NO_NAME = re.compile(rf"Unknown$|.*(?:{re.escape(PASSWORD_REMOVED)}|\[credential removed\])")
# Of a message cut into more passages than this, only the first ones keep the name.
MAX_BEFORE = 5
_WORD = r"[^\W\d_][\w.'’&()-]*"
_DATE = r"\d{1,4}\s?[./-]\s?\d{1,2}(?:\s?[./-]\s?\d{2,4})?"
# A line that can start somebody else's words.
_OTHER = re.compile(
    # Quoted or forwarded mail, in English, Spanish and Chinese.
    r"\s*>"
    r"|\s*[*_]*(?:From|Sent|De|Enviado|发件人|寄件者|寄件人|发件时间|发送时间)[*_]*\s*[:：]"
    r"|\s*-{2,}.*(?:Original|Forwarded|原始|转发)"
    r"|.*(?:\bwrote|\bescribi[oó]|写道|寫道)\s*[:：]\s*$"
    # A dated note: "9.9.2026 Name: ..." or "Name 9/9: ...".
    rf"|[\s*•\[(-]*{_DATE}[^:：\n]{{0,45}}[^\W\d_][^:：\n]{{0,45}}[:：]"
    rf"|[\s*•-]*{_WORD}(?: {_WORD}){{0,4}}[\s,(\[-]+{_DATE}[)\]]?\s*[:：]"
    # The next message: "Name: ...", "name@company.com: ...".
    r"|[^\s:：]+@[^\s:：]+\s*[:：]",
    re.I,
)
_LABEL = re.compile(rf"\s*[*_]*({_WORD}(?:,? {_WORD}){{0,5}})[*_]*\s*[:：]")
# The next message of the same passage: "Name: text". Senders are called anything
# ("cindy wu", "RSL - Bo (SH)", a phone number), so every short start counts. That also
# drops the name after "please note: ...": no name is better than a wrong one.
_MESSAGE = re.compile(r"[^\s:：][^:：]{0,89}: ")


def _may_be_another(line: str) -> bool:
    if _OTHER.match(line):
        return True
    label = _LABEL.match(line)
    if not label:
        return False
    words = label[1].split()
    # A name starts and ends with a capital; Chinese has none, so it counts too.
    # One small word may be a user name ("bob: approved").
    return len(words) == 1 or all(not word[0].islower() for word in (words[0], words[-1]))


def _states(speaker: str, text: str, own: bool) -> list[tuple[int, int, bool, bool]]:
    """Per line: start, end, surely the speaker's, still in the first message."""
    lines: list[tuple[int, int, bool, bool]] = []
    label, first, start = f"{speaker}: ", True, 0
    # Earlier passages continue the same turn. A label cannot undo uncertainty there.
    # A speaker whose own message starts further down did not say what comes before.
    can_restore = own = own and (text.startswith(label) or f"\n{label}" not in text)
    for number, line in enumerate(text.split("\n")):
        said = line.removeprefix(label)
        # Inside a quoted mail the same words may only address the speaker.
        if number and said != line and can_restore:
            own, first = True, False
        if _OTHER.match(said):
            can_restore = False
        if _may_be_another(said) or (said == line and _MESSAGE.match(line)):
            own = False
        lines.append((start, start + len(line), own, first))
        start += len(line) + 1
    return lines


def fingerprint(turn: int, text: str) -> str:
    """The fingerprint of a passage: where it starts, and its text."""
    return sha256(f"{turn}\n{text}".encode()).hexdigest()[:12]


def _message_lines(turn: Any, text: str, messages: Messages) -> list[int] | None:
    """Per line of the passage the message it belongs to; None when they do not fit."""
    if not isinstance(turn, int) or fingerprint(turn, text) not in messages.passages:
        return None
    # A piece of one long message has at most its lines; whole messages have all of theirs.
    counts = [count for _, _, count in messages.senders[turn - 1 :]]
    lines = text.count("\n") + 1
    out = [n for n, count in enumerate(counts, turn - 1) for _ in range(count)][:lines]
    return out if len(out) == lines else None


def _known_lines(
    locator: dict[str, Any], text: str, own: bool, messages: Messages
) -> list[tuple[int, int, bool, int]] | None:
    """Per line: start, end, surely its sender's, message number; None when unknown."""
    numbers = _message_lines(locator.get("turn"), text, messages)
    if numbers is None:
        return None
    out: list[tuple[int, int, bool, int]] = []
    start, last = 0, None
    for line, number in zip(text.split("\n"), numbers, strict=True):
        said = line
        if number != last:
            own = own if last is None else True
            said, last = line.removeprefix(f"{messages.senders[number][0]}: "), number
        if _may_be_another(said):
            own = False
        out.append((start, start + len(line), own, number))
        start += len(line) + 1
    return out


def certain_locator(
    locator: Any,
    text: str,
    quote: str | None = None,
    before: Sequence[str] = (),
    messages: Messages | None = None,
) -> Any:
    """The passage's ``locator`` without a speaker or time that may be wrong for ``quote``.

    Without a quote it answers for the whole passage. ``before`` are the earlier
    passages of the same long message, in order: a forwarded mail that starts
    there goes on here. With the conversation's ``messages`` the sender and time are
    those of the message that holds the quote.
    """
    if not isinstance(locator, dict) or not isinstance(locator.get("speaker"), str):
        return locator
    speaker = locator["speaker"]
    own = len(before) <= MAX_BEFORE
    for earlier in before if own else ():
        known = _known_lines(locator, earlier, own, messages) if messages else None
        own = (known or _states(speaker, earlier, own))[-1][2]
    known = _known_lines(locator, text, own, messages) if messages else None
    spans = [(0, len(text))]
    if quote:
        spans = [(m.start(), m.start() + len(quote)) for m in re.finditer(re.escape(quote), text)]
    lines = known or _states(speaker, text, own)
    touched = [
        line for line in lines for start, end in spans if line[0] < end and start <= line[1]
    ]
    sure = bool(touched) and all(line[2] for line in touched)
    if known and sure and messages:
        numbers = {line[3] for line in touched}
        senders = {messages.senders[number][0] for number in numbers}
        speaker, at, _ = messages.senders[min(numbers)]
        sure, same_message = len(senders) == 1, len(numbers) == 1 and at is not None
        locator = {**locator, "speaker": speaker, "t0": at}
    else:
        same_message = sure and all(line[3] for line in touched)
    sure = sure and not _NO_NAME.match(speaker)
    return {
        key: value
        for key, value in locator.items()
        if (key != "speaker" or sure) and (key != "t0" or same_message)
    }


def earlier_passages(conn: Any, chunk_ids: Sequence[str]) -> dict[str, list[str]]:
    """Per passage, the texts before it that belong to the same long message."""
    rows = conn.execute(
        "SELECT c.id::text, array_agg(p.text ORDER BY p.ordinal) FROM cmap.chunk c "
        "JOIN cmap.chunk p ON p.source_id = c.source_id AND p.ordinal < c.ordinal "
        "AND p.ordinal >= c.ordinal - %s AND p.locator->>'turn' = c.locator->>'turn' "
        "WHERE c.id = ANY(%s::uuid[]) GROUP BY c.id",
        (MAX_BEFORE + 1, list(chunk_ids)),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def messages_of(
    conn: Any, source_ids: Sequence[str], employee_id: str | None = None
) -> dict[str, Messages]:
    """The stored messages of those conversations that ``employee_id`` may open."""
    visible, params = source_visible_sql("s", employee_id)
    return {
        row[0]: Messages(row[1], frozenset(row[2]))
        for row in conn.execute(
            "SELECT m.source_id::text, m.messages, m.passages FROM cmap.conversation_messages m "
            "JOIN cmap.source s ON s.id = m.source_id "
            f"WHERE m.source_id = ANY(%s::uuid[]) AND m.messages IS NOT NULL AND {visible}",
            [sorted(set(source_ids)), *params],
        ).fetchall()
    }


def certain_locators(
    passages: Sequence[tuple[Any, str]], messages: Messages | None = None
) -> list[Any]:
    """``certain_locator`` for every whole passage of one source, given in order."""
    out: list[Any] = []
    turn: Any = None
    before: list[str] = []
    for locator, text in passages:
        number = locator.get("turn") if isinstance(locator, dict) else None
        if number is None or number != turn:
            turn, before = number, []
        out.append(
            certain_locator(locator, text, before=before[: MAX_BEFORE + 1], messages=messages)
        )
        before.append(text)
    return out
