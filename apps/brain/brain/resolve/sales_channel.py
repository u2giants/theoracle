"""Walmart's stores, Walmart.com and its marketplace are three customers.

Albert's ruling of 2026-07-16 (popcre/shared-db,
docs/coldlion-customer-dedupe-review.md, section 2.5, rows 4 and 5). A name that
says which of the three it means never joins an entry that is another one.

Amazon has the same ruling (row 11), but ColdLion gives both its customers one
name, so only the customer number tells them apart and no rule on names can.
"""

from __future__ import annotations

import re

from brain.extract.normalize import normalize_name

_WALMART = re.compile(r"wall? ?mart|\bwmt|\bwal0[168]0")
_MARKETPLACE = re.compile(r"market ?place|seller ?cent|\b3p\b|\bwfs\b|\bwmfc\b|\bwal080")
# A whole word: an address at walmart.com says nothing about the customer.
_ONLINE = re.compile(
    r"\b(?:https?)?(?:www)?(?:wal060)?(?:wall? ?mart|wmt) ?com\b"
    r"|\b1p\b|\be ?com(?:merce)?\b|\bwal060"
)
_ADDRESS = re.compile(r"\w(?:wall?mart|wmt)com\b")


def walmart_channel(name: str) -> str | None:
    """``stores``, ``online`` or ``marketplace``; None when the name says neither."""
    norm = normalize_name(name, "Customer")
    if not _WALMART.search(norm):
        return None
    if _MARKETPLACE.search(norm):
        return "marketplace"
    if _ONLINE.search(norm):
        return "online"
    return None if _ADDRESS.search(norm) else "stores"


def other_channel(entity_type: str, name: str, canonical_name: str) -> bool:
    """True when the name means another of Walmart's customers than the entry."""
    if entity_type != "Customer":
        return False
    channel = walmart_channel(name)
    if channel is None:
        return False
    return walmart_channel(canonical_name) not in (None, channel)
