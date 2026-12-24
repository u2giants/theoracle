"""#768 B4: customer receipt mapping on fixtures shaped like Coldlion's spec."""

from datetime import date

from brain.extract.customer_receipt import OrderLine, map_receipts

LINES = [
    OrderLine("EH-SO1#1", "WMT", "SO1", "PO9", "MTC6XMVSP01"),
    OrderLine("EH-SO1#2", "WMT", "SO1", "PO9", "MTC6XDYNX01"),
    OrderLine("EH-SO2#1", "TGT", "SO2", "PO7", "MTC6XMVSP01"),
]


def _rec(**kw):
    base = {"transactionNo": "R100", "transactionDate": "2026-12-20T00:00:00",
            "customerCode": "WMT", "details": [{"itemNo": "MTC6XMVSP01", "qty": 40}]}
    return base | kw


def test_receipt_links_to_the_one_matching_line_with_qty_and_date() -> None:
    links, problems = map_receipts([_rec(salesOrderNo="SO1")], LINES)
    assert problems == []
    (link,) = links
    assert link.order_line == "EH-SO1#1" and link.quantity == 40.0
    assert link.received_on == date(2026, 12, 20) and link.source_ref == "R100"


def test_customer_po_match_requires_the_same_customer() -> None:
    links, _ = map_receipts([_rec(customerPONo="PO7")], LINES)
    assert links == []  # PO7 belongs to another customer
    links, _ = map_receipts([_rec(customerCode="TGT", customerPONo="PO7")], LINES)
    assert [ln.order_line for ln in links] == ["EH-SO2#1"]


def test_ambiguous_or_unreferenced_receipts_are_reported_not_guessed() -> None:
    dup = LINES + [OrderLine("EH-SO1#3", "WMT", "SO1", "PO9", "MTC6XMVSP01")]
    links, problems = map_receipts([_rec(salesOrderNo="SO1")], dup)
    assert links == [] and "2 matching" in problems[0]
    links, problems = map_receipts([_rec()], LINES)  # no order or PO reference
    assert links == [] and "0 matching" in problems[0]
    links, problems = map_receipts([_rec(transactionDate=None)], LINES)
    assert links == [] and "missing reference or date" in problems[0]


def test_sales_order_and_customer_po_must_both_match() -> None:
    lines = LINES + [OrderLine("EH-SO3#1", "WMT", "SO3", "PO8", "MTC6XMVSP01")]
    links, problems = map_receipts([_rec(salesOrderNo="SO1", customerPONo="PO8")], lines)
    assert links == [] and "0 matching" in problems[0]
    links, problems = map_receipts([_rec(salesOrderNo="SO1", customerPONo="PO9")], lines)
    assert [link.order_line for link in links] == ["EH-SO1#1"]
    assert problems == []


def test_receipt_keys_survive_reordering_and_repeated_receipts() -> None:
    details = _rec()["details"] + [{"itemNo": "MTC6XDYNX01", "qty": 20}]
    original = _rec(salesOrderNo="SO1", details=details)
    reordered = _rec(salesOrderNo="SO1", details=details[::-1])
    expected, _ = map_receipts([original], LINES)
    links, problems = map_receipts([reordered, original, reordered], LINES)
    assert len(expected) == len(links) == 2
    assert len({link.receipt_key for link in links}) == 2
    assert set(links) == set(expected)
    assert problems == []


def test_conflicting_copies_leave_quantity_unconfirmed() -> None:
    original = _rec(salesOrderNo="SO1")
    changed = _rec(salesOrderNo="SO1", details=[{"itemNo": "MTC6XMVSP01", "qty": 41}])
    links, problems = map_receipts([original, changed, original], LINES)
    assert links == [] and "conflicting details" in problems[0]


def test_blank_customer_or_item_cannot_match_blank_order_fields() -> None:
    lines = [
        OrderLine("SO1#1", "", "SO1", "PO9", "MTC6XMVSP01"),
        OrderLine("SO1#2", "WMT", "SO1", "PO9", ""),
    ]
    receipts = [
        _rec(salesOrderNo="SO1", customerCode=" "),
        _rec(salesOrderNo="SO1", details=[{"itemNo": None, "qty": 40}]),
    ]
    links, problems = map_receipts(receipts, lines)
    assert links == []
    assert len(problems) == 2
    assert all("missing customer or item code" in problem for problem in problems)
