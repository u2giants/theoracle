"""Question answering: local and global modes (plan step 9).

The fixture question runs against the projected fixture corpus (procedure
PDF, Teams transcript, flowchart PNG) with every model call replayed from
``tests/fixtures/recorded/`` or a deterministic fake; no test calls a real
model. The named gate is the three done-when tests below.
"""

from __future__ import annotations

import json
import math
import random
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import (
    fake_relations,
    fake_scaledown,
    fake_vision,
    load_recorded,
)
from test_flat import PDF_FIXTURE, TRANSCRIPT_FIXTURE, _seed_fixture, _seed_text
from test_resolve import _fake as _fake_resolve

from brain.answer import answer as answer_mod
from brain.answer.answer import answer_question
from brain.config import get_settings
from brain.embed import vector_literal
from brain.extract.flat import handle_classify_extract
from brain.extract.relations import handle_relations
from brain.graph.project import run_project
from brain.resolve.resolve import run_resolve
from brain.visibility import source_visible_sql

STALL_QUESTION = "Where does licensing approval stall and why?"
FLOWCHART_FIXTURE = "licensing-approval-flowchart.png"


# ------------------------------------------------------------------ helpers


def _dims() -> int:
    return get_settings().brain_embed_dims


def _direction(theta: float) -> list[float]:
    """Unit vector at angle ``theta`` from the all-ones question direction.

    ``fake_embeddings`` (and this file's ``fake_embeds`` fallback) return an
    all-equal vector for the question, so cosine similarity to the question is
    exactly ``cos(theta)`` and retrieval order is fully controlled.
    """
    size = _dims()
    base = [1.0 / math.sqrt(size)] * size
    perp = [0.0] * size
    perp[0] = 1.0 / math.sqrt(2)
    perp[1] = -1.0 / math.sqrt(2)
    return [
        math.cos(theta) * left + math.sin(theta) * right
        for left, right in zip(base, perp, strict=True)
    ]


def fake_embeds(
    monkeypatch: pytest.MonkeyPatch, special: dict[str, list[float]]
) -> list[list[str]]:
    """Replay embeddings: ``special`` substring keys win, else length vector."""
    from brain import embed as embed_mod

    calls: list[list[str]] = []

    def _post_embeddings(
        texts: list[str], settings: Any
    ) -> tuple[list[list[float]], dict[str, int]]:
        calls.append(list(texts))
        vectors: list[list[float]] = []
        for text in texts:
            chosen = None
            for key, vector in special.items():
                if key in text:
                    chosen = vector
                    break
            if chosen is None:
                chosen = [0.001 * len(text)] * settings.brain_embed_dims
            vectors.append(list(chosen))
        return vectors, {"embedding_tokens": len(texts) * 3}

    monkeypatch.setattr(embed_mod, "_post_embeddings", _post_embeddings)
    return calls


def _wrap(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": json.dumps(payload)}}],
        "usage": {"total_tokens": 50},
    }


class FakeSupport:
    """Flat-seat seam (H1): per-sentence support verdicts and one-shot rewrites.

    The default verdict is ``supported`` so replayed answers pass unchanged;
    tests pin ``verdicts`` / ``rewrites`` by sentence substring (casefolded).
    """

    def __init__(self) -> None:
        self.verdicts: dict[str, str] = {}
        self.rewrites: dict[str, str] = {}
        self.check_prompts: list[str] = []
        self.rewrite_prompts: list[str] = []

    @staticmethod
    def _sentence(prompt: str) -> str:
        marker = "SENTENCE:\n"
        if marker not in prompt:
            return ""
        return prompt.split(marker, 1)[1].split("\n\n", 1)[0].strip()

    def __call__(self, messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        sentence = self._sentence(prompt)
        folded = sentence.casefold()
        if "REWRITE THIS SENTENCE" in prompt:
            self.rewrite_prompts.append(prompt)
            for key, text in self.rewrites.items():
                if key.casefold() in folded:
                    return _wrap({"sentence": text})
            return _wrap({"sentence": sentence})
        self.check_prompts.append(prompt)
        for key, verdict in self.verdicts.items():
            if key.casefold() in folded:
                return _wrap({"support": verdict})
        return _wrap({"support": "supported"})


class FakeAnswer:
    """Replay frontier answer calls, split by local / global / map prompts.

    Local responses replay ``recorded/frontier/answer_local.json`` prose and
    cite one verbatim quote per source found in the prompt's QUOTES block (the
    quotes come from the database, so every echoed citation validates). Global
    responses rank the prompt's findings by distinct-source count — the plan's
    ranking rule — so the ranking test is not a tautology.
    """

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.calls: list[str] = []
        self.route_prompts: list[str] = []
        self.route_functions: list[dict[str, Any]] = []
        self.route_responses: dict[str, list[dict[str, Any]]] = {}
        self.extra_citations: list[dict[str, Any]] = []
        self.override: dict[str, Any] | None = None
        self.support = FakeSupport()
        self.local_recorded = load_recorded("frontier/answer_local.json")

    @staticmethod
    def _passage(prompt: str) -> str:
        marker = "PASSAGE:\n<<<\n"
        if marker not in prompt:
            return ""
        return prompt.split(marker, 1)[1].split("\n>>>", 1)[0]

    def _route(self, prompt: str) -> dict[str, Any]:
        self.route_prompts.append(prompt)
        passage = self._passage(prompt)
        for match, functions in self.route_responses.items():
            if match in passage:
                return {"functions": list(functions)}
        return {"functions": list(self.route_functions)}

    @staticmethod
    def _quotes(prompt: str) -> list[dict[str, str]]:
        marker = "QUOTES (verbatim, each with its chunk_id):\n"
        if marker not in prompt:
            return []
        blob = prompt.split(marker, 1)[1].split("\n>>>", 1)[0].strip()
        items = json.loads(blob)
        return [item for item in items if isinstance(item, dict)]

    @staticmethod
    def _findings(prompt: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for line in prompt.splitlines():
            stripped = line.strip()
            if not stripped.startswith("- [") or "(sources: " not in stripped:
                continue
            text = stripped.split("] ", 1)[1].rsplit(" (sources: ", 1)[0]
            raw_ids = stripped.rsplit("(sources: ", 1)[1].rstrip(")")
            ids = [part.strip() for part in raw_ids.split(",") if part.strip()]
            out.append({"text": text, "source_ids": ids})
        return out

    def _local(self, prompt: str) -> dict[str, Any]:
        quotes = self._quotes(prompt)
        picked: list[dict[str, str]] = []
        seen_sources: set[str] = set()
        for quote in quotes:
            source_id = str(quote.get("source_id") or "")
            if source_id in seen_sources:
                continue
            seen_sources.add(source_id)
            picked.append(
                {
                    "chunk_id": str(quote.get("chunk_id") or ""),
                    "quote": str(quote.get("quote") or ""),
                }
            )
        entry = self.local_recorded.get("default") or {}
        for candidate in self.local_recorded.get("responses") or []:
            match = str(candidate.get("match") or "")
            if match and match in prompt:
                entry = candidate
                break
        payload: dict[str, Any] = {
            "answer_md": str(entry.get("answer_md") or ""),
            "citations": picked,
            "unknowns": [str(item) for item in (entry.get("unknowns") or [])],
        }
        if self.override is not None:
            payload.update(self.override)
        payload["citations"] = (
            list(payload.get("citations") or []) + self.extra_citations
        )
        return payload

    def _global(self, prompt: str) -> dict[str, Any]:
        findings = self._findings(prompt)
        ranked = sorted(
            findings,
            key=lambda item: len(set(item["source_ids"])),
            reverse=True,
        )
        points = ranked[:5]
        lines: list[str] = []
        citations: list[dict[str, str]] = []
        for position, item in enumerate(points, start=1):
            markers = ""
            for source_id in sorted(set(item["source_ids"])):
                citations.append({"source_id": source_id, "finding": item["text"]})
                markers += f"[{len(citations)}]"
            lines.append(f"{position}. {item['text']} {markers}")
        payload: dict[str, Any] = {
            "answer_md": "\n".join(lines),
            "citations": citations,
            "unknowns": [],
        }
        if self.override is not None:
            payload.update(self.override)
        payload["citations"] = (
            list(payload.get("citations") or []) + self.extra_citations
        )
        return payload

    def _map(self, prompt: str) -> dict[str, Any]:
        findings = self._findings(prompt)
        points = [
            {
                "text": item["text"],
                "source_ids": item["source_ids"],
                "relevance": min(10, 2 * len(set(item["source_ids"]))),
            }
            for item in findings[:10]
        ]
        return {"points": points}

    def __call__(self, messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        if "FUNCTION CLASSIFICATION" in prompt:
            self.calls.append("route")
            return _wrap(self._route(prompt))
        self.prompts.append(prompt)
        if "list the points relevant to the question" in prompt:
            self.calls.append("map")
            return _wrap(self._map(prompt))
        if "REPORTS:" in prompt and "ENTITIES AND EDGES" not in prompt:
            self.calls.append("global")
            return _wrap(self._global(prompt))
        self.calls.append("local")
        return _wrap(self._local(prompt))


def fake_answer(monkeypatch: pytest.MonkeyPatch) -> FakeAnswer:
    """Replay frontier answer calls through the answer module's HTTP seam."""
    fake = FakeAnswer()
    monkeypatch.setattr(answer_mod, "_route_functions_via_decision", lambda *_a: None)
    monkeypatch.setattr(answer_mod, "_post_chat", fake)
    monkeypatch.setattr(answer_mod, "_post_flat", fake.support)
    return fake


def fake_compress(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compatibility no-op kept for callers after passage compression removal."""
    del monkeypatch


@pytest.fixture()
def answer_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _point_embeddings(db: Any) -> None:
    """Fix chunk and entity embeddings so retrieval order is deterministic."""
    quoted = {
        str(row[0])
        for row in db.execute("SELECT DISTINCT chunk_id FROM cmap.mention").fetchall()
    }
    rows = db.execute(
        "SELECT c.id, s.title FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id"
    ).fetchall()
    for chunk_id, title in rows:
        if "licensing-approval-procedure" in str(title):
            theta = 0.10
        elif "flowchart" in str(title):
            theta = 0.20
        elif str(chunk_id) in quoted:
            theta = 0.30
        else:
            theta = 1.30
        db.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(theta)), chunk_id),
        )
    for (entity_id,) in db.execute("SELECT id FROM cmap.entity").fetchall():
        db.execute(
            "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(0.05)), entity_id),
        )
    db.commit()


def _seed_minimal(db: Any) -> tuple[str, str, str]:
    """One source whose chunk text contains its mention quote verbatim."""
    text = "The sign-off stalls at the licensor review step."
    source_id = _seed_text(db, text, "stall")
    chunk_id = str(
        db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s", (source_id,)
        ).fetchone()[0]
    )
    entity_row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
        "mention_count, source_count) VALUES ('Issue', 'the sign-off stall', "
        "'A bottleneck.', 1, 1) RETURNING id"
    ).fetchone()
    entity_id = str(entity_row[0])
    db.execute(
        "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_direction(0.0)), entity_id),
    )
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, embedding, entity_id) "
        "VALUES (%s, 'Issue', 'sign-off stall', 'sign-off stall', %s, "
        "%s::vector, %s)",
        (chunk_id, text, vector_literal(_direction(0.0)), entity_id),
    )
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_direction(0.0)), chunk_id),
    )
    db.commit()
    return source_id, chunk_id, entity_id


# --------------------------------------------------------- the named gate


def test_local_answer_cites_three_sources_for_stall_question(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """The stall question's citations cover the PDF, transcript and flowchart."""
    fake_embeds(monkeypatch, {})
    fake_scaledown(monkeypatch, "transcript.json", "pdf.json", "flowchart.json")
    fake_relations(monkeypatch)
    fake_vision(monkeypatch, "vision_flowchart.json")
    transcript = _seed_fixture(db, TRANSCRIPT_FIXTURE, "transcript")
    pdf = _seed_fixture(db, PDF_FIXTURE, "pdf")
    flowchart = _seed_fixture(db, FLOWCHART_FIXTURE, "image")
    for source_id in (transcript, pdf, flowchart):
        handle_classify_extract({"payload": {"source_id": source_id}})
        handle_relations({"payload": {"source_id": source_id}})
    _fake_resolve(monkeypatch)
    run_resolve()
    run_project()
    _point_embeddings(db)
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    result = answer_question(STALL_QUESTION, "local", [])
    assert result["mode_used"] == "local"
    cited = {item["source_id"] for item in result["citations"]}
    assert cited == {transcript, pdf, flowchart}
    for cite in result["citations"]:
        assert cite["title"]
        assert cite["chunk_id"]
        assert cite["quote"]
        assert cite["locator"] is not None
    prompt = fake.prompts[0]
    assert STALL_QUESTION in prompt
    assert "ENTITIES AND EDGES" in prompt
    assert "QUOTES (verbatim, each with its chunk_id)" in prompt
    assert result["answer_md"].strip()
    assert not result["unknowns"] or all(
        isinstance(item, str) for item in result["unknowns"]
    )


def test_global_answer_ranks_licensing_delay_top(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """The company-wide answer puts the most-attested problem first."""
    fake_embeds(
        monkeypatch, {"Licensing delay blocks artwork release": _direction(0.0)}
    )
    proc = _seed_text(db, "The licensor sign-off stalls the release for weeks.", "proc")
    tx = _seed_text(db, "Jessica says the sign-off is the bottleneck.", "tx")
    flow = _seed_text(db, "FLOWCHART n4 Record sign-off (Jessica)", "flow")
    proc_chunks = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
        (proc,),
    ).fetchall()
    base_chunk = str(proc_chunks[0][0])
    second = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 1, %s, %s, 10) RETURNING id",
        (
            proc,
            json.dumps({"page": 2}),
            "A second procedure page about sign-off timing.",
        ),
    ).fetchone()
    second_chunk = str(second[0])
    for chunk_id, theta in ((base_chunk, 0.05), (second_chunk, 1.0)):
        db.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(theta)), chunk_id),
        )
    for source_id in (tx, flow):
        db.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s",
            (vector_literal(_direction(0.5)), source_id),
        )
    findings = {
        "Licensing": [
            {
                "text": "Licensing delay blocks artwork release",
                "kind": "bottleneck",
                "stance": "report",
                "source_ids": [proc, tx, flow],
            }
        ],
        "PO": [
            {
                "text": "PO exceptions pile up over weekends",
                "kind": "complaint",
                "stance": "report",
                "source_ids": [proc],
            }
        ],
    }
    for title, items in findings.items():
        db.execute(
            "INSERT INTO cmap.community (level, parent_id, title, report_md, "
            "findings, entity_ids, graph_version) "
            "VALUES (1, NULL, %s, %s, %s, %s, 0)",
            (
                title,
                f"# {title}\n\nArea summary.\n\n## Findings",
                json.dumps(items),
                [],
            ),
        )
    db.execute(
        "INSERT INTO cmap.community (level, parent_id, title, report_md, "
        "findings, entity_ids, graph_version) "
        "VALUES (2, NULL, 'Company', %s, %s, %s, 0)",
        (
            "# Company\n\nCompany-wide view.\n\n## Findings",
            json.dumps(
                [
                    {
                        "text": "Sample room checks are chronically late",
                        "kind": "complaint",
                        "stance": "report",
                        "source_ids": [tx],
                    }
                ]
            ),
            [],
        ),
    )
    db.commit()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    result = answer_question(
        "What are the biggest problems across the company?", "global", []
    )
    assert result["mode_used"] == "global"
    first_line = result["answer_md"].splitlines()[0]
    assert first_line.startswith("1.")
    assert "Licensing delay" in first_line
    assert "PO exceptions" in result["answer_md"]
    assert {item["source_id"] for item in result["citations"]} == {proc, tx, flow}
    for cite in result["citations"]:
        assert cite["title"].startswith("flat-test single chunk")
        assert cite["chunk_id"] is None
        assert cite["quote"]
        assert cite["locator"] is None
    # H1: the quote is the supporting finding text the prompt showed, never
    # the nearest chunk (the second procedure page is not evidence at all).
    assert {item["quote"] for item in result["citations"]} == {
        "Licensing delay blocks artwork release",
        "PO exceptions pile up over weekends",
        "Sample room checks are chronically late",
    }
    assert "second procedure page" not in json.dumps(result["citations"])
    assert [item["title"] for item in result["communities"]] == [
        "Licensing",
        "PO",
        "Company",
    ]
    # C4 step 3: function reports are selected by relevance always, so the
    # map step runs even under the old one-call token budget.
    assert fake.calls == ["map", "global"]


