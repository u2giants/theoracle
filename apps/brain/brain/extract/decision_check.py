"""Does the passage itself bear out a decision's decider and subject? (#768 Step 4.1)

No model call. In a blind grade of 2026-12-30 about one named decider in six was
wrong: the sender of a standing notice, or somebody who only passed another
party's decision on. A wrong name is worse than none, so a name or a subject the
passage does not bear out is emptied, and the decision stays.
"""

from __future__ import annotations

import re

from brain.extract.relations import _QUOTE_FOLD

_CJK = "\u4e00-\u9fff"
_NAME = rf"(?:[A-Z][\w'’.-]*(?:,? [A-Z][\w'’.-]*){{0,3}}|[{_CJK}]{{2,4}})"
_DATE = r"\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?"
# A dated note ("9.22.26 Name - text"), a mail header, a turn ("Name: text").
_NOTE = re.compile(rf"^\W*{_DATE}\W+(?P<n>{_NAME})\s*(?:[-–—:;]|LIC\b)")
_MAIL = re.compile(r"^(?:[^\n:]{1,80}: )?\W*(?:From|发件人|寄件者)\s*[:：]\s*(?P<n>[^\n]+)")
_TURN = re.compile(rf"^\W*(?P<n>{_NAME})(?: \([^)]*\))?\s*[:：]\s*")
_LABELS = frozenset(
    {
        "action", "attachments", "cc", "comments", "date", "deadline", "details", "email",
        "fw", "hi all", "important", "importance", "items", "lic status", "note", "notes",
        "order", "packaging", "please note", "price", "pricing", "priority", "question",
        "quantity", "re", "sample", "samples", "sent", "size", "sku", "status", "subject",
        "tel", "testing", "timeline", "timing", "title", "to", "update",
        "主题", "主旨", "发送时间", "日期", "收件人", "抄送", "备注", "附件",
    }
)
# Somebody else's decision, passed on.
_RELAY = re.compile(
    r"\b(?:were|was|has been|have been|been) (?:not )?(?:approved|rejected|declined)\b|"
    r"\b(?:allowed|approved|told|asked|instructed) us\b|\binstructions? from\b|"
    r"\bnot approved\b|\bapproved as[- ]is\b|\baccording to\b",
    re.I,
)
# The writer's own words, also inside a list or beside a relayed fact.
_OWN = re.compile(
    r"^\W*(?:I|We)\b|\b(?:I|we) will\b|"
    r"\bI(?: have|'ve)? (?:issued|approved|decided|confirmed)\b"
)
_BULLET = re.compile(r"^\s*(?:[*•\-]|\d+[.)])\s+")
_ANNOUNCES = re.compile(r"\b(?:follow|see) (?:the )?(?:below|following)\b", re.I)
_GENERAL = frozenset(
    {
        "and", "item", "items", "license", "option", "options", "or", "order",
        "orders", "photos", "process", "product", "products", "revision",
        "submission", "submissions", "the",
    }
)


def _words(value: str) -> list[str]:
    return re.findall(r"\w+", value.lower())


def _locate(passage: str, quote: str) -> int:
    """Where the quote starts; its spaces and quote marks may differ from the passage's."""
    passage, quote = passage.translate(_QUOTE_FOLD), quote.translate(_QUOTE_FOLD)
    at = passage.find(quote)
    if at >= 0 or not quote.split():
        return at
    found = re.search(r"\s+".join(map(re.escape, quote.split())), passage)
    return found.start() if found else -1


def speaker_of(passage: str, quote: str) -> str | None:
    """Who says the quote: the nearest name that starts to speak at or above it."""
    at = _locate(passage, quote)
    if at < 0:
        return None
    end = passage.find("\n", at)
    for line in reversed(passage[: end if end >= 0 else None].split("\n")):
        for pattern in (_NOTE, _MAIL, _TURN):  # "Forwarder: From: Writer" is a mail header
            match = pattern.match(line)
            if match is None or " ".join(_words(match["n"])) in _LABELS:
                continue
            if pattern is _TURN and _is_heading(match["n"]):
                continue
            # "Forwarder: 9.16.2026 Writer - text": the writer says it.
            inner = _NOTE.match(line[match.end():]) if pattern is _TURN else None
            return str((inner or match)["n"])
    return None


def _is_heading(name: str) -> bool:
    """An item number, "NOTES" or "Pat's answer" before a colon, not a speaker."""
    return bool(re.search(r"\d|['’]s\b", name)) or (name.isupper() and len(name) > 3)


def _same_person(one: str, other: str) -> bool:
    a, b = (set(re.sub(r"[\d_]", " ", " ".join(_words(v))).split()) for v in (one, other))
    return bool(a and b and (a <= b or b <= a or len(a & b) >= 2))


def _in_a_list(passage: str, quote: str) -> bool:
    """The quote is one line of a list: a notice its sender did not have to write."""
    at = _locate(passage, quote)
    if at < 0:
        return False
    lines = passage.split("\n")
    row = passage.count("\n", 0, at)
    if _BULLET.match(lines[row]):
        return True
    near = [x for x in lines[:row] if x.strip()][-1:] + [x for x in lines[row + 1:] if x.strip()][:1]
    return any(_BULLET.match(x) for x in near)


def decider_borne_out(decider: str, passage: str, quote: str) -> bool:
    """The passage shows this person deciding, not sending or relaying."""
    if not _words(decider):
        return False
    own = _OWN.search(quote.translate(_QUOTE_FOLD))
    if not own and (_in_a_list(passage, quote) or _RELAY.search(quote)):
        return False
    first = re.escape(_words(decider)[0])
    if re.search(rf"\b{first}\b.{{0,30}}\b(?:issued|approved|decided|confirmed)\b", " ".join(_words(quote))):
        return True
    speaker = speaker_of(passage, quote)
    return speaker is not None and _same_person(speaker, decider)


def subject_borne_out(subject: str, passage: str) -> bool:
    """The subject says something, and most of it stands in the passage."""
    words = _words(subject)
    if all(w in _GENERAL or w.isdigit() for w in words):
        return False
    folded = passage.lower()
    return sum(w in folded for w in words) >= 0.6 * len(words)


def states_nothing(quote: str) -> bool:
    """A line that only announces what follows, or a few bare status words."""
    if _ANNOUNCES.search(quote):
        return True
    return len(_words(quote)) <= 3 and not re.search(rf"[{_CJK}]", quote)


def names(text: str, person: str) -> bool:
    """Whether the text still names this person."""
    said = set(_words(text))
    return any(w in said for w in _words(person) if len(w) > 2 or re.search(rf"[{_CJK}]", w))
