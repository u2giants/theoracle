"""Which unlinked mentions are due for linking, and which rare names wait (#768).

On 2026-12-25 628,000 names were new to the map. 64% occurred once, nearly all in
email: bare numbers, dates, half sentences. Most cost a model call, and the
134,000 names seen three times or more hold 71% of the mentions. So a name seen
once or twice, only in email, waits: ``cmap.mention.waits_since`` is set, and the
mention stays stored and unlinked. Passage search does not read mentions, so a
question still finds the text. It is linked once its name is known:

* a third mention, or one outside email, is not marked and is linked as usual;
* the next run then links the waiting ones by name (``_link_waiting_names``).

A short bare number waits too, however often it occurs (``set_numbers_aside``). Of
50 such entries read on 2026-12-26, 35 mixed meanings: a price, a store number and
a pull request under one number.

"No mention is unlinked" therefore never holds: ask ``MENTION_DUE`` instead.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from brain.db import get_pool
from brain.extract.tables import noted_as_order_or_item
from brain.intake.clean import REMOVED_MARKER
from brain.intake.email_files import SKIPPED
from brain.intake.ingest import CREDENTIAL_REMOVED
from brain.intake.passwords import PASSWORD_REMOVED
from brain.versions import REPLACED_SQL

logger = logging.getLogger(__name__)

# Our own marks for removed text are no names. Taken for one, "[password removed]"
# made every blanked password the same person or thing (#520). Neither is a name that
# holds one ("[password removed]@..."). A mark counts with or without its brackets,
# because ``normalize_name`` takes them off.
_MARKS = "|".join(
    mark.strip("[]") for mark in (PASSWORD_REMOVED, CREDENTIAL_REMOVED, REMOVED_MARKER)
)
_IS_NAMED = " AND ".join(
    f"m.{column} !~* '{_MARKS}'"
    for column in ("surface_name", "normalized_name")
)

# Conditions on ``cmap.mention m``; one of them holds for every unlinked mention
# that has a name. All linking asks them, so a mark is never linked or learned.
MENTION_DUE = f"m.entity_id IS NULL AND m.waits_since IS NULL AND {_IS_NAMED}"
MENTION_WAITS = f"m.entity_id IS NULL AND m.waits_since IS NOT NULL AND {_IS_NAMED}"

# Entities are shown to all staff. Only shared sources may contribute names
# or count toward frequency. Other mentions stay due if the source opens.
SOURCE_SHARED = "s.retracted_at IS NULL AND s.visibility_scope = 'workspace'"
# The names of a file its email did not allow are not matched either: one such customs
# form took a third of the matching calls of 2026-12-29 (#520). Its mark goes when a
# later message allows the file, whatever ``hide_refused_files`` says meanwhile.
SOURCE_OPEN = f"{SOURCE_SHARED} AND s.read_error IS DISTINCT FROM '{SKIPPED}'"

MANY_NAMES = 2000  # new names of one file worth a warning before they are matched

RARE_BELOW = 3
# A customer mentioned once still matters.
NEVER_WAIT_TYPES = ("Person", "Customer", "Vendor", "Licensor")
NUMBER_TYPES = ("Artifact", "Product")
NUMBER_DIGITS = 4
# Only digits, separators, signs and quote marks; a letter makes it a name.
_BARE_NUMBER = re.compile(r"\W*\d[\d\s.,/$%#:'\"\u2018-\u201d\u2032\u2033-]*\W*")
_WHOLE_NUMBER = re.compile(r"#?\s*(\d+)")
# What a fact must say right before the number. Left out on purpose: "invoice" (an
# invoice and a sales order of one customer can have the same number) and "item"
# (a place in a list).
_NUMBER_OF = (
    r"(?<!\w)(?:p\.?o\.?|purchase order|sales order|container size)"
    r"(?:\s(?:no\.?|number))?[\s:#]*"
)
_FACTS_AT_ONCE = 1000
_INDEXES = ("mention_due_chunk_idx", "mention_waiting_name_idx")


def names_are_due(conn: Any, source_id: str | None = None) -> bool:
    """Whether any mention (of one source) can still be linked."""
    only, params = (" AND s.id = %s::uuid", (source_id,)) if source_id else ("", ())
    row = conn.execute(
        "SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        f"WHERE {MENTION_DUE} AND {SOURCE_OPEN} AND NOT {REPLACED_SQL}{only} LIMIT 1",
        params,
    ).fetchone()
    return row is not None


def warn_of_many_names(source_id: str) -> int:
    """Log it when one source brings very many new names, before they cost calls (#520)."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT count(DISTINCT (m.entity_type, m.normalized_name)) FROM cmap.source s "
            "JOIN cmap.chunk c ON c.source_id = s.id JOIN cmap.mention m ON m.chunk_id = c.id "
            f"WHERE s.id = %s::uuid AND {MENTION_DUE} AND {SOURCE_OPEN} "
            "AND NOT EXISTS (SELECT 1 FROM cmap.entity_alias a "
            "WHERE a.entity_type = m.entity_type AND a.normalized_name = m.normalized_name)",
            (source_id,),
        ).fetchone()
    names = int(row[0]) if row is not None else 0
    if names > MANY_NAMES:
        logger.warning("source %s brings %d new names to match", source_id, names)
    return names