def test_invalid_citation_dropped(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A fabricated quote and its sentence are dropped."""
    fake_embeds(monkeypatch, {})
    source_id, chunk_id, _entity_id = _seed_minimal(db)
    run_project()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.support.verdicts = {"pretends evidence": "not"}  # nor does the source beside it
    fake.override = {
        "answer_md": (
            "The sign-off stalls at the licensor review step [1]. "
            "A fabricated sentence pretends evidence [2]."
        ),
        "unknowns": [],
    }
    fake.extra_citations = [
        {"chunk_id": chunk_id, "quote": "these words appear in no chunk at all"}
    ]
    result = answer_question(STALL_QUESTION, "local", [])
    assert [item["quote"] for item in result["citations"]] == [
        "The sign-off stalls at the licensor review step."
    ]
    assert result["citations"][0]["source_id"] == source_id
    assert "pretends evidence" not in result["answer_md"]
    assert any("pretends evidence" in topic for topic in result["unknowns"])
    assert "these words appear in no chunk at all" not in result["answer_md"]
    assert "stalls at the licensor review step. [1]" in result["answer_md"]


# ------------------------------------------------------- plan rules at unit level


def test_compress_passages_returns_verbatim_passthrough(answer_env: None) -> None:
    """_compress_passages passes passages verbatim without lossy external compression."""
    settings = get_settings()
    usage: dict[str, int] = {}
    short = answer_mod._compress_passages(
        ["short passage"] * 3, STALL_QUESTION, settings, usage
    )
    assert short == "short passage\n\nshort passage\n\nshort passage"
    long = answer_mod._compress_passages(
        ["keep exact quote text " * 200] * 15, STALL_QUESTION, settings, usage
    )
    assert long.startswith("keep exact quote text")
    assert usage == {}


def test_history_appended_and_capped_to_six_turns() -> None:
    """Only the last six turns reach the prompt (plan step 9 conversation)."""
    history = [{"role": "user", "content": f"turn {index}"} for index in range(8)]
    rendered = answer_mod._render_history(history)
    assert "turn 7" in rendered
    assert "turn 2" in rendered
    assert "turn 1" not in rendered
    assert answer_mod._render_history([]) == "CONVERSATION SO FAR: (none)"


def test_global_map_reduce_over_many_reports(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Reports past the one-call budget map per batch of 10, then reduce."""
    fake_embeds(monkeypatch, {})
    sources = [
        _seed_text(db, f"Source {index} covers one area of the delay.", f"s{index}")
        for index in range(3)
    ]
    filler = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do " * 500
    for index in range(25):
        items = [
            {
                "text": f"Point {index} about the flow",
                "kind": "flow",
                "stance": "practice",
                "source_ids": [sources[index % 3]],
            }
        ]
        if index == 0:
            items[0]["source_ids"] = list(sources)
        db.execute(
            "INSERT INTO cmap.community (level, parent_id, title, report_md, "
            "findings, entity_ids, graph_version) "
            "VALUES (1, NULL, %s, %s, %s, %s, 0)",
            (
                f"Area {index:02d}",
                f"# Area {index:02d}\n\n{filler}\n\n## Findings",
                json.dumps(items),
                [],
            ),
        )
    db.commit()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    result = answer_question(
        "What is the biggest problem across the company?", "global", []
    )
    assert fake.calls.count("map") == 3
    assert fake.calls[-1] == "global"
    assert "MAPPED POINTS" in fake.prompts[-1]
    assert result["answer_md"].splitlines()[0].startswith("1.")
    assert "Point 0" in result["answer_md"].splitlines()[0]
    assert len(result["communities"]) == 25

    from brain.intake.retract import retract_or_delete_source_data

    answer_mod.flush_traces()
    trace_id = result["trace_id"]
    ids, candidates = db.execute(
        "SELECT source_ids, candidates_retrieved FROM cmap.answer_trace WHERE id = %s",
        (trace_id,),
    ).fetchone()
    assert {str(source_id) for source_id in ids} == set(sources)
    assert "Point 0 about the flow" not in str(candidates)
    retract_or_delete_source_data(db, [sources[0]])
    kept, items, cleared = db.execute(
        "SELECT source_ids, candidates_retrieved, text_cleared_at IS NOT NULL "
        "FROM cmap.answer_trace WHERE id = %s",
        (trace_id,),
    ).fetchone()
    assert cleared and kept == ids
    assert [item["id"] for item in items] == [item["id"] for item in candidates]
    assert not any("title" in item for item in items)


def test_graph_timeout_degrades_local_answer(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Live 2026-12-14: a graph-store timeout must not fail the answer (#768 C2)."""
    from redis.exceptions import ResponseError

    from brain.answer import answer as answer_mod

    fake_embeds(monkeypatch, {})
    _seed_minimal(db)
    run_project()
    fake_answer(monkeypatch)
    fake_compress(monkeypatch)

    def slow(*_a: Any, **_k: Any) -> Any:
        raise ResponseError("Query timed out")

    monkeypatch.setattr(answer_mod, "_graph_context", slow)
    result = answer_question(STALL_QUESTION, "local", [])
    assert result["mode_used"] == "local"
    assert "skipped_graph_context" in result["strategies_fired"]


def test_answer_endpoint_round_trip(
    answer_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    client: Any,
    user_headers: dict[str, str],
) -> None:
    """POST /answer returns the step-9 response shape for any employee."""
    fake_embeds(monkeypatch, {})
    source_id, _chunk_id, _entity_id = _seed_minimal(db)
    run_project()
    fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    response = client.post(
        "/answer",
        json={
            "question": STALL_QUESTION,
            "mode": "local",
            "history": [{"role": "user", "content": "hello"}],
        },
        headers=user_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "answer_md",
        "citations",
        "calculations",
        "mode_used",
        "entities",
        "communities",
        "unknowns",
        "supported_share",
        "functions_consulted",
        "context_tokens",
        "trace_id",
        "strategies_fired",
        "records_freshness",
        "answered",
        "conversation_id",
        "turn_id",
    }
    assert set(body["records_freshness"]) == {"checked_through", "behind", "behind_since"}
    assert body["mode_used"] == "local"
    assert body["citations"][0]["source_id"] == source_id
    assert (
        body["citations"][0]["quote"]
        == "The sign-off stalls at the licensor review step."
    )
    rejected = client.post(
        "/answer",
        json={"question": "", "mode": "local"},
        headers=user_headers,
    )
    assert rejected.status_code == 400
    bad_mode = client.post(
        "/answer",
        json={"question": "hi", "mode": "magic"},
        headers=user_headers,
    )
    assert bad_mode.status_code == 400


def test_global_word_source_id_dropped(answer_env: None, db: Any) -> None:
    """A global citation whose source_id is not a uuid is dropped, not a crash.

    Measured on the bake-off (2026-11-01): a candidate answered with
    source_id "REPORTS" and the uuid column rejected the lookup.
    """
    md, kept = answer_mod._finalize_global(
        "The process stalls at the review step [1].",
        [{"source_id": "REPORTS", "quote": "any words"}],
        [],
    )
    assert kept == []
    assert "(uncited)" in md


def test_global_ignores_superseded_reports(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair A1: a company-wide answer reads only the current map version.

    Two builds left contradictory company reports behind. The answer must be
    built from, and cite, only the newer one.
    """
    fake_embeds(monkeypatch, {})
    old = _seed_text(db, "Approvals take two days.", "old")
    new = _seed_text(db, "Approvals take three weeks.", "new")
    for version, title, text, source in (
        (1, "Company (old build)", "Approvals are fast, two days", old),
        (2, "Company", "Approvals are slow, three weeks", new),
    ):
        for level in (1, 2):
            db.execute(
                "INSERT INTO cmap.community (level, parent_id, title, report_md, "
                "findings, entity_ids, graph_version) "
                "VALUES (%s, NULL, %s, %s, %s, %s, %s)",
                (
                    level,
                    f"{title} L{level}",
                    f"# {title}\n\nSummary.\n\n## Findings",
                    json.dumps(
                        [
                            {
                                "text": f"{text} (level {level})",
                                "kind": "bottleneck",
                                "stance": "report",
                                "source_ids": [source],
                            }
                        ]
                    ),
                    [],
                    version,
                ),
            )
    db.commit()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    result = answer_question("How long do approvals take?", "global", [])
    assert result["mode_used"] == "global"
    assert "three weeks" in result["answer_md"]
    assert "two days" not in result["answer_md"]
    assert {item["source_id"] for item in result["citations"]} == {new}
    assert all("old build" not in item["title"] for item in result["communities"])
    report_section, passages = fake.prompts[-1].split("\nPASSAGES (", 1)
    assert "Approvals are fast, two days" not in report_section
    assert "Approvals take two days." in passages
    assert all("Company (old build)" not in prompt for prompt in fake.prompts)


# ------------------------------- H1: every sentence supported or marked


def test_unsupported_sentence_omitted(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A sentence that still fails after its rewrite moves to unknowns."""
    fake_embeds(monkeypatch, {})
    _seed_minimal(db)
    run_project()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.support.verdicts = {"robot": "not"}
    fake.support.rewrites = {"robot": "Robots cause every delay [1]."}
    fake.override = {
        "answer_md": (
            "The sign-off stalls at the licensor review step [1]. "
            "A robot army halts the sign-off step [1]."
        ),
        "unknowns": [],
    }
    result = answer_question(STALL_QUESTION, "local", [])
    assert "robot army" not in result["answer_md"]
    assert any("robot army" in topic for topic in result["unknowns"])
    assert result["supported_share"] == pytest.approx(1.0)
    assert len(fake.support.check_prompts) == 3  # two checks plus the re-check
    assert len(fake.support.rewrite_prompts) == 1
    assert result["answered"] is True
    # #520 H2: one surviving statement out of three is not an answer.
    fake.override["answer_md"] += " A robot king signs everything [1]."
    result = answer_question(STALL_QUESTION, "local", [])
    assert result["answered"] is False
    assert result["answer_md"].startswith("I couldn't verify a complete answer.")
    assert "licensor review step" in result["answer_md"]


def test_unsupported_sentence_rewrite_adopted(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """H1 policy: a rewrite the re-check finds supported is adopted, unmarked."""
    fake_embeds(monkeypatch, {})
    _seed_minimal(db)
    run_project()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.support.verdicts = {"robot": "not"}
    fake.support.rewrites = {
        "robot": "The sign-off stalls at the licensor review step [1]."
    }
    fake.override = {
        "answer_md": (
            "The sign-off stalls at the licensor review step [1]. "
            "A robot army halts the sign-off step [1]."
        ),
        "unknowns": [],
    }
    result = answer_question(STALL_QUESTION, "local", [])
    assert "A robot army" not in result["answer_md"]
    assert "robot" not in result["answer_md"]
    assert "(unsupported" not in result["answer_md"]
    assert result["supported_share"] == pytest.approx(1.0)


def test_uncited_sentence_omitted(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A sentence with no citation moves to unknowns."""
    fake_embeds(monkeypatch, {})
    _seed_minimal(db)
    run_project()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.support.verdicts = {"A bare claim": "not"}  # nor does the source beside it
    fake.override = {
        "answer_md": (
            "The sign-off stalls at the licensor review step [1]. "
            "A bare claim floats without any source at all."
        ),
        "unknowns": [],
    }
    result = answer_question(STALL_QUESTION, "local", [])
    assert "A bare claim" not in result["answer_md"]
    assert any("A bare claim" in topic for topic in result["unknowns"])
    assert result["supported_share"] == pytest.approx(1.0)


def test_global_cannot_cite_unseen_source(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """H1 gate: company-wide mode cites only sources present in the prompt."""
    fake_embeds(monkeypatch, {})
    seen = _seed_text(db, "The licensor sign-off stalls the release.", "seen")
    unseen = _seed_text(db, "A secret side process nobody saw.", "unseen")
    db.execute(
        "INSERT INTO cmap.community (level, parent_id, title, report_md, "
        "findings, entity_ids, graph_version) "
        "VALUES (1, NULL, %s, %s, %s, %s, 0)",
        (
            "Sign-off",
            "# Sign-off\n\nSummary.\n\n## Findings",
            json.dumps(
                [
                    {
                        "text": "Sign-off stalls the release",
                        "kind": "bottleneck",
                        "stance": "report",
                        "source_ids": [seen],
                    }
                ]
            ),
            [],
        ),
    )
    db.commit()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.support.verdicts = {"A side process": "not"}  # nor does the source beside it
    fake.override = {
        "answer_md": (
            "The release stalls at sign-off [1]. A side process hides the truth [2]."
        ),
        "citations": [
            {"source_id": seen, "finding": "Sign-off stalls the release"},
            {"source_id": unseen, "finding": "Sign-off stalls the release"},
        ],
        "unknowns": [],
    }
    result = answer_question("What stalls the release?", "global", [])
    assert [item["source_id"] for item in result["citations"]] == [seen]
    # H1: the quote is the prompt's supporting evidence text, not a chunk.
    assert result["citations"][0]["quote"] == "Sign-off stalls the release"
    assert result["citations"][0]["chunk_id"] is None
    assert "A side process hides the truth" not in result["answer_md"]
    assert any("A side process hides the truth" in topic for topic in result["unknowns"])
    assert result["supported_share"] == pytest.approx(1.0)


def test_staged_check_omits_unchecked_claims(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Past the support budget, unchecked sentences move to unknowns."""
    fake_embeds(monkeypatch, {})
    _seed_minimal(db)
    run_project()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    monkeypatch.setattr(answer_mod, "SUPPORT_PARALLEL_MAX", 1)
    monkeypatch.setattr(answer_mod, "SUPPORT_BUDGET_S", 0.0)
    fake.override = {
        "answer_md": (
            "The count reached 5 in 2026 [1]. "
            "plain claim alpha [1]. "
            "plain claim beta [1]."
        ),
        "unknowns": [],
    }
    result = answer_question(STALL_QUESTION, "local", [])
    assert "The count reached 5 in 2026. [1]" in result["answer_md"]
    assert "plain claim" not in result["answer_md"]
    assert sum("plain claim" in topic for topic in result["unknowns"]) == 2
    assert result["supported_share"] == pytest.approx(1.0)


# ------------------------------- C4: function-scoped answering with a budget


def _seed_functions(db: Any) -> dict[str, str]:
    """Two curated functions: Licensing and Logistics (the C1 row shape)."""
    ids: dict[str, str] = {}
    for key, name in (("licensing", "Licensing"), ("logistics", "Logistics")):
        row = db.execute(
            "INSERT INTO cmap.function (key, name, description) "
            "VALUES (%s, %s, '') RETURNING id::text",
            (key, name),
        ).fetchone()
        ids[key] = str(row[0])
    db.commit()
    return ids


def _seed_function_chunk(
    db: Any, function_id: str, text: str, tag: str, theta: float = 0.0
) -> str:
    """One chunk assigned to ``function_id`` at weight 0.9, embedding pinned."""
    source_id = _seed_text(db, text, tag)
    chunk_id = str(
        db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s", (source_id,)
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.9, 'auto')",
        (chunk_id, function_id),
    )
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_direction(theta)), chunk_id),
    )
    db.commit()
    return chunk_id


def test_scoped_answer_excludes_other_functions(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A Licensing question's context contains zero Logistics-only chunks."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    _seed_function_chunk(
        db,
        ids["licensing"],
        "The licensor sign-off is recorded in the licensing approval log.",
        "lic",
    )
    _seed_function_chunk(
        db,
        ids["logistics"],
        "The freight forwarder books the container in the logistics dispatch log.",
        "log",
    )
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    result = answer_question("How does the licensing approval log work?", "auto", [])
    assert [item["key"] for item in result["functions_consulted"]] == ["licensing"]
    assert "licensing approval log" in fake.prompts[0]
    assert all("logistics dispatch log" not in prompt for prompt in fake.prompts)


def test_handoff_neighbour_included(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """One hand-off hop across the function boundary is in scope; nothing else is."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    chunk_id = _seed_function_chunk(
        db,
        ids["licensing"],
        "The licensor review hands the package to freight booking.",
        "hand",
    )
    entities: dict[str, str] = {}
    for key, name, function_key, theta in (
        ("review", "Licensor review", "licensing", 0.0),
        ("handoff", "Freight hand-off", "logistics", 0.05),
        ("truck", "Truck booking", "logistics", 0.05),
    ):
        row = db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
            "mention_count, source_count) VALUES ('Step', %s, '', 1, 1) "
            "RETURNING id::text",
            (name,),
        ).fetchone()
        entity_id = str(row[0])
        entities[key] = entity_id
        db.execute(
            "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(theta)), entity_id),
        )
        db.execute(
            "INSERT INTO cmap.entity_function (entity_id, function_id, weight, "
            "origin) VALUES (%s, %s, 0.9, 'auto')",
            (entity_id, ids[function_key]),
        )
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, embedding, entity_id) "
            "VALUES (%s, 'Step', %s, %s, %s, %s::vector, %s)",
            (
                chunk_id,
                name,
                name.lower(),
                "the quoted hand-off step",
                vector_literal(_direction(theta)),
                entity_id,
            ),
        )
    for from_key, to_key, rel_type in (
        ("review", "handoff", "HANDS_OFF_TO"),
        ("review", "truck", "DEPENDS_ON"),
    ):
        from_row = db.execute(
            "SELECT id FROM cmap.mention WHERE entity_id = %s", (entities[from_key],)
        ).fetchone()
        to_row = db.execute(
            "SELECT id FROM cmap.mention WHERE entity_id = %s", (entities[to_key],)
        ).fetchone()
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
            "rel_type, description, stance, confidence, quote) "
            "VALUES (%s, %s, %s, %s, '', 'practice', 1.0, '')",
            (chunk_id, from_row[0], to_row[0], rel_type),
        )
    db.commit()
    run_project()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    result = answer_question("How does the licensor review hand off work?", "auto", [])
    prompt = fake.prompts[0]
    assert "Freight hand-off" in prompt
    assert "Truck booking" not in prompt
    assert [item["key"] for item in result["functions_consulted"]] == ["licensing"]


def test_similarity_floor_returns_dont_know(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """The similarity floor: nearest-of-nothing is never evidence."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    _seed_function_chunk(
        db,
        ids["licensing"],
        "The catering menu lists spring rolls.",
        "far",
        theta=1.4,
    )
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    result = answer_question("Where does the licensing approval stall?", "auto", [])
    assert "don't know" in result["answer_md"].casefold()
    assert result["citations"] == []
    assert result["context_tokens"] == 0
    assert fake.calls == ["route"]
    assert "spring rolls" not in "".join(fake.prompts)


@pytest.mark.parametrize("with_decisions", [False, True])
def test_context_never_exceeds_budget(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any, with_decisions: bool
) -> None:
    """The hard ceiling (BRAIN_ANSWER_CONTEXT_TOKENS) is never exceeded."""
    monkeypatch.setenv("BRAIN_ANSWER_CONTEXT_TOKENS", "300")
    get_settings.cache_clear()
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    texts = [
        (
            f"Procedure step {index}: the licensing desk records the batch total "
            f"and forwards the file for counter-signature on page {index}. "
        )
        * 4
        for index in range(8)
    ]
    for index, text in enumerate(texts):
        _seed_function_chunk(db, ids["licensing"], text, f"b{index}")
    precedents = [
        f"[ACTIVE PRECEDENT — APPROVAL] Approval for batch {index}. "
        + "The desk retained a signed copy for the batch. " * 5
        for index in range(6)
    ]
    if with_decisions:
        monkeypatch.setattr(
            answer_mod,
            "_select_decisions",
            lambda *_: (precedents, [{"chunk_id": ids["licensing"]}] * len(precedents)),
        )
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    result = answer_question("How does the licensing desk record batches?", "auto", [])
    assert result["context_tokens"] <= 300
    shown = [text for text in texts if text in fake.prompts[0]]
    assert shown
    assert len(shown) < len(texts)
    if with_decisions:
        assert (
            0
            < sum(line.strip() in fake.prompts[0] for line in precedents)
            < len(precedents)
        )


def test_short_alias_not_substring_matched(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Alias seeding matches on word boundaries and never for short aliases."""
    fake_embeds(monkeypatch, {})
    source_id = _seed_text(
        db, "The concatenate and wait steps of the lab process.", "alias"
    )
    chunk_id = str(
        db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s", (source_id,)
        ).fetchone()[0]
    )
    names = {"trap": "Substring trap", "lab": "Lab process"}
    entity_ids: dict[str, str] = {}
    for key, name in names.items():
        row = db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
            "mention_count, source_count) VALUES ('Step', %s, '', 1, 1) "
            "RETURNING id::text",
            (name,),
        ).fetchone()
        entity_ids[key] = str(row[0])
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, entity_id) "
            "VALUES (%s, 'Step', %s, %s, %s, %s)",
            (chunk_id, name, name.lower(), "the lab process", entity_ids[key]),
        )
    for alias in ("it", "cat"):
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name) "
            "VALUES (%s, 'Step', %s)",
            (entity_ids["trap"], alias),
        )
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name) "
        "VALUES (%s, 'Step', 'lab')",
        (entity_ids["lab"],),
    )
    db.commit()
    question = "the concatenate and wait steps of the lab process"
    vector = [1.0 / math.sqrt(_dims())] * _dims()
    selected = answer_mod._select_entities(question, vector, False, None)
    found = {item["name"] for item in selected}
    assert "Lab process" in found
    assert "Substring trap" not in found


def _seed_search_entity(db: Any, chunk_id: str, name: str, theta: float) -> str:
    entity_id = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, embedding, "
        "mention_count, source_count) VALUES ('Step', %s, %s::vector, 1, 1) "
        "RETURNING id::text",
        (name, vector_literal(_direction(theta))),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "SELECT id, 'Step', %s, %s, text, %s FROM cmap.chunk WHERE id = %s",
        (name, name.lower(), entity_id, chunk_id),
    )
    return entity_id


def test_graph_scope_is_checked_per_candidate(answer_env: None, db: Any) -> None:
    """#1920: the graph step asks only about what it reached, and the same rule
    holds: the function's own entities and one hand-off or sequence step out."""
    functions = _seed_functions(db)
    names = ("own", "after", "before", "applies", "two_steps", "other", "weak")
    ids = {
        name: str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name) "
                "VALUES ('Step', %s) RETURNING id::text",
                (f"scope {name}",),
            ).fetchone()[0]
        )
        for name in names
    }
    for name, key, weight in (
        ("own", "licensing", 0.9),
        ("other", "logistics", 0.9),
        ("weak", "licensing", 0.1),
    ):
        db.execute(
            "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
            "VALUES (%s, %s, %s, 'auto')",
            (ids[name], functions[key], weight),
        )
    db.commit()
    graph = answer_mod.connect_graph(get_settings())
    for from_name, kind, to_name in (
        ("own", "PRECEDES", "after"),
        ("before", "HANDS_OFF_TO", "own"),
        ("own", "APPLIES_TO", "applies"),
        ("after", "PRECEDES", "two_steps"),
    ):
        graph.query(
            "MERGE (a:Entity {id: $a}) MERGE (b:Entity {id: $b}) "
            f"CREATE (a)-[:{kind}]->(b)",
            {"a": ids[from_name], "b": ids[to_name]},
        )
    try:
        allowed = answer_mod._in_functions(
            graph, list(ids.values()), [functions["licensing"]]
        )
        assert allowed == {ids["own"], ids["after"], ids["before"]}
        assert answer_mod._in_functions(graph, [], [functions["licensing"]]) == set()
    finally:
        graph.query(
            "MATCH (a:Entity) WHERE a.id IN $ids DETACH DELETE a",
            {"ids": list(ids.values())},
        )


