"""#768 Task C: the item journey is built from stored flows; gaps are named."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from brain import item_journey
from brain.item_journey import STAGES, _stage_rows, build_journey, is_journey_question


class _Conn:
    def __init__(self, hits: dict[str, list[tuple]], designflow: list[tuple] | None = None):
        self.hits = hits
        self.designflow = designflow or []

    def execute(self, _sql, params):
        if not isinstance(params, dict):  # DesignFlow stage-source lookup
            rows = self.designflow
            return type("R", (), {"fetchall": lambda self: rows})()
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
    assert not any("DesignFlow" in g for g in journey["gaps"])
    assert any("Licensor" in g for g in journey["gaps"])


def test_designflow_records_cited_first_for_design_and_licensing(monkeypatch):
    design = next(s for s in STAGES if s.key == "design")
    conn = _Conn(
        {design.pattern: [("f1", "Creative Design Process", 1, ["s1"], ["Designer"])]},
        designflow=[("design", "df-design"), ("licensor_concept", "df-concept")],
    )
    stages = {s["key"]: s for s in build_journey(conn)["stages"]}
    assert stages["design"]["source_ids"] == ["df-design", "s1"]
    # A stage with no described flow still has evidence from DesignFlow records.
    assert stages["licensor_concept"]["evidence"] == "found"
    assert stages["licensor_concept"]["source_ids"] == ["df-concept"]
    assert stages["licensor_sample"]["evidence"] == "missing"
    monkeypatch.setattr(
        item_journey, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(conn))
    )
    lines, evidence = item_journey.journey_items()
    assert evidence[2]["text"] == lines[2].removeprefix("- ").rsplit(" (sources: ", 1)[0]
    assert lines[2].endswith("(sources: df-design, s1)")


def test_journey_items_preserve_source_order_and_citation_alignment(monkeypatch):
    design = next(s for s in STAGES if s.key == "design")
    source_ids = [f"s{i}" for i in range(10)]
    conn = _Conn({
        design.pattern: [
            ("f1", "Creative Design Process", 6, source_ids[:6], ["Designer"]),
            ("f2", "Artwork review", 5, [source_ids[2], *source_ids[6:]], None),
        ],
    })
    monkeypatch.setattr(
        item_journey, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(conn))
    )

    assert build_journey()["stages"][1]["source_count"] == 10
    lines, evidence = item_journey.journey_items()
    assert len(lines) == len(evidence) == len(STAGES) + 2
    assert lines[0].startswith("## Item journey:")
    assert lines[-1].startswith("MISSING EVIDENCE:")
    (design_evidence,) = [item for item in evidence if item is not None]
    assert evidence[2] == design_evidence
    assert design_evidence["source_ids"] == source_ids[:8]
    assert "Creative Design Process; Artwork review" in design_evidence["text"]
    assert lines[2] == f"- {design_evidence['text']} (sources: {', '.join(source_ids[:8])})"
    assert "NO EVIDENCE" in lines[1]


@pytest.fixture
def journey_source(db):
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', 'Order instructions', 'test/item-journey', %s, 0) "
        "RETURNING id::text",
        ("0" * 64,),
    ).fetchone()[0]
    entities = dict(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Process', 'Order intake'), ('Role', 'Buyer'), ('Person', 'Alex') "
            "RETURNING entity_type, id"
        ).fetchall()
    )
    for title, state in [
        ("Review PO", "active"),
        ("Order intake", "provisional"),
        ("Review PO archived", "deprecated"),
        ("Review PO replaced", "superseded"),
        ("Review XPO2", "active"),
    ]:
        flow_id = db.execute(
            "INSERT INTO cmap.process_flow (process_entity_id, title, lifecycle_state, sources) "
            "VALUES (%s, %s, %s, %s::uuid[]) RETURNING id",
            (entities["Process"], title, state, [source_id] if title == "Review PO" else []),
        ).fetchone()[0]
        if title == "Order intake":
            db.execute(
                "INSERT INTO cmap.flow_step "
                "(flow_id, ordinal, output, performer_entity_id, performer_role_entity_id) "
                "VALUES (%s, 1, 'Send (po) to factory', %s, %s)",
                (flow_id, entities["Person"], entities["Role"]),
            )
    db.commit()
    return source_id


def test_stage_query_filters_and_joins_flows(db, journey_source):
    purchase_order = next(stage for stage in STAGES if stage.key == "purchase_order")
    assert [row[1:] for row in _stage_rows(db, purchase_order)] == [
        ("Review PO", 1, [journey_source], None),
        ("Order intake", 0, None, ["Buyer"]),
    ]


def test_item_journey_endpoint_requires_employee_and_returns_journey(
    client, user_headers, journey_source
):
    assert client.get("/item-journey").status_code == 401
    assert client.get(
        "/item-journey", headers={"x-brain-token": user_headers["x-brain-token"]}
    ).status_code == 401

    response = client.get("/item-journey", headers=user_headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["title"] == item_journey.JOURNEY_TITLE
    assert payload["stage_total"] == len(payload["stages"]) == len(STAGES)
    order_stage = next(stage for stage in payload["stages"] if stage["key"] == "purchase_order")
    assert order_stage["source_ids"] == [journey_source]
    assert order_stage["roles"] == ["Buyer"]
    assert [flow["title"] for flow in order_stage["flows"]] == ["Review PO", "Order intake"]


@pytest.mark.parametrize("mode", ["local", "global"])
def test_journey_answer_includes_and_cites_stage(monkeypatch, journey_source, mode):
    from brain.answer import answer as answer_mod

    def ask(prompt, _settings, _usage):
        assert item_journey.JOURNEY_TITLE in prompt
        assert f"Review PO; Order intake (sources: {journey_source})" in prompt
        finding = next(
            line.removeprefix("- ").rsplit(" (sources: ", 1)[0]
            for line in prompt.splitlines()
            if f"Review PO; Order intake (sources: {journey_source})" in line
        )
        return {
            "answer_md": "The buyer handles the purchase order. [1]",
            "citations": [{"source_id": journey_source, "finding": finding}],
        }

    monkeypatch.setattr(answer_mod, "_ask", ask)
    monkeypatch.setattr(
        answer_mod, "_run_checks", lambda planned, _: ({index: "supported" for index, *_ in planned}, 0)
    )
    monkeypatch.setattr(
        answer_mod, "embed_texts", lambda _texts, settings, _usage: [[1.0] * settings.brain_embed_dims]
    )
    if mode == "local":
        monkeypatch.setattr(answer_mod, "_graph_context", lambda *_: ([], []))

    result = answer_mod.answer_question("How does an item go from idea to customer?", mode=mode)
    assert result["mode_used"] == mode
    (citation,) = result["citations"]
    assert citation["source_id"] == journey_source
    assert "Customer purchase order — done by: Buyer" in citation["quote"]


def test_uncited_designflow_stage_records_are_added(monkeypatch):
    from brain.answer import answer as answer_mod

    design = "00000000-0000-4000-8000-000000000001"
    concept = "00000000-0000-4000-8000-000000000002"
    retracted = "00000000-0000-4000-8000-000000000003"
    missing = "00000000-0000-4000-8000-000000000004"
    titles = {design: "Stored design title", concept: "Stored concept title"}
    checked = []

    def execute(sql, params):
        if "ANY(%s::uuid[])" in sql:
            source_ids = params[0]
            checked.extend(source_ids)
            rows = [(sid, titles[sid]) for sid in source_ids if sid in titles]
            return SimpleNamespace(fetchall=lambda: rows)
        assert "retracted_at IS NULL" in sql
        (source_id,) = params
        checked.append(source_id)
        row = (titles[source_id],) if source_id in titles else None
        return SimpleNamespace(fetchone=lambda: row)

    conn = SimpleNamespace(execute=execute)
    monkeypatch.setattr(
        answer_mod, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(conn))
    )
    concept_line = f"- Concept line (sources: {concept})"
    concept_item = {
        "text": concept_line,
        "source_ids": [concept],
        "designflow_source_id": concept,
        "stage_name": "Licensor concept approval",
    }
    evidence = [
        {"text": "Design line", "source_ids": [design], "designflow_source_id": design,
         "stage_name": "Design and artwork"},
        concept_item,
        concept_item,
        {"text": "Old line", "source_ids": [retracted], "designflow_source_id": retracted,
         "stage_name": "Retracted stage"},
        {"text": "Missing line", "source_ids": [missing], "designflow_source_id": missing,
         "stage_name": "Missing stage"},
        {"designflow_source_id": "incomplete stage"},
    ]
    md, cites = answer_mod._finalize_local(
        "Dropped [1]. Design [2].",
        [{"chunk_id": "invalid", "source_id": design}, {"source_id": design}],
        [],
        evidence,
    )
    assert [c["source_id"] for c in cites] == [design, concept]
    assert checked == [design, concept, retracted, missing]
    assert cites[1]["title"] == "Stored concept title"
    assert cites[1]["quote"] == concept_line
    assert md.startswith("Dropped. (uncited) Design. [1]")
    assert md.endswith("DesignFlow PLM records: Licensor concept approval [2].")

    def check_support(planned, _settings):
        assert [quotes for _, _, quotes in planned] == [
            ["[Source: Stored design title]\nDesign line"],
            [f"[Source: Stored concept title]\n{concept_line}"],
            ["[Source: Stored design title]\nDesign line"],  # the uncited one beside it
        ]
        return {planned[0][0]: "supported", planned[1][0]: None, planned[2][0]: "not"}, 0

    monkeypatch.setattr(answer_mod, "_run_checks", check_support)
    monkeypatch.setattr(answer_mod, "withheld_texts", lambda *_: ([], set()))
    result = answer_mod._verify_support({"answer_md": md, "citations": cites}, None, {})
    assert result["answer_md"] == "Design. [1]"
    assert [item["source_id"] for item in result["citations"]] == [design]
    assert any("Licensor concept approval" in topic for topic in result["unknowns"])
    assert result["supported_share"] == 1.0


def test_item_trace_answer_includes_delivery_evidence(monkeypatch):
    monkeypatch.setattr(
        item_journey, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(None))
    )
    trace = {
        "steps_total": 0,
        "records": {"order_lines": ["SO1:1"]},
        "handoffs": [],
        "delivery_status": "pod_received",
        "delivery_basis": "Coldlion bills only after proof of delivery arrives.",
        "delivery_source_ids": ["invoice-source"],
        "missing_evidence": [],
    }

    lines, evidence = item_journey._item_trace_items(["ITEM1"], lambda *_: trace)

    text = "Delivery status: proof of delivery received. " + trace["delivery_basis"]
    assert lines[1] == f"- {text} (sources: invoice-source)"
    assert evidence[1] == {"text": text, "source_ids": ["invoice-source"]}
    assert len(lines) == len(evidence)
