"""Customer receipt -> sales order line (#768 B4), pre-built behind a flag.

Customer receipt is logged in Coldlion by POP's outsourced operations team.
Coldlion's API has no customer-receivings endpoint yet (expected ~late Dec
2026). This maps records shaped like its existing ``ReceivingHeader`` /
``ReceivingDetail`` (transactionNo, transactionDate, customerCode,
details[].itemNo, quantity) onto order lines, so the endpoint can be wired in
when it ships. Field names for the sales order and quantity are assumptions
until the endpoint's spec is published; they are kept in one place below.

A receipt links to an order line only when exactly one line matches; an
ambiguous or unmatched receipt is reported, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

# Assumed field names on the future endpoint (confirm against its spec).
ORDER_FIELDS = ("salesOrderNo", "orderNo")
CUSTOMER_PO_FIELDS = ("customerPONo", "custPONumber", "poNumber")
QTY_FIELDS = ("receivedQty", "qty", "wipQty")


@dataclass(frozen=True)
class OrderLine:
    key: str  # Oracle order_line object key, e.g. "EDGEHOME-SO1#1"
    customer: str
    sales_order: str
    customer_po: str
    sku: str


@dataclass(frozen=True)
class ReceiptLink:
    receipt_key: str  # "receipt:<transactionNo>:<order line key>", escaped components
    order_line: str
    quantity: float | None
    received_on: date
    source_ref: str  # transactionNo, a non-raw reference


def _first(rec: dict[str, Any], names: tuple[str, ...]) -> str:
    for n in names:
        v = rec.get(n)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _qty(rec: dict[str, Any]) -> float | None:
    for n in QTY_FIELDS:
        v = rec.get(n)
        if isinstance(v, int | float) and not isinstance(v, bool):
            return float(v)
    return None


def map_receipts(
    receipts: list[dict[str, Any]], lines: list[OrderLine]
) -> tuple[list[ReceiptLink], list[str]]:
    """Links for unambiguous receipt details; problems listed by reference."""
    links: dict[str, ReceiptLink | None] = {}
    problems: list[str] = []
    for rec in receipts:
        ref = _first(rec, ("transactionNo",))
        when = _day(rec.get("transactionDate"))
        if not ref or when is None:
            problems.append(f"receipt {ref or '?'}: missing reference or date")
            continue
        customer = _first(rec, ("customerCode",))
        order = _first(rec, ORDER_FIELDS)
        po = _first(rec, CUSTOMER_PO_FIELDS)
        for i, det in enumerate(rec.get("details") or []):
            sku = _first(det, ("itemNo",))
            if not customer or not sku:
                problems.append(f"receipt {ref} detail {i}: missing customer or item code")
                continue
            match = [
                ln for ln in lines
                if ln.customer == customer and ln.sku == sku
                and (order or po)
                and (not order or ln.sales_order == order)
                and (not po or ln.customer_po == po)
            ]
            if len(match) != 1:
                problems.append(
                    f"receipt {ref} detail {i}: {len(match)} matching order lines"
                )
                continue
            line_key = match[0].key
            receipt_key = f"receipt:{quote(ref, safe='')}:{quote(line_key, safe='')}"
            link = ReceiptLink(
                receipt_key=receipt_key,
                order_line=line_key,
                quantity=_qty(det),
                received_on=when,
                source_ref=ref,
            )
            # The source shape has no detail ID. Conflicting copies cannot prove a quantity.
            previous = links.setdefault(receipt_key, link)
            if previous is not None and previous != link:
                problems.append(f"receipt {ref}: conflicting details for order line {line_key}")
                links[receipt_key] = None
    return [link for link in links.values() if link is not None], problems
