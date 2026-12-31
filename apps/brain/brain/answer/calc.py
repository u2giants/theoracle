"""C1 verified calculations and first-action judgment (#768 evidence refactor).

A computed claim is kept only when the stated number reproduces from the
authorized input records behind it. Each calculation keeps its inputs (record
id, value, supporting source ids), so the verifier recomputes the result after
the answer is written, with the reader's current rights: an input whose source
is no longer visible withdraws the whole calculation (plan C1 "require access
to all supporting inputs"). A calculation proves only its result, never cause.

The priority judge scores advice against a pre-registered reference: the
correct first action must come first, a justified tie or the named next check
is accepted, and invented causes, prohibited actions or indiscriminate
abstention fail.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

# "metric" is one stored number (cmap.metric_value). It rests on no document, so
# it needs ``inputs_current`` to read the store again (#520 J2).
KINDS = frozenset({"count", "rate", "median", "p90", "mean", "first_action", "metric"})
CALC_MARKER = re.compile(r"\[calc:([0-9a-f]{8})\]")
GROUPED_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)+)\]")
CALC_TAG = "(calculated)"
_PAIRED_FORMATTING = re.compile(
    r"(?<![^\s:])(?P<marker>\*{1,3}|__|`)(?![\s*`_])"
    r"(?P<content>[^*`_\n]+?)(?<!\s)(?P=marker)(?=$|[\s:]|[.%](?!\w))"
)
_INTEGER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_NUMBER = rf"{_INTEGER}(?:\.[0-9]+)?"
_STATISTICS = {
    "median": "median",
    "mean": "arithmetic mean",
    "p90": "90th percentile",
    "count": "count",
    "rate": "rate",
    "first_action": "recommended first action",
    "metric": "stored number",
}
METHOD_LABELS = {
    "count": "count",
    "rate": "rate (%)",
    "median": "median (linear interpolation)",
    "p90": "90th percentile (linear interpolation)",
    "mean": "arithmetic mean",
    "first_action": "ranked first action by evidenced count",
    "metric": "stored company number",
}
_UNIT_WORDS = {"hours": r"(?:hours?|hrs?)", "days": r"days?", "percent": r"(?:%|percent)"}


@dataclass(frozen=True)
class Input:
    """One authorized input record of a calculation."""

    record_id: str
    value: float | None
    source_ids: tuple[str, ...]
    revision: int = 0


def dedupe_inputs(inputs: Iterable[Input]) -> list[Input]:
    """One input per business identifier: the latest revision wins.

    Latest copies must agree and at least one must have evidence. Otherwise
    withhold the entire population to avoid a misleading partial result.
    """
    best: dict[str, Input] = {}
    conflicts: set[str] = set()
    for item in inputs:
        current = best.get(item.record_id)
        if current is None or item.revision > current.revision:
            conflicts.discard(item.record_id)
            best[item.record_id] = item
        elif item.revision == current.revision:
            if item.value != current.value:
                conflicts.add(item.record_id)
            elif item.source_ids and (
                not current.source_ids or sorted(item.source_ids) < sorted(current.source_ids)
            ):
                best[item.record_id] = item
    if conflicts or any(not item.source_ids for item in best.values()):
        return []
    return [best[key] for key in sorted(best)]


@dataclass
class Calculation:
    """A reproducible aggregate over named input records."""

    kind: str
    unit: str
    population: str
    inputs: list[Input]
    numerator_ids: tuple[str, ...] | None = None
    result: float | None = None
    denominator: int = 0
    id: str = field(default="")
    label: str = ""
    # The whole sentence for a stored number, without marker and full stop. When it
    # is set, only this wording passes, so every number in it is checked.
    said: str = ""
    inputs_current: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    action_groups: tuple[tuple[str, tuple[str, ...]], ...] = ()
    undated_ids: tuple[str, ...] = ()
    expected_action: str | None = field(default=None, init=False)
    # Works the same calculation out again from what the reader may see now, or
    # ``None`` when there is nothing left to work it out from (#1921).
    rework: Callable[[], Calculation | None] | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown calculation kind {self.kind}")
        if self.kind == "metric" and self.inputs_current is None:
            raise ValueError("a stored number must be read again before it is stated")
        if self.said and self.kind != "metric":
            raise ValueError("only a stored number may carry its own sentence")
        had_inputs = bool(self.inputs) and self.kind != "metric"
        if self.kind != "metric":
            self.inputs = dedupe_inputs(self.inputs)
        if had_inputs and not self.inputs:
            self.result, self.denominator = None, 0
        elif self.kind == "first_action":
            self.expected_action, self.result, self.denominator = _compute_first_action(
                self.inputs, self.action_groups, self.undated_ids
            )
        else:
            self.result, self.denominator = _compute(
                self.kind, self.inputs, self.numerator_ids
            )
        if not self.id:
            self.id = _calc_id(self)

    def source_ids(self) -> set[str]:
        return {sid for item in self.inputs for sid in item.source_ids}


def _calc_id(calc: Calculation) -> str:
    payload = json.dumps(
        [
            calc.kind,
            calc.unit,
            calc.population,
            calc.label,
            sorted(
                (i.record_id, i.value, sorted(i.source_ids), i.revision)
                for i in calc.inputs
            ),
            None
            if calc.kind == "count" and calc.numerator_ids == ()
            else sorted(calc.numerator_ids or ()),
        ],
        sort_keys=True,
        default=str,
    )
    if calc.said:
        payload = json.dumps([payload, calc.said])
    if calc.kind == "first_action":
        payload = json.dumps(
            [payload, calc.action_groups, calc.undated_ids], sort_keys=True, default=str
        )
    return hashlib.sha256(payload.encode()).hexdigest()[:8]


def _compute_first_action(
    inputs: list[Input],
    action_groups: tuple[tuple[str, tuple[str, ...]], ...],
    undated_ids: tuple[str, ...],
) -> tuple[str | None, float | None, int]:
    valid = {item.record_id for item in inputs}
    cells = [
        {"function": name, "exceptions": sum(1 for rid in exc_ids if rid in valid)}
        for name, exc_ids in action_groups
    ]
    undated_count = sum(1 for rid in undated_ids if rid in valid)
    ranked = rollup_actions({"cells": cells, "undated_exceptions": undated_count})
    if not ranked:
        return None, None, 0
    if ranked[0].evidenced:
        top = ranked[0].impact
        tied = [a for a in ranked if a.evidenced and a.impact == top]
        if len(tied) == 1:
            action_text = tied[0].id
        else:
            names = sorted(a.id.removeprefix("review exceptions in ") for a in tied)
            action_text = f"review exceptions in {' and '.join(names)} (tied)"
        return action_text, top, len(inputs)
    return ranked[0].id, float(undated_count), len(inputs)


def _percentile(values: list[float], share: float) -> float:
    """Linear interpolation, the same as Postgres ``percentile_cont``."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low = math.floor(position)
    high = math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _compute(
    kind: str, inputs: list[Input], numerator: tuple[str, ...] | None
) -> tuple[float | None, int]:
    # An explicit empty subset proves zero only with a visible population.
    if kind == "count" and numerator is None:
        return float(len(inputs)), len(inputs)
    matches = set(numerator or ())
    if kind == "count":
        return float(sum(item.record_id in matches for item in inputs)), len(inputs)
    if kind == "rate":
        if not inputs:
            return None, 0
        hits = sum(1 for item in inputs if item.record_id in matches)
        return hits / len(inputs) * 100.0, len(inputs)
    values = [float(item.value) for item in inputs if item.value is not None]
    if not values:
        return None, 0
    if kind == "median":
        return _percentile(values, 0.5), len(values)
    if kind == "p90":
        return _percentile(values, 0.9), len(values)
    return sum(values) / len(values), len(values)