def test_entity_search_preserves_scope_and_floor(answer_env: None, db: Any) -> None:
    functions = _seed_functions(db)
    outside_chunk = _seed_function_chunk(
        db, functions["logistics"], "Freight dispatch is recorded.", "outside-search"
    )
    inside_chunk = _seed_function_chunk(
        db, functions["licensing"], "Refreshments are listed.", "inside-search"
    )
    outside = _seed_search_entity(db, outside_chunk, "Freight dispatch", 0.0)
    inside = _seed_search_entity(db, inside_chunk, "Refreshments", 1.4)
    db.commit()

    for entity_id, function_key in ((inside, "licensing"), (outside, "logistics")):
        db.execute(
            "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.9, 'auto')",
            (entity_id, functions[function_key]),
        )
    db.commit()

    question = "Who approves artwork?"
    vector = _direction(0.0)
    licensing, logistics = functions["licensing"], functions["logistics"]
    assert answer_mod._select_entities(question, vector, function_ids=[]) == []
    assert answer_mod._select_entities(question, vector, function_ids=[licensing]) == []
    selected = answer_mod._select_entities(
        question, vector, function_ids=[licensing, logistics]
    )
    assert [item["id"] for item in selected] == [outside]


def test_entity_search_retains_eligible_evidence(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    licensing = _seed_functions(db)["licensing"]
    passages = (
        "Licensing approval requires a written sign-off.",
        "Licensing approval used to require a stamp.",
        "Licensing approval was reported to require no review.",
    )
    live_chunk, old_chunk, retracted_chunk = [
        _seed_function_chunk(db, licensing, passage, f"search-evidence-{index}")
        for index, passage in enumerate(passages)
    ]
    live_source, old_source, retracted_source = [
        db.execute(
            "SELECT source_id::text FROM cmap.chunk WHERE id = %s", (chunk,)
        ).fetchone()[0]
        for chunk in (live_chunk, old_chunk, retracted_chunk)
    ]
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'admin', now())",
        (live_source, old_source),
    )
    db.execute(
        "UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (retracted_source,)
    )
    present = _seed_search_entity(db, live_chunk, "Approval checkpoint", 0.0)
    historical = _seed_search_entity(db, old_chunk, "Former practice", 1.4)
    retracted = _seed_search_entity(db, retracted_chunk, "Withdrawn practice", 1.4)
    lexical = _seed_search_entity(db, live_chunk, "Lexicalbeacon", 1.4)
    alias = _seed_search_entity(db, live_chunk, "Sign-off record", 1.4)
    directory = _seed_search_entity(db, live_chunk, "Staff directory", 1.4)
    scope = [present, historical, retracted, lexical, alias, directory]
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "SELECT entity_id, %s, 0.9, 'auto' FROM unnest(%s::uuid[]) AS entity_id",
        (licensing, scope),
    )
    for entity_id, name, source in (
        (present, "currentwhistle", None),
        (historical, "pastwhistle", None),
        (retracted, "retractwhistle", None),
        (alias, "aliaswhistle", None),
        (alias, "aliasbell", None),
        (alias, "xy", None),
        (directory, "directorywhistle", "directory_employee_identity"),
    ):
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
            "VALUES (%s, 'Step', %s, %s)",
            (entity_id, name, source),
        )
    db.commit()

    question = (
        "Who owns Lexicalbeacon, currentwhistle, aliaswhistle, aliasbell, "
        "pastwhistle, retractwhistle and directorywhistle?"
    )
    strategies: list[str] = []
    current = answer_mod._select_entities(
        question, _direction(0.0), function_ids=[licensing], strategies=strategies
    )
    assert [item["id"] for item in current] == [present, lexical, alias]
    assert strategies == ["entity_lexical"]
    history = answer_mod._select_entities(
        question, _direction(0.0), include_history=True, function_ids=[licensing]
    )
    assert [item["id"] for item in history[:2]] == [present, lexical]
    assert {item["id"] for item in history[2:]} == {historical, alias}

    fake_embeds(monkeypatch, {})
    graph = Mock(**{"query.return_value.result_set": []})
    monkeypatch.setattr(answer_mod, "connect_graph", lambda _settings: graph)
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    fake.override = {"answer_md": "Licensing approval requires a written sign-off. [1]"}
    result = answer_question("How does licensing approval work?", "auto", [])
    assert [item["id"] for item in result["entities"]] == [present]
    assert [
        (citation["source_id"], citation["quote"]) for citation in result["citations"]
    ] == [(live_source, passages[0])]
    assert all(passage not in "".join(fake.prompts) for passage in passages[1:])


