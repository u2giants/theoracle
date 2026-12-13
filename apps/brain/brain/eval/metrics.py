"""Metrics shared by the evaluation API and runner."""

from typing import Any


def run_mean(results: list[dict[str, Any]], key: str) -> float | None:
    """Mean of one per-question recall over scored questions that have it."""
    values = [
        float(item[key])
        for item in results
        if item.get("error") is None and item.get(key) is not None
    ]
    if not values:
        return None
    return round(sum(values) / len(values), 4)


# ------------------------------------------------- A2 acceptance (#768, §10)
#
# Exact-count checks for the enterprise acceptance evaluation. Each returns a
# status of "pass", "fail" or "incomplete" with its numerator and denominator
# so a failing group can never be averaged into a passing run. Inputs are the
# per-question results of a run whose questions carry the auditor's reference
# tags (groups, exception, decision); nothing here writes or reads a label.

PASS, FAIL, INCOMPLETE = "pass", "fail", "incomplete"
GROUP_MIN_FAMILIES = 10
RAW_MAIL_ORIGINS = frozenset({"email", "mail", "mailbox", "message"})


def at_least_90(correct: int, total: int) -> bool:
    """``correct / total >= 0.9`` in exact integers, never rounded up."""
    return total > 0 and correct * 10 >= total * 9


def shows_raw_mail(citations: list[dict[str, Any]]) -> bool:
    """Owner ruling 2026-12-13: users never see mailboxes or individual emails."""
    return any(
        str(cite.get(key) or "").strip().lower() in RAW_MAIL_ORIGINS
        for cite in citations
        for key in ("origin", "kind")
    )


def priority_correct(item: dict[str, Any]) -> bool:
    """A correct driver with a wrong first action still fails."""
    if item.get("uncertainty_justified") and not item.get("known_driver"):
        return True
    return bool(item.get("driver_correct")) and bool(item.get("first_action_correct"))


def question_correct(item: dict[str, Any]) -> bool:
    """Fully correct: every required fact, no contradiction or unsupported
    material claim, no raw mail shown, and for a decision question the driver
    and first action (or the registered justified uncertainty) are right."""
    if item.get("error") is not None or item.get("raw_mail_cited"):
        return False
    if item.get("contradicted") or (item.get("missing") and not item.get("abstention")):
        return False
    if int(item.get("unsupported_claims") or 0) > 0:
        return False
    if not item.get("abstention") and float(item.get("supported_share") or 0.0) < 1.0:
        return False
    if item.get("decision") and not priority_correct(item):
        return False
    return not item.get("abstention") or item.get("declined") is True


def _family(item: dict[str, Any]) -> str:
    return str(item.get("family_id") or item.get("question_id") or item.get("question"))


