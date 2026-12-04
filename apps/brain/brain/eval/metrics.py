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