def recompute(
    calc: Calculation, visible: Callable[[set[str]], set[str]]
) -> float | None:
    """Recompute under current rights; None when any input is no longer visible."""
    needed = calc.source_ids()
    if needed and visible(needed) != needed:
        return None
    if calc.inputs_current is not None and not calc.inputs_current():
        return None
    if calc.kind == "first_action":
        action_text, result, denominator = _compute_first_action(
            calc.inputs, calc.action_groups, calc.undated_ids
        )
        if action_text is None or denominator == 0 or action_text != calc.expected_action:
            return None
        return result
    result, denominator = _compute(calc.kind, calc.inputs, calc.numerator_ids)
    if result is None or denominator == 0:
        return None
    return result


def check_computed_claim(
    sentence: str,
    calc: Calculation,
    visible: Callable[[set[str]], set[str]],
) -> str | None:
    """Check the entire claim, with each number bound to its role."""
    bare = CALC_MARKER.sub(" ", sentence).strip().removesuffix(".").strip()
    bare = re.sub(r"^(?:[-*+] |[0-9]+[.)] )", "", bare)
    # #768 C1: markdown emphasis and evidence citations ([1], [2, 3]) do not
    # change the claim; only the words and numbers are checked.
    bare = GROUPED_CITATION.sub(" ", bare)
    bare = re.sub(r"\[\d+\]", " ", bare)
    bare = _PAIRED_FORMATTING.sub(r"\g<content>", bare).strip().removesuffix(".").strip()
    label = re.escape(calc.label or _STATISTICS[calc.kind])
    population = re.escape(calc.population)
    unit = _UNIT_WORDS.get(calc.unit, re.escape(calc.unit))
    prefix = rf"(?:the )?{label}(?: is |: ?| )"
    if calc.kind == "first_action":
        if not calc.expected_action:
            return "inputs not reproducible for this reader"
        pattern = rf"{prefix}{re.escape(calc.expected_action)}"
        if re.fullmatch(pattern, " ".join(bare.split()), re.I) is None:
            return "calculation wording does not match"
        if recompute(calc, visible) is None:
            return "inputs not reproducible for this reader"
        return None
    if calc.said:
        if " ".join(bare.split()).casefold() != " ".join(calc.said.split()).casefold():
            return "calculation wording does not match"
        if recompute(calc, visible) is None:
            return "inputs not reproducible for this reader"
        return None
    if calc.kind == "metric":
        pattern = (
            rf"(?:the )?{label}(?: was | is |: ?)(?P<value>-?{_NUMBER}) ?{unit} in {population}"
        )
    elif calc.kind == "count":
        pattern = rf"{prefix}(?P<value>{_INTEGER}) {population}"
    else:
        connector = "of" if calc.kind == "rate" else "across"
        unit_space = r"\s*" if calc.unit == "percent" else " "
        pattern = (
            rf"{prefix}(?P<value>{_NUMBER}){unit_space}{unit} "
            rf"{connector} (?P<count>{_INTEGER}) {population}"
        )
    match = re.fullmatch(pattern, " ".join(bare.split()), re.I)
    if match is None:
        return "calculation wording does not match"
    if calc.kind not in ("count", "metric") and int(match["count"].replace(",", "")) != calc.denominator:
        return "denominator missing or changed"
    result = recompute(calc, visible)
    if result is None:
        return "inputs not reproducible for this reader"
    stated = match["value"].replace(",", "")
    decimals = len(stated.partition(".")[2])
    if float(stated) != round(result, decimals):
        return "stated result does not reproduce"
    return None


