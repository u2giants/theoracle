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
_BLANK_LINE = re.compile(r"\n[ \t]*\r?\n")
_SMALL_START = re.compile(
    r"^((?:[ \t]*(?:[-+*]|\d{1,9}[.)])[ \t]+)?[*_\"“']*)([a-z])(?=[a-z]*(?:[\s,;:.]|$))"
)
# The stop after a citation that closed its sentence already: no sentence.
_STRAY_STOP = re.compile(r"[\s.,;:!?]+")
_LAST_SEMICOLON = re.compile(r";(?=(?:[ \t]*\[\d+\])*\s*$)")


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
            open_items = [(i, start) for i, start in open_items if i < indent]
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


def _renumbered(
    slices: list[tuple[str, str]],
    items: dict[int, list[int]],
    gone: set[int],
    quotes: dict[int, list[str]],
) -> dict[int, str]:
    """New openings for the numbered items of a list that lost an item.

    A list whose numbers its own source gives keeps them.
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
        if any(
            re.search(rf"(?m)^[ \t]*{found[2]}[.)][ \t]", quote)
            for start, found in members
            for index in items[start]
            for quote in quotes.get(index, [])
        ):
            continue
        number = int(members[0][1][2])
        for start, found in members:
            if start not in gone:
                out[start] = found[0][: found.start(2)] + str(number) + found[0][found.end(2):]
                number += 1
    return out


def assemble(
    slices: list[tuple[str, str]],
    shown: dict[int, str],
    quotes: dict[int, list[str]],
    is_heading: Callable[[str], bool],
) -> str:
    """The answer from the sentences in ``shown``, by their place in ``slices``."""
    shown = dict(shown)
    items = _items(slices)
    gone: set[int] = set()
    for start, places in items.items():
        said = [i for i in places if not is_heading(slices[i][0])]
        # A heading whose whole text went says nothing: its item goes with it.
        if said and not any(i in shown for i in said):
            for i in places:
                shown.pop(i, None)
        if not any(i in shown for i in places):
            gone.add(start)
    openings = _renumbered(slices, items, gone, quotes)
    pieces: list[str] = []
    waiting: tuple[int, str] | None = None  # an item whose first sentence went
    cut = False  # the sentence before this one was left out
    before = ""  # the separator before this sentence
    for index, (sentence, separator) in enumerate(slices):
        if _STRAY_STOP.fullmatch(sentence):
            if pieces and (not cut or "\n" in separator):
                pieces[-1] = pieces[-1].rstrip() + separator
            cut = cut and "\n" not in separator
            before = separator
            continue
        found = _ITEM.match(sentence)
        if waiting and (found or index not in items[waiting[0]]):
            waiting = None
        if found or _BLANK_LINE.search(before):
            cut = False
        text = shown.get(index)
        if text is None:
            # A dropped heading passes nothing on: its number headed only itself.
            if found and index not in gone and not is_heading(sentence):
                waiting = index, openings.get(index, found[0])
            if pieces and not cut and "\n" not in before:
                pieces[-1] = _LAST_SEMICOLON.sub(".", pieces[-1])
            if pieces and "\n" in separator:
                pieces[-1] = pieces[-1].rstrip() + separator
            cut = True
        else:
            if found and index in openings:
                text = openings[index] + text[len(found[0]):]
            if waiting:
                text = waiting[1] + _capital(text.lstrip())
            elif cut:
                text = _capital(text)
            pieces.append(text + separator)
            waiting, cut = None, False
        before = separator
    return "".join(pieces)
