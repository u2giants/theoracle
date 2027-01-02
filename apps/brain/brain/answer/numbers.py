"""Stored company numbers for an answer (#520 J2).

An answer may say how the company performs only with a number read from
``cmap.metric_value``, naming the month and the system it came from. Each month
is registered as a calculation, so the sentence is checked against the store
again after the answer is written and removed when the number differs. So a
comparison of the months ("which was the slowest?") needs a sentence of its own.

Late samples (#2197) are stated the same way, counted from ``cmap.sample_delay``.
"""

from __future__ import annotations

import re
from functools import partial
from typing import Any, NamedTuple

from brain import late_samples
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
    names = [month_name(period) for period, _ in months]
    recorded = f"{', '.join(names[:-1])} and {names[-1]}"
    for word, value in (("Longest" if time else "Highest", max(values)),
                        ("Shortest" if time else "Lowest", min(values))):
        if values.count(value) == 1:  # two equal months: neither is "the" longest
            period = months[values.index(value)][0]
            scope = f"{month_name(period)}, of the recorded months {recorded},"
            claims.append((f"{word} {metric['name']}", scope, period, value))
    return claims


def _still(metric_id: str, claim: tuple[str, str, str, float]) -> bool:
    with get_pool().connection() as conn:
        return any(m["id"] == metric_id and claim in _claims(m) for m in load_metrics(conn))


def _sentence(number: Calculation, marker: str) -> str:
    """The only wording in which a stored number may be stated."""
    if number.said:
        return f"{number.said} {marker}."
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


# ----------------------------------------------------------- late samples

LATE_PATTERNS = 4
# How a main cause is called in the sentence that lists them.
_CAUSE_WORDS = {
    "factory": "the factory",
    "files_sent": "our design files",
    "licensor_approval": "the Licensor's approval",
    "our_revision": "our own changes",
}
_SAMPLE = r"\bsampl(?:es?|ing)\b"
_LATE = (
    r"\b(?:late(?:ness|r)?|delay\w*|behind|overdue|slow\w*|on time|(?:too|so) long|"
    r"h[eo]ld\w* up|bottlenecks?)\b"
)
_ASKS_LATE_SAMPLES = re.compile(
    rf"{_SAMPLE}.*{_LATE}|{_LATE}.*{_SAMPLE}|样品.*[晚迟延拖]|[晚迟延拖].*样品", re.I | re.S
)
_LATE_MEANS = (
    "What the late sample counts mean: a batch is the samples of one Licensor approved and "
    "photographed on the same days. It is late when it took longer than the DesignFlow stage "
    "times plus the days we actually took to send our files, up to "
    f"{late_samples.FILES_ALLOWED_DAYS} days. If the send date is unknown, we assume the full "
    "allowance. This limit is a working assumption. Staff's normal time is two working days "
    "after the Licensor's approval, only when a factory is already chosen and no RFQ line has "
    "to be made. The records do not show whether that was so, so no batch is called late on "
    "that rule. Waiting for a customer's order is not "
    "lateness. The main cause is the step "
    "furthest over its time. Where the records cannot tell, the cause is not known."
)


class _LateClaim(NamedTuple):
    label: str
    batches: int
    scope: str
    said: str


def _late_level(conn: Any, employee_id: str | None) -> str:
    """What this reader may be told: "names", "totals" or nothing."""
    row = employee_id is not None and conn.execute(
        "SELECT is_admin FROM public.employees WHERE id = %s AND disabled_at IS NULL",
        (employee_id,),
    ).fetchone()
    if not row:  # no employee: a question without a name, or an account that was closed
        return ""
    if row[0] or late_samples.CHAT_AUDIENCE == "everyone":
        return "names"
    return "totals" if late_samples.CHAT_AUDIENCE == "totals" else ""


def _batches(n: int) -> str:
    return "batch" if n == 1 else "batches"


def _causes_sentence(late: dict[str, int], total: int) -> str:
    """Every main cause with its count, most frequent first and "not known" last."""
    known = sorted(
        ((step, n) for step, n in late.items() if step in _CAUSE_WORDS),
        key=lambda item: (-item[1], item[0]),
    )
    named = [f"{_CAUSE_WORDS[step]} in {n}" for step, n in known]
    parts = []
    if named:
        parts.append("was " + " and ".join(filter(None, (", ".join(named[:-1]), named[-1]))))
    if unknown := total - sum(n for _, n in known):
        parts.append(f"is not known in {unknown}")
    return f"Of the {total} late sample {_batches(total)}, the main cause {', and '.join(parts)}"


def _late_claims(question: str, employee_id: str | None) -> list[_LateClaim]:
    """What may be said to this reader, each a whole sentence built from the store."""
    with get_pool().connection() as conn:
        level = _late_level(conn, employee_id)
        if not level:
            return []
        causes = late_samples.load_batch_causes(conn)
        patterns = late_samples.load_patterns(conn)
    late = {s: n for s, n in causes.items() if s not in ("on_time", "waiting_for_order")}
    if not late:
        return []
    total, judged = sum(late.values()), sum(causes.values())
    claims = [
        _LateClaim(
            "Late sample batches", total, f"the past year, out of {judged} judged",
            f"{total} of {judged} sample {_batches(judged)} judged in the past year "
            f"{'was' if total == 1 else 'were'} late",
        ),
        _LateClaim(
            "Main causes of late sample batches", total, "the past year",
            _causes_sentence(late, total),
        ),
    ]
    if level == "totals":
        patterns = [p for p in patterns if p["by"] == "all"]
    asked = question.casefold()
    kinds = re.sub(r"\bfactories\b", "factory", asked)
    # What the question names comes first, then the kind it asks about ("which factory").
    patterns.sort(key=lambda p: (
        p["name"].casefold() not in asked, p["by"].replace("_", " ") not in kinds
    ))
    for p in patterns[:LATE_PATTERNS]:
        # A full stop or semicolon ("Co.") would end the sentence that is checked.
        name = re.sub(r"[.;]", "", p["name"])
        whose = "" if p["by"] == "all" else f"For {name}, "
        advice = p["suggestion"].replace(p["name"], name).removesuffix(".")
        claims.append(_LateClaim(
            f"Sample batches over the planned time for {p['step_words']}: {name}",
            p["over"],
            f"the past year, out of {p['batches']}",
            f"{whose}{p['over']} of {p['batches']} sample batches with known dates for this "
            f"step took longer than planned for "
            f"{p['step_words']}, by a median of {p['days_over']:g} "
            f"{'day' if p['days_over'] == 1 else 'days'}"
            + (f" (suggestion: {advice[0].lower()}{advice[1:]})" if advice else ""),
        ))
    return claims


def late_sample_items(question: str, employee_id: str | None) -> tuple[list[str], list[None]]:
    """One checked sentence per line, for a question about late samples only.

    Counts and names of factories, Licensors and product types; never a person,
    an item or words from a message.
    """
    if not _ASKS_LATE_SAMPLES.search(question):
        return [], []

    def still(claim: _LateClaim) -> bool:
        return claim in _late_claims(question, employee_id)

    lines: list[str] = []
    for claim in _late_claims(question, employee_id):
        number = Calculation(
            "metric", _batches(claim.batches), claim.scope,
            [Input(f"late_samples:{claim.label}", claim.batches, ())],
            label=claim.label, said=claim.said, inputs_current=partial(still, claim),
        )
        marker = register(number)
        lines.append(f"VERIFIED CALCULATION {marker}: {_sentence(number, marker)}")
    if lines:
        lines.append(_LATE_MEANS)
    return lines, [None] * len(lines)