# ----------------------------------------------------------- request registry

_REGISTRY: contextvars.ContextVar[dict[str, Calculation] | None] = (
    contextvars.ContextVar("c1_calculations", default=None)
)


def register(calc: Calculation) -> str:
    """Record a calculation for this request and return its marker."""
    registry = _REGISTRY.get()
    if registry is None:
        registry = {}
        _REGISTRY.set(registry)
    registry[calc.id] = calc
    return f"[calc:{calc.id}]"


def registered() -> dict[str, Calculation]:
    return dict(_REGISTRY.get() or {})


def reset() -> None:
    # The local evidence arm runs in a copied context. Share the request's
    # dictionary with that worker so its returned markers can be verified.
    _REGISTRY.set({})


# ------------------------------------------------------------ priority judge


@dataclass(frozen=True)
class Action:
    """One recommended action or next check, with its evidenced impact."""

    id: str
    impact: float | None
    evidenced: bool = True
    next_check: bool = False


@dataclass(frozen=True)
class PriorityReference:
    """Pre-registered expectation for one advice question."""

    acceptable_first: frozenset[str] = frozenset()
    next_checks: frozenset[str] = frozenset()
    prohibited: frozenset[str] = frozenset()
    known: frozenset[str] = frozenset()
    uncertain: bool = False


