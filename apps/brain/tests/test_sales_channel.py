"""Walmart's stores, Walmart.com and the marketplace are never joined (#3071)."""

from __future__ import annotations

import pytest

from brain.corrections import Corrections
from brain.resolve.resolve import (
    Mention,
    ResolveIndex,
    _blocker_for,
    _try_deterministic_match,
)
from brain.resolve.sales_channel import other_channel, walmart_channel

STORES = "WAL-MART STORES INC"
ONLINE = "WAL-MART.COM (WAL060)"
MARKET = "WALMART SELLER CENTER"


@pytest.mark.parametrize(
    ("name", "channel"),
    [
        (STORES, "stores"),
        ("Walmart", "stores"),
        ("Wall Mart", "stores"),
        ("WMT", "stores"),
        ("WAL010 Walmart Stores Inc", "stores"),
        ("Walmart 2026", "stores"),
        ("Walmart Company", "stores"),
        (ONLINE, "online"),
        ("walmart.com", "online"),
        ("www.walmart.com", "online"),
        ("Walmart com", "online"),
        ("Walmart 1P", "online"),
        ("Walmart e-commerce", "online"),
        (MARKET, "marketplace"),
        ("Walmart Marketplace (WMT.com)", "marketplace"),
        ("walmart.com 3P", "marketplace"),
        ("Walmart WFS", "marketplace"),
        ("WAL080", "marketplace"),
        ("Walmart Marketplace.com", "marketplace"),
        ("buyer@walmart.com", None),
        ("Amazon 3P", None),
        ("Target", None),
        ("", None),
    ],
)
def test_the_channel_a_name_says(name: str, channel: str | None) -> None:
    assert walmart_channel(name) == channel


def test_only_another_channel_is_refused() -> None:
    for name, own in (("walmart", STORES), ("walmartcom", ONLINE), ("walmart 3p", MARKET)):
        for entry in (STORES, ONLINE, MARKET):
            assert other_channel("Customer", name, entry) is (entry != own)
    assert not other_channel("Customer", "walmartcom", "Target")
    assert not other_channel("Customer", "buyerwalmartcom", STORES)
    assert not other_channel("System", "walmartcom", STORES)


def _index() -> ResolveIndex:
    index = ResolveIndex()
    for eid, name in (("s", STORES), ("o", ONLINE)):
        index.add_entity(eid, "Customer", name, "")
    return index


def _mention(name: str) -> Mention:
    return Mention("m", "Customer", name, name, None, "", "", False)


def test_a_name_learned_by_the_wrong_customer_no_longer_joins_it() -> None:
    index = _index()
    index.add_alias("s", "Customer", "walmartcom")
    index.add_alias("s", "Customer", "walmart")
    none = Corrections()
    assert _try_deterministic_match(_mention("walmartcom"), index, none, {}) is None
    assert _try_deterministic_match(_mention("walmart com"), index, none, {}) is None
    known = {("Customer", "walmartcom"): "s"}
    assert _try_deterministic_match(_mention("walmartcom"), index, none, known) is None
    assert _try_deterministic_match(_mention("walmart"), index, none, {}) == ("alias", "s")


def test_the_right_customer_stays_open() -> None:
    index = _index()
    index.add_alias("o", "Customer", "walmartcom")
    hit = _try_deterministic_match(_mention("walmartcom"), index, Corrections(), {})
    assert hit == ("alias", "o")
    blocked = _blocker_for(Corrections(), "walmart|Customer", index)
    assert blocked("o") and not blocked("s")