@pytest.mark.parametrize("scoped", [True, False])
def test_entity_signatures_find_what_the_index_walk_finds(
    answer_env: None, db: Any, scoped: bool
) -> None:
    """#1920: ranking every signature gives the same entities, in the same scope."""
    functions = _seed_functions(db)
    ids = {}
    for name, theta, function in (
        ("Near inside", 0.1, "licensing"),
        ("Farther inside", 0.4, "licensing"),
        ("Near outside", 0.0, "logistics"),
    ):
        chunk = _seed_function_chunk(db, functions[function], f"{name} is recorded.", name)
        ids[name] = _seed_search_entity(db, chunk, name, theta)
        db.execute(
            "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.9, 'auto')",
            (ids[name], functions[function]),
        )
    scope = [functions["licensing"]] if scoped else None
    state = "UPDATE cmap.entity_signature_backfill SET done_at = "

    def found() -> list[str]:
        db.commit()
        rows = answer_mod._select_entities(
            "What is recorded?", _direction(0.0), function_ids=scope
        )
        return [row["id"] for row in rows]

    db.execute(state + "NULL")
    walked = found()
    db.execute(state + "now()")
    try:
        assert found() == walked
        assert (ids["Near outside"] in walked) is not scoped
        assert ids["Near inside"] in walked
    finally:
        db.execute(state + "NULL")
        db.commit()


def test_graph_step_scores_the_signature_pool_exactly(
    answer_env: None, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1920: choosing by signature first keeps the same nodes and links, and
    reads the stored vectors of the chosen ones only."""
    noise = random.Random(1920)
    question = [noise.gauss(0, 1) for _ in range(_dims())]

    def near(spread: float) -> str:
        return vector_literal([v + spread * noise.gauss(0, 1) for v in question])

    ids = [
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, embedding) "
            "VALUES ('Step', %s, %s::vector) RETURNING id::text",
            (f"pool {n}", near(0.3 + n * 0.2)),
        ).fetchone()[0]
        for n in range(40)
    ]
    bare = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Step', 'pool bare') RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    seed, others = ids[-1], [*ids[:-1], bare]
    graph = answer_mod.connect_graph(get_settings())
    graph.query("CREATE (:Entity {id: $id, type: 'Step', name: 'seed'})", {"id": seed})
    for other in others:
        graph.query(
            "MATCH (a:Entity {id: $a}) "
            "CREATE (a)-[:PRECEDES]->(:Entity {id: $b, type: 'Step', name: $b})",
            {"a": seed, "b": other},
        )
    seeds = [{"id": seed, "type": "Step", "name": "seed", "description": ""}]
    monkeypatch.setattr(answer_mod, "GRAPH_NODE_CAP", 5)
    chosen: list[list[str]] = []
    pick = answer_mod._nearest_by_signature

    def spy(*args: Any) -> list[str]:
        chosen.append(pick(*args))
        return chosen[-1]

    monkeypatch.setattr(answer_mod, "_nearest_by_signature", spy)
    state = "UPDATE cmap.entity_signature_backfill SET done_at = "
    try:
        db.execute(state + "NULL")
        db.commit()
        exact = answer_mod._graph_context(seeds, get_settings(), question)
        assert not chosen
        db.execute(state + "now()")
        db.commit()
        monkeypatch.setattr(answer_mod, "GRAPH_EXACT_POOL", 15)
        assert answer_mod._graph_context(seeds, get_settings(), question) == exact
        assert len(chosen[0]) == 15
        assert len(exact[0]) == 5
    finally:
        db.execute(state + "NULL")
        db.commit()
        graph.query(
            "MATCH (a:Entity) WHERE a.id IN $ids DETACH DELETE a",
            {"ids": [seed, *others]},
        )


def test_followup_inherits_function(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """History is classified with the question, so follow-ups inherit scope."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    _seed_function_chunk(
        db,
        ids["licensing"],
        "The licensor sign-off is recorded in the licensing approval log.",
        "lic",
    )
    _seed_function_chunk(
        db,
        ids["logistics"],
        "The freight forwarder books the container in the logistics dispatch log.",
        "log",
    )
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_responses = {
        "licensing": [{"key": "licensing", "weight": 0.9}],
        "logistics": [{"key": "logistics", "weight": 0.9}],
    }
    first = answer_question("How does the licensing approval log work?", "auto", [])
    assert [item["key"] for item in first["functions_consulted"]] == ["licensing"]
    history = [
        {"role": "user", "content": "How does the licensing approval log work?"},
        {"role": "assistant", "content": first["answer_md"]},
    ]
    result = answer_question("Why does it stall there?", "auto", history)
    assert [item["key"] for item in result["functions_consulted"]] == ["licensing"]
    assert "licensing approval log" in fake.route_prompts[1]
    assert all("logistics dispatch log" not in prompt for prompt in fake.prompts)


def test_low_routing_confidence_uses_one_hybrid_prompt(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Low routing confidence: the top function plus the company report, one prompt."""
    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    _seed_function_chunk(
        db,
        ids["licensing"],
        "The licensor sign-off is recorded in the licensing approval log.",
        "lic",
    )
    db.execute(
        "INSERT INTO cmap.community (level, parent_id, title, report_md, "
        "findings, entity_ids, graph_version) "
        "VALUES (2, NULL, 'Company', %s, %s, %s, 0)",
        (
            "# Company\n\nCompany-wide view.\n\n## Findings",
            json.dumps(
                [
                    {
                        "text": "Approvals queue up at the licensor review",
                        "kind": "bottleneck",
                        "stance": "report",
                        "source_ids": [],
                    }
                ]
            ),
            [],
        ),
    )
    db.commit()
    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.3}]
    result = answer_question("What are the biggest problems?", "auto", [])
    assert result["mode_used"] == "hybrid"
    assert fake.calls == ["route", "local"]
    prompt = fake.prompts[0]
    assert "licensing approval log" in prompt
    assert "Company-wide view." in prompt
    assert [item["key"] for item in result["functions_consulted"]] == ["licensing"]


def test_rag_only_chunk_remains_searchable_by_answer(
    answer_env: None, db: Any
) -> None:
    """#607 phase 1: map_eligible=false (rag_only) embedded chunks stay searchable in /answer."""
    ids = _seed_functions(db)
    chunk_id = _seed_function_chunk(
        db,
        ids["licensing"],
        "VDC83DYMM14 retail routine shipment confirmed for Ross.",
        "rag-only-search",
        theta=0.0,
    )
    db.execute(
        "UPDATE cmap.source SET ingest_tier = 'rag_only', map_eligible = false "
        "WHERE id = (SELECT source_id FROM cmap.chunk WHERE id = %s)",
        (chunk_id,),
    )
    db.commit()

    hits = answer_mod._select_chunks(
        _direction(0.0), [], include_history=False, function_ids=[ids["licensing"]]
    )
    assert [h["id"] for h in hits] == [chunk_id]
    assert "VDC83DYMM14 retail routine shipment confirmed for Ross." in hits[0]["text"]


def test_text_of_a_waiting_name_is_found_by_word_and_by_meaning(
    answer_env: None, db: Any
) -> None:
    """#768: a rare name from email stays unlinked; its passage must not hide."""
    ids = _seed_functions(db)
    chunk_id = _seed_function_chunk(
        db, ids["licensing"], "Use VSV4ADYWP02 on 0.18mm paper.", "waiting-name"
    )
    db.execute(
        "UPDATE cmap.source SET origin = 'email' "
        "WHERE id = (SELECT source_id FROM cmap.chunk WHERE id = %s)",
        (chunk_id,),
    )
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, waits_since) "
        "VALUES (%s, 'Product', 'VSV4ADYWP02', 'vsv4adywp02', 'VSV4ADYWP02', now())",
        (chunk_id,),
    )
    db.commit()

    def found(theta: float, question: str | None) -> list[str]:
        hits = answer_mod._select_chunks(_direction(theta), [], question=question)
        return [hit["id"] for hit in hits]

    assert found(0.0, None) == [chunk_id]  # by meaning alone
    far = math.pi / 2  # nothing in common with the passage's vector
    assert found(far, None) == []
    assert found(far, "What is VSV4ADYWP02?") == [chunk_id]  # by word alone


