"""Put the sentences the support check kept back into readable markdown (#520).

Nothing here decides what is supported: a dropped sentence stays dropped. It
only keeps what is left from losing its list number, starting in small letters
or counting past the items that went.
"""

from __future__ import annotations

import re
from collections.abc import Callable

# "- ", "3. ", "**3. ", "## 3. " at the start of a sentence: it opens a list item.
_ITEM = re.compile(
    r"([ \t]*)(?:[-+*][ \t]+(?=\S)|(?=(?:#{1,6}[ \t]+)?(?:\*\*)?\d{1,9}[.)][ \t]))"
    r"(?:(?:#{1,6}[ \t]+)?(?:\*\*)?(\d{1,9})[.)][ \t]+)?"
)
# A numbered heading keeps the unindented paragraphs under it.
_HEADED = re.compile(r"[ \t]*(?:#|\*\*)")
# What dresses a heading's number: not handed to a body sentence.
_DRESSING = re.compile(r"#{1,6}[ \t]+|\*\*")
# "item 3", "steps 2 and 4", "#3": words that point at a list's numbers.
_REFERENCE = re.compile(
    r"(?:\b(?:item|step|point|cause|reason|number)s?[ \t]+#?|#)"
    r"(\d{1,9}(?:[ \t]*(?:,|and|or|&|-|–)[ \t]*\d{1,9})*)",
    re.I,
)
# A leading list mark, with the bold that opens before its number.
_MARK = re.compile(
    r"^[ \t]*(?:[-+*][ \t]+)?(?:#{1,6}[ \t]+)?(\*\*)?(?:\d{1,9}[.)][ \t]+)?"
)
_BLANK_LINE = re.compile(r"\n[ \t]*\r?\n")
# Only a whole line of alignment cells divides labels from data.
TABLE_DIVIDER = r"(?=[^\n]*\|)[ \t]*(?:\|[ \t]*)?:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*(?:\|[ \t]*)?"
_TABLE_HEAD = re.compile(rf"[ \t]*\|[^\n]*\n{TABLE_DIVIDER}\r?\n(?=[ \t]*\|)")
# A heading, a table row or a quote: a line that is no wrap of the one above.
_NEW_BLOCK = re.compile(r"[ \t]*[#|>]")
_SMALL_START = re.compile(
    r"^((?:[ \t]*(?:[-+*]|\d{1,9}[.)])[ \t]+)?[*_\"“']*)([a-z])(?=[a-z]*(?:[\s,;:.]|$))"
)
# The stop after a citation that closed its sentence already: no sentence.
_STRAY_STOP = re.compile(r"[\s.,;:!?]+")
# What stays in front of bold put back on a sentence: its bullet, heading and number.
_BEFORE_BOLD = re.compile(
    r"[ \t]*(?:[-+*][ \t]+)?(?:#{1,6}[ \t]+)?(?:\d{1,9}[.)][ \t]+)?"
)
_LAST_SEMICOLON = re.compile(r";(?=(?:[ \t]*\[\d+\]|\*\*)*\s*$)")


def unmarked(text: str) -> str:
    """``text`` without the list mark it opens with."""
    return _MARK.sub(r"\1", text)


def _capital(text: str) -> str:
    """A sentence that now opens what is left starts with a capital."""
    return _SMALL_START.sub(lambda m: m[1] + m[2].upper(), text, count=1)


def _items(slices: list[tuple[str, str]]) -> dict[int, list[int]]:
    """Each list item's first sentence, with the places of all that belongs to it."""
    items: dict[int, list[int]] = {}
    open_items: list[tuple[int, int]] = []  # (indent, first place), outermost first
    blank = False
    for index, (sentence, separator) in enumerate(slices):
        found = _ITEM.match(sentence)
        if found:
            indent = len(found[1])
            # A bullet level with a numbered heading is under it, not after it (#2987).
            open_items = [
                (i, start)
                for i, start in open_items
                if i < indent
                or (i == indent and not found[2] and _HEADED.match(slices[start][0]))
            ]
            open_items.append((indent, index))
            items[index] = []
        elif blank and not sentence.startswith((" ", "\t")):
            open_items = [
                (i, start) for i, start in open_items if _HEADED.match(slices[start][0])
            ]
        for _indent, start in open_items:
            items[start].append(index)
        blank = bool(_BLANK_LINE.search(separator))
    return items


