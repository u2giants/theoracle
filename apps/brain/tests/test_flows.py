"""Whole-document process pass (repair plan E2).

The gate runs the frozen fixture corpus through the real pipeline (flat →
relations → resolve, every model call replayed), then the process pass on
recorded-shaped responses. No test calls a real model. The grounding contract
is what these tests guard: every stored step cites an existing relation or
mention, an ungrounded step is dropped and logged, cross-source merge records
its disagreements as D3 contradictions, and a flowchart image yields a flow
whose order follows the diagram.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import (
    fake_embeddings,
    fake_relations,
    fake_scaledown,
    fake_vision,
)
from psycopg.types.json import Json
from test_flat import PDF_FIXTURE, TRANSCRIPT_FIXTURE, _seed_fixture
from test_resolve import _fake as _fake_resolve

from brain import llm
from brain import process_pass as process_pass_mod
from brain.config import get_settings
from brain.extract.flat import handle_classify_extract
from brain.extract.normalize import normalize_name
from brain.extract.relations import handle_relations
from brain.process_pass import handle_process_pass
from brain.resolve.resolve import run_resolve

FLOWCHART_FIXTURE = "licensing-approval-flowchart.png"

# The procedure fixture's steps, in execution order (test_flat).
PROCEDURE_ORDER = [
    "Design submits the concept package",
    "The Licensing Manager reviews the package",
    "The Licensing Manager submits the package to the licensor",
    "the Licensing Manager records the sign-off",
    "Design releases the artwork to QA and to the buyer",
    "The Buyer may create the purchase order",
]

# The flowchart fixture's diagram order (vision output): the decision at
# "Licensor approval?" branches to the resubmit loop (plan E2).
FLOWCHART_ORDER = [
    "Submit concept package",
    "Compliance review",
    "Licensor approval?",
    "Record sign-off (Jessica)",
    "Create PO",
]
FLOWCHART_BRANCH = "Fix package and resubmit"
FLOWCHART_DECISION_ORDINAL = 3


class FakeProcessPass:
    """Replay builder-composed process-pass responses over the prompt seam.

    The builder sees the ENTITIES and EVIDENCE inventories the prompt carried
    (keyed ``e…`` / ``r…`` / ``m…``) and returns the flow payload, so a
    response can only cite keys that really exist — or prove they get dropped.
    """

    def __init__(self, builder: Callable[[list[dict], list[dict], str], dict]) -> None:
        self.builder = builder
        self.prompts: list[str] = []

    @staticmethod
    def _inventory(prompt: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        entities: list[dict[str, Any]] = []
        evidence: list[dict[str, Any]] = []
        for chunk in prompt.split("<<<\n")[1:]:
            body = chunk.split("\n>>>", 1)[0]
            try:
                parsed = json.loads(body)
            except ValueError:
                continue
            if not isinstance(parsed, list):
                continue
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("key") or "")
                if key.startswith("e"):
                    entities.append(item)
                elif key:
                    evidence.append(item)
        return entities, evidence

    def __call__(self, messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        self.prompts.append(prompt)
        entities, evidence = self._inventory(prompt)
        payload = self.builder(entities, evidence, prompt)
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {"total_tokens": 20},
        }


def fake_process_pass(
    monkeypatch: pytest.MonkeyPatch,
    builder: Callable[[list[dict], list[dict], str], dict],
) -> FakeProcessPass:
    """Replay builder-composed responses through the process-pass HTTP seam."""
    from brain import process_pass as process_pass_mod

    fake = FakeProcessPass(builder)
    monkeypatch.setattr(process_pass_mod, "_post_chat", fake)
    return fake


def _norm(name: str, entity_type: str = "Step") -> str:
    return normalize_name(str(name), entity_type)


def _pick(entities: list[dict[str, Any]], expected: str) -> dict[str, Any]:
    """The inventory entity whose name matches ``expected`` after normalisation.

    Exact matches win over containment, so a Role "Licensing Manager" never
    shadows the Step "The Licensing Manager reviews the package".
    """
    wanted = _norm(expected)
    for item in entities:
        if _norm(str(item.get("name") or "")) == wanted:
            return item
    for item in entities:
        name = _norm(str(item.get("name") or ""))
        if wanted in name or name in wanted:
            return item
    raise AssertionError(f"no inventory entity matches {expected!r} in {entities!r}")


def _grounded_step(
    entity: dict[str, Any],
    evidence: list[dict[str, Any]],
    ordinal: int,
    **extra: Any,
) -> dict[str, Any]:
    step = {
        "ordinal": ordinal,
        "step_key": entity["key"],
        "performer_key": "",
        "system_key": "",
        "input": "",
        "output": "",
        "decision": "",
        "branch_of": 0,
        "typical_duration": "",
        "evidence": [evidence[0]["key"]] if evidence else [],
    }
    step.update(extra)
    return step


# ---------------------------------------------------------------- pipeline


def _fixture_pipeline(
    monkeypatch: pytest.MonkeyPatch, db: Any, fixtures: tuple[str, ...]
) -> dict[str, str]:
    """Flat + relations + resolve over the frozen fixtures, model calls replayed."""
    monkeypatch.setenv("BRAIN_SCALEDOWN_ENABLED", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "test-scaledown-key")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    fake_embeddings(monkeypatch)
    fake_scaledown(monkeypatch, "transcript.json", "pdf.json", "flowchart.json")
    fake_relations(monkeypatch)
    fake_vision(monkeypatch, "vision_flowchart.json")
    available = {
        "transcript": (TRANSCRIPT_FIXTURE, "transcript"),
        "pdf": (PDF_FIXTURE, "pdf"),
        "flowchart": (FLOWCHART_FIXTURE, "image"),
    }
    ids = {
        name: _seed_fixture(db, available[name][0], available[name][1])
        for name in fixtures
    }
    for source_id in ids.values():
        handle_classify_extract({"payload": {"source_id": source_id}})
        handle_relations({"payload": {"source_id": source_id}})
    _fake_resolve(monkeypatch)
    run_resolve()
    return ids


def _flow_rows(db: Any) -> list[tuple[int, str | None, str | None]]:
    rows = db.execute(
        "SELECT fs.ordinal, e.canonical_name, fs.branch_of "
        "FROM cmap.flow_step fs "
        "JOIN cmap.process_flow pf ON pf.id = fs.flow_id "
        "LEFT JOIN cmap.entity e ON e.id = fs.step_entity_id "
        "ORDER BY fs.ordinal",
        (),
    ).fetchall()
    return [(int(ordinal), name, branch_of) for ordinal, name, branch_of in rows]


def _assert_evidence_grounded(db: Any) -> None:
    """Every step's citations resolve to a real relation or mention (locked)."""
    rows = db.execute("SELECT evidence_relation_ids FROM cmap.flow_step", ()).fetchall()
    assert rows, "the flow has steps"
    for (evidence_ids,) in rows:
        assert evidence_ids, "every step cites evidence"
        for ref_id in evidence_ids:
            found = db.execute(
                "SELECT 1 FROM cmap.relation WHERE id = %s "
                "UNION ALL SELECT 1 FROM cmap.mention WHERE id = %s",
                (str(ref_id), str(ref_id)),
            ).fetchone()
            assert found is not None, f"evidence {ref_id} is not a relation or mention"