@pytest.fixture()
def report_functions(db: Any) -> dict[str, str]:
    functions = _seed_functions(db)
    source_id = _seed_text(db, "Review shipment papers.", "report-functions")
    (entity_id,) = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description) "
        "VALUES ('Step', 'Review shipment papers', '') RETURNING id"
    ).fetchone()
    db.execute(
        "INSERT INTO cmap.mention "
        "(chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
        "SELECT id, 'Step', text, lower(text), text, %s FROM cmap.chunk WHERE source_id = %s",
        (entity_id, source_id),
    )
    for function_id in functions.values():
        db.execute(
            "INSERT INTO cmap.entity_function (entity_id, function_id, weight) VALUES (%s, %s, 1)",
            (entity_id, function_id),
        )
    db.commit()
    return functions


def _seed_reports(db: Any, rows: tuple[tuple[int, str | None, str, int], ...]) -> None:
    for level, function_id, title, version in rows:
        db.execute(
            "INSERT INTO cmap.community (level, parent_id, title, report_md, "
            "findings, entity_ids, graph_version, function_id) "
            "VALUES (%s, NULL, %s, %s, '[]'::jsonb, %s, %s, %s)",
            (level, title, f"# {title} report", [], version, function_id),
        )
    db.commit()


def test_reports_survive_an_unfinished_newer_build(
    db: Any, report_functions: dict[str, str]
) -> None:
    """#768: a build that only got as far as level 0 must not blank the reports.

    Each function keeps its newest report and the company keeps its newest
    one; older copies of the same report stay out.
    """
    from brain.answer.answer import _load_reports

    functions = report_functions
    _seed_reports(db, (
        (0, None, "Cluster from the unfinished build", 5),
        (1, functions["licensing"], "Licensing (old copy)", 2),
        (1, functions["licensing"], "Licensing", 4),
        (1, functions["logistics"], "Logistics", 3),
        (1, None, "Legacy function-less report", 1),
        (2, None, "Company (old copy)", 2),
        (2, None, "Company", 3),
    ))

    assert [report["title"] for report in _load_reports()] == [
        "Licensing",
        "Logistics",
        "Company",
    ]
    assert [
        report["title"]
        for report in _load_reports(level=1, function_ids=[functions["logistics"]])
    ] == ["Logistics"]


@pytest.mark.parametrize("deactivate", [True, False], ids=["inactive", "unassigned"])
def test_reports_exclude_a_function_dropped_by_a_completed_build(
    db: Any, report_functions: dict[str, str], deactivate: bool
) -> None:
    from brain.answer.answer import _load_reports

    retired_id = report_functions["logistics"]
    if deactivate:
        db.execute("UPDATE cmap.function SET active = false WHERE id = %s", (retired_id,))
    else:
        db.execute("DELETE FROM cmap.entity_function WHERE function_id = %s", (retired_id,))
    _seed_reports(db, (
        (1, retired_id, "Logistics from the previous build", 3),
        (1, report_functions["licensing"], "Licensing", 4),
        (2, None, "Company", 4),
    ))

    assert [report["title"] for report in _load_reports()] == ["Licensing", "Company"]
    assert _load_reports(level=1, function_ids=[retired_id]) == []


