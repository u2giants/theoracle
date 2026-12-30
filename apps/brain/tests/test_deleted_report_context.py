"""Deleted mail can be revealed by a question and answer together (#2986)."""

import json
from typing import Any
from unittest.mock import Mock

import pytest

from brain.intake import private_reports

ONLY = "The buyer refused the blue sample."
STAYS = "Order 4471 ships Friday."


def test_deleted_fact_revealed_only_by_lines_together(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = ["Which sample did the buyer refuse?", "The blue one.", STAYS]
    checked: list[str] = []

    def model(_cfg: Any, prompt: str) -> tuple[dict[str, Any], float]:
        if "\nREPORT LINES:\n<<<" in prompt:
            reply: dict[str, Any] = {
                "found": [
                    {"line": n, "removed": 1, "deleted": ONLY, "repeats": line}
                    for n, line in enumerate(lines, 1)
                ]
            }
        else:
            report = prompt.split("\nREPORT LINE:\n<<<\n")[1].split("\n>>>")[0]
            if "\nREMAINING LINES:\n<<<" in prompt:
                checked.append(report)
                reply = {"said": False}
            else:
                reply = {
                    "tells": all(line in report for line in lines[:2])
                    and f"[target] {STAYS}" not in report
                }
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}, 0.0

    monkeypatch.setattr(private_reports, "_model", model)
    monkeypatch.setattr(private_reports, "_cached", lambda parts, stored, ask: ask()[0])
    gone = private_reports._rests_on_deleted(Mock(), lines, [ONLY], {"": [STAYS]}, False)
    assert gone == {0, 1}
    assert checked == [
        f"[target] {lines[0]}\n[context] {lines[1]}\n[context] {STAYS}",
        f"[context] {lines[0]}\n[target] {lines[1]}\n[context] {STAYS}",
    ]