def _split_bold(slices: list[tuple[str, str]]) -> list[tuple[int, int]]:
    """Where bold opens in one sentence and closes in a later one of the same line."""
    pairs: list[tuple[int, int]] = []
    opened: int | None = None
    for index, (sentence, separator) in enumerate(slices):
        for _ in range(sentence.count("**")):
            if opened is None:
                opened = index
                continue
            if opened != index:
                pairs.append((opened, index))
            opened = None
        # Bold runs on over a wrapped line, never into another block (#2987).
        following = slices[index + 1][0] if index + 1 < len(slices) else ""
        if "\n" in separator and (
            _BLANK_LINE.search(separator)
            or _ITEM.match(following)
            or _NEW_BLOCK.match(following)
        ):
            opened = None
    return pairs


def _takers(
    slices: list[tuple[str, str]],
    items: dict[int, list[int]],
    shown: dict[int, str],
    is_heading: Callable[[str], bool],
) -> dict[int, int]:
    """For each item whose first sentence went: the sentence that takes its opening.

    The next one shown in the item, before any item inside it. A dropped heading
    passes nothing across a blank line: its number headed only itself.
    """
    takers: dict[int, int] = {}
    for start, places in items.items():
        if start in shown:
            continue
        heading = is_heading(slices[start][0])
        for index in places[1:]:
            if _ITEM.match(slices[index][0]):
                break
            if heading and _BLANK_LINE.search(slices[index - 1][1]):
                break
            if index in shown and not _STRAY_STOP.fullmatch(slices[index][0]):
                takers[start] = index
                break
    return takers


def _renumbered(
    slices: list[tuple[str, str]],
    items: dict[int, list[int]],
    gone: set[int],
    quotes: dict[int, list[str]],
    referred: set[int],
) -> dict[int, str]:
    """New numbers for the items of a numbered list that lost an item.

    A list whose numbers its own source gives, or ``referred`` to in words, keeps
    them.
    """
    lists: list[list[tuple[int, re.Match[str]]]] = []
    latest: dict[int, tuple[int, int]] = {}  # indent -> (last number, its list)
    for start in items:
        found = _ITEM.match(slices[start][0])
        if not found or not found[2]:
            continue
        indent, number = len(found[1]), int(found[2])
        last = latest.get(indent)
        if last is None or number != last[0] + 1:
            lists.append([])
        place = len(lists) - 1 if last is None or number != last[0] + 1 else last[1]
        lists[place].append((start, found))
        latest[indent] = (number, place)
    out: dict[int, str] = {}
    for members in lists:
        if not any(start in gone for start, _ in members):
            continue
        if referred & {int(found[2]) for _, found in members}:
            continue
        if any(
            re.search(rf"(?m)^[ \t]*{found[2]}[.)][ \t]", quote)
            for start, found in members
            for index in items[start]
            for quote in quotes.get(index, [])
        ):
            continue
        number = int(members[0][1][2])
        for start, _found in members:
            if start not in gone:
                out[start] = str(number)
                number += 1
    return out


def _under(text: str, number: str, draft: re.Match[str]) -> str:
    """``text`` under list number ``number``, as the draft item ``draft`` had one.

    A rewrite may have left the number out, so only a mark found on ``text`` itself
    is ever replaced: never words.
    """
    own = _ITEM.match(text)
    if own and own[2]:
        return text[: own.start(2)] + number + text[own.end(2) :]
    bare = text[own.end() :] if own else text.lstrip()
    # The draft's bold held its number: the number goes back inside it.
    held = r"(?:#{1,6}[ \t]+)?(?:\*\*)?" if "**" in draft[0] else r"(?:#{1,6}[ \t]+)?"
    lead = re.match(held, bare)[0]  # type: ignore[index]  # it matches emptiness
    return draft[1] + lead + number + draft[0][draft.end(2) :] + bare[len(lead) :]