# ------------------------------------------------------------- direct seeds


def _seed_flow_source(
    db: Any,
    tag: str,
    process_name: str,
    step_names: list[str],
    entity_ids: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Direct-seed one flow-bearing source with entities and one relation.

    ``entity_ids`` reuses existing entities (the cross-source case: the same
    Process and Step entities mentioned in several sources). Returns the
    source id, the entity id per name and the seeded relation ids.
    """
    text = f"{process_name} procedure. " + ". ".join(step_names) + "."
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('text', %s, %s, %s, %s) RETURNING id",
        (
            f"flows {tag}",
            f"test/flows-{tag}.txt",
            f"flows-{tag}-{len(step_names)}",
            len(text),
        ),
    ).fetchone()
    source_id = str(row[0])
    chunk_id = str(
        db.execute(
            "INSERT INTO cmap.chunk "
            "(source_id, ordinal, locator, text, token_count, passage_kind) "
            "VALUES (%s, 0, %s, %s, %s, 'process') RETURNING id",
            (source_id, Json({"page": 1}), text, 10),
        ).fetchone()[0]
    )
    ids = dict(entity_ids or {})
    names = [process_name, *step_names]
    for name in names:
        if name in ids:
            continue
        entity_type = "Process" if name == process_name else "Step"
        ids[name] = str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES (%s, %s) RETURNING id",
                (entity_type, name),
            ).fetchone()[0]
        )
    mention_ids: dict[str, str] = {}
    for name in names:
        entity_type = "Process" if name == process_name else "Step"
        mention_ids[name] = str(
            db.execute(
                "INSERT INTO cmap.mention "
                "(chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (
                    chunk_id,
                    entity_type,
                    name,
                    _norm(name, entity_type),
                    text,
                    ids[name],
                ),
            ).fetchone()[0]
        )
    relation_ids = []
    if len(step_names) >= 2:
        relation_ids.append(
            str(
                db.execute(
                    "INSERT INTO cmap.relation "
                    "(chunk_id, from_mention_id, to_mention_id, rel_type, description, "
                    "stance, confidence, quote) "
                    "VALUES (%s, %s, %s, 'PRECEDES', %s, 'policy', 0.9, %s) RETURNING id",
                    (
                        chunk_id,
                        mention_ids[step_names[0]],
                        mention_ids[step_names[1]],
                        f"{step_names[0]} comes before {step_names[1]} in {tag}.",
                        text,
                    ),
                ).fetchone()[0]
            )
        )
    else:
        relation_ids.append(
            str(
                db.execute(
                    "INSERT INTO cmap.relation "
                    "(chunk_id, from_mention_id, to_mention_id, rel_type, description, "
                    "stance, confidence, quote) "
                    "VALUES (%s, %s, %s, 'PART_OF', %s, 'policy', 0.9, %s) RETURNING id",
                    (
                        chunk_id,
                        mention_ids[step_names[0]],
                        mention_ids[process_name],
                        f"{step_names[0]} is part of {process_name}.",
                        text,
                    ),
                ).fetchone()[0]
            )
        )
    db.commit()
    return {"source_id": source_id, "entity_ids": ids, "relation_ids": relation_ids}


# ------------------------------------------------------------- gate tests


def test_fixture_approval_flow_ordered(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Gate: the fixture procedure becomes one ordered, fully grounded flow.

    The model reply lists the steps with explicit ordinals but shuffled; the
    stored order must follow the ordinals — Design submits … → Buyer creates
    the purchase order — and every step must cite a real relation or mention.
    """
    ids = _fixture_pipeline(monkeypatch, db, ("transcript", "pdf", "flowchart"))

    def builder(
        entities: list[dict], evidence: list[dict], prompt: str
    ) -> dict[str, Any]:
        del prompt
        steps = [
            _grounded_step(_pick(entities, expected), evidence, ordinal)
            for ordinal, expected in enumerate(PROCEDURE_ORDER, start=1)
        ]
        return {
            "title": "Licensing approval flow",
            "trigger": "Design submits a concept package",
            "outcome": "The Buyer creates the purchase order",
            "process_key": "",
            "steps": list(reversed(steps)),
        }

    fake = fake_process_pass(monkeypatch, builder)
    handle_process_pass({"payload": {"source_id": ids["pdf"]}})
    assert len(fake.prompts) == 1

    rows = _flow_rows(db)
    stored = [_norm(str(name)) for _ordinal, name, _branch in rows]
    assert stored == [_norm(name) for name in PROCEDURE_ORDER]
    assert [ordinal for ordinal, _name, _branch in rows] == [1, 2, 3, 4, 5, 6]
    _assert_evidence_grounded(db)
    flow = db.execute(
        "SELECT title, trigger, outcome, sources FROM cmap.process_flow", ()
    ).fetchone()
    assert flow is not None
    assert str(flow[0]) == "Licensing approval flow"
    assert str(flow[1]) == "Design submits a concept package"
    assert len(flow[3]) == 1 and str(flow[3][0]) == ids["pdf"]


def test_ungrounded_step_dropped(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    """Gate: a step with no citable evidence is dropped and logged — never kept."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    seeded = _seed_flow_source(db, "ungrounded", "Artwork approval", ["Review artwork"])

    def builder(
        entities: list[dict], evidence: list[dict], prompt: str
    ) -> dict[str, Any]:
        del prompt
        process_key = _pick(entities, "Artwork approval")["key"]
        step = _pick(entities, "Review artwork")
        return {
            "title": "Artwork approval",
            "trigger": "artwork arrives",
            "outcome": "artwork approved",
            "process_key": process_key,
            "steps": [
                _grounded_step(step, evidence, 1),
                dict(_grounded_step(step, evidence, 2), evidence=["r404", "m404"]),
            ],
        }

    fake = fake_process_pass(monkeypatch, builder)
    handle_process_pass({"payload": {"source_id": seeded["source_id"]}})
    assert len(fake.prompts) == 1

    rows = _flow_rows(db)
    assert len(rows) == 1, "the ungrounded step is dropped, the grounded one kept"
    _assert_evidence_grounded(db)
    notes = db.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (seeded["source_id"],)
    ).fetchone()[0]
    assert notes["process_pass"]["drop_reasons"] == {
        "ungrounded_step": 1,
        "unknown_evidence": 2,
        "unknown_entity": 0,
    }
    assert notes["process_pass"]["steps"] == 1

    # Idempotent: the same prompt never runs the source again.
    handle_process_pass({"payload": {"source_id": seeded["source_id"]}})
    assert len(fake.prompts) == 1
    assert len(_flow_rows(db)) == 1


def test_same_stated_order_despite_reversed_model_list(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Both documents say approve before release, regardless of model ordinals."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    process_name = "Sample review"
    step_names = ["Approve artwork", "Release artwork"]
    first = _seed_flow_source(db, "merge-a", process_name, step_names)
    second = _seed_flow_source(
        db,
        "merge-b",
        process_name,
        step_names,
        entity_ids=first["entity_ids"],
    )

    def builder_for(order: list[str]) -> Callable[[list[dict], list[dict], str], dict]:
        def builder(
            entities: list[dict], evidence: list[dict], prompt: str
        ) -> dict[str, Any]:
            del prompt
            return {
                "title": process_name,
                "trigger": "a sample arrives",
                "outcome": "the sample is released",
                "process_key": _pick(entities, process_name)["key"],
                "steps": [
                    _grounded_step(_pick(entities, name), evidence, ordinal)
                    for ordinal, name in enumerate(order, start=1)
                ],
            }

        return builder

    fake_process_pass(monkeypatch, builder_for(["Approve artwork", "Release artwork"]))
    handle_process_pass({"payload": {"source_id": first["source_id"]}})
    fake_process_pass(monkeypatch, builder_for(["Release artwork", "Approve artwork"]))
    handle_process_pass({"payload": {"source_id": second["source_id"]}})

    flow = db.execute(
        "SELECT id, sources, version FROM cmap.process_flow", ()
    ).fetchone()
    assert flow is not None, "both sources land on one flow"
    assert sorted(str(value) for value in flow[1]) == sorted(
        [first["source_id"], second["source_id"]]
    )
    assert int(flow[2]) >= 2, "the merge bumps the flow version"

    rows = _flow_rows(db)
    assert [_norm(str(name)) for _o, name, _b in rows] == [
        _norm(name) for name in step_names
    ], "the merged order keeps the stored account"

    conflicts = db.execute(
        "SELECT kind, summary, status FROM cmap.contradiction", ()
    ).fetchall()
    assert conflicts == []


def test_flowchart_image_yields_flow(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    """Gate: a flowchart image source yields a flow ordered like the diagram."""
    ids = _fixture_pipeline(monkeypatch, db, ("flowchart",))

    def builder(
        entities: list[dict], evidence: list[dict], prompt: str
    ) -> dict[str, Any]:
        del prompt
        steps = [
            _grounded_step(
                _pick(entities, expected),
                evidence,
                ordinal,
                **(
                    {"decision": "Does the licensor approve the package?"}
                    if expected == FLOWCHART_ORDER[2]
                    else {}
                ),
            )
            for ordinal, expected in enumerate(FLOWCHART_ORDER, start=1)
        ]
        branch = _grounded_step(
            _pick(entities, FLOWCHART_BRANCH),
            evidence,
            len(steps) + 1,
            branch_of=FLOWCHART_DECISION_ORDINAL,
            decision="",
        )
        return {
            "title": "Licensing approval flow",
            "trigger": "a concept package is submitted",
            "outcome": "a purchase order is created",
            "process_key": _pick(entities, "Licensing approval flow")["key"],
            "steps": steps + [branch],
        }

    fake = fake_process_pass(monkeypatch, builder)
    handle_process_pass({"payload": {"source_id": ids["flowchart"]}})
    assert len(fake.prompts) == 1

    rows = _flow_rows(db)
    assert [_norm(str(name)) for _o, name, _b in rows] == [
        _norm(name) for name in [*FLOWCHART_ORDER, FLOWCHART_BRANCH]
    ], "the flow follows the diagram's edge order, branch last"
    assert rows[-1][2] == FLOWCHART_DECISION_ORDINAL, (
        "the resubmit loop is a branch of the decision step"
    )
    _assert_evidence_grounded(db)
    marker = db.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (ids["flowchart"],)
    ).fetchone()[0]["process_pass"]
    assert marker["status"] == "done"
    assert marker["drop_reasons"]["ungrounded_step"] == 0


# ------------------------------------------- bounded JSON repair seam (#592)


class _Reply:
    """One canned chat-completions HTTP reply."""

    def __init__(self, content: str, status_code: int = 200) -> None:
        self.status_code = status_code
        self.text = content
        self._content = content

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def test_process_pass_repairs_non_json_reply_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#592: a prose reply from the process seat is re-asked once, then parses.

    The seat's model id comes from the seat (patched here to a fixture id);
    one malformed reply must not burn a whole job attempt.
    """
    monkeypatch.setattr(
        process_pass_mod, "stage_model", lambda settings, stage: "test/frontier-model"
    )
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Reply:
        seen.append(kw["json"])
        if len(seen) == 1:
            return _Reply("Happy to help! Here is a summary of the flow in prose.")
        return _Reply(json.dumps({"title": "Licensing approval flow", "steps": []}))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    settings = get_settings().model_copy(update={"straitly_api_key": "k"})
    body = process_pass_mod._post_chat(
        [{"role": "user", "content": "extract the flow"}], settings
    )
    payload = process_pass_mod.parse_process_json(
        process_pass_mod.message_content(body)
    )
    assert payload["title"] == "Licensing approval flow"
    assert len(seen) == 2, "exactly one repair re-ask"
    assert seen[1]["messages"][-1]["role"] == "user"
    assert "ONLY the JSON object" in seen[1]["messages"][-1]["content"]
    assert seen[1]["max_tokens"] == process_pass_mod.MAX_TOKENS * 2


def test_process_pass_persistent_non_json_fails_naming_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#592: a persistently non-JSON reply fails with a provider-bearing error."""
    monkeypatch.setattr(
        process_pass_mod, "stage_model", lambda settings, stage: "test/frontier-model"
    )
    calls: list[int] = []

    def fake_post(url: str, **kw: Any) -> _Reply:
        calls.append(1)
        return _Reply("I would rather explain the process in prose.")

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    settings = get_settings().model_copy(update={"straitly_api_key": "k"})
    with pytest.raises(
        process_pass_mod.ProcessPassError,
        match=r"provider straitly, model 'test/frontier-model'",
    ):
        process_pass_mod._post_chat(
            [{"role": "user", "content": "extract the flow"}], settings
        )
    assert len(calls) == 2, "bounded: first call plus one repair re-ask"


def test_only_a_statement_about_it_can_disagree() -> None:
    """Two documents that merely mention the same steps do not disagree on their order."""
    row = {"ordinal": 1, "step_entity_id": "s1", "system_entity_id": "x", "performer_entity_id": "p"}
    stored = [
        {**row, "evidence_relation_ids": ["about", "order-a", "uses-a", "does-a"]},
        {"ordinal": 2, "step_entity_id": "s2", "evidence_relation_ids": ["about", "order-a"]},
    ]
    empty = {"input": "", "output": "", "decision": "", "branch_of": None, "typical_duration": ""}
    new = [
        process_pass_mod.FlowStepDraft(
            ordinal=1, model_ordinal=1, step_entity_id="s2", performer_entity_id=None,
            system_entity_id=None, evidence_ids=["order-b"], **empty,
        ),
        process_pass_mod.FlowStepDraft(
            ordinal=2, model_ordinal=2, step_entity_id="s1", performer_entity_id="q",
            system_entity_id="y", evidence_ids=["order-b", "uses-b", "does-b"], **empty,
        ),
    ]
    says = {
        "about": ("APPLIES_TO", "s1", "s2"),
        "order-a": ("PRECEDES", "s1", "s2"),
        "order-b": ("HANDS_OFF_TO", "s2", "s1"),
        "uses-a": ("USES", "s1", "x"),
        "uses-b": ("USES", "s1", "y"),
        "does-a": ("PERFORMS", "p", "s1"),
        "does-b": ("PERFORMS", "q", "s1"),
    }
    _, found = process_pass_mod._merge_steps(stored, new, {}, says)
    assert [(c.relation_a, c.relation_b) for c in found] == [
        ("order-a", "order-b"), ("does-a", "does-b"), ("uses-a", "uses-b"),
    ]
    for order, performer, system in (
        (("s1", "s2"), ("p", "s1"), ("s1", "x")),  # same claims
        (("s2", "s3"), ("q", "s3"), ("s3", "y")),  # different steps
        (("s3", "s1"), ("s1", "q"), ("y", "s1")),  # wrong endpoints
    ):
        other = {
            **says,
            "order-b": ("PRECEDES", *order),
            "does-b": ("PERFORMS", *performer),
            "uses-b": ("USES", *system),
        }
        assert process_pass_mod._merge_steps(stored, new, {}, other)[1] == []
    unrelated = {key: ("APPLIES_TO", a, b) for key, (_, a, b) in says.items()}
    assert process_pass_mod._merge_steps(stored, new, {}, unrelated)[1] == []

    stored[0]["performer_role_entity_id"] = "reviewer"
    new[1].performer_role_entity_id = "reviewer"
    _, found = process_pass_mod._merge_steps(stored, new, {}, says)
    assert [(c.relation_a, c.relation_b) for c in found] == [
        ("order-a", "order-b"), ("uses-a", "uses-b"),
    ]


def test_a_rule_printed_under_many_emails_is_stored_once(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#520: steps without a Step entity were added again by every email."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    names = ["Weigh the carton", "Sign for the carton"]
    ids = _seed_flow_source(db, "one", "Carton dispatch", names)["entity_ids"]
    _seed_flow_source(db, "two", "Carton dispatch", names, ids)
    db.commit()

    def builder(entities: list[dict], evidence: list[dict], prompt: str) -> dict[str, Any]:
        return {
            "about": "way_of_working", "title": "Carton dispatch", "trigger": "", "outcome": "",
            "process_key": next(i["key"] for i in entities if i["type"] == "Process"),
            "steps": [
                _grounded_step({"key": ""}, evidence, n, output=words)
                for n, words in enumerate(("weighed", "signed for"), start=1)
            ],
        }

    fake_process_pass(monkeypatch, builder)

    def stored() -> list[tuple[str, int]]:
        rows = db.execute(
            "SELECT output, cardinality(evidence_relation_ids) FROM cmap.flow_step ORDER BY 1"
        ).fetchall()
        db.commit()
        return [(str(output), int(proofs)) for output, proofs in rows]

    sources = dict(db.execute("SELECT title, id::text FROM cmap.source").fetchall())
    db.commit()
    for tag in ("one", "two"):
        handle_process_pass({"payload": {"source_id": sources[f"flows {tag}"]}})
    assert stored() == [("signed for", 2), ("weighed", 2)]


def test_one_shared_sentence_does_not_make_two_steps_one() -> None:
    """#520: a different step that quotes the same sentence was lost in the stored one."""

    def draft(given: str, output: str) -> process_pass_mod.FlowStepDraft:
        return process_pass_mod.FlowStepDraft(
            ordinal=1, model_ordinal=1, step_entity_id=None, performer_entity_id=None,
            system_entity_id=None, input=given, output=output, decision="", branch_of=None,
            typical_duration="", evidence_ids=["new"],
        )

    rule = "pack two cartons keep one and send the other"
    words = {"input": "Finished cartons", "output": "Two cartons packed, one kept and one sent"}

    def left(row: dict[str, str], new: process_pass_mod.FlowStepDraft) -> tuple[int, list[str]]:
        stored = {"ordinal": 1, "step_entity_id": None, "evidence_relation_ids": ["old"], **row}
        rest = process_pass_mod._add_repeats([stored], [new], {"old": rule, "new": rule})
        return len(rest), stored["evidence_relation_ids"]  # type: ignore[return-value]

    again = draft("Cartons that are finished", "Two packed cartons; one is kept and one is sent")
    other = draft("Rejected delivery", "The whole process is repeated")
    assert left(words, again) == (0, ["old", "new"])
    assert left(words, other) == (1, ["old"])
    for given in ("", "Finished carton"):
        approved = {"input": given, "output": "Carton approved"}
        assert left(approved, draft(given, "Carton rejected")) == (1, ["old"])
        assert left(approved, draft(given, "Carton approved")) == (0, ["old", "new"])
    # Chinese has no spaces, and some steps hold only short words.
    chinese = {"input": "成品纸箱两箱", "output": "一箱留底,一箱寄出"}
    assert left(chinese, draft("两箱成品纸箱", "留底一箱,寄出一箱")) == (0, ["old", "new"])
    assert left(chinese, draft("客户退货", "重新检验全部货物")) == (1, ["old"])
    short = {"input": "QC box", "output": "2 pcs out"}
    assert left(short, draft("QC box", "2 pcs out")) == (0, ["old", "new"])
    assert left({"output": "Pay VAT"}, draft("", "Pay VAT")) == (0, ["old", "new"])
    # A stored step that lost its words takes them from the source that quotes it.
    assert left({}, other) == (0, ["new", "old"])


def test_quote_matches_preserve_extra_steps_and_opposite_instructions() -> None:
    def draft(identity: str | None, proof: str) -> process_pass_mod.FlowStepDraft:
        return process_pass_mod.FlowStepDraft(
            ordinal=1, model_ordinal=1, step_entity_id=identity, performer_entity_id=None,
            system_entity_id=None, input="Carton for dispatch", output=proof, decision="",
            branch_of=None, typical_duration="", evidence_ids=[proof],
        )

    rule = "weigh the carton and sign for it"
    quotes = {"old": rule, "weigh": rule, "sign": rule}
    row: dict[str, Any] = {
        "step_entity_id": "weigh", "input": "Carton for dispatch", "output": "weigh",
        "evidence_relation_ids": ["old"],
    }
    repeat, extra = draft("weigh", "weigh"), draft("sign", "sign")
    match = process_pass_mod._add_repeats
    assert match([row], [extra], quotes) == [extra]
    assert match([row], [repeat, extra], quotes) == [repeat, extra]  # Entity merge follows.
    assert row["evidence_relation_ids"] == ["old"]

    unnamed = {**row, "step_entity_id": None}
    assert match([unnamed], [repeat], quotes) == []
    assert unnamed["step_entity_id"] == "weigh"
    assert match([unnamed], [extra], quotes) == [extra]

    row["step_entity_id"] = repeat.step_entity_id = extra.step_entity_id = None
    assert match([row], [repeat, extra], quotes) == [extra]
    assert row["evidence_relation_ids"] == ["old", "weigh"]

    release = "release the shipment immediately"
    row["evidence_relation_ids"] = ["hold"]
    assert match([row], [repeat], {"hold": "do not " + release, "weigh": release}) == [repeat]
    assert row["evidence_relation_ids"] == ["hold"]


# ----------------------------------------- contradiction FK guard (#752)


def test_merge_conflict_prefers_relation_over_leading_mention(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#752: stored or incoming steps with a leading mention id still record conflicts."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    process_name = "Tech pack handoff"
    step_names = ["Send tech pack", "Confirm receipt"]
    first = _seed_flow_source(db, "fk-a", process_name, step_names)
    second = _seed_flow_source(
        db,
        "fk-b",
        process_name,
        step_names[::-1],
        entity_ids=first["entity_ids"],
    )

    def builder_for(order: list[str]) -> Callable[[list[dict], list[dict], str], dict]:
        def builder(
            entities: list[dict], evidence: list[dict], prompt: str
        ) -> dict[str, Any]:
            del prompt
            mention_key = next(
                item["key"] for item in evidence if item["kind"] == "mention"
            )
            relation_key = next(
                item["key"] for item in evidence if item["kind"] == "relation"
            )
            return {
                "title": process_name,
                "trigger": "tech pack ready",
                "outcome": "receipt confirmed",
                "process_key": _pick(entities, process_name)["key"],
                "steps": [
                    dict(
                        _grounded_step(_pick(entities, name), evidence, ordinal),
                        evidence=[mention_key, relation_key],
                    )
                    for ordinal, name in enumerate(order, start=1)
                ],
            }

        return builder

    fake_process_pass(monkeypatch, builder_for(["Send tech pack", "Confirm receipt"]))
    handle_process_pass({"payload": {"source_id": first["source_id"]}})
    # Simulate an existing pre-fix row in prod whose evidence_relation_ids starts
    # with a cmap.mention id before its cmap.relation id.
    first_mention_id = str(
        db.execute(
            "SELECT m.id FROM cmap.mention m "
            "JOIN cmap.chunk c ON c.id = m.chunk_id "
            "WHERE c.source_id = %s LIMIT 1",
            (first["source_id"],),
        ).fetchone()[0]
    )
    db.execute(
        "UPDATE cmap.flow_step SET evidence_relation_ids = ARRAY[%s::uuid, %s::uuid]",
        (first_mention_id, first["relation_ids"][0]),
    )
    db.commit()

    fake_process_pass(monkeypatch, builder_for(["Confirm receipt", "Send tech pack"]))
    handle_process_pass({"payload": {"source_id": second["source_id"]}})

    conflicts = db.execute(
        "SELECT relation_a::text, relation_b::text, kind, status FROM cmap.contradiction",
        (),
    ).fetchall()
    assert len(conflicts) == 1
    rel_a, rel_b, kind, status = conflicts[0]
    assert rel_a == first["relation_ids"][0]
    assert rel_b == second["relation_ids"][0]
    assert kind == "true_contradiction"
    assert status == "open"


def test_merge_conflict_skips_mention_only_and_missing_relation(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#752: mention-only steps or missing relations never crash _record_conflicts."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    process_name = "Trim approval"
    step_names = ["Submit trim", "Approve trim"]
    first = _seed_flow_source(db, "fk-only-m-a", process_name, step_names)
    second = _seed_flow_source(
        db,
        "fk-only-m-b",
        process_name,
        step_names[::-1],
        entity_ids=first["entity_ids"],
    )

    def builder_for(
        order: list[str], *, mention_only: bool
    ) -> Callable[[list[dict], list[dict], str], dict]:
        def builder(
            entities: list[dict], evidence: list[dict], prompt: str
        ) -> dict[str, Any]:
            del prompt
            kind = "mention" if mention_only else "relation"
            cite_key = next(
                item["key"] for item in evidence if item["kind"] == kind
            )
            return {
                "title": process_name,
                "trigger": "trim arrives",
                "outcome": "trim approved",
                "process_key": _pick(entities, process_name)["key"],
                "steps": [
                    dict(
                        _grounded_step(_pick(entities, name), evidence, ordinal),
                        evidence=[cite_key],
                    )
                    for ordinal, name in enumerate(order, start=1)
                ],
            }

        return builder

    fake_process_pass(
        monkeypatch, builder_for(["Submit trim", "Approve trim"], mention_only=True)
    )
    handle_process_pass({"payload": {"source_id": first["source_id"]}})

    fake_process_pass(
        monkeypatch, builder_for(["Approve trim", "Submit trim"], mention_only=False)
    )
    handle_process_pass({"payload": {"source_id": second["source_id"]}})

    notes = db.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (second["source_id"],)
    ).fetchone()[0]
    assert notes["process_pass"]["status"] == "done"
    assert db.execute("SELECT count(*) FROM cmap.contradiction", ()).fetchone()[0] == 0

    # Direct _record_conflicts guard: mention id or unknown uuid must not raise.
    mention_id = str(
        db.execute(
            "SELECT m.id FROM cmap.mention m "
            "JOIN cmap.chunk c ON c.id = m.chunk_id "
            "WHERE c.source_id = %s LIMIT 1",
            (first["source_id"],),
        ).fetchone()[0]
    )
    written = process_pass_mod._record_conflicts(
        db,
        [
            process_pass_mod.MergeConflict(
                relation_a=mention_id,
                relation_b=second["relation_ids"][0],
                summary="bad relation_a",
            ),
            process_pass_mod.MergeConflict(
                relation_a=first["relation_ids"][0],
                relation_b="00000000-0000-4000-8000-999999999999",
                summary="missing relation_b",
            ),
        ],
    )
    assert written == 0


def test_one_bad_document_does_not_stop_the_process_pass(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#520: a run reads at most ``limit`` documents and goes on after a bad one."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    for n in range(4):
        _seed_flow_source(db, f"turn-{n}", f"Process {n}", [f"First {n}", f"Second {n}"])
        db.execute(
            "UPDATE cmap.source SET created_at = now() - make_interval(hours => %s) "
            "WHERE title = %s",
            (n + 1, f"flows turn-{n}"),  # the newest is read first
        )
    db.commit()
    bad = {"0"}

    def builder(entities: list[dict], evidence: list[dict], prompt: str) -> dict[str, Any]:
        del prompt
        process = next(item for item in entities if str(item["name"]).startswith("Process"))
        n = str(process["name"]).split()[-1]
        if n in bad:
            raise process_pass_mod.ProcessPassError("unreadable reply")
        return {
            "title": process["name"], "trigger": "", "outcome": "",
            "process_key": process["key"],
            "steps": [_grounded_step(_pick(entities, f"First {n}"), evidence, 1)],
        }

    def status() -> dict[str, str | None]:
        rows = db.execute(
            "SELECT title, read_notes->'process_pass'->>'status' FROM cmap.source ORDER BY title"
        ).fetchall()
        db.commit()
        return {str(title)[-1]: state for title, state in rows}

    fake = fake_process_pass(monkeypatch, builder)
    stats = process_pass_mod.run_process_pass(limit=2)
    assert (stats["sources"], stats["failed"], stats["left"]) == (1, 1, 2)
    assert status() == {"0": "failed", "1": "done", "2": None, "3": None}
    # The bad one goes last.
    stats = process_pass_mod.run_process_pass(limit=2)
    assert (stats["sources"], stats["failed"], stats["left"]) == (2, 0, 1)
    assert status() == {"0": "failed", "1": "done", "2": "done", "3": "done"}
    # When nothing works, the job fails: it does not count as a success.
    with pytest.raises(process_pass_mod.ProcessPassError):
        process_pass_mod.run_process_pass()
    bad.clear()
    assert process_pass_mod.run_process_pass()["sources"] == 1
    assert set(status().values()) == {"done"}

    # A provider that refuses every call is not asked for each document.
    db.execute("UPDATE cmap.source SET read_notes = '{}'")
    db.commit()
    bad.update("0123")
    asked = len(fake.prompts)
    monkeypatch.setenv("BRAIN_PROCESS_PASS_PARALLEL", "8")
    get_settings.cache_clear()
    with pytest.raises(process_pass_mod.ProcessPassError):
        process_pass_mod.run_process_pass()
    assert len(fake.prompts) - asked == process_pass_mod.MAX_FAILURES_IN_A_ROW


def test_the_sweep_takes_flowcharts_and_texts_that_name_a_process_and_steps(db: Any) -> None:
    """#520: every page read as a picture counted as a process, so 36,000 waited."""
    _seed_flow_source(db, "whole", "Order entry", ["Check order", "Enter order"])
    _seed_flow_source(db, "one-step", "Art check", ["Look at art"])

    def picture(tag: str, text: str) -> str:
        source_id = str(
            db.execute(
                "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
                "VALUES ('image', %s, %s, %s, 1) RETURNING id",
                (f"flows {tag}", f"test/{tag}.png", f"flows-{tag}"),
            ).fetchone()[0]
        )
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, %s, %s, 5)",
            (source_id, Json({"image": True, "visual": True}), text),
        )
        return source_id

    table = picture("table", "Sizes\nTABLE.")
    picture("product", "A blue lamp with a flowchart print")
    chart = picture("chart", 'Approval\nFLOWCHART (swimlanes: Sales).\na "Ask" -> b "Approve"')
    db.commit()

    def titles(source_id: str | None = None) -> set[str]:
        found = process_pass_mod._pending_source_ids(db, "new prompt", source_id)
        rows = db.execute(
            "SELECT title FROM cmap.source WHERE id = ANY(%s::uuid[])", (found,)
        ).fetchall()
        db.commit()
        return {str(row[0]) for row in rows}

    assert titles() == {"flows whole", "flows chart"}
    # A file sent with a message is read only once it passed the private-paper check.
    db.execute("UPDATE cmap.source SET kind = 'pdf' WHERE id = %s", (chart,))
    for check in (None, "private", "passed"):
        db.execute(
            "UPDATE cmap.source SET origin = 'email', provider_item_type = 'attachment', "
            "file_check = %s WHERE id = %s",
            (check, chart),
        )
        shown = {"flows chart"} if check == "passed" else set()
        assert titles() == {"flows whole"} | shown and titles(chart) == shown
    assert titles(chart) == {"flows chart"} and titles(table) == set()
    context = process_pass_mod._load_context(db, chart)
    assert context.flow_bearing and '"Ask" -> b "Approve"' in context.outline
    assert not process_pass_mod._load_context(db, table).flow_bearing
    db.commit()


def test_a_sweep_that_leaves_documents_queues_the_next(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#520: at one run a day a backlog of thousands would take months."""
    result = {"left": 5, "failed": 0}
    monkeypatch.setattr(process_pass_mod, "run_process_pass", lambda **_: dict(result))
    monkeypatch.setattr(process_pass_mod, "follow_rebuilt_conversations", lambda: 0)

    def run(payload: dict[str, Any]) -> int:
        """Run one job; how many sweeps wait afterwards. They are then done."""
        job_id = db.execute(
            "INSERT INTO cmap.job (kind, payload, state) "
            "VALUES ('process_pass', %s, 'running') RETURNING id",
            (Json(payload),),
        ).fetchone()[0]
        db.commit()
        handle_process_pass({"id": job_id, "payload": payload})
        queued = db.execute(
            "SELECT payload FROM cmap.job WHERE kind = 'process_pass' AND state = 'queued'"
        ).fetchall()
        assert all(row[0].get("runs_per_day") == payload.get("runs_per_day") for row in queued)
        db.execute("DELETE FROM cmap.job WHERE state = 'queued'")
        db.execute("UPDATE cmap.job SET state = 'done' WHERE state = 'running'")
        db.commit()
        return len(queued)

    assert run({"limit": 20}) == 0  # a check of a few stays a check
    assert run({"source_id": "x"}) == 0
    result.update(failed=1)
    assert run({}) == 0
    result.update(failed=0)
    assert run({}) == 1
    result.update(left=0)
    assert run({}) == 0
    result.update(left=5)
    # The fifth sweep of the day queues no other, unless its job allows more.
    assert run({}) == 0
    assert run({"runs_per_day": 7}) == 1
    assert run({"runs_per_day": 7}) == 0


def test_what_says_nothing_about_how_work_is_done_leaves_the_flows(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#520: the status of one order had become steps of a process."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    names = ["Check order", "Enter order"]
    first = _seed_flow_source(db, "rules", "Order entry", names)
    ids = first["entity_ids"]
    status = _seed_flow_source(db, "status", "Order entry", [*names, "Ship"], ids)["source_id"]
    db.commit()
    other: set[str] = set()

    def builder(entities: list[dict], evidence: list[dict], prompt: str) -> dict[str, Any]:
        if any(f"SOURCE: flows {tag}" in prompt for tag in other):
            return {"about": "other"}
        steps = [item for item in entities if item["type"] == "Step"]
        return {
            "about": "way_of_working", "title": "Order entry", "trigger": "", "outcome": "",
            "process_key": next(i["key"] for i in entities if i["type"] == "Process"),
            "steps": [_grounded_step(s, evidence, n) for n, s in enumerate(steps, start=1)],
        }

    def flow() -> tuple[set[str], set[str]]:
        steps = {str(name) for _ordinal, name, _branch in _flow_rows(db)}
        row = db.execute("SELECT sources::text[] FROM cmap.process_flow").fetchone()
        db.commit()
        return steps, set(row[0])

    fake = fake_process_pass(monkeypatch, builder)
    handle_process_pass({"payload": {}})
    assert flow() == ({*names, "Ship"}, {first["source_id"], status})

    # Read again with new instructions, the status is no way of working.
    db.execute(
        "UPDATE cmap.source SET read_notes = "
        "jsonb_set(read_notes, '{process_pass,prompt_hash}', '\"old\"')"
    )
    db.commit()
    other.add("status")
    asked = len(fake.prompts)
    handle_process_pass({"payload": {}})
    assert len(fake.prompts) - asked == 2
    assert flow() == (set(names), {first["source_id"]})
    marks = dict(
        db.execute(
            "SELECT id::text, read_notes->'process_pass'->>'reason' FROM cmap.source "
            "WHERE read_notes ? 'process_pass'"
        ).fetchall()
    )
    db.commit()
    assert marks == {first["source_id"]: None, status: "not_a_way_of_working"}

    # Work that fits no known process is kept apart, not lost, and is in no flow.
    unnamed = _seed_flow_source(db, "unnamed", "Glue lids", ["Heat glue", "Press lid"])["source_id"]
    monkeypatch.setattr(process_pass_mod, "_attribute_process", lambda *_: None)
    handle_process_pass({"payload": {"source_id": unnamed}})
    mark = db.execute(
        "SELECT read_notes->'process_pass' FROM cmap.source WHERE id = %s", (unnamed,)
    ).fetchone()[0]
    assert (mark["status"], mark["steps"]) == ("unnamed", 2)
    assert flow() == (set(names), {first["source_id"]})


def test_a_flow_without_its_own_process_goes_to_the_closest_name(db: Any) -> None:
    ids = {}
    for name in ("approval", "dg", "sample approval", "sample approval by the buyer"):
        ids[name] = db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, description) "
            "VALUES ('Process', %s, '') RETURNING id::text",
            (name,),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang) "
            "VALUES (%s, 'Process', %s, 'en')",
            (ids[name], name),
        )
    db.commit()
    context = SimpleNamespace(title="", entities=[], entity_by_key={})

    def process(title: str) -> str | None:
        return process_pass_mod._attribute_process({"title": title}, context, db)

    assert process("Sample approval") == ids["sample approval"]
    assert process("Sample approval by the") == ids["sample approval by the buyer"]
    assert process("Approval") == ids["approval"]
    # Neither letters inside a word ("edge") nor one shared word is a match.
    for title in ("Introduction to edge home", "Urgent approval", "Resample approval"):
        assert process(title) is None, title
    db.commit()


def test_process_names_follow_renames_and_current_type(db: Any) -> None:
    context = SimpleNamespace(title="", entity_by_key={})

    def process(title: str) -> str | None:
        return process_pass_mod._attribute_process({"title": title}, context, db)

    entity_id = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description) "
        "VALUES ('Process', 'The Sample Approvals', '') RETURNING id::text"
    ).fetchone()[0]
    assert process("Sample approval") == entity_id
    # A rename preserves the previous name as the only alias.
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang) "
        "VALUES (%s, 'Process', 'buyer review', 'en')",
        (entity_id,),
    )
    assert process("Sample approval") == entity_id
    assert process("Buyer review") == entity_id
    db.execute("UPDATE cmap.entity SET entity_type = 'Role' WHERE id = %s", (entity_id,))
    assert process("Buyer review") is None
    assert process("Sample approval") is None
