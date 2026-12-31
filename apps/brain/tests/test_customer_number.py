"""Customers of one brand stay apart: by number, and by name against web address (#3071)."""

from __future__ import annotations

import json

import pytest

from brain.corrections import Corrections
from brain.extract.flat import mentions_from_entities
from brain.extract.normalize import normalize_mention, normalize_name
from brain.resolve.customer_number import another_customer, customer_numbers
from brain.resolve.resolve import (
    Mention,
    ResolveIndex,
    _blocker_for,
    _try_deterministic_match,
)

KNOWN = {"wal010", "wal060", "wal080", "ama030", "ama3p", "mod010", "mod011", "big226"}


@pytest.mark.parametrize(
    ("name", "numbers"),
    [
        ("wal060walmartcom", {"wal060"}),
        ("walmartcom wal060", {"wal060"}),
        ("ama3p amazoncomindc llcq", {"ama3p"}),
        ("mod010 mod011 burlington", {"mod010", "mod011"}),
        ("walmart fall2026", set()),
        ("walmart fh26", set()),
        ("big2261 order", set()),
        ("xyz999", set()),  # no customer entry has it
        ("walmartcom", set()),
    ],
)
def test_the_numbers_in_a_name(name: str, numbers: set[str]) -> None:
    assert customer_numbers([name], KNOWN.__contains__) == numbers


@pytest.mark.parametrize(
    ("one", "other"), [("wal010", "wal060"), ("wal060", "wal080"), ("ama030", "ama3p")]
)
def test_two_numbers_are_two_customers_both_ways(one: str, other: str) -> None:
    known = KNOWN.__contains__
    for name, entry in ((one, other), (other, one)):
        assert another_customer(f"{name} same name", ["same name", entry], known)
        assert not another_customer(f"{name} same name", ["same name", name], known)


def test_an_entry_without_a_number_or_with_both_takes_the_name() -> None:
    known = KNOWN.__contains__
    assert not another_customer("mod011 burlington", ["burlington"], known)
    assert not another_customer("mod011 burlington", ["mod010", "mod011"], known)
    assert not another_customer("burlington", ["mod010"], known)


def _index() -> ResolveIndex:
    index = ResolveIndex()
    for eid, name, number in (
        ("stores", "WAL-MART STORES INC", "wal010"),
        ("online", "WAL-MART.COM", "wal060"),
        ("first", "AMAZON.COM.INDC LLCQ", "ama030"),
        ("third", "AMAZON.COM.INDC LLCQ", "ama3p"),
    ):
        index.add_entity(eid, "Customer", name, "")
        index.add_alias(eid, "Customer", number)
    return index


@pytest.mark.parametrize(
    ("name", "refused"),
    [
        ("WAL060-WAL-MART.COM", {"stores", "first", "third"}),
        ("WAL010 WAL-MART STORES", {"online", "first", "third"}),
        ("AMA3P (AMAZON.COM.INDC LLCQ)", {"stores", "online", "first"}),
        ("AMA030 AMAZON.COM.INDC LLCQ", {"stores", "online", "third"}),
        ("Amazon", set()),
    ],
)
def test_matching_refuses_the_entries_of_other_numbers(name: str, refused: set[str]) -> None:
    index = _index()
    blocked = _blocker_for(Corrections(), f"{normalize_name(name, 'Customer')}|Customer", index)
    assert {eid for eid in index.entity_meta if blocked(eid)} == refused


@pytest.mark.parametrize(
    ("surface", "quote", "name"),
    [
        ("walmart.com", "Ask name@walmart.com about it.", "web walmart.com"),
        ("walmart.com", "Ask name@email.walmart.com about it.", "web walmart.com"),
        ("www.walmart.com", "See www.walmart.com/ip/123 for it.", "web walmart.com"),
        ("walmart.com", "See https://www.walmart.com for it.", "web walmart.com"),
        ("https://www.walmart.com/", "", "web walmart.com"),
        ("WAL-MART.COM", "WAL060 WAL-MART.COM 12 pcs", "walmartcom"),
        ("WALMART .com", "STORES | WALMART .com", "walmart com"),
        ("Walmart.com", "Amazon, Walmart.com/Sam's and Target", "walmartcom"),
        ("Walmart.com", "Walmart.com wrote from x@walmart.com.", "walmartcom"),
        ("www.Walmart.com", "Shops: www.Walmart.com, www.Target.com", "wwwwalmartcom"),
        ("Walmart", "Ask name@walmart.com about it.", "walmart"),
    ],
)
def test_a_web_address_is_not_the_company_of_that_name(
    surface: str, quote: str, name: str
) -> None:
    assert normalize_mention(surface, "Customer", quote) == name


def test_other_kinds_of_name_keep_their_key() -> None:
    quote = "Log in at https://walmart.com/login"
    assert normalize_mention("walmart.com", "System", quote) == "walmartcom"


def test_the_reading_stores_the_two_apart() -> None:
    text = "WAL-MART.COM ordered. Write to buyer@walmart.com today."
    items = [
        {"text": name, "type": "Customer", "confidence": 0.9, "start": text.index(name),
         "end": text.index(name) + len(name)}
        for name in ("WAL-MART.COM", "walmart.com")
    ]
    found = mentions_from_entities(text, json.loads(json.dumps(items)))
    assert [m.normalized_name for m in found] == ["walmartcom", "web walmart.com"]


def test_an_address_does_not_follow_the_company_name_or_the_reverse() -> None:
    index = _index()
    index.add_alias("online", "Customer", "walmartcom")
    index.add_alias("stores", "Customer", "web walmart.com")
    for name, entry in (("walmartcom", "online"), ("web walmart.com", "stores")):
        mention = Mention("m", "Customer", name, name, None, "", "", False)
        assert _try_deterministic_match(mention, index, Corrections(), {}) == ("alias", entry)
    # Before the address was learned: neither the name nor its bare letters decide.
    fresh = _index()
    fresh.add_alias("online", "Customer", "walmartcom")
    address = Mention("m", "Customer", "walmart.com", "web walmart.com", None, "", "", False)
    assert _try_deterministic_match(address, fresh, Corrections(), {}) is None
