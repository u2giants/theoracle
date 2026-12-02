"""#768 Task C: the item journey is built from stored flows; gaps are named."""

from __future__ import annotations

from brain.item_journey import STAGES, build_journey, is_journey_question


class _Conn:
    def __init__(self, hits: dict[str, list[tuple]]):
        self.hits = hits

    def execute(self, _sql, params):
        rows = self.hits.get(params["re"], [])
        return type("R", (), {"fetchall": lambda self: rows})()


def test_question_detection():
    assert is_journey_question("How does a new item go from idea to handing it over to the customer?")
    assert not is_journey_question("Who approves invoices?")


def test_stages_in_order_with_gaps():
    design = next(s for s in STAGES if s.key == "design")
    conn = _Conn({design.pattern: [("f1", "Creative Design Process", 2, ["s1", "s2"], ["Designer"])]})
    journey = build_journey(conn)
    assert [s["key"] for s in journey["stages"]] == [s.key for s in STAGES]
    found = [s for s in journey["stages"] if s["evidence"] == "found"]
    assert [s["key"] for s in found] == ["design"]
    assert found[0]["source_ids"] == ["s1", "s2"]
    assert any("Idea and concept" in g for g in journey["gaps"])
    assert any("DesignFlow" in g for g in journey["gaps"])
    assert any("Licensor" in g for g in journey["gaps"])
