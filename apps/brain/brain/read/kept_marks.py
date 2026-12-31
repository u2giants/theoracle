"""A new reading never puts back what was taken out of a source's passages (#520).

A stored file can still hold a password or a private line that was cut from the
passages only. Before a reading replaces them, each mark in the old passages is
looked for in the new text by the words around it. Where something else than a
mark stands there now, the old passages stay, the source says why, and the nightly
quality run keeps an issue open until somebody has cleaned the file.

No model and no cost. A new version of a conversation is a source of its own
without old passages, so a number put back on purpose is never stopped here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

from brain.db import get_pool
from brain.intake.ingest import CREDENTIAL_REMOVED
from brain.intake.passwords import PASSWORD_REMOVED
from brain.intake.screen import REMOVED_MARKER
from brain.read.state import KEPT_MARKS_ERROR, set_read_state

PRIVATE_WITHHELD = "[withheld: private]"  # cut by hand, never by the program
_MARK = re.compile(
    "|".join(
        map(re.escape, (PASSWORD_REMOVED, CREDENTIAL_REMOVED, REMOVED_MARKER, PRIVATE_WITHHELD))
    )
)
_M = "\0"  # one mark while comparing: no stored text holds it, and no words match inside it
_NEAR = 60  # characters on each side of a mark
_ENOUGH = 12  # letters and digits that must stand around it to know the place again
_LONGEST = 2000  # characters one mark may stand for


class Place(NamedTuple):
    before: tuple[str, ...]
    after: tuple[str, ...]
    marks: int  # how many stand here side by side


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", _MARK.sub(_M, text.replace(_M, ""))).strip()


def _places(text: str) -> Iterator[Place | str]:
    """The words around each mark, or the short text itself where they are too few."""
    for run in re.finditer(f"{_M}(?: ?{_M})*", text):
        left = text[max(0, run.start() - _NEAR) : run.start()]
        right = text[run.end() : run.end() + _NEAR]
        # Other marks near it part the words.
        before, after = (tuple(p for p in side.split(_M) if p.strip()) for side in (left, right))
        if sum(c.isalnum() for c in "".join(before + after)) >= _ENOUGH:
            yield Place(before, after, run.group().count(_M))
        else:
            yield (left + run.group() + right).strip()


def _shown(place: Place, text: str) -> int:
    """How often fewer marks than before, and something else, stand at this place.

    The longest words are looked for first and the others from there, so a long file
    costs one plain search per mark, also where a passage begins with the mark.
    """
    parts = place.before + place.after
    longest = max(range(len(parts)), key=lambda i: len(parts[i]))
    count, at = 0, text.find(parts[longest])
    while at >= 0:
        value = _value_at(place, longest, at, text)
        count += value.count(_M) < place.marks and bool(value.replace(_M, "").strip())
        at = text.find(parts[longest], at + 1)
    return count


def _value_at(place: Place, found: int, at: int, text: str) -> str:
    """What stands where the marks stood; empty when it is another place."""
    parts, mark, value = place.before + place.after, len(place.before), ""
    start, end = at, at + len(parts[found])
    for i in range(found - 1, -1, -1):
        here = text.rfind(parts[i], max(0, start - _LONGEST - len(parts[i])), max(0, start - 1))
        if here < 0:
            return ""
        if i + 1 == mark:
            value = text[here + len(parts[i]) : start]
        start = here
    for i in range(found + 1, len(parts)):
        here = text.find(parts[i], end + 1, end + _LONGEST + len(parts[i]))
        if here < 0:
            return ""
        if i == mark:
            value = text[end:here]
        end = here + len(parts[i])
    # With no words on one side, the value is as many words there as marks stood.
    if mark == 0:
        value = " ".join(text[max(0, start - _LONGEST) : start].split()[-place.marks :])
    elif mark == len(parts):
        value = " ".join(text[end : end + _LONGEST].split()[: place.marks])
    return value


def puts_back(old: Iterable[str], new: Iterable[str]) -> bool:
    """Whether ``new`` shows something at a place where ``old`` has a mark."""
    old = [_plain(text) for text in old]
    places = {place for text in old if _M in text for place in _places(text)}
    if not places:
        return False
    before, after = " ".join(old), _plain("\n".join(new))
    # The same words may stand elsewhere without a mark: then they did so before too.
    # A short text such as "Kim:" and a mark must stand there as often as before.
    return any(
        after.count(place) < before.count(place)
        if isinstance(place, str)
        else _shown(place, after) > _shown(place, before)
        for place in places
    )


def old_passages(conn: Any, source_id: str, *, lock: bool = False) -> list[str]:
    """``lock``: also wait for a cut that is being made in them."""
    rows = conn.execute(
        "SELECT text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal"
        + (" FOR UPDATE" if lock else ""),
        (source_id,),
    ).fetchall()
    return [text for (text,) in rows]


def keep(source_id: str) -> tuple[bool, list[tuple[str, str]]]:
    """Leave the passages as they are and say why.

    A reading can come before the one before it was through. So this returns whether
    the passages still have to go through extraction, and those without an embedding.
    """
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT s.ingest_tier IS DISTINCT FROM 'rag_only' AND (NOT EXISTS ("
            "  SELECT 1 FROM cmap.chunk c JOIN cmap.extraction e ON e.chunk_id = c.id "
            "  WHERE c.source_id = s.id) "
            "OR COALESCE((SELECT j.kind <> 'relations' OR j.state <> 'done' FROM cmap.job j "
            "  WHERE j.kind IN ('classify_extract', 'relations') "
            "  AND j.payload->>'source_id' = s.id::text "
            "  ORDER BY j.created_at DESC LIMIT 1), false)) "
            "FROM cmap.source s WHERE s.id = %s",
            (source_id,),
        ).fetchone()
        unfinished = bool(row and row[0])
        bare = conn.execute(
            "SELECT id::text, text FROM cmap.chunk WHERE source_id = %s AND embedding IS NULL "
            "ORDER BY ordinal",
            (source_id,),
        ).fetchall()
    set_read_state(source_id, "extracting" if unfinished else "read", KEPT_MARKS_ERROR)
    return unfinished, bare


def count_kept(conn: Any) -> int:
    """Open sources whose last reading was stopped here, whatever their state is now."""
    return conn.execute(
        "SELECT count(*) FROM cmap.source WHERE read_error = %s AND retracted_at IS NULL",
        (KEPT_MARKS_ERROR,),
    ).fetchone()[0]
