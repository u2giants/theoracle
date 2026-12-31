"""Remove the picture codes that were stored as names before #3189 (#3071).

"image001.png@01DD..." is what a mail program calls a picture; the next email uses it for
another one. This removes the stored ones, a file at a time, with the rules, the saving and
the undo of ``clean_table_names``: a code with a link stays, and so does the last place of
one that a process, decision, finding, correction or other description rests on. Closed and
withdrawn files are left alone. Nothing runs it by itself. Safe to start again.

    python -m brain.extract.clean_picture_names              (counts, writes nothing)
    python -m brain.extract.clean_picture_names --rehearse   (the largest file, taken back)
    python -m brain.extract.clean_picture_names --act
    python -m brain.extract.clean_picture_names --undo
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from typing import Any

from brain.db import get_pool
from brain.extract import clean_table_names as tool
from brain.extract.normalize import is_picture_code
from brain.extract.old_table_names import pieces, read_only

Files = list[tuple[str, list[str]]]  # (file, its picture codes), the largest first

_ENDING = "(png|jpe?g|gif|bmp|emz|wmz|tiff?|svg)"
_MENTIONS = """
SELECT m.id::text, m.surface_name, s.id::text,
       s.retracted_at IS NULL AND s.visibility_scope = 'workspace'
FROM {names} JOIN cmap.chunk c ON c.id = m.chunk_id JOIN cmap.source s ON s.id = c.source_id
"""
# Stored names have no punctuation. Wide nets: ``is_picture_code`` decides. Reading every name
# takes over 30 seconds, so each net uses an index. A name need not be learned yet, except one
# that starts with a digit: those are too many to search.
_DIGITS_SQL = _MENTIONS.format(
    names="""(SELECT entity_type, normalized_name FROM cmap.entity_alias
WHERE normalized_name ~ %s) a JOIN cmap.mention m USING (entity_type, normalized_name)"""
)
_BETWEEN_SQL = _MENTIONS.format(
    names="""(SELECT DISTINCT entity_type FROM cmap.entity_alias) t
JOIN cmap.mention m ON m.entity_type = t.entity_type
  AND m.normalized_name >= %s AND m.normalized_name < %s AND m.normalized_name ~ %s"""
)
_BETWEEN = [("cid", "cie")] + [
    (f"image{digit}", f"image{digit + 1}" if digit < 9 else "imagf") for digit in range(10)
]
_SAVED_SQL = """
SELECT id::text, surface_name, source_id::text, true FROM cmap.removed_mention
WHERE cleanup = 'picture'
"""


def _by_file(rows: list[Any]) -> tuple[Files, int]:
    """The picture codes of open files, and how many are in closed ones."""
    files: dict[str, list[str]] = defaultdict(list)
    closed = 0
    for mention_id, surface, source_id, is_open in rows:
        if not is_picture_code(surface):
            continue
        if is_open:
            files[source_id].append(mention_id)
        else:
            closed += 1
    return sorted(files.items(), key=lambda f: (-len(f[1]), f[0])), closed


def _stored(conn: Any) -> tuple[Files, int]:
    """The codes that may go; those with a link are left out here already."""
    rows = conn.execute(_DIGITS_SQL, (rf"^\d+{_ENDING}",)).fetchall()
    for start, end in _BETWEEN:
        rows += conn.execute(_BETWEEN_SQL, (start, end, rf"^(cid|image\d+{_ENDING})")).fetchall()
    files, closed = _by_file(rows)
    every = [mention_id for _, ids in files for mention_id in ids]
    free = {row[0] for piece in pieces(every) for row in tool._removable(conn, piece, "id")}
    kept = [(source_id, [i for i in ids if i in free]) for source_id, ids in files]
    return [(source_id, ids) for source_id, ids in kept if ids], closed


def _saved(conn: Any) -> tuple[Files, int]:
    return _by_file(conn.execute(_SAVED_SQL).fetchall())


def _read(query: Callable[[Any], tuple[Files, int]]) -> tuple[Files, int]:
    with get_pool().connection() as conn:
        read_only(conn)
        found = query(conn)
        conn.rollback()
    return found


def _run(
    files: Files,
    work: Callable[[Any, str, list[str]], Counter[str]],
    *,
    rehearse: bool = False,
) -> dict[str, Any]:
    file_of = {mention_id: source_id for source_id, ids in files for mention_id in ids}

    def parts() -> Iterator[list[str]]:
        for _, ids in files:
            for at in range(0, len(ids), tool.PART):
                yield ids[at : at + tool.PART]

    def one(conn: Any, ids: list[str]) -> Counter[str]:
        source_id = file_of[ids[0]]
        try:
            tool._hold_open(conn, source_id)
        except tool.Refused:  # closed since it was looked up; the others go on
            return Counter(files_closed_meanwhile=1)
        return work(conn, source_id, ids)

    return tool._in_parts(parts(), one, rehearse=rehearse)


def count() -> dict[str, int]:
    """What may go. A code something rests on keeps a last place, so a few fewer will."""
    files, closed = _read(_stored)
    return {
        "files": len(files),
        "mentions_that_may_go": sum(len(ids) for _, ids in files),
        "mentions_in_closed_files": closed,
    }


def act(*, rehearse: bool = False) -> dict[str, Any]:
    done = _run(
        _read(_stored)[0],
        lambda conn, source_id, ids: tool._clean_part(
            conn, source_id, frozenset(), ids, cleanup="picture"
        ),
        rehearse=rehearse,
    )
    return {"taken_back": True, **done} if rehearse else done


def undo() -> dict[str, Any]:
    """Put the picture codes back; what the table clean-up saved stays saved."""
    return _run(
        _read(_saved)[0],
        lambda conn, source_id, ids: tool._undo_part(conn, source_id, ids, cleanup="picture"),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--rehearse", action="store_true")
    how.add_argument("--act", action="store_true")
    how.add_argument("--undo", action="store_true")
    args = parser.parse_args()
    try:
        if args.undo:
            found = undo()
        elif args.act or args.rehearse:
            found = act(rehearse=args.rehearse)
        else:
            found = count()
    except tool.Refused as exc:
        print(json.dumps({"refused": str(exc)}))
        raise SystemExit(1) from None
    print(json.dumps(found))


if __name__ == "__main__":
    main()