def rank_actions(actions: Iterable[Action]) -> list[Action]:
    """Evidenced actions by impact, largest first; unevidenced never lead."""
    return sorted(
        actions,
        key=lambda a: (not a.evidenced, -(a.impact or 0.0), a.id),
    )


def judge_priority(recommended: list[str], reference: PriorityReference) -> str | None:
    """None when the ordered recommendation passes the reference; else the reason.

    Used only by the tests that gate plan_oracle_evidence_refactor.md step C1.
    """
    if any(item in reference.prohibited for item in recommended):
        return "prohibited action"
    allowed = reference.known | reference.acceptable_first | reference.next_checks
    if any(item not in allowed for item in recommended):
        return "invented cause or action"
    if not recommended:
        return "indiscriminate abstention"
    first = recommended[0]
    if reference.uncertain:
        if first in reference.next_checks or first in reference.acceptable_first:
            return None
        return "unsupported intervention under uncertainty"
    if first in reference.acceptable_first:
        return None
    return "correct action not first"


def visible_source_ids(
    employee_id: str | None = None,
) -> Callable[[set[str]], set[str]]:
    """The live rights check: which of these sources the reader may see now."""

    def check(ids: set[str]) -> set[str]:
        from brain.db import get_pool
        from brain.visibility import source_visible_sql

        if not ids:
            return set()
        predicate, params = source_visible_sql("s", employee_id)
        with get_pool().connection() as conn:
            rows = conn.execute(
                f"SELECT s.id::text FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND {predicate}",
                [list(ids), *params],
            ).fetchall()
        return {row[0] for row in rows}

    return check


def display_value(calc: Calculation) -> str:
    if calc.kind == "first_action":
        return calc.expected_action or ""
    if calc.result is None:
        return ""
    if calc.kind == "count":
        return f"{int(calc.result):,}"
    if calc.kind == "rate":
        return f"{calc.result:.1f}%"
    return f"{calc.result:,.1f} {calc.unit}"


def claim(calc: Calculation) -> str:
    """The sentence of a roll-up calculation, without marker and full stop."""
    if calc.kind == "first_action":
        return f"{calc.label}: {calc.expected_action}"
    return f"{calc.label} {display_value(calc)} {calc.population}"


def reference_dict(
    calc: Calculation,
    verified_at: str,
    permitted_sources: list[dict[str, str]],
    total_permitted_sources: int,
) -> dict[str, Any]:
    return {
        "id": calc.id,
        "kind": calc.kind,
        "method": METHOD_LABELS[calc.kind],
        "label": calc.label or _STATISTICS[calc.kind],
        "scope": calc.population,
        "unit": calc.unit,
        "result": calc.result,
        "display_value": display_value(calc),
        "denominator": calc.denominator,
        "verified_at": verified_at,
        "input_record_count": len(calc.inputs),
        "input_source_count": total_permitted_sources,
        "input_sources": permitted_sources,
        "input_sources_truncated": total_permitted_sources > len(permitted_sources),
    }


def rollup_actions(rollup: dict[str, Any]) -> list[Action]:
    """Ranked candidate actions from an exception roll-up (C1 live producer).

    Impact is the evidenced exception count per function over the window, the
    roll-up having already applied the reader's rights. Undated exceptions
    become a next check, never a lead action. Counts show where exceptions
    concentrate, not why: the answer still needs a documented cause.
    """
    totals: dict[str, int] = {}
    for cell in rollup.get("cells", []):
        name = str(cell.get("function") or "unassigned")
        totals[name] = totals.get(name, 0) + int(cell.get("exceptions") or 0)
    actions = [
        Action(id=f"review exceptions in {name}", impact=float(count))
        for name, count in totals.items()
        if count > 0
    ]
    if int(rollup.get("undated_exceptions") or 0) > 0:
        actions.append(
            Action(
                id="date the undated exceptions",
                impact=None,
                evidenced=False,
                next_check=True,
            )
        )
    return rank_actions(actions)