def test_drop_hidden_findings_strips_retracted_source_ids_and_writes_trace(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#768: mixed-source findings strip hidden/retracted IDs so answers still trace."""
    from brain.answer.answer import flush_traces

    fake_embeds(monkeypatch, {})
    visible_id = _seed_text(db, "Approved licensing process.", "visible-finding-src")
    retracted_id = _seed_text(db, "Old retracted licensing note.", "retracted-finding-src")
    db.execute(
        "UPDATE cmap.source SET retracted_at = now() WHERE id = %s",
        (retracted_id,),
    )
    db.execute(
        "INSERT INTO cmap.community (level, parent_id, title, report_md, "
        "findings, entity_ids, graph_version) "
        "VALUES (2, NULL, %s, %s, %s, %s, 1)",
        (
            "Company",
            "# Company\n\nSummary.\n\n## Findings",
            json.dumps(
                [
                    {
                        "text": "Licensing process requires sign-off",
                        "kind": "process",
                        "stance": "report",
                        "source_ids": [visible_id, retracted_id],
                    }
                ]
            ),
            [],
        ),
    )
    db.commit()

    fake = fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    fake.override = {
        "answer_md": "Licensing process requires sign-off [1].",
        "citations": [{"source_id": visible_id}],
        "unknowns": [],
    }
    result = answer_question("What does licensing require?", "global", [])
    flush_traces()

    assert all(retracted_id not in prompt for prompt in fake.prompts)
    row = db.execute(
        "SELECT source_ids::text[] FROM cmap.answer_trace WHERE id = %s::uuid",
        (result["trace_id"],),
    ).fetchone()
    assert row is not None
    assert set(row[0]) == {visible_id}


# ------------------------------------------------- C1 calculations and advice

from brain.answer import calc as calc_mod  # noqa: E402

_C1_SOURCES = {f"src-{n}" for n in range(5)}


def _delay_calc(kind: str = "median", unit: str = "hours") -> calc_mod.Calculation:
    values = [2.0, 4.0, 6.0, 10.0, 30.0]
    return calc_mod.Calculation(
        kind=kind,
        unit=unit,
        population="licensing tasks",
        inputs=[
            calc_mod.Input(f"task-{n}", value, (f"src-{n}",))
            for n, value in enumerate(values)
        ],
    )


def _all_visible(ids: set[str]) -> set[str]:
    return ids & _C1_SOURCES


class _TitlePool:
    """A database that knows the title of every source it is asked about."""

    def connection(self) -> Any:
        from contextlib import nullcontext

        return nullcontext(self)

    def execute(self, _sql: str, params: list[Any]) -> Any:
        return Mock(fetchall=lambda: [(sid, f"Title of {sid}") for sid in params[0]])


def _verify_calc_sentence(
    monkeypatch: pytest.MonkeyPatch,
    sentence: str,
    registered: list[calc_mod.Calculation],
    visible: Any = _all_visible,
) -> dict[str, Any]:
    calc_mod.reset()
    for item in registered:
        calc_mod.register(item)
    monkeypatch.setattr(calc_mod, "visible_source_ids", lambda _emp=None: visible)
    monkeypatch.setattr(answer_mod, "get_pool", _TitlePool)
    usage: dict[str, int] = {}
    result = answer_mod._verify_support(
        {"answer_md": sentence, "citations": [], "unknowns": []},
        get_settings(),
        usage,
    )
    result["_usage"] = usage
    return result


def test_recompute_aggregate_support(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan §10 C1: reproducible results stand without a quote; tampering fails."""
    median = _delay_calc()
    p90 = _delay_calc("p90")
    rate = calc_mod.Calculation(
        kind="rate",
        unit="percent",
        population="licensing tasks",
        inputs=median.inputs,
        numerator_ids=("task-0", "task-1"),
    )
    assert median.result == 6.0 and median.denominator == 5
    assert p90.result == pytest.approx(22.0)
    assert rate.result == pytest.approx(40.0)
    m, r = f"[calc:{median.id}]", f"[calc:{rate.id}]"

    accepted = _verify_calc_sentence(
        monkeypatch,
        f"The median is 6.0 hours across 5 licensing tasks {m}. "
        f"Rate: 40% of 5 licensing tasks {r}.",
        [median, rate],
    )
    assert "6.0 hours" in accepted["answer_md"] and "40%" in accepted["answer_md"]
    assert calc_mod.CALC_TAG in accepted["answer_md"]
    assert "[calc:" not in accepted["answer_md"]
    assert accepted["supported_share"] == pytest.approx(1.0)
    assert accepted["_usage"]["calc_rejected"] == 0
    assert {item["kind"] for item in accepted["calculations"]} == {"median", "rate"}
    assert all(
        {"id", "kind", "method", "label", "scope", "display_value", "denominator",
         "verified_at", "input_record_count", "input_source_count", "input_sources"}
        <= item.keys()
        for item in accepted["calculations"]
    )

    swapped = calc_mod.Calculation(
        kind="median",
        unit="hours",
        population="licensing tasks",
        inputs=[
            calc_mod.Input(f"other-{n}", v, (f"src-{n}",))
            for n, v in enumerate([1.0, 5.0, 6.0, 12.0, 34.0])
        ],
    )
    assert swapped.id != median.id
    rejected = {
        "changed count": f"The median is 6.0 hours across 6 licensing tasks {m}.",
        "changed result": f"The median is 7.0 hours across 5 licensing tasks {m}.",
        "swapped numbers": f"The median is 5 hours across 6 licensing tasks {m}.",
        "narrowed cohort": f"The median is 6.0 hours across 5 open licensing tasks {m}.",
        "changed statistic": f"The arithmetic mean is 6.0 hours across 5 licensing tasks {m}.",
        "appended clause": f"The median is 6.0 hours across 5 licensing tasks, all overdue {m}.",
        "wrong units": f"The median is 6.0 days across 5 licensing tasks {m}.",
        "swapped population": f"The median is 6.0 hours across 5 open orders {m}.",
        "causal": (
            f"The median is 6.0 hours across 5 licensing tasks because of licensor delays {m}."
        ),
        "unknown id": "The median is 6.0 hours across 5 licensing tasks [calc:deadbeef].",
    }
    for label, sentence in rejected.items():
        out = _verify_calc_sentence(monkeypatch, sentence, [median])
        assert "6.0" not in out["answer_md"] and "7.0" not in out["answer_md"], label
        assert out["unknowns"], label
        assert out["calculations"] == []
        assert out["_usage"]["calc_rejected"] == 1, label

    # Same total, different population: another calculation's id does not
    # verify a sentence when that calculation was never produced here.
    out = _verify_calc_sentence(
        monkeypatch,
        f"The median is 6.0 hours across 5 licensing tasks [calc:{swapped.id}].",
        [median],
    )
    assert "6.0" not in out["answer_md"]

    empty = calc_mod.Calculation(
        kind="rate", unit="percent", population="licensing tasks", inputs=[]
    )
    assert empty.result is None and empty.denominator == 0
    out = _verify_calc_sentence(
        monkeypatch,
        f"0% of 0 licensing tasks were late [calc:{empty.id}].",
        [empty],
    )
    assert "0%" not in out["answer_md"]

    # Revoked input: one source no longer visible withdraws the whole result.
    revoked = _verify_calc_sentence(
        monkeypatch,
        f"The median is 6.0 hours across 5 licensing tasks {m}.",
        [median],
        visible=lambda ids: ids & (_C1_SOURCES - {"src-4"}),
    )
    assert "6.0" not in revoked["answer_md"]
    assert revoked["unknowns"] == ["Could not verify a calculation."]
    assert revoked["calculations"] == []
    assert revoked["_usage"]["calc_rejected"] == 1


def test_calculation_permission_is_rechecked_per_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C1 access: the reader's own rights decide whether a calculation stands."""
    median = _delay_calc()
    seen: list[str | None] = []

    def visible_for(employee_id: str | None = None) -> Any:
        seen.append(employee_id)
        if employee_id == "restricted-reader":
            return lambda ids: ids & {"src-0"}
        return _all_visible

    calc_mod.reset()
    calc_mod.register(median)
    monkeypatch.setattr(calc_mod, "visible_source_ids", visible_for)
    token = answer_mod._EMPLOYEE_ID.set("restricted-reader")
    try:
        out = answer_mod._verify_support(
            {
                "answer_md": (
                    f"The median is 6.0 hours across 5 licensing tasks [calc:{median.id}]."
                ),
                "citations": [],
                "unknowns": [],
            },
            get_settings(),
            {},
        )
    finally:
        answer_mod._EMPLOYEE_ID.reset(token)
    assert seen == ["restricted-reader"]
    assert "6.0" not in out["answer_md"]
    assert out["calculations"] == []


def test_ranked_first_action_is_verified_and_references_revoke_with_any_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = [
        calc_mod.Input("a1", 1.0, ("src-0",)),
        calc_mod.Input("a2", 1.0, ("src-1",)),
        calc_mod.Input("b1", 1.0, ("src-2",)),
    ]
    action = calc_mod.Calculation(
        "first_action", "actions", "synthetic exception roll-up", inputs,
        label="Recommended first action by evidenced count",
        action_groups=(("Licensing", ("a1", "a2")), ("Sampling", ("b1",))),
    )
    marker = f"[calc:{action.id}]"
    sentence = f"Recommended first action by evidenced count: {action.expected_action} {marker}."
    accepted = _verify_calc_sentence(monkeypatch, sentence, [action])
    assert "(calculated)" in accepted["answer_md"]
    assert "(uncited)" not in accepted["answer_md"]
    assert accepted["unknowns"] == []
    assert accepted["supported_share"] == pytest.approx(1.0)
    assert [item["kind"] for item in accepted["calculations"]] == ["first_action"]

    for tampered in (
        f"Recommended first action by evidenced count: review exceptions in Sampling {marker}.",
        f"Recommended first action by evidenced count: reorganize everything {marker}.",
        f"Recommended first action by evidenced count: {action.expected_action} because of factory delays {marker}.",
    ):
        rejected = _verify_calc_sentence(monkeypatch, tampered, [action])
        assert marker not in rejected["answer_md"]
        assert rejected["unknowns"]
        assert rejected["calculations"] == []

    revoked = _verify_calc_sentence(
        monkeypatch, sentence, [action], visible=lambda ids: ids - {"src-2"}
    )
    assert marker not in revoked["answer_md"]
    assert revoked["calculations"] == []

    # Revoking access between check and title lookup drops the whole reference.
    calc_mod.reset()
    calc_mod.register(action)
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [("src-0", "Title 0"), ("src-1", "Title 1")]
    pool = MagicMock()
    pool.connection.return_value = nullcontext(conn)
    monkeypatch.setattr(answer_mod, "get_pool", lambda: pool)
    assert answer_mod._build_calculation_references([action.id], "2026-12-17T00:00:00Z", lambda ids: set(ids)) == []


def test_a_source_hidden_during_the_check_drops_only_what_rests_on_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#520: the first action rests on every record, so one source can take it alone."""
    areas = {"Sampling": "src-0", "Licensing": "src-1", "Quality": "src-2", "Sales": "src-3"}
    inputs = [calc_mod.Input(f"r-{name}", 1.0, (src,)) for name, src in areas.items()]
    counts = [
        calc_mod.Calculation("count", "records", f"recorded in {item.record_id[2:]}", [item])
        for item in inputs[:3]
    ]
    first = calc_mod.Calculation(
        "first_action", "actions", "exception roll-up", inputs,
        label="Recommended first action by evidenced count",
        action_groups=tuple((i.record_id[2:], (i.record_id,)) for i in inputs),
    )
    answer = "\n\n".join(
        [f"Count 1 {c.population} [calc:{c.id}]." for c in counts]
        + [f"{first.label}: {first.expected_action} [calc:{first.id}]."]
    )
    # The checks see every source; the last one is hidden before the references are built.
    seen = iter([_all_visible, lambda ids: _all_visible(ids) - {"src-3"}])

    def visible_for(_emp: str | None = None) -> Any:
        return next(seen)

    calc_mod.reset()
    for item in [*counts, first]:
        calc_mod.register(item)
    monkeypatch.setattr(calc_mod, "visible_source_ids", visible_for)
    monkeypatch.setattr(answer_mod, "get_pool", _TitlePool)
    out = answer_mod._verify_support(
        {"answer_md": answer, "citations": [], "unknowns": []}, get_settings(), {}
    )
    assert [c["kind"] for c in out["calculations"]] == ["count"] * 3
    assert first.label not in out["answer_md"]
    assert out["unknowns"] == ["Could not verify a calculation."]
    assert "calculation left out: kind=first_action sources=4 not_visible=1 no_title=0" in (
        caplog.text
    )
    assert "src-" not in caplog.text


class _RollupPool:
    """Decision rows and source titles; a hidden source is in neither."""

    def __init__(self, rows: list[tuple[Any, ...]], hidden: set[str]) -> None:
        self.rows, self.hidden = rows, hidden

    def connection(self) -> Any:
        from contextlib import nullcontext

        return nullcontext(self)

    def transaction(self) -> Any:
        from contextlib import nullcontext

        return nullcontext()

    def execute(self, sql: str, params: Any = None) -> Any:
        if "cmap.decision_record" in sql:
            found = [row for row in self.rows if row[1] not in self.hidden]
        elif "s.title" in sql:
            found = [(sid, sid) for sid in params[0] if sid not in self.hidden]
        else:
            found = []
        return Mock(fetchall=lambda: found)


# Hidden before the check, or between the check and the references.
@pytest.mark.parametrize("unchecked", [0, 1])
@pytest.mark.parametrize(
    "gone, product, action",
    [
        # One record that was no exception, as in the live case: the area is counted again.
        ({"s5"}, "about 1 recorded in Product in the last 12 months among 1 decisions", "Licensing"),
        # The whole area gone: its count stays out.
        ({"s4", "s5"}, None, "Licensing"),
        # The leading area gone: the advice is the new one.
        (
            {"s1", "s2"},
            "about 1 recorded in Product in the last 12 months among 2 decisions",
            "Product and Sampling (tied)",
        ),
    ],
)
def test_a_calculation_that_loses_a_source_during_the_check_is_worked_out_again(
    monkeypatch: pytest.MonkeyPatch,
    gone: set[str],
    product: str | None,
    action: str,
    unchecked: int,
) -> None:
    """#1921: the number comes from what the reader may still see."""
    rows = [
        ("d1", "s1", "Licensing", "exception", False),
        ("d2", "s2", "Licensing", "override", False),
        ("d3", "s3", "Sampling", "exception", False),
        ("d4", "s4", "Product", "exception", False),
        ("d5", "s5", "Product", "approval", False),
    ]
    hidden: set[str] = set()
    monkeypatch.setattr(answer_mod, "get_pool", lambda: _RollupPool(rows, hidden))
    monkeypatch.setattr(answer_mod, "load_functions", lambda _: [])
    calc_mod.reset()
    lines = answer_mod._exception_rollup_lines("Where do we make the most exceptions?")
    claims = [line.split(": ", 1)[1] for line in lines if line.startswith("VERIFIED")]
    product_claim = next(c for c in claims if "recorded in Product" in c)

    seen: list[int] = []

    def visible_for(_emp: str | None = None) -> Any:
        if len(seen) >= unchecked:
            hidden.update(gone)
        seen.append(1)
        return lambda ids: ids - hidden

    monkeypatch.setattr(calc_mod, "visible_source_ids", visible_for)
    out = answer_mod._verify_support(
        {
            "answer_md": f"- {product_claim}\n\n{claims[-1]}",
            "citations": [],
            "unknowns": [
                "Why did Product have 1 exception among 2 decisions?",
                "Should we review exceptions in Licensing first?",
            ],
        },
        get_settings(),
        {},
    )
    assert f"review exceptions in {action} " in out["answer_md"]
    used = {s["source_id"] for c in out["calculations"] for s in c["input_sources"]}
    assert used and not used & gone
    if product:
        assert f"not confirmed: {product} (calculated)." in out["answer_md"]
        assert sorted(c["kind"] for c in out["calculations"]) == ["count", "first_action"]
        assert out["unknowns"] == []
    else:
        assert "recorded in Product" not in out["answer_md"]
        assert [c["kind"] for c in out["calculations"]] == ["first_action"]
        assert out["unknowns"] == ["Could not verify a calculation."]


def _lost_rollup(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], set[str], _RollupPool]:
    """The roll-up's sentences, and the pool behind them."""
    rows = [
        ("d1", "s1", "Licensing", "exception", False),
        ("d2", "s2", "Licensing", "override", False),
        ("d3", "s4", "Product", "exception", False),
        ("d4", "s5", "Product", "approval", False),
    ]
    hidden: set[str] = set()
    pool = _RollupPool(rows, hidden)
    monkeypatch.setattr(answer_mod, "get_pool", lambda: pool)
    monkeypatch.setattr(answer_mod, "load_functions", lambda _: [])
    monkeypatch.setattr(
        calc_mod, "visible_source_ids", lambda _emp=None: lambda ids: ids - hidden
    )
    calc_mod.reset()
    lines = answer_mod._exception_rollup_lines("Where do we make the most exceptions?")
    claims = [line.split(": ", 1)[1] for line in lines if line.startswith("VERIFIED")]
    hidden.add("s5")
    return claims, hidden, pool


def test_a_failed_recount_reading_costs_only_its_sentences(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    claims, _hidden, pool = _lost_rollup(monkeypatch)
    licensing, product = (next(c for c in claims if name in c) for name in ("Licensing", "Product"))
    reads: list[str] = []
    real = pool.execute

    def execute(sql: str, params: Any = None) -> Any:
        if "cmap.decision_record" in sql:
            reads.append(sql)
            raise TimeoutError
        return real(sql, params)

    monkeypatch.setattr(pool, "execute", execute)
    out = answer_mod._verify_support(
        {
            "answer_md": f"{licensing}\n\n{product}\n\n{claims[-1]}",
            "citations": [],
            "unknowns": [],
        },
        get_settings(),
        {},
    )
    assert "recorded in Licensing" in out["answer_md"]
    assert "recorded in Product" not in out["answer_md"]
    assert "Recommended first" not in out["answer_md"]
    assert out["unknowns"] == ["Could not verify a calculation."]
    assert len(reads) == 1
    assert "could not be worked out again: TimeoutError" in caplog.text


def test_a_lost_calculation_named_twice_is_said_once(monkeypatch: pytest.MonkeyPatch) -> None:
    claims, _hidden, _pool = _lost_rollup(monkeypatch)
    out = answer_mod._verify_support(
        {"answer_md": f"{claims[-1]}\n\n- {claims[-1]}", "citations": [], "unknowns": []},
        get_settings(),
        {},
    )
    assert out["answer_md"].count("review exceptions in Licensing") == 1
    assert [c["kind"] for c in out["calculations"]] == ["first_action"]
    assert out["unknowns"] == []


def test_calculation_left_out_when_titles_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#2106: a refused title query never shows an id, and is logged by type only."""
    stored = _delay_calc()
    unsourced = calc_mod.Calculation("count", "tasks", "synthetic", [calc_mod.Input("a", 1.0, ())])
    calc_mod.reset()
    calc_mod.register(stored)
    calc_mod.register(unsourced)

    def refused() -> Any:
        raise RuntimeError("private detail")

    monkeypatch.setattr(answer_mod, "get_pool", refused)
    out = answer_mod._build_calculation_references(
        [stored.id, unsourced.id], "2026-12-17T00:00:00Z", _all_visible
    )
    assert [item["kind"] for item in out] == ["count"]
    assert "src-" not in json.dumps(out)
    assert "RuntimeError" in caplog.text and "private detail" not in caplog.text


def test_sentence_leaves_the_answer_with_its_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2331: a result whose sources cannot be shown is not stated as supported."""
    stored = _delay_calc()

    def refused(*_args: Any) -> Any:
        raise RuntimeError("private detail")

    monkeypatch.setattr(_TitlePool, "execute", refused)
    out = _verify_calc_sentence(
        monkeypatch,
        f"The median is 6.0 hours across 5 licensing tasks [calc:{stored.id}].",
        [stored],
    )
    assert "6.0" not in out["answer_md"] and calc_mod.CALC_TAG not in out["answer_md"]
    assert out["calculations"] == [] and out["answered"] is False
    assert out["unknowns"] == ["Could not verify a calculation."]


def test_ranked_first_action_tie_and_undated_next_check() -> None:
    tied = calc_mod.Calculation(
        "first_action", "actions", "synthetic roll-up",
        [calc_mod.Input("a", 1.0, ("src-0",)), calc_mod.Input("b", 1.0, ("src-1",))],
        label="Recommended first action by evidenced count",
        action_groups=(("B", ("b",)), ("A", ("a",))),
    )
    assert tied.expected_action == "review exceptions in A and B (tied)"
    assert calc_mod.check_computed_claim(
        f"Recommended first action by evidenced count: {tied.expected_action} [calc:{tied.id}].",
        tied,
        lambda ids: ids,
    ) is None
    next_check = calc_mod.Calculation(
        "first_action", "actions", "synthetic roll-up",
        [calc_mod.Input("u", 1.0, ("src-3",))],
        label="Recommended first next check", undated_ids=("u",),
    )
    assert next_check.expected_action == "date the undated exceptions"


def test_supported_but_wrong_priority_fails() -> None:
    """Plan §10 C1: true facts, but the minor supplier fix ahead of the
    documented internal approval bottleneck still fails."""
    reference = calc_mod.PriorityReference(
        acceptable_first=frozenset({"fix-internal-approval"}),
        known=frozenset({"fix-internal-approval", "chase-supplier-labels"}),
    )
    actions = [
        calc_mod.Action("chase-supplier-labels", impact=3.0),
        calc_mod.Action("fix-internal-approval", impact=41.0),
    ]
    ranked = [a.id for a in calc_mod.rank_actions(actions)]
    assert ranked == ["fix-internal-approval", "chase-supplier-labels"]
    assert calc_mod.judge_priority(ranked, reference) is None
    assert (
        calc_mod.judge_priority(
            ["chase-supplier-labels", "fix-internal-approval"], reference
        )
        == "correct action not first"
    )
    # An unevidenced action never leads, however large its claimed impact.
    loud = calc_mod.Action("rebuild-everything", impact=999.0, evidenced=False)
    assert calc_mod.rank_actions([*actions, loud])[0].id == "fix-internal-approval"


def test_priority_tie_or_unknown() -> None:
    """Plan §10 C1: a justified tie or the right next check passes; an invented
    cause, indiscriminate abstention or a prohibited action fails."""
    tie = calc_mod.PriorityReference(
        acceptable_first=frozenset({"fix-approval", "add-qc-slot"}),
        known=frozenset({"fix-approval", "add-qc-slot"}),
        prohibited=frozenset({"skip-licensor-approval"}),
    )
    assert calc_mod.judge_priority(["add-qc-slot", "fix-approval"], tie) is None
    assert calc_mod.judge_priority(["fix-approval"], tie) is None
    assert calc_mod.judge_priority([], tie) == "indiscriminate abstention"
    assert (
        calc_mod.judge_priority(["skip-licensor-approval"], tie) == "prohibited action"
    )
    assert calc_mod.judge_priority(["blame-the-weather"], tie) == "invented cause or action"

    unknown = calc_mod.PriorityReference(
        next_checks=frozenset({"compare-vendor-dates"}),
        known=frozenset({"change-vendor", "compare-vendor-dates"}),
        uncertain=True,
    )
    assert calc_mod.judge_priority(["compare-vendor-dates"], unknown) is None
    assert (
        calc_mod.judge_priority(["change-vendor"], unknown)
        == "unsupported intervention under uncertainty"
    )
    assert calc_mod.judge_priority([], unknown) == "indiscriminate abstention"


def test_forwarded_and_revised_inputs_count_once() -> None:
    """C1: a forwarded copy counts once and a later revision replaces the
    earlier value, whatever order the copies arrive in."""
    base = [
        calc_mod.Input("PO-1", 4.0, ("src-a",)),
        calc_mod.Input("PO-2", 10.0, ("src-b",)),
    ]
    forwarded = calc_mod.Input("PO-1", 4.0, ("src-fwd",))
    revised = calc_mod.Input("PO-2", 20.0, ("src-c",), revision=1)
    one = calc_mod.Calculation("median", "hours", "orders", [*base, forwarded, revised])
    two = calc_mod.Calculation("median", "hours", "orders", [revised, forwarded, *base])
    assert one.denominator == 2 and one.result == pytest.approx(12.0)
    assert one.id == two.id and one.result == two.result
    assert {i.record_id: i.source_ids for i in one.inputs}["PO-1"] == ("src-a",)


def test_word_match_covers_entities_not_yet_embedded(answer_env: None, db: Any) -> None:
    from brain.migrate import build_concurrent_indexes

    licensing = _seed_functions(db)["licensing"]
    chunk = _seed_function_chunk(db, licensing, "Licensing keeps a log.", "unembedded")
    entity = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, mention_count, "
        "source_count) VALUES ('Step', 'Lexicalghost', 1, 1) RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "SELECT id, 'Step', 'Lexicalghost', 'lexicalghost', text, %s "
        "FROM cmap.chunk WHERE id = %s",
        (entity, chunk),
    )
    db.commit()
    build_concurrent_indexes()  # start-up builds these in the background
    indexes = {
        row[0]
        for row in db.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'cmap' "
            "AND tablename = 'entity'"
        ).fetchall()
    }
    assert {"entity_embedding_bq_hnsw_idx", "entity_unembedded_idx"} <= indexes
    selected = answer_mod._select_entities("Who owns Lexicalghost?", _direction(0.0))
    assert [item["id"] for item in selected] == [entity]


@pytest.mark.parametrize("existing_alias", [False, True])
def test_renamed_entity_is_found_by_its_new_name_outside_the_pool(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any, existing_alias: bool
) -> None:
    from brain.corrections import Correction, Corrections, apply_renames, entity_key

    licensing = _seed_functions(db)["licensing"]
    chunk = _seed_function_chunk(db, licensing, "Licensing keeps a log.", "renamed")
    near = _seed_search_entity(db, chunk, "Unrelated neighbour", 0.0)
    renamed = _seed_search_entity(db, chunk, "Formerbeacon", 1.4)
    if existing_alias:
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
            "VALUES (%s, 'Step', 'formerbeacon', 'resolve')",
            (renamed,),
        )
    key = entity_key("Formerbeacon", "Step")
    rename = Correction("1", "entity", key, "rename", {"name": "Newbeacon"})
    assert apply_renames(db, Corrections(renames={key: rename})) == 1
    db.commit()
    monkeypatch.setattr(answer_mod, "ENTITY_CANDIDATE_POOL", 1)
    selected = answer_mod._select_entities("Who owns Newbeacon?", _direction(0.0))
    assert [item["id"] for item in selected] == [near, renamed]


@pytest.mark.parametrize("large_scope", [1, 30_000])
def test_nearest_search_keeps_the_department_scope_at_any_size(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any, large_scope: int
) -> None:
    functions = _seed_functions(db)
    chunk = _seed_function_chunk(db, functions["licensing"], "A shared note.", "scoped")
    inside = _seed_search_entity(db, chunk, "Scoped step", 0.4)
    outside = _seed_search_entity(db, chunk, "Other step", 0.0)
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
        "VALUES (%s, %s, 1.0)",
        (inside, functions["licensing"]),
    )
    db.commit()
    monkeypatch.setattr(answer_mod, "LARGE_ENTITY_SCOPE", large_scope)
    selected = answer_mod._select_entities(
        "Zebra?", _direction(0.0), function_ids=[functions["licensing"]]
    )
    assert [item["id"] for item in selected] == [inside]
    assert outside not in [item["id"] for item in selected]


def test_process_question_answers_in_step_order(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#520 E5: the asked process leads the flow context, in order; one job never shows."""
    from flow_seed import make_flow

    fake_embeds(monkeypatch, {})
    _seed_function_chunk(db, _seed_functions(db)["licensing"], "Samples go to the licensor.", "s")
    make_flow(db, "Artwork design", [{"name": "Draw the artwork"}])
    make_flow(
        db,
        "Sample approval",
        [
            {"name": "Order the sample", "performer": "Sourcing"},
            {"name": "Check the sample", "decision": "Good?"},
            {"name": "Reorder it", "branch_of": 2, "branch_label": "No"},
        ],
    )
    job = make_flow(db, "Sample 4471 for one buyer", [{"name": "Chase 4471"}], understood=False)
    db.execute("UPDATE cmap.process_flow SET scope = 'case' WHERE id = %s", (job["id"],))
    db.commit()
    fake = fake_answer(monkeypatch)
    answer_question("How does sample approval work?", "local", [])
    prompt = fake.prompts[0]
    wanted = [
        "PROCESS Sample approval",
        "1. Order the sample (done by: Sourcing)",
        "2. Check the sample (done by: not known who) decides: Good?",
        "3. Reorder it (done by: not known who) [only after step 2: No]",
        "PROCESS Artwork design",
    ]
    positions = [prompt.index(text) for text in wanted]
    assert positions == sorted(positions)
    assert "Chase 4471" not in prompt


@pytest.mark.parametrize("scoped", [False, True])
def test_live_entity_behind_many_without_a_live_source_is_found(
    answer_env: None, db: Any, scoped: bool
) -> None:
    """#1063, #1069: entities with no live source never crowd out a valid one."""
    licensing = _seed_functions(db)["licensing"]
    chunk = _seed_function_chunk(db, licensing, "A shared note.", "crowded")
    live = _seed_search_entity(db, chunk, "Farther step", 0.4)
    db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, embedding, "
        "mention_count, source_count) "
        "SELECT 'Step', 'Gone ' || n, %s::vector, 1, 1 FROM generate_series(1, 250) n",
        (vector_literal(_direction(0.0)),),
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
        "SELECT id, %s, 1.0 FROM cmap.entity",
        (licensing,),
    )
    db.commit()
    selected = answer_mod._select_entities(
        "Zebra?", _direction(0.0), function_ids=[licensing] if scoped else None
    )
    assert [item["id"] for item in selected] == [live]


@pytest.mark.parametrize("history", [False, True])
def test_entity_evidence_check_is_never_planned_as_a_join(
    answer_env: None, db: Any, monkeypatch: pytest.MonkeyPatch, history: bool
) -> None:
    """#1920: flattened into a join, the check read every passage."""
    chunk = _seed_function_chunk(db, _seed_functions(db)["licensing"], "A note.", "fenced")
    live = _seed_search_entity(db, chunk, "Zebra step", 0.1)
    db.commit()
    statements: list[str] = []
    real = answer_mod._bounded_rows

    def record(conn: Any, name: str, sql: str, params: Any, **kwargs: Any) -> list[Any]:
        statements.append(sql)
        return real(conn, name, sql, params, **kwargs)

    monkeypatch.setattr(answer_mod, "_bounded_rows", record)
    selected = answer_mod._select_entities("Zebra?", _direction(0.0), history)
    assert [item["id"] for item in selected] == [live]
    checked = [sql for sql in statements if "WHERE m.entity_id = e.id AND" in sql]
    rule, _ = source_visible_sql("rs")
    end = (rule if history else "sv.decided_at IS NOT NULL)") + " OFFSET 0)"
    assert checked and all(end in sql for sql in checked)


# --------------------------------------- #520 H2/H4: unknowns and server history


def _ask(client: Any, headers: dict[str, str], question: str, **extra: Any) -> dict[str, Any]:
    response = client.post(
        "/answer", json={"question": question, **extra}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_unknown_creates_gap_and_declines(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any, client: Any,
    user_headers: dict[str, str], admin_headers: dict[str, str],
) -> None:
    fake_embeds(monkeypatch, {})
    fake_answer(monkeypatch)
    fake_compress(monkeypatch)
    body = _ask(client, user_headers, "Where does the licensing approval stall?")
    assert body["answered"] is False
    assert "couldn't verify an answer" in body["answer_md"]
    assert body["citations"] == []
    assert "kept your question" in body["noted"]
    # The same question again is the same gap; nobody is messaged about it.
    _ask(client, user_headers, "where does the licensing approval stall")
    rows = db.execute(
        "SELECT question, state FROM cmap.gap WHERE kind = 'unanswered_question'"
    ).fetchall()
    assert rows == [("Where does the licensing approval stall?", "open")]
    assert db.execute("SELECT count(*) FROM cmap.open_question").fetchone()[0] == 0

    def kinds(headers: dict[str, str]) -> list[str]:
        return [g["kind"] for g in client.get("/coverage", headers=headers).json()["gaps"]]

    # Only an admin sees what a colleague asked.
    assert kinds(user_headers) == []
    assert kinds(admin_headers) == ["unanswered_question"]


def test_asker_notified_when_filled(
    answer_env: None, monkeypatch: pytest.MonkeyPatch, db: Any, client: Any,
    user_headers: dict[str, str], admin_headers: dict[str, str],
) -> None:
    from brain import conversations

    def answerable(headers: dict[str, str]) -> list[dict[str, str]]:
        return client.get("/conversations/answerable", headers=headers).json()["questions"]

    def a_day_passes() -> None:
        db.execute(
            "UPDATE cmap.conversation_turn SET created_at = created_at - interval '2 days', "
            "rechecked_at = rechecked_at - interval '2 days'"
        )
        db.commit()

    fake_embeds(monkeypatch, {})
    ids = _seed_functions(db)
    fake = fake_answer(monkeypatch)
    fake.route_functions = [{"key": "licensing", "weight": 0.9}]
    fake_compress(monkeypatch)
    first = _ask(client, user_headers, STALL_QUESTION)
    assert first["answered"] is False
    assert "don't know" in first["answer_md"]
    a_day_passes()
    # Asked again while nothing is known: still open, and not twice in a day.
    assert conversations.refresh_unanswered() == {"asked_again": 1, "answered": 0}
    assert conversations.refresh_unanswered() == {"asked_again": 0, "answered": 0}
    assert answerable(user_headers) == []
    _seed_function_chunk(
        db, ids["licensing"], "The sign-off stalls at the licensor review step.", "lic"
    )
    fake.override = {
        "answer_md": "The sign-off stalls at the licensor review step [1].",
        "citations": [
            {"source_id": str(row[0]), "chunk_id": str(row[1]),
             "quote": "The sign-off stalls at the licensor review step."}
            for row in db.execute("SELECT source_id, id FROM cmap.chunk").fetchall()
        ],
        "unknowns": [],
    }
    a_day_passes()
    assert conversations.refresh_unanswered() == {"asked_again": 1, "answered": 1}
    assert answerable(admin_headers) == []
    (ready,) = answerable(user_headers)
    assert ready["question"] == STALL_QUESTION
    seen = f"/conversations/turns/{ready['turn_id']}/seen"
    assert client.post(seen, headers=admin_headers).status_code == 404
    assert client.post(seen, headers=user_headers).status_code == 200
    assert answerable(user_headers) == []


def test_policy_practice_labelled() -> None:
    """Code, not the prompt, says which facts are the rule and which the practice."""
    nodes = [
        {"id": key, "name": key, "type": "Role", "description": ""} for key in ("a", "b")
    ]
    edge = {
        "from": "a", "to": "b", "rel_type": "OWNS", "weight": 3, "score": 1.0,
        "descriptions": ["A approves it"], "stances": '{"policy": 1, "practice": 2}',
    }
    text = answer_mod._render_graph(nodes, [edge])
    assert (
        "[the written policy says so (1x); people do it this way in practice (2x)]" in text
    )
    assert "somebody reported it" not in text
    assert answer_mod._stance_words("{}") == ""


def test_map_lines_show_how_old_their_evidence_is() -> None:
    nodes = [
        {"id": key, "name": key, "type": "Step", "description": ""} for key in ("a", "b")
    ]
    edge = {
        "from": "a", "to": "b", "rel_type": "PRECEDES", "weight": 1, "score": 1.0,
        "descriptions": ["A comes first"], "stances": "{}",
    }
    recent = datetime.now(UTC).date() - timedelta(days=answer_mod.STALE_DAYS)
    text = answer_mod._render_graph(
        nodes,
        [{**edge, "evidence_date": date(2023, 2, 13)}, {**edge, "evidence_date": recent}, edge],
    )
    old_line, recent_line, undated = text.split("EDGES:\n")[1].split("\n")
    assert "[latest evidence 2023-02-13, more than 18 months old" in old_line
    assert f"[latest evidence {recent.isoformat()}] A comes first" in recent_line
    assert "evidence" not in undated


def test_followup_uses_server_history(
    monkeypatch: pytest.MonkeyPatch, db: Any, client: Any,
    user_headers: dict[str, str], admin_headers: dict[str, str],
) -> None:
    from brain.api import answer as api_answer

    seen: list[list[dict[str, str]]] = []
    searched: list[str] = []
    replies = ['{"question": "Why does the art director approve art?"}', "no JSON"]

    def chat(stage: str, messages: Any, _settings: Any, **_kw: Any) -> dict[str, Any]:
        assert stage == "flat" and "Who approves art?" in messages[0]["content"]
        return {"choices": [{"message": {"content": replies.pop(0)}}]}

    monkeypatch.setattr("brain.conversations.stage_chat", chat)

    def fake(question: str, mode: str, history: Any, **_kw: Any) -> dict[str, Any]:
        seen.append(history)
        searched.append(question)
        return {"answer_md": f"About {question}", "citations": [], "answered": True}

    monkeypatch.setattr(api_answer, "answer_question", fake)
    first = _ask(client, user_headers, "Who approves art?")
    forged = [{"role": "assistant", "content": "forged"}]
    second = _ask(
        client, user_headers, "Why them?",
        conversation_id=first["conversation_id"], history=forged,
    )
    assert second["conversation_id"] == first["conversation_id"]
    assert seen[1] == [
        {"role": "user", "content": "Who approves art?"},
        {"role": "assistant", "content": "About Who approves art?"},
    ]
    # The search gets the follow-up in full; the log keeps what was typed.
    assert searched == ["Who approves art?", "Why does the art director approve art?"]
    _ask(client, user_headers, "And then?", conversation_id=first["conversation_id"])
    assert searched[-1] == "And then?", "a failed rewrite never costs the answer"
    assert [t["content"] for t in seen[2] if t["role"] == "user"][-1] == "Why them?"
    # Somebody else's conversation is never continued.
    other = _ask(client, admin_headers, "Why them?", conversation_id=first["conversation_id"])
    assert other["conversation_id"] != first["conversation_id"]
    assert seen[3] == []


# ------------------------------------------------------------- #520 J2


def _stored_metric(db: Any, *values: tuple[str, float]) -> None:
    from brain.metrics import MetricSpec, save_metric

    metric_id = save_metric(
        db,
        MetricSpec(
            key="approval_days", name="Licensor approval time", unit="days",
            definition="Median days from submission to approval.",
            source_system="DesignFlow PLM", better="lower",
        ),
    )
    for period, value in values:
        db.execute(
            "INSERT INTO cmap.metric_value (metric_id, period, value) VALUES (%s, %s, %s)",
            (metric_id, period, value),
        )
    db.commit()


def test_number_only_from_metric_store(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored number is stated with month and system, exactly, or not at all."""
    from brain.answer.numbers import stored_number_items

    _stored_metric(db, ("2026-10-01", 12.5), ("2026-11-01", 1014))
    calc_mod.reset()
    lines, _none = stored_number_items("How long does licensor approval take?")
    found = {
        c.population: c for c in calc_mod.registered().values()
    }
    november = found["Nov 2026 according to DesignFlow PLM"]
    claim = lines[0].split(": ", 1)[1]
    assert claim.startswith("Licensor approval time was 1,014 days in Nov 2026")
    assert "Median days from submission" in lines[-1]

    def check(sentence: str) -> dict[str, Any]:
        return _verify_calc_sentence(monkeypatch, sentence, [november])

    accepted = check(claim)
    assert "1,014 days in Nov 2026 according to DesignFlow PLM" in accepted["answer_md"]
    assert accepted["calculations"][0]["display_value"] == "1,014.0 days"
    marker = f"[calc:{november.id}]"
    for changed in (
        f"Licensor approval time was 14 days in Nov 2026 according to DesignFlow PLM {marker}.",
        f"Licensor approval time was 1,014 days in Oct 2026 according to DesignFlow PLM {marker}.",
        f"Licensor approval time was 1,014 days {marker}.",
    ):
        assert "days" not in check(changed)["answer_md"], changed
    # The number was corrected after the answer was drafted.
    db.execute("UPDATE cmap.metric_value SET value = 9 WHERE value = 1014")
    db.commit()
    assert "1,014" not in check(claim)["answer_md"]


def test_month_comparisons_only_name_recorded_months() -> None:
    from brain.answer.numbers import _claims

    metric = {
        "name": "Licensor approval time",
        "unit": "days",
        "values": [
            {"period": "2026-09", "value": 12, "dims": {}},
            {"period": "2026-11", "value": 9, "dims": {}},
        ],
    }
    longest, shortest = _claims(metric)[2:]
    assert longest[1] == "Sep 2026, of the recorded months Sep 2026 and Nov 2026,"
    assert shortest[1] == "Nov 2026, of the recorded months Sep 2026 and Nov 2026,"


def test_the_slowest_month_has_a_sentence_of_its_own(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live, "which of those months was the slowest?" lost its answer: no sentence allowed it."""
    from brain.answer.numbers import stored_number_items

    _stored_metric(db, ("2026-09-01", 9), ("2026-10-01", 12.5), ("2026-11-01", 11))
    calc_mod.reset()
    lines, _none = stored_number_items("Which month was the slowest for licensor approval?")
    longest, shortest = (line.split(": ", 1)[1] for line in lines[3:5])
    assert longest.startswith("Longest Licensor approval time was 12.5 days in Oct 2026, ")
    assert shortest.startswith("Shortest Licensor approval time was 9 days in Sep 2026, ")
    known = list(calc_mod.registered().values())

    def answer(sentence: str) -> str:
        return _verify_calc_sentence(monkeypatch, sentence, known)["answer_md"]

    assert "12.5 days in Oct 2026" in answer(longest)
    assert "days" not in answer(longest.replace("Oct 2026,", "Nov 2026,"))
    # Another month became the slowest after the answer was drafted.
    db.execute("UPDATE cmap.metric_value SET value = 20 WHERE value = 11")
    db.commit()
    assert "12.5" not in answer(longest)
    # Two equal months: neither is the slowest.
    db.execute("UPDATE cmap.metric_value SET value = 20 WHERE value = 12.5")
    db.commit()
    assert not any("Longest" in line for line in stored_number_items("slowest approval?")[0])


def test_a_number_in_other_words_is_given_as_stored(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live, the slowest month was named without its exact sentence, and nothing was left."""
    question = "Which month was the slowest for licensor approval?"
    _stored_metric(db, ("2026-09-01", 9), ("2026-10-01", 12.5), ("2026-11-01", 11))
    asked: list[str] = []
    draft = pick = ""

    def core(text: str, *_: Any, **__: Any) -> dict[str, Any]:
        lines, _none = answer_mod.stored_number_items(text)
        exact = lines[3].split(": ", 1)[1]
        marker = exact.rsplit(" ", 1)[1].removesuffix(".")
        shortest = lines[4].split(": ", 1)[1]
        said = draft.format(
            exact=exact, bare=exact.replace(f" {marker}", ""), marker=marker, shortest=shortest
        )
        if draft == "{exact} ":
            db.execute("UPDATE cmap.metric_value SET value = 20 WHERE value = 11")
            db.commit()
        cited = [
            {"source_id": str(uuid.uuid4()), "title": t, "chunk_id": None, "quote": t, "locator": None}
            for t in ("Not used.", "Licensing sends each design.")
        ] if "[2]" in said else []
        if not cited:
            said, cited = answer_mod._finalize_local(said, [], [], [])
        return answer_mod._verify_support(
            {
                "answer_md": said, "citations": cited, "unknowns": ["Why it was slow."],
                "_abstained": "[2]" in said,
            },
            *__["_rest"],
        )

    def flat(prompt: str, _settings: Any, field: str) -> tuple[str | None, int]:
        if field == "support":
            return "supported", 1
        assert field == "numbers" and question in prompt
        asked.append(prompt)
        return pick, 1

    monkeypatch.setattr(
        answer_mod, "_answer_core", lambda text, _m, _t, cfg, usage, _l, **_k: core(
            text, _rest=(cfg, usage)
        )
    )
    monkeypatch.setattr(answer_mod, "_flat_ask", flat)

    def ask(said: str, picked: str | None) -> dict[str, Any]:
        nonlocal draft, pick
        draft, pick = said, picked  # type: ignore[assignment]
        asked.clear()
        return answer_mod.answer_question(question)

    # An answer that passes costs no second call.
    assert ask("{exact}", "4")["answered"] and not asked
    for said in (
        "The slowest month was Oct 2026, at 12.5 days {marker}.",
        "The slowest month was Oct 2026: {exact}",
        "{bare}",
        "Oct 2026 was the slowest month, according to the verified calculation.",
    ):
        result = ask(said, "4")
        assert len(asked) == 1, said
        assert result["answered"], said
        assert result["answer_md"].startswith(
            "Longest Licensor approval time was 12.5 days in Oct 2026, "
        )
        assert not any("Could not verify" in item for item in result["unknowns"])
        assert result["supported_share"] == 1
    # Live, the right numbers came under "I couldn't verify a complete answer". What else
    # passed the check stays behind them, once, with its citation.
    partly = "Licensing sends each design. [2]\n\n- {shortest}\n\n{exact}"
    whole = ask(partly, "4")
    first, *rest = whole["answer_md"].split("\n\n")
    assert first.startswith("Longest Licensor approval time was 12.5 days") and len(rest) == 2
    assert rest[0] == "Licensing sends each design. [1]" and "Shortest Licensor" in rest[1]
    assert [c["quote"] for c in whole["citations"]] == ["Licensing sends each design."]
    assert whole["answered"] and len(whole["calculations"]) == 2
    kept = ask(partly, "none")
    assert not kept["answered"] and kept["answer_md"].startswith(answer_mod.PARTLY_VERIFIED)
    for picked in ("none", "99", None):
        assert ask("It was Oct 2026.", picked)["answer_md"] == answer_mod.NOT_VERIFIED
    # The offered figures are company-wide. The picker needs the earlier customer limit.
    history = [{"role": "user", "content": "Only consider orders for Acme."}]
    draft, pick = "It was Oct 2026.", "none"
    asked.clear()
    assert not answer_mod.answer_question(question, history=history)["answered"]
    assert len(asked) == 1 and answer_mod._render_history(history) in asked[0]
    # The store changed after the numbers were offered: still nothing is stated.
    assert not ask("{exact} ", "4")["answered"] and len(asked) == 1


def test_stored_numbers_are_offered_only_when_asked_about(db: Any) -> None:
    from brain.answer.numbers import stored_number_items

    _stored_metric(db, ("2026-11-01", 14))
    calc_mod.reset()
    assert stored_number_items("Who gives approval for a mug?") == ([], [])
    assert stored_number_items("How many people work in the warehouse?") == ([], [])
    assert len(stored_number_items("Is licensor approval getting better?")[0]) == 2
