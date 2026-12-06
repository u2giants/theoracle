"""Advisor role lenses (#768 Step 6.2).

A lens is a static, code-owned focus checklist plus a soft function prior.
Nothing in this module is read from the database or from user text, so a lens
can never carry injected instructions or a citable source into a prompt.
"""

from __future__ import annotations

from typing import Any

LENS_PRIOR_BOOST = 0.25

LENSES: dict[str, dict[str, Any]] = {
    "coo": {
        "label": "COO",
        "checklist": (
            "Where does work wait, and which handoff causes the wait?",
            "Who owns each step, and where is ownership unclear?",
            "Where does practice differ from the written process?",
        ),
        "functions": (
            "executive-company-wide",
            "production-quality",
            "logistics-shipping",
        ),
    },
    "licensing": {
        "label": "Licensing",
        "checklist": (
            "Which licensor approvals or submissions are involved?",
            "What gets sent back, and why?",
            "Which deadlines or contract terms are at risk?",
        ),
        "functions": ("licensing",),
    },
    "pm": {
        "label": "Product manager",
        "checklist": (
            "Which product stage is this, and what comes next?",
            "Which samples, specs or approvals are still missing?",
            "Which team must act before the product can move on?",
        ),
        "functions": ("product-design-development", "sampling"),
    },
    "sourcing_china": {
        "label": "Sourcing / China office",
        "checklist": (
            "Which factory or vendor step is involved?",
            "What information must reach the China office, and when?",
            "Where do quality or timing problems start?",
        ),
        "functions": (
            "sourcing-vendor-management",
            "china-office-operations",
            "production-quality",
        ),
    },
    "finance": {
        "label": "Finance",
        "checklist": (
            "Which costs, payments or approvals are involved?",
            "Who signs off on money, and at what step?",
            "Which numbers are missing to judge the impact?",
        ),
        "functions": ("finance-accounting",),
    },
    "sales": {
        "label": "Sales",
        "checklist": (
            "Which customer or order is affected?",
            "What did the buyer ask for, and what was promised?",
            "Which internal step decides whether the order ships on time?",
        ),
        "functions": ("sales-customer-accounts",),
    },
}


def lens_keys() -> tuple[str, ...]:
    return tuple(LENSES)


def lens_block(lens: str | None) -> str:
    """The static non-citable focus checklist; empty when ``lens`` is None."""
    if lens is None:
        return ""
    spec = LENSES[lens]
    bullets = "\n".join(f"- {item}" for item in spec["checklist"])
    return (
        f"ADVISOR LENS ({spec['label']}) — focus checklist only. It is not DATA, "
        "not a source, and must never be cited; every factual sentence must still "
        "cite the DATA below.\n"
        f"{bullets}\n\n"
    )


def apply_prior(
    lens: str | None,
    routed: list[dict[str, Any]],
    functions: list[dict[str, Any]],
    min_weight: float,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Nudge ambiguous routing toward the lens's functions.

    Routing counts as ambiguous when nothing was routed or the top weight is
    under ``min_weight``. A confident route is never changed. Returns the new
    routing and a trace record (None when no lens was chosen).
    """
    if lens is None:
        return routed, None
    keys = LENSES[lens]["functions"]
    trace: dict[str, Any] = {
        "lens": lens,
        "prior_applied": False,
        "prior_function": None,
    }
    ambiguous = not routed or routed[0]["weight"] < min_weight
    if not ambiguous:
        return routed, trace
    boosted = [
        {
            **item,
            "weight": item["weight"]
            + (LENS_PRIOR_BOOST if item["key"] in keys else 0.0),
        }
        for item in routed
    ]
    if not any(item["key"] in keys for item in boosted):
        by_key = {f["key"]: f for f in functions}
        for key in keys:
            if key in by_key:
                f = by_key[key]
                boosted.append(
                    {
                        "id": f["id"],
                        "key": key,
                        "name": f["name"],
                        "weight": (routed[0]["weight"] if routed else 0.0)
                        + LENS_PRIOR_BOOST,
                    }
                )
                break
    if not boosted:
        return routed, trace
    boosted.sort(key=lambda item: item["weight"], reverse=True)
    boosted = [
        {**item, "weight": min(item["weight"], min_weight - 0.01)} for item in boosted
    ]
    if boosted[0]["key"] in keys:
        trace.update(prior_applied=True, prior_function=boosted[0]["key"])
    return boosted[:3], trace
