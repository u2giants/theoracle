"""Which Person entry an address in messages belongs to (#520 G3).

Oracle has the people of its messages twice: by address in ``cmap.party`` and as
entries of the map. A bare first name can only be linked from its conversation
when the two are connected. An address is connected when it is one person's own:

* a full name used for it fits the address (jsmith@, jane.smith@), or
* one single full name, and no other name, is used for it in all messages;

and that full name leads to exactly one entry. A shared mailbox, a mailbox with
several names, and a name that people of two companies carry are not connected;
``cmap.party.profile->>'entry_reason'`` says why. No entries are joined here.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from brain.resolve.parties import (
    PERSONAL_DOMAINS,
    POP_DOMAINS,
    SHARED_MAILBOX_LOCALS,
    _is_multi_word_person,
    _norm_person_name,
)

FITS, ONE_NAME, DIRECTORY = "name_fits_address", "one_name", "directory"
# "Ann and Bob" or "Ann / Bob" is no person. One comma may be "Smith, Jane".
_SEVERAL = re.compile(r"[;/&+]|,.*,|\b(?:and|or)\b", re.IGNORECASE)
_BRACKETS = re.compile(r"[(（].*?[)）]")
_SECOND_LEVEL = frozenset({"co", "com", "net", "org"})  # name.co.uk, name.com.cn


@dataclass(frozen=True)
class Mailbox:
    """One party: its addresses, the names used for it, and the staff name if any."""

    key: str
    emails: tuple[str, ...]
    names: tuple[str, ...]
    staff_name: str = ""


def _words(name: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", name.lower())


def _local(email: str) -> str:
    return email.partition("@")[0].partition("+")[0]


def _full_name(name: str) -> str:
    """The plain full name, or "" for an address, a first name or several people."""
    if "@" in name or _SEVERAL.search(_BRACKETS.sub("", name)):
        return ""
    plain = " ".join(_words(_norm_person_name(name)))
    return plain if _is_multi_word_person(plain) else ""


def _fits(name: str, email: str) -> bool:
    words = _words(name)
    first, last = words[0], words[-1]
    return "".join(_words(_local(email))) in {
        first + last, last + first, first[0] + last, last + first[0], first + last[0],
        last[0] + first, *(word for word in (first, last) if len(word) > 2),
    }


def own_name(box: Mailbox) -> tuple[str, str]:
    """(full name, how it is known) of the one person of a mailbox, or ("", why not)."""
    shared = [_local(email) in SHARED_MAILBOX_LOCALS for email in box.emails]
    # A colleague may also have a shared address beside their own.
    if any(shared) and (all(shared) or not box.staff_name):
        return "", "shared_mailbox"
    if box.staff_name:
        name = _full_name(box.staff_name)
        return (name, DIRECTORY) if name else ("", "no_full_name")
    full: dict[frozenset[str], str] = {}  # the same words in another order are one name
    said: set[str] = set()  # all words of the names that hold a full one
    rest: set[str] = set()  # the words of every other name
    for spelling in box.names:
        if name := _full_name(spelling):
            full.setdefault(frozenset(name.split()), name)
            said.update(name.split(), _words(spelling))
        elif "@" not in spelling and spelling.lower() not in map(_local, box.emails):
            rest.update(_words(spelling))
    fitting = [name for name in full.values() if any(_fits(name, e) for e in box.emails)]
    if len(fitting) == 1:
        return fitting[0], FITS
    if not full:
        return "", "no_full_name"
    # "Iris" beside "Willow Wu": the mailbox went from one person to another.
    if len(full) > 1 or not rest <= said:
        return "", "several_names"
    return next(iter(full.values())), ONE_NAME


def _companies(box: Mailbox) -> set[str]:
    """The companies of a mailbox by domain, personal mail left out; "" is POP."""
    found = set()
    for email in box.emails:
        domain = email.partition("@")[2]
        parts = domain.split(".")
        if domain in POP_DOMAINS:
            found.add("")
        elif domain not in PERSONAL_DOMAINS and len(parts) > 1:
            country = len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL
            found.add(parts[-3 if country else -2])
    return found


def _namesake(box: Mailbox, other: Mailbox) -> bool:
    """Whether another mailbox with the same full name may be another person's.

    Our own colleague keeps the name against an outsider. Two mailboxes of ours are two
    people only when the staff directory has both, not at two of our domains (jsmith@)."""
    mine, theirs = _companies(box), _companies(other)
    if "" in mine:
        both = bool("" in theirs and box.staff_name and other.staff_name)
        return both and not {*map(_local, box.emails)} & {*map(_local, other.emails)}
    return bool(mine and theirs - mine)


def entries_by_name(rows: Iterable[tuple[str, str]]) -> dict[str, set[str]]:
    """Entries per plain full name, from (learned name, entry id)."""
    found: dict[str, set[str]] = defaultdict(set)
    for name, entity_id in rows:
        if len(words := _words(_norm_person_name(name))) > 1:
            found[" ".join(words)].add(entity_id)
    return found


def own_entries(
    boxes: Iterable[Mailbox], entries: Mapping[str, set[str]]
) -> dict[str, tuple[str | None, str]]:
    """Per party: (entry id or None, how it is known or why not)."""
    result: dict[str, tuple[str | None, str]] = {}
    users: dict[str, list[Mailbox]] = defaultdict(list)
    for box in boxes:
        name, reason = own_name(box)
        found = entries.get(name, set())
        if len(found) == 1:
            entity_id = next(iter(found))
            result[box.key] = (entity_id, reason)
            users[entity_id].append(box)
        else:
            missing = "several_entries" if found else "no_entry"
            result[box.key] = (None, missing if name else reason)
    for sharing in users.values():
        for box in sharing:
            if any(_namesake(box, other) for other in sharing if other is not box):
                result[box.key] = (None, "same_name_elsewhere")
    return result


def load_entries(conn: Any) -> dict[str, set[str]]:
    return entries_by_name(
        conn.execute(
            "SELECT normalized_name, entity_id::text FROM cmap.entity_alias "
            "WHERE entity_type = 'Person'"
        ).fetchall()
    )