def _mend_bold(
    slices: list[tuple[str, str]], shown: dict[int, str], handed: dict[int, str]
) -> None:
    """Bold that lost one end with its sentence gets it back on what is left."""
    worded = dict(shown)

    def marked(index: int) -> bool:
        """Whether the sentence still has its draft's end of the bold."""
        stars = worded.get(index, "").count("**")
        return stars > 0 and stars % 2 == slices[index][0].count("**") % 2

    for first, last in _split_bold(slices):
        left = [
            i
            for i in range(first, last + 1)
            if i in shown and not _STRAY_STOP.fullmatch(slices[i][0])
        ]
        opens, closes = marked(first), marked(last)
        if not left or opens == closes:
            continue
        if opens:
            shown[left[-1]] = shown[left[-1]].rstrip() + "**"
        elif "**" not in handed.get(left[0], ""):
            lead = _BEFORE_BOLD.match(shown[left[0]])[0]  # type: ignore[index]
            shown[left[0]] = lead + "**" + shown[left[0]][len(lead) :]


def assemble(
    slices: list[tuple[str, str]],
    shown: dict[int, str],
    quotes: dict[int, list[str]],
    is_heading: Callable[[str], bool],
) -> str:
    """The answer from the sentences in ``shown``, by their place in ``slices``."""
    shown = dict(shown)
    items = _items(slices)
    for places in items.values():
        said = [i for i in places if not is_heading(slices[i][0])]
        # A heading whose whole text went says nothing: its item goes with it.
        if said and not any(i in shown for i in said):
            for i in places:
                shown.pop(i, None)
    takers = _takers(slices, items, shown, is_heading)
    # An item whose number will not show is not counted.
    gone = {start for start in items if start not in shown and start not in takers}
    referred = {
        int(number)
        for text in shown.values()
        for found in _REFERENCE.finditer(text)
        for number in re.findall(r"\d+", found[1])
    }
    numbers = _renumbered(slices, items, gone, quotes, referred)
    handed: dict[int, str] = {}
    for start, taker in takers.items():
        draft = _ITEM.match(slices[start][0])
        assert draft  # every item starts with one
        opening = draft[0]
        if start in numbers:
            opening = opening[: draft.start(2)] + numbers[start] + opening[draft.end(2) :]
        # An even count: the sentence taking over closes no bold of the old one.
        if shown[taker].count("**") % 2 == 0:
            opening = _DRESSING.sub("", opening)
        handed[taker] = opening
    _mend_bold(slices, shown, handed)
    pieces: list[str] = []
    cut = False  # the sentence before this one was left out
    pending_head = ""
    before = ""  # the separator before this sentence
    for index, (sentence, separator) in enumerate(slices):
        if _STRAY_STOP.fullmatch(sentence):
            if pieces and (not cut or "\n" in separator):
                pieces[-1] = pieces[-1].rstrip() + separator
            cut = cut and "\n" not in separator
            before = separator
            continue
        # A table row whose text went takes its closing pipe with it.
        if sentence.strip() == "|" and cut and (not pieces or pieces[-1].endswith("\n")):
            cut, before = False, separator
            continue
        found = _ITEM.match(sentence)
        if _BLANK_LINE.search(before):
            pending_head = ""
            cut = False
        if found:
            cut = False
        text = shown.get(index)
        if pending_head and sentence.strip() != "|":
            if not sentence.lstrip().startswith("|") or _TABLE_HEAD.match(sentence):
                pending_head = ""
            elif text is not None:
                text = pending_head + text
                pending_head = ""
        if text is None:
            # The first row was checked with its labels. Keep only the labels
            # for the next surviving row, never an empty table.
            if head := _TABLE_HEAD.match(sentence):
                pending_head = head[0]
            if pieces and not cut and "\n" not in before:
                pieces[-1] = _LAST_SEMICOLON.sub(".", pieces[-1])
            if pieces and "\n" in separator:
                pieces[-1] = pieces[-1].rstrip() + separator
            cut = True
        else:
            if found and found[2]:
                text = _under(text, numbers.get(index, found[2]), found)
            if index in handed:
                text = handed[index] + _capital(text.lstrip())
            elif cut:
                text = _capital(text)
            pieces.append(text + separator)
            cut = False
        before = separator
    return "".join(pieces)
