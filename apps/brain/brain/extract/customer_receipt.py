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
    receipt_key: str  # "receipt:<transactionNo>:<detail index>"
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
    links: list[ReceiptLink] = []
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
            pool = [ln for ln in lines if ln.customer == customer and ln.sku == sku]
            if order:
                match = [ln for ln in pool if ln.sales_order == order]
            elif po:
                # Settled rule: link by customer PO + same customer, never guess.
                match = [ln for ln in pool if ln.customer_po == po]
            else:
                match = []
            if len(match) != 1:
                problems.append(
                    f"receipt {ref} detail {i}: {len(match)} matching order lines"
                )
                continue
            links.append(
                ReceiptLink(
                    receipt_key=f"receipt:{ref}:{i}",
                    order_line=match[0].key,
                    quantity=_qty(det),
                    received_on=when,
                    source_ref=ref,
                )
            )
    return links, problems