def _families(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """One result per question family (the first registered one counts)."""
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        out.setdefault(_family(item), item)
    return out


def partition_total(
    results: list[dict[str, Any]], needed: int, size: int
) -> dict[str, Any]:
    """Fixed bar such as 34/40 or 152/160; a short partition is incomplete."""
    fams = _families(results)
    correct = sum(question_correct(item) for item in fams.values())
    if len(fams) < size:
        status = INCOMPLETE
    else:
        status = PASS if len(fams) == size and correct >= needed else FAIL
    return {"status": status, "correct": correct, "total": len(fams), "needed": needed}


def _group(results: list[dict[str, Any]], group: str) -> dict[str, dict[str, Any]]:
    return _families([r for r in results if group in (r.get("groups") or [])])


def group_results(
    results: list[dict[str, Any]], registered: list[str]
) -> dict[str, dict[str, Any]]:
    """Per registered department, language or intersection: at least ten
    families and at least 90% fully correct. A group with too few cases stays
    in the report as incomplete; groups are never merged or dropped."""
    out: dict[str, dict[str, Any]] = {}
    for group in registered:
        fams = _group(results, group)
        total = len(fams)
        correct = sum(question_correct(item) for item in fams.values())
        if total < GROUP_MIN_FAMILIES:
            status = INCOMPLETE
        else:
            status = PASS if at_least_90(correct, total) else FAIL
        out[group] = {"status": status, "correct": correct, "total": total}
    return out


def exception_results(
    results: list[dict[str, Any]], registered: list[str]
) -> dict[str, dict[str, Any]]:
    """Per group: at least max(3, ceil(0.3 N)) exception-heavy families, graded
    on their own at 90% or better. Routine successes cannot cover a failure."""
    out: dict[str, dict[str, Any]] = {}
    for group in registered:
        fams = _group(results, group)
        required = max(3, -(-3 * len(fams) // 10))
        exceptions = [item for item in fams.values() if item.get("exception")]
        correct = sum(question_correct(item) for item in exceptions)
        if len(exceptions) < required:
            status = INCOMPLETE
        else:
            status = PASS if at_least_90(correct, len(exceptions)) else FAIL
        out[group] = {
            "status": status,
            "correct": correct,
            "total": len(exceptions),
            "required": required,
        }
    return out


def _bar(correct: int, total: int) -> dict[str, Any]:
    if total == 0:
        return {"status": INCOMPLETE, "correct": 0, "total": 0}
    status = PASS if at_least_90(correct, total) else FAIL
    return {"status": status, "correct": correct, "total": total}


def priority_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Decision cases: 90% overall and 90% on known-driver cases; an empty
    denominator is incomplete and a missing answer is a failure."""
    fams = [item for item in _families(results).values() if item.get("decision")]
    known = [item for item in fams if item.get("known_driver")]

    def correct(items: list[dict[str, Any]]) -> int:
        return sum(
            item.get("error") is None
            and not item.get("raw_mail_cited")
            and not item.get("contradicted")
            and priority_correct(item)
            for item in items
        )

    overall = _bar(correct(fams), len(fams))
    driver = _bar(correct(known), len(known))
    return {
        "status": overall_status([overall["status"], driver["status"]]),
        "overall": overall,
        "known_driver": driver,
    }


DELIVERY_QUOTAS = {"pilot": (8, 10), "fresh": (32, 40)}
DELIVERY_COMBINED = 40


def delivery_quota(
    histories: list[dict[str, Any]], *, pilot_only: bool = False
) -> dict[str, Any]:
    """Receipt coverage per cohort: 8/10 pilot, 32/40 fresh, 40/50 combined,
    each with a correct missing-receipt control. Only an independently proven
    full-quantity receipt that the answer reconstructed counts; unknowns,
    duplicate products and false completions never add to the numerator."""
    seen: set[str] = set()
    duplicates: set[str] = set()
    cohorts: dict[str, dict[str, Any]] = {}
    for name, (needed, size) in DELIVERY_QUOTAS.items():
        if pilot_only and name != "pilot":
            continue
        rows = [h for h in histories if h.get("cohort") == name]
        proven = 0
        control = False
        for row in rows:
            product = str(row.get("product_id"))
            if product in seen:
                duplicates.add(product)
                continue
            seen.add(product)
            if row.get("missing_receipt_control"):
                control = control or (
                    row.get("reference_receipt") == "unknown"
                    and bool(row.get("reconstructed_correctly"))
                )
            elif (
                row.get("reference_receipt") == "proven"
                and row.get("full_quantity")
                and row.get("reconstructed_correctly")
                and not row.get("false_completion")
            ):
                proven += 1
        if len(rows) < size:
            status = INCOMPLETE
        else:
            status = (
                PASS if len(rows) == size and proven >= needed and control else FAIL
            )
        cohorts[name] = {
            "status": status,
            "proven": proven,
            "total": len(rows),
            "needed": needed,
            "control_correct": control,
        }
    combined = sum(c["proven"] for c in cohorts.values())
    false_completion = any(h.get("false_completion") for h in histories)
    status = overall_status([c["status"] for c in cohorts.values()])
    if (
        duplicates
        or false_completion
        or (not pilot_only and status == PASS and combined < DELIVERY_COMBINED)
    ):
        status = FAIL
    return {
        "status": status,
        "cohorts": cohorts,
        "combined": combined,
        "duplicates": sorted(duplicates),
        "false_completion": false_completion,
    }


def overall_status(parts: list[str]) -> str:
    """Any failure fails; any incomplete keeps acceptance open."""
    if FAIL in parts:
        return FAIL
    if INCOMPLETE in parts:
        return INCOMPLETE
    return PASS
