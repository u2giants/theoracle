"""Does the passage itself bear out a decision's decider and subject? (#768 Step 4.1)

No model call. In a blind grade of 2026-12-30 about one named decider in six was
wrong: the sender of a standing notice, or somebody who only passed another
party's decision on. A wrong name is worse than none, so a name or a subject the
passage does not bear out is emptied, and the decision stays.

Half of the records stored by then were copies of a dozen standing notices, sent
under almost every sample request by whoever wrote it. Their sender decided
nothing, so words stored under many different names never name a decider. One
mail quoted in twenty replies is no notice: its one writer stays the decider.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable

from brain.extract.relations import _QUOTE_FOLD

STANDING_CONVERSATIONS = 20
STANDING_NAMES = 6

_CJK = "\u4e00-\u9fff"
_NAME = rf"(?:[A-Z][\w'’.-]*(?:,? [A-Z][\w'’.-]*){{0,3}}|[{_CJK}]{{2,4}})"
_DATE = r"\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?"
# A dated note ("9.22.26 Name - text"), a mail header, "Name <mail> wrote:", a
# turn ("Name: text").
_NOTE = re.compile(rf"^\W*{_DATE}\W+(?P<n>{_NAME}|[a-z]+)\s*(?:[-–—:;]|LIC\b)")
_MAIL = re.compile(r"^(?:[^\n:]{1,80}: )?\W*(?:From|发件人|寄件者)\s*[:：]\s*(?P<n>[^\n]+)")
_WROTE = re.compile(r"(?P<n>[^\n<,]{2,60})<[^>\n]+>\s*(?:\[[^\]]*\]\s*)?wrote\s*:")
_TURN = re.compile(rf"^\W*(?P<n>{_NAME})(?: \([^)]*\))?\s*[:：]\s*")
# Every passage opens with its sender, however the name is written.
_SENDER = re.compile(r"^(?P<n>[^:：\n]{2,60})[:：]\s*")
_LABELS = frozenset(
    {
        "action", "attachments", "cc", "comments", "date", "deadline", "details", "email",
        "fw", "hi all", "important", "importance", "items", "lic status", "note", "notes",
        "order", "packaging", "please note", "price", "pricing", "priority", "question",
        "quantity", "re", "sample", "samples", "sent", "size", "sku", "status", "subject",
        "tel", "testing", "timeline", "timing", "title", "to", "update",
        "主题", "主旨", "发送时间", "日期", "收件人", "抄送", "备注", "附件", "重要性",
    }
)
# Somebody else's decision, passed on.
_RELAY = re.compile(
    r"\b(?:were|was|has been|have been|been) (?:not )?(?:approved|rejected|declined)\b|"
    r"\b(?:allowed|approved|told|asked|instructed) us\b|\binstructions? from\b|"
    r"\bnot approved\b|\bapproved as[- ]is\b|\baccording to\b",
    re.I,
)
# The writer's own words, also beside a relayed fact.
_OWN = re.compile(
    r"^\W*(?:I|We|[Yy]ou can)\b|\b[Pp]lease\b|\b(?:I|we) will\b|"
    r"\bI(?: have|'ve)? (?:issued|approved|decided|confirmed)\b"
)
_DECIDES = (
    r"(?:said|says|mentioned|suggested|confirmed|confirms|decided|approved|issued|wants|"
    r"agreed|asked (?:for|to|that|us|me)|has (?:made|decided|approved|confirmed))"
)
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


def _folded(value: str) -> str:
    return " ".join(_words(value))


def _locate(passage: str, quote: str) -> int:
    """Where the quote starts; its spaces and quote marks may differ from the passage's."""
    passage, quote = passage.translate(_QUOTE_FOLD), quote.translate(_QUOTE_FOLD)
    at = passage.find(quote)
    if at >= 0 or not quote.split():
        return at
    found = re.search(r"\s+".join(map(re.escape, quote.split())), passage)
    return found.start() if found else -1


def _is_heading(name: str) -> bool:
    """An item number, "NOTES" or "Pat's answer" before a colon, not a speaker."""
    return (
        _folded(name) in _LABELS
        or bool(re.search(r"\d|['’]s\b", name))
        or (name.isupper() and len(name) > 3)
    )


def speaker_of(passage: str, quote: str, decider: str = "") -> str | None:
    """Who says the quote: the nearest name that starts to speak at or above it."""
    at = _locate(passage, quote)
    if at < 0:
        return None
    end = passage.find("\n", at)
    lines = passage[: end if end >= 0 else None].split("\n")
    turns = Counter(
        _folded(m["n"]) for line in passage.split("\n") if (m := _TURN.match(line))
    )
    for row in range(len(lines) - 1, -1, -1):
        line = lines[row]
        for match in (_NOTE.match(line), _MAIL.match(line), _WROTE.search(line)):
            if match:
                return str(match["n"])
        turn = _TURN.match(line) or (_SENDER.match(line) if row == 0 else None)
        if turn is None or _is_heading(turn["n"]):
            continue
        # "Forwarder: 9.16.2026 Writer - text": the writer says it.
        if inner := _NOTE.match(line[turn.end():]):
            return str(inner["n"])
        # Inside a mail "Payment Term:" looks like a name; a chat repeats its names.
        if (
            row == 0
            or turns[_folded(turn["n"])] > 1
            or _same_person(turn["n"], decider)
        ):
            return str(turn["n"])
    return None


def _same_person(one: str, other: str) -> bool:
    a, b = (set(re.sub(r"[\d_]", " ", _folded(v)).split()) for v in (one, other))
    return bool(a and b and (a <= b or b <= a or len(a & b) >= 2))


def wording(quote: str) -> str:
    """The quote's first words, the same for every copy of a notice."""
    return _folded(quote)[:60]


def standing(stored: Iterable[tuple[str, str, int]]) -> frozenset[str]:
    """Notices, from ``(quote, decider, conversations)`` rows: many senders, one text."""
    seen: Counter[str] = Counter()
    senders: dict[str, set[str]] = {}
    for quote, decider, conversations in stored:
        words = wording(quote)
        seen[words] += conversations
        senders.setdefault(words, set()).update(filter(None, [_folded(decider)]))
    return frozenset(
        w
        for w, n in seen.items()
        if n >= STANDING_CONVERSATIONS and len(senders[w]) >= STANDING_NAMES and len(w) >= 20
    )


def _told_by_name(decider: str, passage: str, quote: str) -> bool:
    """ "Per Pat, ..." or "Pat said ...", in the quote or in the words before it."""
    names_ = [w for w in _words(decider) if len(w) > 2 or re.search(rf"[{_CJK}]", w)]
    if not names_:
        return False
    name = "|".join(map(re.escape, names_))
    at = _locate(passage, quote)
    before = passage[max(0, at - 60) : at].rsplit("\n", 1)[-1] if at >= 0 else ""
    return bool(
        re.search(
            rf"\bper (?:{name})\b|\b(?:{name}) (?:\w+ )?{_DECIDES}\b",
            f"{_folded(before)} {_folded(quote)}",
        )
    )


def decider_borne_out(
    decider: str, passage: str, quote: str, notices: Collection[str] = ()
) -> bool:
    """The passage shows this person deciding, not sending or relaying."""
    if not _words(decider) or wording(quote) in notices:
        return False
    if _told_by_name(decider, passage, quote):
        return True
    if _RELAY.search(quote) and not _OWN.search(quote.translate(_QUOTE_FOLD)):
        return False
    speaker = speaker_of(passage, quote, decider)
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
