"""Find-then-label relations for uploaded documents (extract/pair_relations.py)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest

from brain import llm
from brain.config import Settings
from brain.extract import pair_relations as pairs
from brain.extract import relations as rel

CONTEXT = "Sales sends the brief to Design."
ANCHOR = "Dana approves the sample sheet. The factory waits for the sample sheet."
WINDOW = [
    ("c1", CONTEXT, [("m-sales", "Department", "Sales", "sales"), ("m-design", "Department", "Design", "design")]),
    ("c2", ANCHOR, [("m-dana", "Person", "Dana", "dana"), ("m-sheet", "Artifact", "sample sheet", "sample sheet")]),
]
FIRST, SECOND = pairs.STAGES


class FakeModels:
    """Answers rereads and labels per stage, and records every request."""

    def __init__(self, labels: dict[str, dict[tuple[str, str], dict[str, Any]]], reread: dict[str, Any] | None = None) -> None:
        self.labels = labels
        self.reread = reread or {"relations": []}
        self.asked: dict[str, list[tuple[str, str]]] = {FIRST: [], SECOND: []}
        self.prompts: list[str] = []

    def __call__(self, payload: dict[str, Any], *, stage: str, **_: Any) -> dict[str, Any]:
        prompt = payload["messages"][0]["content"]
        assert payload["model"] == f"model-{stage}"
        assert payload["provider"] == {"data_collection": "deny"}
        self.prompts.append(prompt)
        if "\nPAIRS:\n" not in prompt:
            return self._body(self.reread)
        reply: dict[str, Any] = {}
        for n, a, b in re.findall(r'^(\d+)\. A = "(.*)" \| B = "(.*)"$', prompt, re.M):
            self.asked[stage].append((a, b))
            reply[n] = self.labels.get(stage, {}).get((a, b), {"type": "NONE"})
        return self._body(reply)

    @staticmethod
    def _body(content: Any) -> dict[str, Any]:
        return {"choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}]}


def _label(rel_type: str, quote: str, direction: str = "AB", **extra: Any) -> dict[str, Any]:
    return {"type": rel_type, "dir": direction, "quote": quote, "description": "d", "stance": "practice", **extra}


@pytest.fixture()
def run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pairs, "stage_model", lambda _settings, stage: f"model-{stage}")
    monkeypatch.setattr(rel.read_state, "BACKOFF_SECONDS", 0)

    def _run(fake: Any, window: Any = None) -> tuple[rel.ChunkResult, rel._Counters]:
        monkeypatch.setattr(llm, "post_chat_with_rescue", fake)
        counters = rel._Counters(Settings())
        return pairs.extract_window("c2", window or WINDOW, counters), counters

    return _run


def _found(result: rel.ChunkResult) -> set[tuple[str, str, str, float]]:
    names = {k: v.name for k, v in result.known.items()} | {m.key: m.surface_name for m in result.new_mentions}
    return {(names[r.from_key], r.rel_type, names[r.to_key], r.confidence) for r in result.relations}


def test_either_model_keeps_a_pair_and_the_first_seat_breaks_ties(run) -> None:
    approve = "Dana approves the sample sheet."
    fake = FakeModels(
        {
            FIRST: {("Dana", "sample sheet"): _label("OWNS", approve)},
            SECOND: {
                ("Dana", "sample sheet"): _label("PERFORMS", approve),
                ("Dana", "Design"): _label("PART_OF", approve),
            },
        }
    )
    result, _ = run(fake)
    assert _found(result) == {
        ("Dana", "OWNS", "sample sheet", pairs.CONFIDENCE_FIRST),
        ("Dana", "PART_OF", "Design", pairs.CONFIDENCE_SECOND_ONLY),
    }
    assert {r.quote_chunk_id for r in result.relations} == {"c2"}


def test_direction_and_agreement(run) -> None:
    label = _label("USES", "Dana approves the sample sheet.", "BA")
    result, _ = run(FakeModels({stage: {("Dana", "sample sheet"): label} for stage in pairs.STAGES}))
    assert _found(result) == {("sample sheet", "USES", "Dana", pairs.CONFIDENCE_SAME)}


def test_each_model_labels_every_anchor_pair_without_seeing_other_answers(run) -> None:
    fake = FakeModels({FIRST: {("Dana", "sample sheet"): _label("OWNS", "Dana approves the sample sheet.")}})
    run(fake)
    # Sales–Design sits wholly in the context: labeled when that passage was the anchor.
    expected = {("Dana", "Design"), ("Dana", "Sales"), ("Dana", "sample sheet"), ("Design", "sample sheet"), ("Sales", "sample sheet")}
    assert {tuple(sorted(p)) for p in fake.asked[FIRST]} == expected
    assert {tuple(sorted(p)) for p in fake.asked[SECOND]} == expected
    assert all("OWNS\", \"dir" not in prompt for prompt in fake.prompts)


def test_reread_adds_a_missed_name_only_when_it_is_in_the_text_and_kept(run) -> None:
    wait = "The factory waits for the sample sheet."
    reread = {
        "relations": [
            {"from": "factory", "type": "BLOCKED_BY", "to": "sample sheet", "quote": wait},
            {"from": "warehouse", "type": "USES", "to": "sample sheet", "quote": wait},
            {"from": "waits", "type": "USES", "to": "Dana", "quote": wait},
        ],
        "new_names": [
            {"name": "factory", "kind": "Vendor"},
            {"name": "warehouse", "kind": "Department"},
            {"name": "waits", "kind": "Step"},
        ],
    }
    label = _label("BLOCKED_BY", wait)
    fake = FakeModels({FIRST: {("factory", "sample sheet"): label}}, reread)
    result, _ = run(fake)
    assert _found(result) == {("factory", "BLOCKED_BY", "sample sheet", pairs.CONFIDENCE_FIRST)}
    mention = result.new_mentions[0]
    assert (len(result.new_mentions), mention.entity_type, mention.quote) == (1, "Vendor", wait)
    assert not any("warehouse" in pair for pair in fake.asked[FIRST])


def test_invented_quote_and_type_are_dropped_and_inference_is_capped(run) -> None:
    text = "Dana approves the sample sheet."
    labels = {
        ("Dana", "sample sheet"): _label("OWNS", text, stance="inference"),
        ("Dana", "Sales"): _label("OWNS", "Dana runs Sales."),
        ("Dana", "Design"): _label("LIKES", text),
    }
    result, counters = run(FakeModels({stage: labels for stage in pairs.STAGES}))
    assert _found(result) == {("Dana", "OWNS", "sample sheet", rel.INFERENCE_MAX_CONFIDENCE)}
    assert counters.drops["quote_mismatch"] == 2
    assert counters.drops["unknown_type"] == 2


def test_unanswered_pairs_are_asked_again(run) -> None:
    fake = FakeModels({})
    calls = {"short": 0}

    def flaky(payload: dict[str, Any], *, stage: str, **kwargs: Any) -> dict[str, Any]:
        body = fake(payload, stage=stage, **kwargs)
        if "\nPAIRS:\n" in payload["messages"][0]["content"] and not calls["short"]:
            calls["short"] += 1
            return FakeModels._body({"1": {"type": "NONE"}})
        return body

    result, counters = run(flaky)
    assert result.relations == []
    assert counters.usage["frontier_calls"] == 5  # 2 rereads, 2 label calls, 1 repeat


def _broken(fake: FakeModels, broken: tuple[str, ...]) -> Any:
    """``fake``, but label calls to the ``broken`` stages never return usable JSON."""

    def call(payload: dict[str, Any], *, stage: str, **kwargs: Any) -> dict[str, Any]:
        if stage in broken and "\nPAIRS:\n" in payload["messages"][0]["content"]:
            return FakeModels._body({})
        return fake(payload, stage=stage, **kwargs)

    return call


def test_one_model_covers_for_the_other_but_never_for_both(run) -> None:
    label = _label("OWNS", "Dana approves the sample sheet.")
    fake = FakeModels({SECOND: {("Dana", "sample sheet"): label}})
    result, counters = run(_broken(fake, (FIRST,)))
    assert _found(result) == {("Dana", "OWNS", "sample sheet", pairs.CONFIDENCE_SECOND_ONLY)}
    assert counters.usage["pairs_one_answer"] == result.payload["pairs_one_answer"] == 5
    with pytest.raises(rel.RelationsError):
        run(_broken(fake, pairs.STAGES))


def test_a_timeout_in_one_model_does_not_lose_the_passage(run) -> None:
    label = _label("OWNS", "Dana approves the sample sheet.")
    fake = FakeModels({SECOND: {("Dana", "sample sheet"): label}})

    def call(payload: dict[str, Any], *, stage: str, **kwargs: Any) -> dict[str, Any]:
        if stage == FIRST:
            raise httpx.ReadTimeout("slow")
        return fake(payload, stage=stage, **kwargs)

    result, _ = run(call)
    assert _found(result) == {("Dana", "OWNS", "sample sheet", pairs.CONFIDENCE_SECOND_ONLY)}


@pytest.mark.parametrize("row", [{}, {"type": ""}, {"type": "OWNS"}, {"type": "OWNS", "dir": "A"}])
def test_an_answer_without_type_or_direction_is_not_an_answer(row: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="1 of 2 pairs"):
        pairs._parse_labels(json.dumps({"1": {"type": "none"}, "2": row}), count=2)


def test_same_name_with_two_types_stays_two_things(run) -> None:
    text = "Design hands the sketch to Dana. Dana then starts the design step."
    window = [("c1", text, [
        ("m-dept", "Department", "Design", "design"),
        ("m-step", "Process", "Design", "design"),
        ("m-dana", "Person", "Dana", "dana"),
    ])]
    label = _label("PERFORMS", "Dana then starts the design step.")
    fake = FakeModels({stage: {("Dana", "Design (Process)"): label} for stage in pairs.STAGES})
    result, _ = run(fake, window)
    assert [result.known[r.to_key].entity_type for r in result.relations] == ["Process"]
    assert ("Dana", "Design (Department)") in fake.asked[FIRST]


def test_far_apart_pairs_are_left_out_past_the_cap(run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pairs, "MAX_PAIRS", 1)
    fake = FakeModels({})
    _, counters = run(fake)
    assert fake.asked[FIRST] == [("Dana", "sample sheet")]
    assert counters.usage["pairs_skipped"] == 4


def test_text_holding_a_placeholder_is_not_filled(run) -> None:
    window = [("c2", ANCHOR + " Use {{pairs}} here.", WINDOW[1][2])]
    fake = FakeModels({})
    run(fake, window)
    assert any("Use {{pairs}} here." in p and "\nPAIRS:\n" in p for p in fake.prompts)


def test_type_table_covers_the_ontology() -> None:
    lines = pairs._prompt(pairs.TYPES).strip().splitlines()
    assert {line.split(":")[0] for line in lines} == set(rel.REL_TYPES)


@pytest.mark.parametrize(
    ("origin", "second", "expected"),
    [(None, "m2", "pairs"), (None, None, "single"), ("email", "m2", "single")],
)
def test_only_uploaded_documents_with_both_seats_use_pairs(
    monkeypatch: pytest.MonkeyPatch, origin: str | None, second: str | None, expected: str
) -> None:
    """Email without a message seat, and documents without a second seat, keep one call."""
    settings = Settings(brain_colab_lease_enabled=False, brain_frontier_model="m1", brain_second_relations_model=second)
    seats = {"relations": "m1", "relations_second": second}
    used: list[tuple[str, str]] = []
    result = rel.ChunkResult("c2", {}, {}, [], [], ("c2",))
    monkeypatch.setattr(rel, "get_settings", lambda: settings)
    monkeypatch.setattr(rel, "stage_model", lambda _s, stage: seats.get(stage))
    monkeypatch.setattr(pairs, "stage_model", lambda _s, stage: seats.get(stage))
    monkeypatch.setattr(rel, "message_relations_chosen", lambda _s: False)
    monkeypatch.setattr(rel, "_source_origin", lambda _: origin)
    monkeypatch.setattr(rel.email_files, "may_read", lambda source_id: True)
    monkeypatch.setattr(rel, "closed_as_private", lambda source_id: False)
    monkeypatch.setattr(rel, "_load_chunks", lambda _: ("docx", [("c2", ANCHOR, None)]))
    monkeypatch.setattr(rel, "_load_mentions", lambda _: {})
    monkeypatch.setattr(rel, "_load_done", lambda _s, prompt_hash: used.append(("hash", prompt_hash)) or {"earlier"})
    monkeypatch.setattr(rel, "_load_identity_index", lambda *_: rel._IdentityIndex(set()))
    monkeypatch.setattr(pairs, "extract_window", lambda *_: used.append(("method", "pairs")) or result)
    monkeypatch.setattr(rel, "_process_window", lambda *_a, **_k: used.append(("method", "single")) or result)
    for name in ("_write_result", "_embed_new_mentions", "record_job_usage", "_record_drop_reasons"):
        monkeypatch.setattr(rel, name, lambda *_a, **_k: None)
    monkeypatch.setattr(rel, "finish_source", lambda *_a, **_k: None)
    monkeypatch.setattr(rel, "reopen_failed_source", lambda *_a: None)
    monkeypatch.setattr(rel, "skip_if_replaced", lambda _sid: False)
    rel.handle_relations({"payload": {"source_id": "s"}})
    wanted = pairs.prompt_hash() if expected == "pairs" else rel.relations_prompt_hash()
    assert used == [("hash", wanted), ("method", expected)]


@pytest.mark.parametrize(
    ("models_up", "reread_since", "expected"),
    [
        (False, False, []),
        (True, False, ["check", "index", "write", "write"]),
        (True, True, ["check"]),
    ],
)
def test_nothing_is_written_until_a_new_result_is_in_hand(
    monkeypatch: pytest.MonkeyPatch, models_up: bool, reread_since: bool, expected: list[str]
) -> None:
    """An outage leaves an already read document with the connections it had."""
    settings = Settings(
        brain_colab_lease_enabled=False, brain_frontier_model="m1", brain_second_relations_model="m2"
    )
    events: list[str] = []

    def extract(chunk_id: str, *_: Any) -> rel.ChunkResult:
        if not models_up:
            raise rel.RelationsError("both models are down")
        return rel.ChunkResult(chunk_id, {}, {}, [], [], (chunk_id,))

    monkeypatch.setattr(rel, "get_settings", lambda: settings)
    monkeypatch.setattr(rel, "stage_model", lambda _s, _stage: "m1")
    monkeypatch.setattr(pairs, "stage_model", lambda _s, _stage: "m1")
    monkeypatch.setattr(rel, "message_relations_chosen", lambda _s: False)
    monkeypatch.setattr(rel, "_source_origin", lambda _: None)
    monkeypatch.setattr(rel, "_load_chunks", lambda _: ("docx", [("c1", CONTEXT, None), ("c2", ANCHOR, None)]))
    monkeypatch.setattr(rel, "_load_mentions", lambda _: {})
    monkeypatch.setattr(rel, "_load_done", lambda *_: set())
    monkeypatch.setattr(rel, "_still_current", lambda *_a: events.append("check") or not reread_since)
    monkeypatch.setattr(rel, "_load_identity_index", lambda *_: events.append("index") or rel._IdentityIndex(set()))
    monkeypatch.setattr(rel, "_write_result", lambda *_a, **_k: events.append("write"))
    monkeypatch.setattr(pairs, "extract_window", extract)
    for name in ("_embed_new_mentions", "record_job_usage", "_record_drop_reasons", "record_chunk_failure"):
        monkeypatch.setattr(rel, name, lambda *_a, **_k: None)
    monkeypatch.setattr(rel, "finish_source", lambda *_a, **_k: None)
    monkeypatch.setattr(rel, "reopen_failed_source", lambda *_a: None)
    monkeypatch.setattr(rel, "skip_if_replaced", lambda _sid: False)

    job = {"payload": {"source_id": "s"}}
    if models_up:
        rel.handle_relations(job)
    else:
        with pytest.raises(rel.RelationsError):
            rel.handle_relations(job)
    assert events == expected
