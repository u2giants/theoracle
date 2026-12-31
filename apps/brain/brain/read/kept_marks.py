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
from typing import Any

from brain.intake.ingest import CREDENTIAL_REMOVED
from brain.intake.passwords import PASSWORD_REMOVED
from brain.intake.screen import REMOVED_MARKER

KEPT_MARKS_ERROR = "the old passages stay: the stored file still shows something that was taken out"
PRIVATE_WITHHELD = "[withheld: private]"  # cut by hand, never by the program
_MARK = re.compile(
    "|".join(map(re.escape, (PASSWORD_REMOVED, CREDENTIAL_REMOVED, REMOVED_MARKER, PRIVATE_WITHHELD)))
)
_NEAR = 60  # characters on each side of a mark
_ENOUGH = 12  # letters and digits that must stand around it to know the place again
_LONGEST = 2000  # characters one mark may stand for


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _places(text: str) -> Iterator[re.Pattern[str]]:
    """Per mark, a pattern that finds the same place, whatever stands at the mark."""
    marks = list(_MARK.finditer(text))
    for mark in marks:
        start, end = max(0, mark.start() - _NEAR), min(len(text), mark.end() + _NEAR)
        for other in marks:  # never begin or end inside a mark
            if other.start() < start < other.end():
                start = other.end()
            if other.start() < end < other.end():
                end = other.start()
        before, after = text[start : mark.start()], text[mark.end() : end]
        if sum(c.isalnum() for c in _MARK.sub("", before + after)) < _ENOUGH:
            continue
        value = rf"(.{{1,{_LONGEST}}}?)" if after.strip() else rf"({_MARK.pattern}|\S+)"
        yield re.compile(
            value.join(
                rf".{{1,{_LONGEST}}}?".join(re.escape(part) for part in _MARK.split(side))
                for side in (before, after)
            )
        )


def _shown(place: re.Pattern[str], text: str) -> int:
    return sum(not _MARK.search(found.group(1)) for found in place.finditer(text))


def puts_back(old: Iterable[str], new: Iterable[str]) -> bool:
    """Whether ``new`` shows something at a place where ``old`` has a mark."""
    old = [_plain(text) for text in old]
    marked = [text for text in old if _MARK.search(text)]
    if not marked:
        return False
    before, after = " ".join(old), _plain("\n".join(new))
    # The same words may stand elsewhere without a mark: then they did so before too.
    return any(
        _shown(place, after) > _shown(place, before) for text in marked for place in _places(text)
    )


def keeps_old_passages(conn: Any, source_id: str, new: Iterable[str]) -> bool:
    rows = conn.execute(
        "SELECT text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (source_id,)
    ).fetchall()
    return puts_back((text for (text,) in rows), new)


def count_kept(conn: Any) -> int:
    """Open sources whose last reading was stopped here."""
    return conn.execute(
        "SELECT count(*) FROM cmap.source WHERE read_state = 'failed' AND read_error = %s "
        "AND retracted_at IS NULL",
        (KEPT_MARKS_ERROR,),
    ).fetchone()[0]
