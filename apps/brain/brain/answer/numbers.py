"""Stored company numbers for an answer (#520 J2).

An answer may say how the company performs only with a number read from
``cmap.metric_value``, naming the month and the system it came from. Each month
is registered as a calculation, so the sentence is checked against the store
again after the answer is written and removed when the number differs. So a
comparison of the months ("which was the slowest?") needs a sentence of its own.
"""

from __future__ import annotations

import re
from functools import partial
from typing import Any

from brain.answer import lexical
from brain.answer.calc import Calculation, Input, register, registered
from brain.db import get_pool
from brain.metrics import load_metrics, month_name, monthly, plain

MONTHS = 6
_ASKS_NUMBER = re.compile(
    r"\b(?:how (?:long|many|much|often|fast)|average|median|typical(?:ly)?|usual(?:ly)?|"
    r"duration|days|weeks|percent(?:age)?|rate|trend|metrics?|numbers?|kpis?|"
    r"longer|faster|slower|longest|shortest|fastest|slowest|highest|lowest)\b",
    re.I,
)


def _words(text: str) -> set[str]:
    return {w.removesuffix("s") for w in lexical.question_terms(text)}


def _asked_about(question: str, metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Metrics whose name the question uses: one word when it asks for a number, else two."""
    need = 1 if _ASKS_NUMBER.search(question) else 2
    asked = _words(question)
    return [m for m in metrics if len(asked & _words(m["name"])) >= need]


def _claims(metric: dict[str, Any]) -> list[tuple[str, str, str, float]]:
    """What may be said: label, months, period and value; newest month first."""
    months = monthly(metric)[-MONTHS:]
    claims = [(metric["name"], month_name(p), p, value) for p, value in reversed(months)]
    values = [value for _period, value in months]
    if len(set(values)) < 2:
        return claims
    time = metric["unit"] in ("days", "hours", "minutes")
    span = f"{month_name(months[0][0])} to {month_name(months[-1][0])}"
    for word, value in (("Longest" if time else "Highest", max(values)),
                        ("Shortest" if time else "Lowest", min(values))):
        if values.count(value) == 1:  # two equal months: neither is "the" longest
            period = months[values.index(value)][0]
            scope = f"{month_name(period)}, of the months {span},"
            claims.append((f"{word} {metric['name']}", scope, period, value))
    return claims


def _still(metric_id: str, claim: tuple[str, str, str, float]) -> bool:
    with get_pool().connection() as conn:
        return any(m["id"] == metric_id and claim in _claims(m) for m in load_metrics(conn))


def _sentence(number: Calculation, marker: str) -> str:
    """The only wording in which a stored number may be stated."""
    value = plain(float(number.inputs[0].value or 0))
    return f"{number.label} was {value} {number.unit} in {number.population} {marker}."


def offered_sentences() -> list[str]:
    """Every stored number this answer may state, each as its own sentence."""
    return [
        _sentence(number, f"[calc:{key}]")
        for key, number in registered().items()
        if number.kind == "metric"
    ]


def stored_number_items(question: str) -> tuple[list[str], list[None]]:
    """One checked line per month, the longest and shortest, then what the number means."""
    if not lexical.question_terms(question):
        return [], []
    with get_pool().connection() as conn:
        metrics = load_metrics(conn)
    lines: list[str] = []
    for metric in _asked_about(question, metrics):
        claims = _claims(metric)
        for claim in claims:
            label, months, period, value = claim
            scope = f"{months} according to {metric['source_system']}"
            number = Calculation(
                "metric", metric["unit"], scope, [Input(f"{metric['key']}:{period}", value, ())],
                label=label,
                inputs_current=partial(_still, metric["id"], claim),
            )
            marker = register(number)
            lines.append(f"VERIFIED CALCULATION {marker}: {_sentence(number, marker)}")
        if claims:
            lines.append(f"What \"{metric['name']}\" counts: {metric['definition']}")
    return lines, [None] * len(lines)
