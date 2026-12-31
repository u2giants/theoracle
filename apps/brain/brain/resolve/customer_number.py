"""A name with one customer number never joins an entry that has only other numbers.

ColdLion numbers are how POP keeps customers of one brand apart: WAL010 is the
Wal-Mart stores, WAL060 Walmart.com and WAL080 its marketplace, AMA030 Amazon and
AMA3P its third-party sales (Albert, 2026-07-16; popcre/shared-db,
docs/coldlion-customer-dedupe-review.md, section 2.5, rows 4, 5 and 11).

Two numbers can also be one customer. An entry that has both, because a person or
an earlier match joined them, takes names with either.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

_NUMBER = re.compile(r"[a-z]{2,4}\d[a-z0-9]{1,3}")
_SHORTEST, _LONGEST = 5, 7


def _word_number(word: str, known: Callable[[str], bool]) -> str | None:
    """The number a word is or starts with: "WAL060-WAL-MART.COM" is one word."""
    for size in range(min(len(word), _LONGEST), _SHORTEST - 1, -1):
        number, rest = word[:size], word[size:]
        # "big2261" is not BIG226.
        if rest[:1].isdigit() or not _NUMBER.fullmatch(number):
            continue
        if known(number):
            return number
    return None


def customer_numbers(names: Iterable[str], known: Callable[[str], bool]) -> set[str]:
    """The customer numbers in normalized names.

    ``known`` tells whether a customer entry has the number as a name of its own,
    so "fall2026" or an item number is none.
    """
    found = {_word_number(word, known) for name in names for word in name.split()}
    return {number for number in found if number}


def another_customer(
    name: str, entity_names: Iterable[str], known: Callable[[str], bool]
) -> bool:
    """True when the name and the entry have customer numbers, and none in common."""
    numbers = customer_numbers([name], known)
    if not numbers:
        return False
    own = customer_numbers(entity_names, known)
    return bool(own) and not numbers & own