def rare_names_may_wait() -> bool:
    """False until the indexes that find due and waiting mentions are built."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE i.indrelid = 'cmap.mention'::regclass AND i.indisvalid "
            "AND c.relname = ANY(%s)",
            (list(_INDEXES),),
        ).fetchone()
    return row is not None and int(row[0]) == len(_INDEXES)


def set_rare_aside(mentions: list[tuple[str, str, str]]) -> set[str]:
    """Let the rare ones among (id, type, name) wait; return their ids.

    Replaced versions can still link to known names for free, but do not
    count toward sending a new name for matching.
    Email includes the files attached to it (``origin = 'email'``).
    A file its email did not allow does not count, on purpose: a name in one open
    message and in such a file is rare until the file is allowed. The file's own
    names are matched then, and the waiting one is linked with them.
    """
    asked = [m for m in mentions if m[2] and m[1] not in NEVER_WAIT_TYPES]
    if not asked or not rare_names_may_wait():
        return set()
    names = sorted({(etype, name) for _, etype, name in asked})
    with get_pool().connection() as conn:
        rare = {
            (str(etype), str(name))
            for etype, name in conn.execute(
                "SELECT q.entity_type, q.name "
                "FROM unnest(%s::text[], %s::text[]) AS q(entity_type, name) "
                "CROSS JOIN LATERAL ("
                "  SELECT count(*) AS n, "
                "  bool_or(x.origin IS DISTINCT FROM 'email') AS elsewhere FROM ("
                "    SELECT s.origin FROM cmap.mention m "
                "    JOIN cmap.chunk c ON c.id = m.chunk_id "
                "    JOIN cmap.source s ON s.id = c.source_id "
                "    WHERE m.entity_type = q.entity_type "
                f"    AND m.normalized_name = q.name AND {SOURCE_OPEN} "
                f"    AND NOT {REPLACED_SQL} LIMIT %s) x"
                ") seen WHERE seen.n < %s AND NOT COALESCE(seen.elsewhere, false)",
                ([t for t, _ in names], [n for _, n in names], RARE_BELOW, RARE_BELOW),
            ).fetchall()
        }
        ids = [mid for mid, etype, name in asked if (etype, name) in rare]
        marked = conn.execute(
            "UPDATE cmap.mention m SET waits_since = now() "
            f"WHERE m.id = ANY(%s::uuid[]) AND {MENTION_DUE} RETURNING m.id::text",
            (ids,),
        ).fetchall()
        conn.commit()
    return {str(row[0]) for row in marked}


def is_short_number(entity_type: str, surface: str) -> bool:
    """Whether a name is only a number of up to four digits, signs aside."""
    return (
        entity_type in NUMBER_TYPES
        and sum(char.isdigit() for char in surface) <= NUMBER_DIGITS
        and _BARE_NUMBER.fullmatch(surface) is not None
    )


def _says_what(fact: str, number: str) -> bool:
    return (
        re.search(rf"{_NUMBER_OF}{number}(?!\w|[.,/\u2013-]\d)", fact, re.IGNORECASE) is not None
    )


def unclear_numbers(mentions: list[tuple[str, str, str, str | None]]) -> set[str]:
    """Ids of the short bare numbers among (id, type, surface, note) to leave alone.

    A number is linked when it comes from an order or item column, or when a fact
    about that very mention calls it a PO, a sales order or a container size.
    """
    unclear = {
        mid: _WHOLE_NUMBER.fullmatch(surface.strip())
        for mid, etype, surface, note in mentions
        if is_short_number(etype, surface) and not noted_as_order_or_item(note)
    }
    if not unclear or not rare_names_may_wait():
        return set()
    whole = sorted(mid for mid, number in unclear.items() if number)
    clear: set[str] = set()
    with get_pool().connection() as conn:
        for start in range(0, len(whole), _FACTS_AT_ONCE):
            for mid, fact in conn.execute(
                "SELECT q.id::text, r.description FROM unnest(%s::uuid[]) AS q(id) "
                "CROSS JOIN LATERAL ("
                "  SELECT description FROM cmap.relation WHERE from_mention_id = q.id "
                "  AND valid_to IS NULL AND retracted_at IS NULL "
                "  UNION ALL "
                "  SELECT description FROM cmap.relation WHERE to_mention_id = q.id "
                "  AND valid_to IS NULL AND retracted_at IS NULL"
                ") r WHERE r.description IS NOT NULL",
                (whole[start : start + _FACTS_AT_ONCE],),
            ).fetchall():
                number = unclear[mid]
                if number and _says_what(str(fact), number[1]):
                    clear.add(mid)
    return unclear.keys() - clear


def set_numbers_aside(mentions: list[tuple[str, str, str, str | None]]) -> set[str]:
    """Let the unclear numbers among the due mentions wait; return their ids."""
    unclear = unclear_numbers(mentions)
    if unclear:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.mention m SET waits_since = now() "
                f"WHERE m.id = ANY(%s::uuid[]) AND {MENTION_DUE}",
                (sorted(unclear),),
            )
            conn.commit()
    return unclear


# mention_waiting_short_number_idx holds exactly these numbers: change both or neither.
_TOLD_SQL = (
    "SELECT m.id::text, m.entity_type, m.surface_name, m.description "
    "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
    "JOIN cmap.source s ON s.id = c.source_id "
    f"WHERE {MENTION_WAITS} AND {SOURCE_OPEN} AND m.entity_type = ANY(%s) "
    "AND m.normalized_name ~ '^[0-9]{1,4}$' "
    "AND (EXISTS (SELECT 1 FROM cmap.relation r WHERE r.from_mention_id = m.id "
    "AND r.observed_at > m.waits_since - interval '1 hour') "
    "OR EXISTS (SELECT 1 FROM cmap.relation r WHERE r.to_mention_id = m.id "
    "AND r.observed_at > m.waits_since - interval '1 hour'))"
)


def release_told_numbers() -> int:
    """Make waiting numbers due again when a later fact says what they are.

    Facts are read after names, and a number no entry has yet is not found by name.
    """
    if not rare_names_may_wait():
        return 0
    with get_pool().connection() as conn:
        # The hour covers a fact whose transaction was open while the number was set aside.
        rows = conn.execute(
            _TOLD_SQL,
            (list(NUMBER_TYPES),),
        ).fetchall()
    mentions = [(row[0], row[1], row[2], row[3]) for row in rows]
    told = {mention[0] for mention in mentions} - unclear_numbers(mentions)
    if told:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.mention m SET waits_since = NULL "
                f"WHERE m.id = ANY(%s::uuid[]) AND {MENTION_WAITS}",
                (sorted(told),),
            )
            conn.commit()
    return len(told)


def waiting_count() -> int:
    """How many mentions wait, for the health page."""
    if not rare_names_may_wait():
        return 0
    with get_pool().connection() as conn:
        row = conn.execute(
            f"SELECT count(*) FROM cmap.mention m WHERE {MENTION_WAITS}"
        ).fetchone()
    return int(row[0]) if row is not None else 0
