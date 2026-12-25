"""Stored company numbers for an answer (#520 J2).

An answer may say how the company performs only with a number read from
``cmap.metric_value``, naming the month and the system it came from. Each month
is registered as a calculation, so the sentence is checked against the store
again after the answer is written and removed when the number differs.
"""

from __future__ import annotations

import re
from functools import partial
from typing import Any

from brain.answer import lexical
from brain.answer.calc import Calculation, Input, register
from brain.db import get_pool
from brain.metrics import load_metrics, month_name, monthly, plain

MONTHS = 6
_ASKS_NUMBER = re.compile(
    r"\b(?:how (?:long|many|much|often|fast)|average|median|typical(?:ly)?|usual(?:ly)?|"
    r"duration|days|weeks|percent(?:age)?|rate|trend|metrics?|numbers?|kpis?|"
    r"longer|faster|slower)\b",
    re.I,
)


def _words(text: str) -> set[str]:
    return {w.removesuffix("s") for w in lexical.question_terms(text)}


def _asked_about(question: str, metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Metrics whose name the question uses: one word when it asks for a number, else two."""
    need = 1 if _ASKS_NUMBER.search(question) else 2
    asked = _words(question)
    return [m for m in metrics if len(asked & _words(m["name"])) >= need]


def _still(metric_id: str, period: str, value: float) -> bool:
    with get_pool().connection() as conn:
        return any(
            m["id"] == metric_id and (period, value) in monthly(m) for m in load_metrics(conn)
        )


def stored_number_items(question: str) -> tuple[list[str], list[None]]:
    """One checked line per month, then what the number means."""
    if not lexical.question_terms(question):
        return [], []
    with get_pool().connection() as conn:
        metrics = load_metrics(conn)
    lines: list[str] = []
    for metric in _asked_about(question, metrics):
        months = monthly(metric)[-MONTHS:]
        for period, value in reversed(months):
            scope = f"{month_name(period)} according to {metric['source_system']}"
            marker = register(
                Calculation(
                    "metric", metric["unit"], scope, [Input(f"{metric['key']}:{period}", value, ())],
                    label=metric["name"],
                    inputs_current=partial(_still, metric["id"], period, value),
                )
            )
            lines.append(
                f"VERIFIED CALCULATION {marker}: {metric['name']} was {plain(value)} "
                f"{metric['unit']} in {scope} {marker}."
            )
        if months:
            lines.append(f"What \"{metric['name']}\" counts: {metric['definition']}")
    return lines, [None] * len(lines)
