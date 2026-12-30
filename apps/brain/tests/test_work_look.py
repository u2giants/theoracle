"""A decision model drops what is not about the work; the seat only sorts the rest."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest

from brain.config import get_settings
from brain.intake import gate, work_look


@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    """No database needed."""


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Nothing here truncates tables."""


def _thread(key: str, origin: str = "email") -> dict[str, Any]:
    items = [{"author_ref": "kim@example.com", "body_text": key, "raw": {}}]
    return {"origin": origin, "thread_key": key, "title": key, "input_digest": None, "items": items}


@pytest.fixture()
def run(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Judges threads: ``said`` is the yes/no answer per title, ``sorts`` the seat's group."""

    def go(said: dict[str, Any], sorts: str, **options: Any) -> tuple[dict[str, Any], Any, list[str]]:
        saved: dict[str, Any] = {}
        sorted_: list[str] = []

        def decide(state: str, questions: Any, **_k: Any) -> dict[str, Any]:
            assert questions is work_look.QUESTION
            title = state.split("TITLE: ")[1].split("\n")[0]
            if isinstance(said[title], Exception):
                raise said[title]
            return {"answers": {"q": {"probabilities": {"yes": said[title]}}}}

        def seat(cid: str, prompt: str, *_a: Any, **_k: Any) -> tuple[str, dict[str, Any]]:
            sorted_.append(prompt)
            return cid, {**work_look.no_answer(0.0), "category": sorts, "reason": "seat"}

        def save(_c: Any, cand: Any, verdict: str, tier: str, scores: Any, *a: Any) -> None:
            saved[cand["thread_key"]] = (verdict, tier, scores.get("about_work"), a[2])

        monkeypatch.setattr(gate, "stage_model", lambda *_a: "chat/seat")
        monkeypatch.setattr(gate, "is_decision_model", lambda *_a: False)
        monkeypatch.setattr(gate, "_load_gate_candidates", lambda *_a, **_k: [_thread(t) for t in said])
        monkeypatch.setattr(gate, "build_gate_prompt", lambda header, _s: str(header["title"]))
        monkeypatch.setattr(gate, "_gate_sync_one", seat)
        monkeypatch.setattr(gate, "_save_verdict", save)
        monkeypatch.setattr(work_look, "decisions_available", lambda _s: True)
        monkeypatch.setattr(work_look, "decision_model", lambda _s: options.get("model", "liquid/d1.3-ultra"))
        monkeypatch.setattr(work_look, "post_decision", decide)
        stats = gate.gate_pending_threads(Mock(), get_settings())
        return saved, stats, sorted_

    return go


def test_only_a_clear_no_is_dropped_and_the_seat_never_sees_it(run: Any) -> None:
    saved, stats, sorted_ = run({"news": 0.0999, "order": 0.1}, "knowledge")
    assert saved["news"] == ("dropped", "drop_irrelevant_internal", 0.0999, "liquid/d1.3-ultra")
    assert saved["order"] == ("kept", "knowledge", 0.1, "chat/seat")
    assert sorted_ == ["order"] and (stats["kept"], stats["dropped"]) == (1, 1)


@pytest.mark.parametrize("group", ["drop_marketing_auto", "drop_irrelevant_internal"])
def test_the_seat_no_longer_drops(run: Any, group: str) -> None:
    saved, _, _ = run({"file name": 0.4}, group)
    assert saved["file name"][:2] == ("kept", "transactional_routine")


@pytest.mark.parametrize("bad", [RuntimeError("down"), None, True, 7])
def test_a_failed_question_leaves_the_thread_waiting(run: Any, bad: Any) -> None:
    saved, stats, sorted_ = run({"lost": bad, "order": 0.9}, "transactional_routine")
    assert list(saved) == ["order"] and sorted_ == ["order"] and stats["errors"] == 1


def test_an_untested_decision_model_leaves_the_seat_to_decide(run: Any) -> None:
    saved, _, _ = run({"news": 0.0}, "drop_marketing_auto", model="other/model")
    assert saved["news"] == ("dropped", "drop_marketing_auto", None, "chat/seat")


def test_a_clickup_task_with_fields_is_always_kept() -> None:
    task = {"origin": "clickup", "has_structured_fields": True}
    assert not work_look.dropped(0.0, task)
    assert work_look.dropped(0.0, task | {"has_structured_fields": False})
