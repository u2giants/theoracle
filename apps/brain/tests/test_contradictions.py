"""D3 gate: contradictions across sources are detected and queued.

Five binding gates (plan Phase D3): two owners flagged, a date change is not a
contradiction, a policy-vs-practice gap is recorded, an interview answer that
contradicts a document creates a gap immediately, and a PRECEDES cycle is
flagged. The classifier seam is ``brain.contradictions._post_chat``; the date
rule (dates differ -> not a conflict) runs in code and never reaches a model.
"""

from __future__ import annotations

import json
import random
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from time import monotonic, sleep
from typing import Any

import psycopg
import pytest

from brain import contradictions as cx
from brain import llm
from brain.api.onboarding import _open_conflicts, _questions
from brain.config import get_settings
from brain.contradiction_pairs import COMPARED_WITH, ScanFile, pair_key
from brain.glossary import _load_disagreements
from brain.graph import communities
from brain.interview import tick
from brain.interview.tick import queued_for
from brain.migrate import SQL_DIR, run_sql
from brain.proactive import Budget, daily_stream_anomalies, feed
from brain.resolve.resolve import _Frontier
from brain.visibility import _set_visibility


@pytest.fixture()
def frontier_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The contradictions seat must name a model for classifier calls."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class FakeClassifier:
    """Replay the contradiction classifier; records every prompt."""

    def __init__(
        self, classification: str, summary: str = "sources make opposing claims"
    ) -> None:
        self.classification = classification
        self.summary = summary
        self.prompts: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        del settings
        self.prompts.append(str(messages[-1]["content"]))
        payload = {"classification": self.classification, "summary": self.summary}
        if "LOOP CHECK" in self.prompts[-1]:
            payload = {"real": True, "reason": "the orders exclude each other"}
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {"total_tokens": 10},
        }


def _fake_classifier(
    monkeypatch: pytest.MonkeyPatch, classification: str
) -> FakeClassifier:
    fake = FakeClassifier(classification)
    monkeypatch.setattr(cx, "_post_chat", fake)
    return fake


def _seed_entity(db: Any, name: str, entity_type: str = "Process") -> str:
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES (%s, %s) RETURNING id::text",
        (entity_type, name),
    ).fetchone()
    db.commit()
    return str(row[0])


def _seed_source(db: Any, title: str, effective_date: str, kind: str = "text") -> str:
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
        "effective_date, read_state) VALUES (%s, %s, %s, %s, 10, %s, 'read') "
        "RETURNING id::text",
        (kind, title, f"cmap/test/{title}", f"sha-{title}", effective_date),
    ).fetchone()
    db.commit()
    return str(row[0])


def _seed_relation(
    db: Any,
    source_id: str,
    from_entity: str,
    to_entity: str,
    description: str,
    quote: str,
    *,
    rel_type: str = "OWNS",
    stance: str = "practice",
) -> str:
    ordinal = int(
        db.execute(
            "SELECT count(*) FROM cmap.chunk WHERE source_id = %s::uuid", (source_id,)
        ).fetchone()[0]
    )
    chunk_id = str(
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s::uuid, %s, %s::jsonb, %s, 20) RETURNING id::text",
            (source_id, ordinal, json.dumps({"page": ordinal + 1}), quote),
        ).fetchone()[0]
    )
    from_m = str(
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, entity_id) "
            "VALUES (%s::uuid, 'Process', 'from', 'from', %s, %s::uuid) RETURNING id::text",
            (chunk_id, quote, from_entity),
        ).fetchone()[0]
    )
    to_m = str(
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, entity_id) "
            "VALUES (%s::uuid, 'Process', 'to', 'to', %s, %s::uuid) RETURNING id::text",
            (chunk_id, quote, to_entity),
        ).fetchone()[0]
    )
    rel_id = str(
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
            "rel_type, description, stance, confidence, quote) "
            "VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, 0.9, %s) "
            "RETURNING id::text",
            (chunk_id, from_m, to_m, rel_type, description, stance, quote),
        ).fetchone()[0]
    )
    db.commit()
    return rel_id


def _contradictions(db: Any) -> list[tuple[str, str, str]]:
    return [
        (str(row[0]), str(row[1]), str(row[2]))
        for row in db.execute(
            "SELECT kind, status, summary FROM cmap.contradiction ORDER BY kind"
        ).fetchall()
    ]


def _gap_rows(db: Any) -> list[tuple[Any, ...]]:
    return db.execute(
        "SELECT question, why, entity_ids, department, suggested_person, "
        "target_employee_id::text FROM cmap.open_question "
        "WHERE why LIKE 'Sources disagree:%'"
    ).fetchall()


# ------------------------------------------------------------- the named gates


def test_two_owners_flagged(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two OWNS statements from two sources about one entity pair are flagged."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    rel_a = _seed_relation(
        db,
        first,
        person,
        project,
        "Jessica owns the licensing approval.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    rel_b = _seed_relation(
        db,
        second,
        person,
        project,
        "Ilona owns the licensing approval, not Jessica.",
        "Ilona owns sign-off, not Jessica.",
        rel_type="OWNS",
        stance="practice",
    )
    fake = _fake_classifier(monkeypatch, "true contradiction")
    stats = cx.run_contradictions()
    assert stats["conflicts"] == 1 and stats["gaps"] == 1
    assert len(fake.prompts) == 1
    rows = _contradictions(db)
    assert rows == [("true_contradiction", "open", "sources make opposing claims")]
    stored = db.execute(
        "SELECT relation_a::text, relation_b::text FROM cmap.contradiction"
    ).fetchone()
    assert {str(stored[0]), str(stored[1])} == {rel_a, rel_b}
    gaps = _gap_rows(db)
    assert len(gaps) == 1
    question, why, entity_ids, department, suggested_person, target = gaps[0]
    assert "Which statement is correct" in str(question)
    assert str(why) == "Sources disagree: sources make opposing claims"
    assert set(str(item) for item in entity_ids) == {person, project}
    assert department is None and suggested_person is None and target is None


def test_date_change_is_not_contradiction(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same claim at different source dates: recorded for D2, never a conflict."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    old = _seed_source(db, "Ownership policy", "2026-01-01")
    new = _seed_source(db, "Ownership policy v2", "2026-03-01")
    _seed_relation(
        db,
        old,
        person,
        project,
        "Jessica owns the licensing approval.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _seed_relation(
        db,
        new,
        person,
        project,
        "Ilona owns the licensing approval.",
        "Ilona owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    # The date rule wins in code: a model call would be a wasted frontier call.
    fake = FakeClassifier("true contradiction")
    monkeypatch.setattr(cx, "_post_chat", fake)
    stats = cx.run_contradictions()
    assert fake.prompts == []
    assert stats["changed_over_time"] == 1 and stats["conflicts"] == 0
    rows = _contradictions(db)
    assert rows and rows[0][0] == "changed_over_time"
    assert rows[0][1] == "explained"
    resolution = db.execute("SELECT resolution FROM cmap.contradiction").fetchone()
    assert "timeline change" in str(resolution[0])
    assert _gap_rows(db) == []


def test_policy_vs_practice_recorded(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A policy stance vs a practice stance is stored as a gap, even across dates."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    policy_doc = _seed_source(db, "Approval procedure", "2026-01-01")
    meeting = _seed_source(db, "March standup", "2026-03-14")
    _seed_relation(
        db,
        policy_doc,
        person,
        project,
        "The policy says the VP approves every licensing package.",
        "The VP approves every licensing package.",
        rel_type="APPROVES",
        stance="policy",
    )
    _seed_relation(
        db,
        meeting,
        person,
        project,
        "In practice Jessica signs off on licensing packages herself.",
        "We sign off ourselves.",
        rel_type="APPROVES",
        stance="practice",
    )
    fake = _fake_classifier(monkeypatch, "policy-vs-practice gap")
    stats = cx.run_contradictions()
    assert len(fake.prompts) == 1, "the date rule must not swallow stance pairs"
    assert stats["conflicts"] == 1 and stats["gaps"] == 1
    rows = _contradictions(db)
    assert rows == [("policy_vs_practice", "open", "sources make opposing claims")]
    gaps = _gap_rows(db)
    assert len(gaps) == 1
    assert "Why does practice differ" in str(gaps[0][0])


def test_interview_answer_contradicting_doc_creates_gap(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interview answer contradicting a document triggers the same path now."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    doc = _seed_source(db, "Approval procedure", "2026-01-01")
    _seed_relation(
        db,
        doc,
        person,
        project,
        "Jessica owns the licensing approval.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="policy",
    )
    answer_source = _seed_source(
        db,
        "Interview answer — Test Employee — 2026-03-14",
        "2026-03-14",
        kind="transcript",
    )
    _seed_relation(
        db,
        answer_source,
        person,
        project,
        "Ilona owns the licensing approval.",
        "Ilona owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, "
        "answer, answer_source_id) VALUES (%s, %s, %s, 'answered', %s, %s::uuid)",
        (
            "Who owns sign-off?",
            "answered question",
            [person],
            "Ilona does.",
            answer_source,
        ),
    )
    db.commit()
    # The relations hook queues an immediate scoped scan for an interview
    # answer — and only for one.
    cx.after_source_relations(answer_source)
    cx.after_source_relations(doc)
    jobs = db.execute(
        "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'contradictions'"
    ).fetchall()
    assert [str(row[0]) for row in jobs] == [answer_source]
    job = db.execute(
        "SELECT id, payload FROM cmap.job WHERE kind = 'contradictions'"
    ).fetchone()
    fake = _fake_classifier(monkeypatch, "true contradiction")
    cx.handle_contradictions(
        {"id": job[0], "kind": "contradictions", "payload": job[1]}
    )
    assert len(fake.prompts) == 1
    assert _contradictions(db) == [
        ("true_contradiction", "open", "sources make opposing claims")
    ]
    gaps = _gap_rows(db)
    assert len(gaps) == 1
    assert str(gaps[0][1]) == "Sources disagree: sources make opposing claims"


def test_precedes_cycle_flagged(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PRECEDES cycle among current relations is flagged once its sentences are read."""
    step_a = _seed_entity(db, "Draft package", "Step")
    step_b = _seed_entity(db, "Send to licensor", "Step")
    step_c = _seed_entity(db, "Record approval", "Step")
    source = _seed_source(db, "Process notes", "2026-03-01")
    _seed_relation(
        db,
        source,
        step_a,
        step_b,
        "Drafting precedes sending.",
        "Draft first.",
        rel_type="PRECEDES",
        stance="practice",
    )
    _seed_relation(
        db,
        source,
        step_b,
        step_c,
        "Sending precedes recording.",
        "Send before recording.",
        rel_type="PRECEDES",
        stance="practice",
    )
    _seed_relation(
        db,
        source,
        step_c,
        step_a,
        "Recording precedes drafting the next one.",
        "Recording comes before the next draft.",
        rel_type="PRECEDES",
        stance="practice",
    )
    fake = FakeClassifier("true contradiction")
    monkeypatch.setattr(cx, "_post_chat", fake)
    stats = cx.run_contradictions()
    assert len(fake.prompts) == 1
    for quote in ("Draft first.", "Send before recording.", "Recording comes before"):
        assert quote in fake.prompts[0]
    assert stats["cycles"] == 1 and stats["gaps"] == 1
    rows = _contradictions(db)
    assert rows[0][:2] == ("precedes_cycle", "open")
    assert rows[0][2].startswith("PRECEDES cycle: ")
    gaps = _gap_rows(db)
    assert len(gaps) == 1
    assert "In what order" in str(gaps[0][0])


# ------------------------------------------------------- storage and surfacing


@pytest.mark.parametrize(
    ("has_contributor", "verdict"),
    [
        (False, None),
        (True, None),
        (True, {"answered": True, "importance": 4}),
        (True, {"answered": False, "importance": 4}),
    ],
)
def test_gap_addresses_the_function_most_relevant_role(
    db: Any,
    frontier_env: None,
    monkeypatch: pytest.MonkeyPatch,
    has_contributor: bool,
    verdict: dict[str, Any] | None,
) -> None:
    """The interview queue accepts only a gap with an eligible recipient."""
    employee_id = "00000000-0000-4000-8000-0000000000a1"
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    _seed_relation(
        db,
        first,
        person,
        project,
        "Jessica owns sign-off.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _seed_relation(
        db,
        second,
        person,
        project,
        "Ilona owns sign-off.",
        "Ilona owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description, aliases, sort) "
            "VALUES ('licensing', 'Licensing', 'Approvals', "
            "ARRAY['Licensing']::text[], 10) RETURNING id::text"
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s::uuid, %s::uuid, 1.0, 'auto')",
        (project, function_id),
    )
    db.execute(
        "INSERT INTO cmap.employee_flags (employee_id, department, job_title, interviews_paused) "
        "VALUES (%s, 'Licensing', 'Licensing Manager', false)",
        (employee_id,),
    )
    if has_contributor:
        db.execute(
            "INSERT INTO cmap.teams_intake (employee_id, source_id, state) "
            "VALUES (%s, %s, 'closed')",
            (employee_id, first),
        )
    db.commit()
    _fake_classifier(monkeypatch, "true contradiction")
    cx.run_contradictions()
    gaps = _gap_rows(db)
    assert len(gaps) == 1
    question, _, _, department, suggested_person, target = gaps[0]
    assert department == "Licensing"
    assert target is None
    assert queued_for(db, employee_id) == []

    def vet_gap(conn: Any, groups: Any, *args: Any, **kwargs: Any) -> list:
        expected = [[question]] if has_contributor else []
        assert [questions for questions, _ in groups] == expected
        return [
            {question: {**verdict, "person": "", "department": ""}} if verdict else {}
            for _ in groups
        ]

    monkeypatch.setattr(communities, "_vet_question_groups", vet_gap)
    settings = get_settings()
    run_started = db.execute("SELECT clock_timestamp()").fetchone()[0]
    assert communities._refresh_open_questions(
        db, run_started, set(), _Frontier(settings, "reports"), settings
    ) == int(bool(verdict and verdict["answered"]))

    assert suggested_person == ("Test Admin" if has_contributor else None)
    approved = bool(verdict and not verdict["answered"])
    assert _gap_rows(db)[0][-1] == (employee_id if approved else None)
    expected_queue = [question] if approved else []
    assert [text for _, text in queued_for(db, employee_id)] == expected_queue


def test_same_pair_recorded_once_and_never_reclassified(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same/refinement verdict is the pair's record: no gap, no second call."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    _seed_relation(
        db,
        first,
        person,
        project,
        "Jessica owns sign-off.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _seed_relation(
        db,
        second,
        person,
        project,
        "Jessica owns the licensing sign-off.",
        "Jessica owns the licensing sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    fake = _fake_classifier(monkeypatch, "same")
    cx.run_contradictions()
    assert len(fake.prompts) == 1
    rows = _contradictions(db)
    assert rows == [("same", "explained", "sources make opposing claims")]
    assert _gap_rows(db) == []
    cx.run_contradictions()
    assert len(fake.prompts) == 1, "the recorded pair is never re-classified"


def test_entity_and_answers_surface_the_conflict(
    db: Any,
    frontier_env: None,
    monkeypatch: pytest.MonkeyPatch,
    client: Any,
    user_headers: dict[str, str],
) -> None:
    """The entity payload and the answer context both carry the labelled conflict."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    _seed_relation(
        db,
        first,
        person,
        project,
        "Jessica owns sign-off.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _seed_relation(
        db,
        second,
        person,
        project,
        "Ilona owns sign-off.",
        "Ilona owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _fake_classifier(monkeypatch, "true contradiction")
    cx.run_contradictions()
    body = client.get(f"/entities/{person}", headers=user_headers).json()
    assert len(body["contradictions"]) == 1
    item = body["contradictions"][0]
    assert item["kind"] == "true_contradiction"
    assert item["status"] == "open"
    assert item["summary"] == "sources make opposing claims"
    assert item["resolution"] is None
    assert item["source_a_title"] == "Ownership policy"
    assert item["source_b_title"] == "Team notes"
    listed = client.get("/contradictions", headers=user_headers).json()[
        "contradictions"
    ]
    assert len(listed) == 1
    assert listed[0]["relation_a"]["quote"] == "Jessica owns sign-off."
    assert {e["id"] for e in listed[0]["entities"]} == {person, project}
    lines = cx.disagreement_lines(db, [person])
    assert lines == [
        "sources disagree: sources make opposing claims "
        "(Ownership policy vs Team notes)"
    ]


# ------------------------------------------- bounded JSON repair seam (#592)


class _Reply:
    """One canned chat-completions HTTP reply."""

    def __init__(self, content: str, status_code: int = 200) -> None:
        self.status_code = status_code
        self.text = content
        self._content = content

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def test_contradictions_repairs_non_json_reply_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#592: a prose reply from the contradictions seat re-asks once, then parses."""
    monkeypatch.setattr(
        cx, "stage_model", lambda settings, stage: "test/frontier-model"
    )
    seen: list[dict[str, Any]] = []

    def fake_post(url: str, **kw: Any) -> _Reply:
        seen.append(kw["json"])
        if len(seen) == 1:
            return _Reply("Sure, comparing the two statements: they look similar.")
        return _Reply(json.dumps({"classification": "same", "summary": "one claim"}))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    settings = get_settings().model_copy(update={"straitly_api_key": "k"})
    body = cx._post_chat([{"role": "user", "content": "classify the pair"}], settings)
    assert cx._parse_response(body) == {
        "classification": "same",
        "summary": "one claim",
    }
    assert len(seen) == 2, "exactly one repair re-ask"
    assert seen[1]["messages"][-1]["role"] == "user"
    assert "ONLY the JSON object" in seen[1]["messages"][-1]["content"]
    assert seen[1]["max_tokens"] == cx.MAX_TOKENS * 2


def test_contradictions_persistent_non_json_fails_naming_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#592: a persistently non-JSON reply fails with a provider-bearing error."""
    monkeypatch.setattr(
        cx, "stage_model", lambda settings, stage: "test/frontier-model"
    )
    calls: list[int] = []

    def fake_post(url: str, **kw: Any) -> _Reply:
        calls.append(1)
        return _Reply("I would rather discuss the statements in prose.")

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    settings = get_settings().model_copy(update={"straitly_api_key": "k"})
    with pytest.raises(
        cx.ContradictionError,
        match=r"provider straitly, model 'test/frontier-model'",
    ):
        cx._post_chat([{"role": "user", "content": "classify the pair"}], settings)
    assert len(calls) == 2, "bounded: first call plus one repair re-ask"


def test_gap_target_skips_paused_employees(db: Any) -> None:
    """#587: paused employees are never selected by gap_target."""
    from uuid import uuid4

    project = _seed_entity(db, "Licensing package")
    source = _seed_source(db, "Licensing notes", "2026-03-01")
    paused_id = str(uuid4())
    active_id = str(uuid4())
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description, aliases, sort) "
            "VALUES ('licensing', 'Licensing', 'Approvals', "
            "ARRAY['Licensing']::text[], 10) RETURNING id::text"
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s::uuid, %s::uuid, 1.0, 'auto')",
        (project, function_id),
    )
    try:
        db.execute(
            "INSERT INTO public.employees (id, email, name) VALUES "
            "(%s::uuid, %s, 'Paused Person'), (%s::uuid, %s, 'Active Person')",
            (paused_id, f"{uuid4().hex[:8]}@test.invalid", active_id, f"{uuid4().hex[:8]}@test.invalid"),
        )
        db.execute(
            "INSERT INTO cmap.employee_flags (employee_id, department, job_title, interviews_paused) VALUES "
            "(%s::uuid, 'Licensing', 'Paused Role', true), "
            "(%s::uuid, 'Licensing', 'Active Role', false)",
            (paused_id, active_id),
        )
        chunk_id = str(
            db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s::uuid, 0, '{}'::jsonb, 'Paused Person and Active Person', 10) RETURNING id::text",
                (source,),
            ).fetchone()[0]
        )
        for _ in range(3):
            db.execute(
                "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote) "
                "VALUES (%s::uuid, 'Person', 'Paused Person', 'paused person', 'Paused Person')",
                (chunk_id,),
            )
        db.commit()

        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, entity_id) "
            "VALUES (%s::uuid, 'Process', 'Licensing package', 'licensing package', 'Licensing package', %s::uuid)",
            (chunk_id, project),
        )
        for emp in (paused_id, active_id):
            db.execute(
                "INSERT INTO cmap.teams_intake (employee_id, source_id, state) "
                "VALUES (%s::uuid, %s::uuid, 'closed')",
                (emp, source),
            )
        db.commit()

        dept, role, target = cx.gap_target(db, [project], [source])
        assert dept == "Licensing"
        assert role == "Active Person"  # #768 Step 3.1: a directory name, never a title
        assert target == active_id

        db.execute(
            "UPDATE cmap.employee_flags SET interviews_paused = true WHERE employee_id = %s::uuid",
            (active_id,),
        )
        db.commit()
        dept2, role2, target2 = cx.gap_target(db, [project], [source])
        assert dept2 == "Licensing"
        assert role2 is None
        assert target2 is None
    finally:
        db.execute(
            "DELETE FROM public.employees WHERE id = ANY(%s::uuid[])",
            ([paused_id, active_id],),
        )
        db.commit()


def test_write_gap_deduplicates_identical_open_question(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#587: several statements of the same loop are one cycle and one open_question."""
    step_a = _seed_entity(db, "Step A", "Step")
    step_b = _seed_entity(db, "Step B", "Step")
    step_c = _seed_entity(db, "Step C", "Step")
    first = _seed_source(db, "Flow A", "2026-03-01")
    second = _seed_source(db, "Flow B", "2026-03-01")
    for src in (first, second):
        _seed_relation(db, src, step_a, step_b, "A -> B", "A -> B", rel_type="PRECEDES")
        _seed_relation(db, src, step_b, step_c, "B -> C", "B -> C", rel_type="PRECEDES")
        _seed_relation(db, src, step_c, step_a, "C -> A", "C -> A", rel_type="PRECEDES")
    fake = FakeClassifier("same")
    monkeypatch.setattr(cx, "_post_chat", fake)
    stats = cx.run_contradictions()
    assert stats["cycles"] == 1
    assert stats["gaps"] == 1
    assert len(_gap_rows(db)) == 1
    assert cx.run_contradictions()["cycles"] == 0


def test_self_loop_cycle_does_not_create_gap(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#587: a 1-step self-loop PRECEDES cycle does not write an open question."""
    step_a = _seed_entity(db, "Concept", "Step")
    source = _seed_source(db, "Self loop notes", "2026-03-01")
    _seed_relation(db, source, step_a, step_a, "Concept -> Concept", "Concept -> Concept", rel_type="PRECEDES")
    fake = FakeClassifier("same")
    monkeypatch.setattr(cx, "_post_chat", fake)
    stats = cx.run_contradictions()
    assert stats["cycles"] == 1
    assert stats["gaps"] == 0
    assert _gap_rows(db) == []


# ------------------------------------------- issue #570 regression tests


def test_valid_report_entity_ids_filters_malformed_values() -> None:
    """#570: _valid_report_entity_ids discards junk values before SQL uuid[] binding."""
    from brain.answer.answer import _valid_report_entity_ids

    valid = "00000000-0000-4000-8000-000000000011"
    reports = [
        {
            "findings": [
                {"entity_ids": ["Jessica", "1234", None, "", f"  {valid}  ", valid]},
                {"entity_ids": "not-a-list"},
                {"entity_ids": None},
            ]
        }
    ]
    assert _valid_report_entity_ids(reports) == [valid]


def test_global_answer_ignores_malformed_entity_ids(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#570: malformed finding entity_ids do not crash _global_answer with 500."""
    from brain.answer import answer as answer_mod

    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    _seed_relation(
        db,
        first,
        person,
        project,
        "Jessica owns sign-off.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _seed_relation(
        db,
        second,
        person,
        project,
        "Ilona owns sign-off.",
        "Ilona owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    _fake_classifier(monkeypatch, "true contradiction")
    cx.run_contradictions()

    # Mix malformed model-output entity_ids with one valid conflicting entity UUID.
    db.execute(
        "INSERT INTO cmap.community (level, parent_id, title, report_md, "
        "findings, entity_ids, graph_version) "
        "VALUES (2, NULL, 'Company', '# Company\n\nSummary.', %s::jsonb, '{}'::uuid[], 0)",
        (
            json.dumps(
                [
                    {
                        "text": "Sign-off ownership is disputed.",
                        "kind": "conflict",
                        "stance": "report",
                        "source_ids": [first, second],
                        "entity_ids": ["Jessica", "not-a-uuid", None, "", person],
                    }
                ]
            ),
        ),
    )
    db.commit()

    prompts: list[str] = []

    def fake_ask(prompt: str, settings: Any, usage: dict[str, int]) -> dict[str, Any]:
        del settings, usage
        prompts.append(prompt)
        return {"answer_md": "Sign-off is disputed.", "citations": [], "unknowns": []}

    monkeypatch.setattr(answer_mod, "_ask", fake_ask)
    monkeypatch.setattr(answer_mod, "_global_passages", lambda *_: ([], [], []))
    monkeypatch.setattr(
        answer_mod, "_finalize_global", lambda md, raw, ev, **_kw: (md, [])
    )

    result = answer_mod._global_answer("Who owns sign-off?", [], get_settings(), {})
    assert result["mode_used"] == "global"
    assert len(prompts) == 1
    assert "SOURCES DISAGREE:" in prompts[0]
    assert "sources disagree: sources make opposing claims" in prompts[0]

    # Also verify disagreement_lines directly tolerates invalid UUIDs.
    assert cx.disagreement_lines(db, ["not-a-uuid", "Jessica"]) == []
    assert len(cx.disagreement_lines(db, ["not-a-uuid", person])) == 1


def _pairs(
    relations: list[dict[str, Any]],
    source_id: str | None = None,
    seen: set[tuple[str, str]] | None = None,
) -> list[tuple[str, str, str]]:
    """What a scan finds in these relations, given oldest first."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with ScanFile() as scan:
        scan.add_people(["emma", "carol"])
        scan.add(
            {
                "visibility_scope": "workspace",
                "authority": 0,
                "quote": rel["id"],
                "description": rel["id"],
                **rel,
                "source_created_at": start + timedelta(microseconds=n),
            }
            for n, rel in enumerate(relations)
        )
        scan.add_seen(seen or ())
        count = scan.find_pairs(source_id)
        found = [(a["id"], b["id"], kind) for a, b, kind in scan.pairs()]
    assert count == len(found)
    return found


def _said(n: int, quote: str = "", description: str = "", **more: Any) -> dict[str, Any]:
    """Statement ``n``, from its own document, about one metric."""
    return {
        "id": f"r{n:03d}",
        "rel_type": "APPLIES_TO",
        "stance": "report",
        "quote": quote or f"quote {n}",
        "description": description or f"claim {n}",
        "from_entity": "metric",
        "to_entity": f"order {n}",
        "from_type": "Metric",
        "to_type": "Artifact",
        "source_id": f"s{n}",
        "effective_date": date(2026, 3, 1),
        **more,
    }


def _ids(found: list[tuple[str, str, str]]) -> set[tuple[int, int]]:
    return {(int(a[1:]), int(b[1:])) for a, b, _ in found}


def test_every_statement_gets_its_turn_however_many_came_before() -> None:
    """The questions grow with the statements, and the last is compared too (#570)."""
    many = [_said(n) for n in range(300)]
    found = _pairs(many)
    assert len(found) == sum(min(n, COMPARED_WITH) for n in range(300))
    seen = {pair_key(a, b) for a, b, _ in found}
    assert _pairs(many, seen=seen) == []  # nothing is put in the place of a judged pair
    late = _pairs([*many, _said(300)], seen=seen)
    assert len(late) == COMPARED_WITH and {b for _, b, _ in late} == {"r300"}
    assert _pairs(many, "s299") == [p for p in found if p[1] == "r299"]


def test_a_statement_meets_the_ones_most_likely_to_clash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("brain.contradiction_pairs.COMPARED_WITH", 2)
    new = "the test covers four of eight styles"
    others = [
        _said(1, description="the invoice was paid"),
        _said(2, description="the test covers all eight styles"),
        _said(3, description="the test covers four of eight styles today", to_entity="order 9"),
        _said(4, description="a lab was chosen", authority=1),
    ]
    last = _said(9, description=new, to_entity="order 9")
    asked = {a for a, b in _ids(_pairs([*others, last])) if b == 9}
    # Authority first, then wording; the same two names mostly repeat themselves.
    assert asked == {4, 2}
    same_paper = [{**rel, "source_id": "s9"} for rel in others[1:]]
    assert {a for a, b in _ids(_pairs([others[0], *same_paper, last])) if b == 9} == {1}


def test_one_sentence_in_many_documents_is_one_statement() -> None:
    """No question and no row, unless it is credited to two different people."""
    copies = [_said(n, "All 8 styles need tests.", f"claim {n}") for n in range(5)]
    assert _pairs(copies) == []
    later = _said(7, "all 8 styles need tests", effective_date=date(2026, 4, 1))
    assert _pairs([*copies, later]) == []
    found = _pairs([*copies, _said(8, "Only four.")])
    assert _ids(found) == {(0, 8)}
    # A pair judged through any of its copies is not asked again.
    assert _pairs([*copies, _said(8, "Only four.")], seen={("r003", "r008")}) == []
    credited = [_said(1, "I'll ship it.", "Emma said she would ship it."),
                _said(2, "I'll ship it.", "Carol will ship it."),
                _said(3, "I'll ship it.", "Emma Li ships it."),
                _said(4, "I'll ship it.", "Somebody ships it.")]
    assert _ids(_pairs(credited)) == {(1, 2)}


def test_each_date_is_compared_with_the_date_before_it() -> None:
    dated = [_said(n, effective_date=date(2026, 3, 1 + n // 2)) for n in range(6)]
    assert _ids(_pairs(dated)) == {(0, 1), (2, 3), (4, 5), (0, 2), (2, 4)}


def test_a_policy_meets_a_practice_of_any_date_and_likely_clashes_come_first() -> None:
    ends = {"from_type": "Step", "from_entity": "x", "to_entity": "y"}
    relations = [
        _said(1),
        _said(2),
        _said(3, effective_date=date(2026, 5, 1)),
        _said(4, effective_date=date(2026, 5, 1)),
        _said(5, from_type="Rule", from_entity="rule"),
        _said(6, from_type="Rule", from_entity="rule"),
        _said(10, stance="policy", **ends),
        _said(11, stance="policy", **ends),
        _said(12, stance="practice", effective_date=date(2026, 6, 1), **ends),
        _said(13, stance="policy", effective_date=date(2026, 7, 1), **ends),
        _said(20, rel_type="OWNS", from_type="Role", from_entity="z", to_entity="y"),
        _said(21, rel_type="OWNS", from_type="Role", from_entity="z", to_entity="y"),
    ]
    found = [(int(a[1:]), int(b[1:]), kind) for a, b, kind in _pairs(relations)]
    assert found == [
        (20, 21, "pair"),
        (12, 13, "stance"),
        (10, 12, "stance"),
        (11, 12, "stance"),
        (10, 11, "policy"),  # two rules of one date; the one of July replaces them
        (5, 6, "statement"),
        (1, 3, "statement"),
        (3, 4, "statement"),
        (1, 2, "statement"),
    ]


def test_store_verdict_is_idempotent_on_concurrent_insert(db: Any) -> None:
    """The second transaction waits for the first before checking for a verdict."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    rel_a_id = _seed_relation(
        db,
        first,
        person,
        project,
        "Jessica owns sign-off.",
        "Jessica owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )
    rel_b_id = _seed_relation(
        db,
        second,
        person,
        project,
        "Ilona owns sign-off.",
        "Ilona owns sign-off.",
        rel_type="OWNS",
        stance="practice",
    )

    rel_a = {
        "id": rel_a_id,
        "from_entity": person,
        "to_entity": project,
        "source_id": first,
        "description": "Jessica owns sign-off.",
    }
    rel_b = {
        "id": rel_b_id,
        "from_entity": person,
        "to_entity": project,
        "source_id": second,
        "description": "Ilona owns sign-off.",
    }

    summary = "sources make opposing claims"
    with (
        psycopg.connect(get_settings().database_url, connect_timeout=5) as contender,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        contender.execute("SET LOCAL statement_timeout = '10s'")
        contender_pid = contender.info.backend_pid
        assert cx._store_verdict(db, rel_a, rel_b, cx.KIND_TRUE, summary) == (True, True)
        future = executor.submit(
            cx._store_verdict, contender, rel_b, rel_a, cx.KIND_TRUE, summary
        )
        try:
            deadline = monotonic() + 5
            while True:
                blockers = db.execute(
                    "SELECT pg_blocking_pids(%s)", (contender_pid,)
                ).fetchone()[0]
                if db.info.backend_pid in blockers:
                    break
                assert not future.done(), "the second writer never waited for the first"
                assert monotonic() < deadline, "the second writer did not reach the lock"
                sleep(0.01)
        finally:
            db.commit()
        assert future.result(timeout=5) == (False, False)

    assert len(_contradictions(db)) == 1
    assert len(_gap_rows(db)) == 1


# ------------------------------------------- visibility of both sides (#2081)

HIDDEN_QUOTE = "Only the closed group may approve samples."
HIDDEN_TITLE = "Closed approval note"
HIDDEN_SUMMARY = "the closed note and the open guide name different approvers"
EMPLOYEE_ID = "00000000-0000-4000-8000-0000000000b1"
ADMIN_ID = "00000000-0000-4000-8000-0000000000a1"


def _seed_conflict(db: Any, *, status: str = "open") -> tuple[str, str]:
    """One conflict between an open guide and a note; returns (entity, note id)."""
    person = _seed_entity(db, "Reviewer", "Role")
    process = _seed_entity(db, "Sample approval")
    guide = _seed_source(db, "Open approval guide", "2026-03-01")
    note = _seed_source(db, HIDDEN_TITLE, "2026-03-01")
    rel_a = _seed_relation(db, guide, person, process, "a", "Everyone may approve samples.")
    rel_b = _seed_relation(db, note, person, process, "b", HIDDEN_QUOTE)
    db.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, status) "
        "VALUES (%s::uuid, %s::uuid, 'true_contradiction', %s, %s)",
        (rel_a, rel_b, HIDDEN_SUMMARY, status),
    )
    db.commit()
    return person, note


def _narrow(db: Any, source_id: str, scope: str, allowed: list[str]) -> None:
    _set_visibility(db, source_id, scope, allowed, "test", False)
    db.commit()


def _assert_no_trace(response: Any) -> None:
    assert response.status_code == 200
    for secret in (HIDDEN_QUOTE, HIDDEN_TITLE, HIDDEN_SUMMARY):
        assert secret not in response.text


def test_contradictions_hide_restricted_side(
    db: Any, client: Any, user_headers: dict[str, str]
) -> None:
    _, note = _seed_conflict(db)
    before = client.get("/contradictions", headers=user_headers)
    assert len(before.json()["contradictions"]) == 1
    _narrow(db, note, "restricted", [ADMIN_ID])
    after = client.get("/contradictions", headers=user_headers)
    _assert_no_trace(after)
    assert after.json()["contradictions"] == []


def test_contradictions_show_restricted_side_to_audience(
    db: Any, client: Any, user_headers: dict[str, str]
) -> None:
    person, note = _seed_conflict(db)
    _narrow(db, note, "restricted", [EMPLOYEE_ID])
    rows = client.get("/contradictions", headers=user_headers).json()["contradictions"]
    assert [row["summary"] for row in rows] == [HIDDEN_SUMMARY]
    page = client.get(f"/entities/{person}", headers=user_headers).json()
    assert [row["summary"] for row in page["contradictions"]] == [HIDDEN_SUMMARY]


def test_contradictions_hide_quarantined_side(
    db: Any, client: Any, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    _, note = _seed_conflict(db)
    _narrow(db, note, "quarantined", [])
    _assert_no_trace(client.get("/contradictions", headers=user_headers))
    _assert_no_trace(client.get("/contradictions", headers=admin_headers))


def test_entity_page_hides_restricted_contradiction(
    db: Any, client: Any, user_headers: dict[str, str]
) -> None:
    person, note = _seed_conflict(db)
    _narrow(db, note, "restricted", [ADMIN_ID])
    page = client.get(f"/entities/{person}", headers=user_headers)
    _assert_no_trace(page)
    assert page.json()["contradictions"] == []


def test_resolved_contradiction_respects_visibility(
    db: Any, client: Any, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    _, note = _seed_conflict(db, status="resolved")
    _narrow(db, note, "restricted", [ADMIN_ID])
    _assert_no_trace(client.get("/contradictions", headers=user_headers))
    kept = client.get("/contradictions", headers=admin_headers).json()["contradictions"]
    assert [row["status"] for row in kept] == ["resolved"]


def test_disagreement_evidence_respects_visibility(db: Any) -> None:
    """Scoped and unscoped reads, and no employee at all, which fails closed."""
    person, note = _seed_conflict(db)
    assert len(cx.disagreement_evidence(db, [person])) == 1
    _narrow(db, note, "restricted", [ADMIN_ID])
    for scope in (None, [person]):
        assert cx.disagreement_evidence(db, scope) == []
        assert cx.disagreement_evidence(db, scope, employee_id=EMPLOYEE_ID) == []
        assert len(cx.disagreement_lines(db, scope, employee_id=ADMIN_ID)) == 1


def test_shared_readers_skip_conflicts_with_a_closed_side(db: Any) -> None:
    """The glossary draft, the daily feed and the onboarding count."""
    person, note = _seed_conflict(db)

    def found_conflicts() -> list[str]:
        found = daily_stream_anomalies(db, Budget(0.0), get_settings())
        return [f["text"] for f in found["findings"] if f["type"] == "new_contradiction"]

    assert len(_load_disagreements(db)) == 1
    assert found_conflicts() == [HIDDEN_SUMMARY]
    assert _open_conflicts(db, EMPLOYEE_ID, [person]) == 1
    _narrow(db, note, "restricted", [ADMIN_ID])
    assert _load_disagreements(db) == []
    assert found_conflicts() == []
    assert _open_conflicts(db, EMPLOYEE_ID, [person]) == 0
    assert _open_conflicts(db, ADMIN_ID, [person]) == 1


# ---------------------------------- questions written from a conflict (#2139)


def _seed_question(
    db: Any, monkeypatch: pytest.MonkeyPatch, entity: str, note: str
) -> str:
    """The question ``_write_gap`` stores for the seeded conflict, in licensing."""
    guide = db.execute(
        "SELECT id::text FROM cmap.source WHERE title = 'Open approval guide'"
    ).fetchone()[0]
    name = "Licensing"
    db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', %s) "
        "ON CONFLICT (key) DO UPDATE SET name = EXCLUDED.name, active = true",
        (name,),
    )
    monkeypatch.setattr(cx, "gap_target", lambda *_: (name, None, None))
    question = f"Which statement is correct: \u201cx\u201d or \u201c{HIDDEN_QUOTE}\u201d?"
    assert cx._write_gap(db, question, HIDDEN_SUMMARY, [entity], [guide, note])
    db.commit()
    return question


def test_questions_from_a_conflict_follow_both_documents(
    db: Any,
    client: Any,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cards, function page, onboarding and the admin list, before and after."""
    person, note = _seed_conflict(db)
    question = _seed_question(db, monkeypatch, person, note)
    pages = ("/map/functions", "/map/functions/licensing")
    for page in pages:
        assert HIDDEN_QUOTE in client.get(page, headers=user_headers).text
    assert [q["question"] for q in _questions(db, EMPLOYEE_ID, [person])] == [question]

    _narrow(db, note, "restricted", [EMPLOYEE_ID])
    detail = client.get("/map/functions/licensing", headers=user_headers)
    assert HIDDEN_QUOTE in detail.text, "its audience still sees the question"
    assert len(_questions(db, EMPLOYEE_ID, [person])) == 1
    cards = client.get("/map/functions", headers=user_headers)
    _assert_no_trace(cards)  # shared by everyone
    card = next(c for c in cards.json()["functions"] if c["key"] == "licensing")
    assert card["open_gaps"] == 0
    _assert_no_trace(client.get("/map/functions/licensing", headers=admin_headers))
    _assert_no_trace(client.get("/interview/overview", headers=admin_headers))
    assert _questions(db, ADMIN_ID, [person]) == []


def test_question_on_a_closed_document_is_never_sent(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, note = _seed_conflict(db)
    question = _seed_question(db, monkeypatch, person, note)
    db.execute("UPDATE cmap.open_question SET target_employee_id = %s", (EMPLOYEE_ID,))
    db.commit()
    target = tick.Target(EMPLOYEE_ID, "Test Employee", {})
    monkeypatch.setattr(tick, "reachable_employees", lambda *_: {"test employee": target})
    monkeypatch.setattr(tick, "select_target", lambda *_: target)
    assert [text for _, text in queued_for(db, EMPLOYEE_ID)] == [question]
    _narrow(db, note, "restricted", [EMPLOYEE_ID])
    assert queued_for(db, EMPLOYEE_ID) == []


def test_old_conflict_questions_get_their_documents_or_stay_hidden(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upgrade links what is still recorded; an unknown origin fails closed."""
    person, note = _seed_conflict(db)
    question = _seed_question(db, monkeypatch, person, note)
    db.execute("UPDATE cmap.open_question SET source_ids = NULL")
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids) VALUES "
        "('Orphan?', 'Sources disagree: gone', %s::uuid[]), "
        "('Ordinary?', 'Nobody knows', %s::uuid[])",
        ([person], [person]),
    )
    db.commit()
    run_sql(SQL_DIR / "106_question_sources.sql")
    shown = {q["question"] for q in _questions(db, EMPLOYEE_ID, [person])}
    assert shown == {question, "Ordinary?"}
    _narrow(db, note, "restricted", [ADMIN_ID])
    shown = {q["question"] for q in _questions(db, EMPLOYEE_ID, [person])}
    assert shown == {"Ordinary?"}


# ------------------------------------ questions written from a report (#2342)


def _report_question(db: Any, person: str, sources: list[str]) -> str:
    """The question a department report stores, with the documents it can come from."""
    db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Licensing') "
        "ON CONFLICT (key) DO UPDATE SET name = EXCLUDED.name, active = true"
    )
    question = f"Who decides after the Reviewer says \u201c{HIDDEN_QUOTE}\u201d?"
    verdict = {"importance": 4, "person": "", "department": "Licensing"}
    communities._insert_open_questions(
        db, {"title": "Licensing report"}, [person], sources, [(question, verdict)]
    )
    db.commit()
    return question


def _shown(db: Any, employee_id: str, person: str) -> list[str]:
    found = [q["question"] for q in _questions(db, employee_id, [person])]
    db.commit()
    return found


def test_a_report_question_follows_each_document_it_can_come_from(
    db: Any,
    client: Any,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, note = _seed_conflict(db)
    guide = _source_id(db, "Open approval guide")
    question = _report_question(db, person, [guide, note])
    page = "/map/functions/licensing"
    assert HIDDEN_QUOTE in client.get(page, headers=user_headers).text
    _narrow(db, note, "restricted", [EMPLOYEE_ID])
    assert HIDDEN_QUOTE in client.get(page, headers=user_headers).text
    assert _shown(db, EMPLOYEE_ID, person) == [question]
    assert HIDDEN_QUOTE not in client.get(page, headers=admin_headers).text
    assert HIDDEN_QUOTE not in client.get("/interview/overview", headers=admin_headers).text
    assert HIDDEN_QUOTE not in client.get("/map/functions", headers=user_headers).text
    assert _shown(db, ADMIN_ID, person) == []

    # Its words are not sent to the model either, and it is still waiting.
    def _no_model(*_: Any, **__: Any) -> Any:
        raise AssertionError("a hidden question reached the model")

    monkeypatch.setattr(communities, "_vet_question_groups", _no_model)
    now = db.execute("SELECT now() + interval '1 hour'").fetchone()[0]
    frontier, settings = _Frontier(get_settings(), "reports"), get_settings()
    kept = db.execute(
        "INSERT INTO cmap.community (level, title, entity_ids, graph_version) "
        "VALUES (0, 'Licensing report', %s::uuid[], 1) RETURNING id::text",
        ([person],),
    ).fetchone()[0]
    db.commit()
    assert communities._refresh_open_questions(db, now, {kept}, frontier, settings) == 0

    _narrow(db, note, "workspace", [])
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (note,))
    db.commit()
    assert _shown(db, EMPLOYEE_ID, person) == []
    assert HIDDEN_QUOTE not in client.get(page, headers=user_headers).text
    # Its area was written again: the old question goes, hidden or not.
    assert communities._refresh_open_questions(db, now, set(), frontier, settings) == 1


def _source_id(db: Any, title: str) -> str:
    row = db.execute("SELECT id::text FROM cmap.source WHERE title = %s", (title,)).fetchone()
    return str(row[0])


def test_question_sources_are_the_findings_and_what_the_prompt_showed() -> None:
    report = {"findings": [{"source_ids": ["a", "gone"]}, {"source_ids": ["b"]}]}
    known = {"a", "b", "c", "member-only"}
    assert communities._question_sources(report, ["c", "b"], known) == ["a", "b", "c"]


def test_old_report_questions_get_their_documents_or_are_hidden(db: Any) -> None:
    person, note = _seed_conflict(db)
    guide = _source_id(db, "Open approval guide")
    closed = _seed_source(db, "Closed note", "2026-03-01")
    _narrow(db, closed, "restricted", [ADMIN_ID])
    findings = json.dumps([{"text": "x", "source_ids": [guide]}])
    for title, used in (
        ("Known report", [guide, note]), ("Twice", [guide]), ("Twice", [guide]),
        ("Partly closed", [guide, closed]),
    ):
        db.execute(
            "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
            "graph_version, source_ids) VALUES (0, %s, '# x', %s, ARRAY[%s::uuid], 1, "
            "%s::uuid[])",
            (title, findings, person, used),
        )
    role = "role change detected by the directory or role lifting"
    for question, why in (
        ("Known?", "Known report"), ("Two reports?", "Twice"), ("Gone?", "Gone report"),
        ("Closed?", "Partly closed"),
        ("Moved?", role), ("Conflict?", "Sources disagree: x"),
    ):
        db.execute(
            "INSERT INTO cmap.open_question (question, why, entity_ids) "
            "VALUES (%s, %s, ARRAY[%s::uuid])",
            (question, why, person),
        )
    db.commit()
    for _ in range(2):
        run_sql(SQL_DIR / "136_report_question_sources.sql")
    stored = dict(
        db.execute("SELECT question, source_ids::text[] FROM cmap.open_question").fetchall()
    )
    db.commit()
    assert stored == {
        "Known?": [guide], "Two reports?": [], "Gone?": [], "Closed?": [], "Moved?": None,
        "Conflict?": None,
    }
    assert set(_shown(db, EMPLOYEE_ID, person)) == {"Known?", "Moved?"}

    # An answered question that was reopened later, without a list (148).
    for question, state in (("Reopened?", "open"), ("Answered?", "answered")):
        db.execute(
            "INSERT INTO cmap.open_question (question, why, entity_ids, state) "
            "VALUES (%s, 'Gone report', ARRAY[%s::uuid], %s)",
            (question, person, state),
        )
    db.commit()
    for _ in range(2):
        run_sql(SQL_DIR / "148_reopened_question_sources.sql")
    after = dict(
        db.execute("SELECT question, source_ids::text[] FROM cmap.open_question").fetchall()
    )
    db.commit()
    assert after == {**stored, "Reopened?": [], "Answered?": None}
    assert "Reopened?" not in _shown(db, EMPLOYEE_ID, person)


def test_a_question_of_unknown_origin_takes_the_documents_of_its_conflict(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, note = _seed_conflict(db)
    question = _seed_question(db, monkeypatch, person, note)
    db.execute("UPDATE cmap.open_question SET source_ids = '{}', why = 'Gone report'")
    db.commit()
    assert _shown(db, EMPLOYEE_ID, person) == []
    assert cx._write_gap(db, question, HIDDEN_SUMMARY, [person], [note]) is False
    db.commit()
    assert _shown(db, EMPLOYEE_ID, person) == [question]


# ------------------------------------- stored shared text on narrowing (#2148)


def test_narrowing_a_middle_step_removes_the_cycle_and_keeps_it_out(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = [_seed_entity(db, f"Step {n}") for n in "ABC"]
    sources = [_seed_source(db, f"Order note {n}", "2026-03-01") for n in range(3)]
    for i, source in enumerate(sources):
        _seed_relation(
            db, source, steps[i], steps[(i + 1) % 3], "next", f"order {i}",
            rel_type="PRECEDES",
        )
    _fake_classifier(monkeypatch, "same")
    cx.run_contradictions()

    def cycles() -> list[Any]:
        db.commit()
        return db.execute(
            "SELECT ca.source_id::text, cb.source_id::text FROM cmap.contradiction ct "
            "JOIN cmap.relation a ON a.id = ct.relation_a JOIN cmap.chunk ca ON ca.id = a.chunk_id "
            "JOIN cmap.relation b ON b.id = ct.relation_b JOIN cmap.chunk cb ON cb.id = b.chunk_id "
            "WHERE ct.kind = 'precedes_cycle'"
        ).fetchall()

    ends = cycles()
    assert len(ends) == 1
    middle = next(s for s in sources if s not in ends[0])
    _narrow(db, middle, "restricted", [ADMIN_ID])
    assert cycles() == []
    cx.run_contradictions()
    assert cycles() == []


def test_narrowing_forgets_saved_summaries_and_unreviewed_terms(db: Any) -> None:
    closed = _seed_source(db, HIDDEN_TITLE, "2026-03-01")
    other = _seed_source(db, "Open approval guide", "2026-03-01")
    for source, key in ((closed, "closed"), (other, "open")):
        db.execute(
            "INSERT INTO cmap.proactive_run (job_key, status, summary_md, source_ids) "
            "VALUES ('daily_stream_anomalies', 'done', %s, ARRAY[%s::uuid])",
            (key, source),
        )
        db.execute(
            "INSERT INTO cmap.business_term (term, normalized_term, definition, "
            "evidence_source_ids) VALUES (%s, %s, 'd', ARRAY[%s::uuid])",
            (key, key, source),
        )
    db.execute(
        "INSERT INTO cmap.business_term (term, normalized_term, definition, status, "
        "updated_by, evidence_source_ids) "
        "VALUES ('kept', 'kept', 'd', 'canonical', %s, ARRAY[%s::uuid])",
        (ADMIN_ID, closed),
    )
    db.commit()
    _narrow(db, closed, "restricted", [ADMIN_ID])
    assert [run["summary_md"] for run in feed(db)] == ["open"]
    terms = db.execute("SELECT term FROM cmap.business_term ORDER BY term").fetchall()
    assert [t[0] for t in terms] == ["kept", "open"]


def test_a_returning_question_takes_the_reason_of_its_own_documents(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old question of unknown origin never shows its old reason (#2156)."""
    person, note = _seed_conflict(db)
    question = _seed_question(db, monkeypatch, person, note)
    db.execute(
        "UPDATE cmap.open_question SET source_ids = NULL, why = 'Sources disagree: old secret'"
    )
    assert not cx._write_gap(db, question, "new reason", [person], [note])
    assert not cx._write_gap(db, question, "later reason", [person], [note])
    rows = db.execute("SELECT why, source_ids::text[] FROM cmap.open_question").fetchall()
    assert rows == [("Sources disagree: new reason", [note])]


def test_a_file_replaced_by_a_newer_copy_does_not_hide_a_question(db: Any) -> None:
    """#2342: only a real withdrawal or a closed copy hides the text."""
    person, _ = _seed_conflict(db)

    def copy(title: str, *, gone: bool) -> str:
        sid = _seed_source(db, title, "2026-03-01")
        db.execute(
            "UPDATE cmap.source SET retracted_at = CASE WHEN %s THEN now() END WHERE id = %s",
            (gone, sid),
        )
        return sid

    old = copy("Price list v1", gone=True)
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, source_ids) "
        "VALUES ('Who sets the price?', 'Pricing', ARRAY[%s::uuid], ARRAY[%s::uuid])",
        (person, old),
    )
    db.commit()

    def shown() -> bool:
        sql, params = cx.question_shown_sql("q", EMPLOYEE_ID)
        return db.execute(
            f"SELECT {sql} FROM cmap.open_question q WHERE q.why = 'Pricing'", params
        ).fetchone()[0]

    assert not shown()  # withdrawn, with no newer copy
    new = copy("Price list v2", gone=False)
    db.commit()
    assert not shown()  # a live file that did not take its place changes nothing
    db.execute("UPDATE cmap.source SET replaced_by = %s WHERE id = %s", (new, old))
    db.commit()
    assert shown()
    _narrow(db, new, "restricted", [ADMIN_ID])
    assert not shown()
    _narrow(db, new, "workspace", [])
    db.execute("UPDATE cmap.source SET visibility_scope = 'quarantined' WHERE id = %s", (old,))
    db.commit()
    assert not shown()


def _all_relations(db: Any) -> list[dict[str, Any]]:
    """Every current relation in one statement, as the scan read them before."""
    keys = (
        "id", "rel_type", "stance", "from_entity", "to_entity", "from_type", "to_type",
        "source_id", "effective_date", "quote", "description",
    )
    return [
        dict(zip(keys, row, strict=True))
        for row in db.execute(
            "SELECT r.id::text, r.rel_type, r.stance, fm.entity_id::text, tm.entity_id::text, "
            "fm.entity_type, tm.entity_type, c.source_id::text, s.effective_date, "
            "r.quote, r.description "
            "FROM cmap.relation r JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "JOIN cmap.chunk c ON c.id = r.chunk_id JOIN cmap.source s ON s.id = c.source_id "
            "WHERE r.status = 'current' AND r.valid_to IS NULL AND r.retracted_at IS NULL "
            "AND s.retracted_at IS NULL AND fm.entity_id IS NOT NULL "
            "AND tm.entity_id IS NOT NULL ORDER BY s.created_at, r.id"
        ).fetchall()
    ]


def test_short_reads_find_the_same_pairs_as_the_whole_map(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan in short statements, whole or for one source, misses no pair."""
    pick = random.Random(7)
    kinds = ["Process", "Rule", "Metric", "Product", "Step"]
    names = [(_seed_entity(db, f"Name {n}", kinds[n % 5]), kinds[n % 5]) for n in range(10)]
    sources = [_seed_source(db, f"Paper {n}", f"2026-03-0{n % 3 + 1}") for n in range(8)]
    for n in range(160):
        (a, kind_a), (b, kind_b) = pick.sample(names, 2)
        rel = _seed_relation(
            db, pick.choice(sources), a, b, f"Claim {n}", f"Quote {n}",
            rel_type=pick.choice(["OWNS", "PRECEDES", "APPLIES_TO", "USES", "PART_OF"]),
            stance=pick.choice(["policy", "practice", "report", "report"]),
        )
        for side, kind in (("from", kind_a), ("to", kind_b)):
            db.execute(
                f"UPDATE cmap.mention SET entity_type = %s WHERE id = "
                f"(SELECT {side}_mention_id FROM cmap.relation WHERE id = %s)",
                (kind, rel),
            )
        if n % 20 == 0:  # no longer current
            db.execute("UPDATE cmap.relation SET retracted_at = now() WHERE id = %s", (rel,))
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (sources[7],))
    db.commit()
    monkeypatch.setattr(cx, "CHUNKS_PER_READ", 7)

    whole = _all_relations(db)
    assert len(_pairs(whole)) > 50
    for source in (None, *sources):
        with ScanFile() as scan:
            cx._load_relations(db, scan, source)
            scan.find_pairs(source)
            found = [(a["id"], b["id"], kind) for a, b, kind in scan.pairs()]
            assert found == _pairs(whole, source)
            # Loops are looked for in every step order, also for one source.
            assert [r["id"] for r in scan.step_orders()] == [
                r["id"] for r in whole if r["rel_type"] == "PRECEDES"
            ]


def test_a_department_or_role_is_no_step_of_a_loop() -> None:
    """An order between a step and a department says who has the work next (#2857)."""
    def loop(kind: str) -> list[dict[str, Any]]:
        ends = [("a", "Step"), ("b", kind), ("c", "Step")]
        return [
            {
                "id": f"{n}", "rel_type": "PRECEDES",
                "from_entity": ends[n][0], "from_type": ends[n][1],
                "to_entity": ends[(n + 1) % 3][0], "to_type": ends[(n + 1) % 3][1],
            }
            for n in range(3)
        ]

    assert len(cx.precedes_cycles(loop("Artifact"))) == 1
    for kind in ("Role", "Department", "System", "Person", "Customer", "Licensor"):
        assert cx.precedes_cycles(loop(kind)) == []


def test_one_sentence_read_both_ways_asks_nobody(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sentence, or a copy of it, does not disagree with itself (#2857)."""
    monkeypatch.setattr(cx, "_post_chat", FakeClassifier("same"))
    a, b = _seed_entity(db, "Sign-off", "Step"), _seed_entity(db, "Photos", "Step")
    first = _seed_source(db, "Mail", "2026-03-01")
    copy = _seed_source(db, "Copy of the mail", "2026-03-01")
    _seed_relation(db, first, a, b, "one", "Sign off first, before photos.", rel_type="PRECEDES")
    _seed_relation(db, copy, b, a, "two", "Note: sign off first, before photos", rel_type="PRECEDES")
    stats = cx.run_contradictions()
    assert (stats["cycles"], stats["misread_cycles"], stats["gaps"]) == (0, 1, 0)
    assert _contradictions(db) == [] and _gap_rows(db) == []
    # Another sentence that says the opposite is a real question.
    other = _seed_source(db, "Manual", "2026-03-01")
    c = _seed_entity(db, "Shipping", "Step")
    _seed_relation(db, first, a, c, "three", "Sign off, then ship.", rel_type="PRECEDES")
    _seed_relation(db, other, c, a, "four", "Ship, then sign off.", rel_type="PRECEDES")
    stats = cx.run_contradictions()
    assert (stats["cycles"], stats["misread_cycles"], stats["gaps"]) == (1, 1, 1)


KEEP = "The dots on her face need to be kept, not deleted."
DELETE = "If possible just delete the dots on her face altogether."


@pytest.mark.parametrize(
    ("one", "other", "same_things", "expected"),
    [
        (KEEP, KEEP.upper(), False, True),
        ("Hello. " + KEEP, KEEP, False, True),  # one copy holds a bit more
        (KEEP, DELETE, True, False),
        ("9/22/2026", "9/22/2026", True, True),
        ("9/22/2026", "9/22/2026", False, False),  # a date of another order
        ("Shipped 9/22/2026", "9/22/2026", True, False),
        ("we ship in 5 days or so", "we ship in 55 days or so", True, False),
        ("?", "!", True, False),
        ("Ship the order on this Friday.", "Do not ship the order on this Friday.", True, False),
        ("Ship the order on this Friday.", "Don't ship the order on this Friday.", True, False),
        (KEEP, KEEP + " Unless the licensor says otherwise.", True, False),
    ],
)
def test_one_sentence_is_known_by_its_words(
    one: str, other: str, same_things: bool, expected: bool
) -> None:
    left = cx._side({"quote": one, "from_entity": "a", "to_entity": "b"})
    right = cx._side({"quote": other, "from_entity": "a", "to_entity": "b" if same_things else "c"})
    assert cx._said_the_same(left, right) is expected
    assert cx._said_the_same(right, left) is expected


def _sources_of(db: Any, *relations: str) -> list[str]:
    return [
        str(row[0])
        for row in db.execute(
            "SELECT c.source_id FROM cmap.relation r JOIN cmap.chunk c ON c.id = r.chunk_id "
            "WHERE r.id = ANY(%s::uuid[])",
            (list(relations),),
        ).fetchall()
    ]


def test_a_question_of_another_finding_with_the_same_summary_stays(
    db: Any, frontier_env: None
) -> None:
    face, dots = _seed_entity(db, "Face"), _seed_entity(db, "Dots")
    texts = [(KEEP, DELETE), (KEEP, DELETE), ("The lid must be blue on all of them.", "Make the lid red.")]
    for n, quotes in enumerate(texts):
        pair = [
            _seed_relation(db, _seed_source(db, f"{q} {n}", "2026-03-01"), face, dots, q, q)
            for q in quotes
        ]
        db.execute(
            "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, detected_at) "
            "VALUES (%s::uuid, %s::uuid, 'true_contradiction', 'they disagree', "
            "'2026-03-01'::timestamptz + %s * interval '1 day')",
            (*pair, n),
        )
        db.execute(
            "INSERT INTO cmap.open_question (question, why, entity_ids, state, source_ids) "
            "VALUES (%s, %s, '{}', 'open', %s::uuid[])",
            (f"question {n}", f"{cx.GAP_WHY_PREFIX}they disagree", _sources_of(db, *pair)),
        )
    db.commit()
    assert cx._settle_repeats(db)["repeat_questions_closed"] == 1
    assert db.execute(
        "SELECT question, state FROM cmap.open_question ORDER BY question"
    ).fetchall() == [("question 0", "open"), ("question 1", "dismissed"), ("question 2", "open")]


def test_a_copy_that_never_had_a_question_gets_one_when_it_stands_alone(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    face, dots = _seed_entity(db, "Face"), _seed_entity(db, "Dots")
    keep = _seed_relation(db, _seed_source(db, "Mail 1", "2026-03-01"), face, dots, "k1", KEEP)
    _seed_relation(db, _seed_source(db, "Mail 2", "2026-03-01"), face, dots, "d", DELETE)
    _fake_classifier(monkeypatch, "true contradiction")
    assert cx.run_contradictions()["gaps"] == 1
    _seed_relation(db, _seed_source(db, "Mail 3", "2026-03-01"), face, dots, "k3", "Hi. " + KEEP)
    # Its own twin is no disagreement.
    _fake_classifier(monkeypatch, "same")
    assert cx.run_contradictions()["repeats"] == 1
    db.execute("DELETE FROM cmap.contradiction WHERE %s::uuid IN (relation_a, relation_b)", (keep,))
    db.execute("UPDATE cmap.relation SET retracted_at = now() WHERE id = %s::uuid", (keep,))
    db.commit()
    stats = cx.run_contradictions()
    assert stats["repeats_reopened"] == 1
    asked = [
        str(row[0])
        for row in db.execute(
            "SELECT question FROM cmap.open_question WHERE state = 'open'"
        ).fetchall()
    ]
    assert len([q for q in asked if "k3" in q and "k1" not in q]) == 1
    assert cx.run_contradictions()["repeats_reopened"] == 0


def test_a_sentence_said_again_is_one_disagreement(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy adds its document to the finding, and asks neither model nor staff (#3256)."""
    face, dots = _seed_entity(db, "Face"), _seed_entity(db, "Dots")
    for title, quote in (("Mail 1", KEEP), ("Mail 2", DELETE)):
        _seed_relation(db, _seed_source(db, title, "2026-03-01"), face, dots, title, quote)
    fake = _fake_classifier(monkeypatch, "true contradiction")
    assert cx.run_contradictions()["conflicts"] == 1
    copy = _seed_source(db, "Mail 3", "2026-03-01")
    _seed_relation(db, copy, face, dots, "said again", "Hi all. " + KEEP)
    prompts = len(fake.prompts)
    stats = cx.run_contradictions()
    # The copy against the opposite sentence is known; against its own twin it is asked.
    assert (stats["conflicts"], stats["repeats"], stats["gaps"]) == (1, 1, 1)
    assert len(fake.prompts) == prompts + 1
    first = next(r for r in cx.list_rows(db) if "Mail 2" in str(r) and r["also_said_in"])
    assert [s["title"] for s in first["also_said_in"]] == ["Mail 3"]
    # Another sentence about the same things is still compared.
    other = _seed_source(db, "Mail 4", "2026-03-01")
    _seed_relation(db, other, face, dots, "new", "Please make the dots on her face green.")
    stats = cx.run_contradictions()
    assert (stats["conflicts"], stats["repeats"]) == (2, 1)


def test_stored_copies_point_to_the_first_finding_and_come_back(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    face, dots, eyes = (_seed_entity(db, name) for name in ("Face", "Dots", "Eyes"))
    rels = []
    for n, thing in enumerate((dots, dots, eyes)):
        keep = _seed_source(db, f"Keep {n}", "2026-03-01")
        gone = _seed_source(db, f"Delete {n}", "2026-03-01")
        rels.append(
            (
                _seed_relation(db, keep, face, thing, "k", KEEP),
                _seed_relation(db, gone, face, thing, "d", DELETE),
            )
        )
    for n, (keep, gone) in enumerate(rels):
        db.execute(
            "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, detected_at) "
            "VALUES (%s::uuid, %s::uuid, 'true_contradiction', %s, "
            "'2026-03-01'::timestamptz + %s * interval '1 day')",
            (*((keep, gone) if n else (gone, keep)), f"finding {n}", n),
        )
        db.execute(
            "INSERT INTO cmap.open_question (question, why, entity_ids, state, source_ids) "
            "VALUES (%s, %s, '{}', 'open', %s::uuid[])",
            (f"question {n}", f"{cx.GAP_WHY_PREFIX}finding {n}", _sources_of(db, keep, gone)),
        )
    db.commit()

    def state() -> list[tuple[str, str]]:
        db.commit()
        return db.execute(
            "SELECT ct.status, q.state FROM cmap.contradiction ct JOIN cmap.open_question q "
            "ON starts_with(q.why, %s || ct.summary) ORDER BY ct.summary",
            (cx.GAP_WHY_PREFIX,),
        ).fetchall()

    assert cx._settle_repeats(db) == {
        "repeats_marked": 2, "repeats_reopened": 0, "repeat_questions_closed": 2,
    }
    assert state() == [("open", "open"), ("explained", "dismissed"), ("explained", "dismissed")]
    assert cx._settle_repeats(db)["repeats_marked"] == 0
    assert len(cx.list_rows(db)) == 1
    db.execute("DELETE FROM cmap.contradiction WHERE summary = 'finding 0'")
    assert cx._settle_repeats(db) == {
        "repeats_marked": 1, "repeats_reopened": 1, "repeat_questions_closed": 0,
    }
    assert state() == [("open", "open"), ("explained", "dismissed")]


def test_a_copy_keeps_its_question_when_the_first_finding_has_none(
    db: Any, frontier_env: None
) -> None:
    face, dots = _seed_entity(db, "Face"), _seed_entity(db, "Dots")
    for n in range(2):
        pair = [
            _seed_relation(db, _seed_source(db, f"{quote} {n}", "2026-03-01"), face, dots, "x", quote)
            for quote in (KEEP, DELETE)
        ]
        db.execute(
            "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, detected_at) "
            "VALUES (%s::uuid, %s::uuid, 'true_contradiction', %s, "
            "'2026-03-01'::timestamptz + %s * interval '1 day')",
            (*pair, f"finding {n}", n),
        )
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, source_ids) "
        "VALUES ('which?', %s, '{}', 'open', %s::uuid[])",
        (f"{cx.GAP_WHY_PREFIX}finding 1", _sources_of(db, *pair)),
    )
    db.commit()
    stats = cx._settle_repeats(db)
    assert (stats["repeats_marked"], stats["repeat_questions_closed"]) == (1, 0)


def test_a_loop_is_stored_as_the_model_read_it(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A "no" is kept and never asked again; no usable answer stores nothing (#2857)."""
    source = _seed_source(db, "Mail", "2026-03-01")
    for n in range(3):
        a, b = _seed_entity(db, f"One {n}", "Step"), _seed_entity(db, f"Two {n}", "Step")
        _seed_relation(db, source, a, b, "x", f"{n}: one, then two.", rel_type="PRECEDES")
        _seed_relation(db, source, b, a, "y", f"{n}: two, then one.", rel_type="PRECEDES")
    answers: list[Any] = []
    asked: list[str] = []

    def chat(messages: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
        asked.append(messages[-1]["content"])
        return {"choices": [{"message": {"content": json.dumps(answers.pop(0))}}]}

    monkeypatch.setattr(cx, "_post_chat", chat)

    def scan(*replies: Any) -> tuple[int, ...]:
        answers[:] = replies
        stats = cx.run_contradictions()
        assert not answers
        return tuple(
            stats[k] for k in ("cycles", "loops_read_as_none", "loops_unread", "gaps")
        )

    no = {"real": False, "reason": "two different acts"}
    yes = {"real": True, "reason": "opposite orders"}
    assert scan({"real": "maybe"}, {"real": True}, ["no"]) == (0, 0, 3, 0)
    assert _contradictions(db) == [] and _gap_rows(db) == []
    monkeypatch.setattr(cx, "MAX_MODEL_LOOPS_PER_RUN", 2)
    assert scan(no, yes) == (1, 1, 1, 1)
    assert scan(no) == (0, 1, 0, 0)
    assert scan() == (0, 0, 0, 0)
    assert len(asked) == 6
    assert sorted(row[1] for row in _contradictions(db)) == ["explained", "explained", "open"]
    assert len(_gap_rows(db)) == 1
    assert db.execute(
        "SELECT count(*) FROM cmap.contradiction WHERE resolution = %s",
        (cx.READ_AS_NO_LOOP + "two different acts",),
    ).fetchone() == (2,)


def test_a_changed_rule_reaches_the_stored_loops(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each full scan judges stored loops again; what a person settled stays (#2857)."""
    monkeypatch.setattr(cx, "_post_chat", FakeClassifier("same"))
    source = _seed_source(db, "Mail", "2026-03-01")
    other = _seed_source(db, "Manual", "2026-03-01")

    def loop(name: str) -> None:
        a, b = _seed_entity(db, f"{name} one", "Step"), _seed_entity(db, f"{name} two", "Step")
        _seed_relation(db, source, a, b, "x", f"{name}: one, then two.", rel_type="PRECEDES")
        _seed_relation(db, other, b, a, "y", f"{name}: two, then one.", rel_type="PRECEDES")

    def state(name: str) -> tuple[Any, ...]:
        db.rollback()
        return db.execute(
            "SELECT c.status, q.state FROM cmap.contradiction c, cmap.open_question q "
            "WHERE c.kind = 'precedes_cycle' AND c.summary LIKE %s AND q.question LIKE %s",
            (f"%{name} one%", f"%{name} one%"),
        ).fetchone()

    def become(name: str, kind: str) -> None:
        db.execute(
            "UPDATE cmap.mention SET entity_type = %s WHERE entity_id = "
            "(SELECT id FROM cmap.entity WHERE canonical_name = %s)",
            (kind, f"{name} two"),
        )
        db.commit()

    names = ("Kept", "Changed", "Answered", "Asked", "Picked", "Resolved")
    for name in names:
        loop(name)
    first = cx.run_contradictions()
    assert (first["cycles"], first["loops_closed"], first["loop_questions_closed"]) == (6, 0, 0)
    for change, name in (
        ("cmap.open_question SET state = 'answered', answer = 'one first' WHERE question", "Answered"),
        ("cmap.open_question SET state = 'asked', asked_at = now() WHERE question", "Asked"),
        ("cmap.open_question SET target_employee_id = gen_random_uuid() WHERE question", "Picked"),
        ("cmap.contradiction SET status = 'resolved', resolution = 'a person' WHERE summary", "Resolved"),
    ):
        db.execute(f"UPDATE {change} LIKE %s", (f"%{name} one%",))
    for name in names[1:]:
        become(name, "Role")
    again = cx.run_contradictions()
    assert (again["loops_closed"], again["loop_questions_closed"]) == (3, 2)
    assert state("Kept") == ("open", "open")
    assert state("Changed") == ("explained", "dismissed")
    assert state("Answered") == ("open", "answered")
    assert state("Asked") == ("explained", "asked")
    assert state("Picked") == ("explained", "dismissed")
    assert state("Resolved") == ("resolved", "open")

    become("Changed", "Step")
    assert cx.run_contradictions()["loops_reopened"] == 1
    assert state("Changed") == ("open", "open")


def test_a_run_asks_the_model_only_so_often(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rest waits for the next run; pairs decided by their dates do not count."""
    a, b = _seed_entity(db, "Name a"), _seed_entity(db, "Name b")
    for n, day in enumerate(["2026-03-01"] * 4 + ["2026-04-01"]):
        source = _seed_source(db, f"Paper {n}", day)
        _seed_relation(db, source, a, b, f"Claim {n}", f"Quote {n}")
    fake = _fake_classifier(monkeypatch, "same")
    monkeypatch.setattr(cx, "MAX_MODEL_PAIRS_PER_RUN", 4)
    first, second, third = (cx.run_contradictions() for _ in range(3))
    # Four statements of one date: 0 + 1 + 2 + 3 questions; the fifth is a later date.
    assert (first["left_for_next_run"], first["changed_over_time"]) == (2, 1)
    assert first["same_or_refinement"] == 4
    assert (second["left_for_next_run"], second["compared"], third["compared"]) == (0, 2, 0)
    assert len(fake.prompts) == 6


@pytest.mark.parametrize("length", [4, 9])
def test_long_loop_prefers_workspace_evidence(length: int) -> None:
    relations = [
        {
            "id": f"{prefix}-{i}",
            "from_entity": str(i),
            "to_entity": str((i + 1) % length),
            "rel_type": "PRECEDES",
            "visibility_scope": scope,
        }
        for i in range(length)
        for prefix, scope in (("a", "restricted"), ("b", "workspace"))
    ]
    expected = [{
        "entities": [str(i) for i in range(length)],
        "edges": [f"b-{i}" for i in range(length)],
    }]
    assert cx.precedes_cycles(relations) == expected
    assert cx.precedes_cycles(relations[::-1]) == expected
    # A restricted middle link cannot be checked by readers.
    assert cx.precedes_cycles([r for r in relations if r["id"] != "b-1"]) == []


@pytest.mark.parametrize(
    ("source_id", "left", "goes_on"),
    [("answer", 5, True), ("answer", 0, False), (None, 5, False), (None, 0, False)],
)
def test_a_full_scan_never_goes_on_by_itself(
    db: Any,
    monkeypatch: pytest.MonkeyPatch,
    source_id: str | None,
    left: int,
    goes_on: bool,
) -> None:
    """An old rest is a number, not a reason for a run (#3004)."""
    payload = {"source_id": source_id} if source_id else {}
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES "
        "('contradictions', %s::jsonb, 'running') RETURNING id",
        (json.dumps(payload),),
    ).fetchone()[0]
    db.commit()
    monkeypatch.setattr(cx, "run_contradictions", lambda **kw: {"left_for_next_run": left})
    for _ in range(2):  # one waits at most
        cx.handle_contradictions({"id": job_id, "payload": payload})
    waiting = db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'contradictions' AND state = 'queued'"
    ).fetchall()
    assert waiting == ([(payload,)] if goes_on else [])


def test_the_loop_search_ends_on_a_tangled_map() -> None:
    """Every step before every other: all loops together would never be listed."""
    steps = [f"{n:02d}" for n in range(30)]
    relations = [
        {"id": f"{a}-{b}", "rel_type": "PRECEDES", "from_entity": a, "to_entity": b}
        for a in steps
        for b in steps
        if a != b
    ]
    started = monotonic()
    cycles = cx.precedes_cycles(relations)
    assert monotonic() - started < 10
    assert {len(c["entities"]) for c in cycles} == {2, 3}
    assert len(cycles) == 30 * 29 // 2 + 30 * 29 * 28 // 3


def test_a_private_paper_is_never_compared(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source closed to everyone reaches no model and no summary (#2399)."""
    a, b = _seed_entity(db, "Name a"), _seed_entity(db, "Name b")
    papers = [_seed_source(db, f"Paper {n}", "2026-03-01") for n in range(2)]
    for n, paper in enumerate(papers):
        _seed_relation(db, paper, a, b, f"Claim {n}", f"Quote {n}")
        _seed_relation(db, paper, b, a, f"Order {n}", f"Order {n}", rel_type="PRECEDES")
    _seed_relation(db, papers[0], a, b, "Order back", "Order back", rel_type="PRECEDES")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', allowed_employee_ids = '{}' "
        "WHERE id = %s",
        (papers[0],),
    )
    db.commit()
    fake = _fake_classifier(monkeypatch, "true contradiction")
    for source in (None, *papers):
        assert cx.run_contradictions(source_id=source)["compared"] == 0
    assert fake.prompts == [] and _contradictions(db) == []
    # One that closes between the search and the comparison is left out too.
    rel_a, rel_b = ({"id": r[0]} for r in db.execute(
        "SELECT id::text FROM cmap.relation WHERE rel_type = 'OWNS'"
    ).fetchall())
    assert cx._with_words(db, rel_a, rel_b) is None


def _one_name_unlinked(db: Any) -> tuple[str, str, str]:
    """Two documents that disagree, one name of the second not linked yet."""
    person = _seed_entity(db, "Jessica")
    project = _seed_entity(db, "Licensing approval")
    first = _seed_source(db, "Ownership policy", "2026-03-01")
    second = _seed_source(db, "Team notes", "2026-03-01")
    for source in (first, second):
        _seed_relation(db, source, person, project, "Someone owns it.", f"Said in {source}.")
    mention = db.execute(
        "UPDATE cmap.mention m SET entity_id = NULL FROM cmap.chunk c "
        "WHERE c.id = m.chunk_id AND c.source_id = %s::uuid AND m.normalized_name = 'from' "
        "RETURNING m.id::text",
        (second,),
    ).fetchone()[0]
    db.commit()
    return second, str(mention), person


def _fake_linking(monkeypatch: pytest.MonkeyPatch, db: Any, mention: str, entity: str) -> list[int]:
    runs: list[int] = []

    def link(*_: Any, **__: Any) -> dict[str, int]:
        runs.append(1)
        db.execute(
            "UPDATE cmap.mention SET entity_id = %s::uuid WHERE id = %s::uuid", (entity, mention)
        )
        db.commit()
        return {}

    monkeypatch.setattr("brain.resolve.resolve.run_resolve", link)
    return runs


def test_a_full_scan_links_no_names_and_leaves_unlinked_statements_for_later(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mention, person = _one_name_unlinked(db)
    fake = _fake_classifier(monkeypatch, "true contradiction")
    runs = _fake_linking(monkeypatch, db, mention, person)
    assert cx.run_contradictions()["pairs_seen"] == 0
    assert runs == [] and fake.prompts == []
    # The linking worker has linked the name since: the next scan compares it.
    db.execute(
        "UPDATE cmap.mention SET entity_id = %s::uuid WHERE id = %s::uuid", (person, mention)
    )
    db.commit()
    assert cx.run_contradictions()["conflicts"] == 1
    assert runs == []


def test_the_scan_of_one_answer_links_its_names_first(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer, mention, person = _one_name_unlinked(db)
    _fake_classifier(monkeypatch, "true contradiction")
    runs = _fake_linking(monkeypatch, db, mention, person)
    assert cx.run_contradictions(source_id=answer)["conflicts"] == 1
    assert runs == [1]


def test_only_a_short_loop_is_written_and_a_longer_one_is_counted(
    db: Any, frontier_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _seed_source(db, "Two loops", "2026-03-01")
    for length in (3, 4):
        steps = [_seed_entity(db, f"Step {n} of {length}", "Step") for n in range(length)]
        for step, following in zip(steps, steps[1:] + steps[:1], strict=True):
            text = f"{step} before {following}"
            _seed_relation(db, source, step, following, text, text, rel_type="PRECEDES")
    monkeypatch.setattr(cx, "_post_chat", FakeClassifier("same"))
    stats = cx.run_contradictions()
    assert (stats["cycles"], stats["long_cycles"], stats["gaps"]) == (1, 1, 1)
    summaries = [row[2] for row in _contradictions(db)]
    questions = [str(row[0]) for row in _gap_rows(db)]
    assert len(summaries) == len(questions) == 1
    assert all("of 3" in text and "of 4" not in text for text in summaries + questions)
    # Nothing new on the next run, and the long loop is still told.
    again = cx.run_contradictions()
    assert (again["cycles"], again["long_cycles"], again["gaps"]) == (0, 1, 0)


def _insert_contradiction(
    db: Any,
    relation_a: str,
    relation_b: str,
    kind: str,
    status: str,
    summary: str,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, status, summary) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id::text",
        (relation_a, relation_b, kind, status, summary),
    ).fetchone()
    return str(row[0])


def _walk_plan(node: dict[str, Any]) -> tuple[list[str], set[str]]:
    seq_tables: list[str] = []
    indexes: set[str] = set()
    if node.get("Node Type") == "Seq Scan" and node.get("Relation Name"):
        seq_tables.append(str(node["Relation Name"]))
    if "Index Name" in node:
        indexes.add(str(node["Index Name"]))
    for child in node.get("Plans") or ():
        child_scans, child_indexes = _walk_plan(child)
        seq_tables.extend(child_scans)
        indexes |= child_indexes
    return seq_tables, indexes


def test_entity_contradictions_parity_and_filtering(db: Any) -> None:
    """#2289: UNION rewrite matches the old EXISTS query across sides and filters."""
    admin_id = "00000000-0000-4000-8000-0000000000a1"
    employee_id = "00000000-0000-4000-8000-0000000000b1"
    src_a = _seed_source(db, "CX Source A", "2026-01-01")
    src_b = _seed_source(db, "CX Source B", "2026-02-01")
    src_hidden = _seed_source(db, "CX Source Hidden", "2026-03-01")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = ARRAY[%s::uuid] WHERE id = %s::uuid",
        (admin_id, src_hidden),
    )

    center = _seed_entity(db, "CX Center")
    peer_x = _seed_entity(db, "CX Peer X")
    peer_y = _seed_entity(db, "CX Peer Y")
    isolated = _seed_entity(db, "CX Isolated")

    r_center_a = _seed_relation(db, src_a, center, peer_x, "c-a", "c-a")
    r_center_b = _seed_relation(db, src_b, peer_x, center, "c-b", "c-b")
    r_other_a = _seed_relation(db, src_a, peer_x, peer_y, "o-a", "o-a")
    r_other_b = _seed_relation(db, src_b, peer_x, peer_y, "o-b", "o-b")
    r_hidden = _seed_relation(db, src_hidden, center, peer_y, "h", "h")

    left_id = _insert_contradiction(
        db, r_center_a, r_other_b, "true_contradiction", "open", "left side"
    )
    right_id = _insert_contradiction(
        db, r_other_a, r_center_b, "policy_vs_practice", "open", "right side"
    )
    both_id = _insert_contradiction(
        db, r_center_a, r_center_b, "changed_over_time", "explained", "both sides"
    )
    hidden_id = _insert_contradiction(
        db, r_hidden, r_center_a, "true_contradiction", "open", "hidden side"
    )
    _insert_contradiction(db, r_center_a, r_other_a, "true_contradiction", "resolved", "resolved")
    _insert_contradiction(db, r_center_a, r_other_b, "same", "explained", "same")
    _insert_contradiction(db, r_center_b, r_other_a, "refinement", "explained", "refinement")
    _insert_contradiction(db, r_other_a, r_other_b, "true_contradiction", "open", "unrelated")
    db.commit()

    def old_query(entity_id: str, viewer: str) -> list[dict[str, Any]]:
        visible, visible_params = cx._both_sides_visible(viewer)
        rows = db.execute(
            "SELECT DISTINCT ct.id::text, ct.kind, ct.status, ct.summary, ct.resolution, "
            "sa.title, sb.title, sa.id::text, sb.id::text "
            "FROM cmap.contradiction ct "
            "JOIN cmap.relation ra ON ra.id = ct.relation_a "
            "JOIN cmap.relation rb ON rb.id = ct.relation_b "
            "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
            "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
            "JOIN cmap.source sa ON sa.id = ca.source_id "
            "JOIN cmap.source sb ON sb.id = cb.source_id "
            "WHERE ct.status <> 'resolved' "
            "AND ct.kind NOT IN ('same', 'refinement') "
            f"AND (ct.status <> 'open' OR ({cx._LIVE_CONFLICT_EVIDENCE})) AND {visible} "
            "AND EXISTS ("
            "  SELECT 1 FROM cmap.relation r "
            "  JOIN cmap.mention m ON m.id IN (r.from_mention_id, r.to_mention_id) "
            "  WHERE r.id IN (ct.relation_a, ct.relation_b) "
            "  AND m.entity_id = %s::uuid) "
            "ORDER BY ct.kind, sa.title",
            [*visible_params, entity_id],
        ).fetchall()
        return [
            {
                "id": row[0],
                "kind": str(row[1]),
                "status": str(row[2]),
                "summary": str(row[3]),
                "resolution": str(row[4]) if row[4] is not None else None,
                "source_a_title": str(row[5]),
                "source_b_title": str(row[6]),
                "source_a_id": row[7],
                "source_b_id": row[8],
            }
            for row in rows
        ]

    emp_rows = cx.entity_contradictions(db, center, employee_id=employee_id)
    assert emp_rows == old_query(center, employee_id)
    assert {row["id"] for row in emp_rows} == {left_id, right_id, both_id}
    assert len(emp_rows) == 3

    admin_rows = cx.entity_contradictions(db, center, employee_id=admin_id)
    assert admin_rows == old_query(center, admin_id)
    assert {row["id"] for row in admin_rows} == {left_id, right_id, both_id, hidden_id}
    assert len(admin_rows) == 4

    assert cx.entity_contradictions(db, isolated, employee_id=employee_id) == []


def test_entity_contradictions_uses_indexes(db: Any) -> None:
    """#2289: EXPLAIN uses contradiction and mention indexes without Seq Scan on mention/relation."""
    from brain.db import run_sql
    from brain.migrate import SQL_DIR

    # Start-up skips CONCURRENTLY index files; apply them here as production has.
    db.rollback()
    run_sql(SQL_DIR / "093_mention_entity_chunk_index.sql")
    run_sql(SQL_DIR / "167_retire_redundant_indexes.sql")

    sql, params = cx._entity_contradictions_query(
        "00000000-0000-4000-8000-000000002289",
        "00000000-0000-4000-8000-0000000000b1",
    )
    try:
        db.execute("SET LOCAL enable_seqscan = off")
        plan = db.execute("EXPLAIN (FORMAT JSON) " + sql, params).fetchone()[0][0]["Plan"]
        seq_tables, indexes = _walk_plan(plan)
        assert "mention" not in seq_tables, (seq_tables, plan)
        assert "relation" not in seq_tables, (seq_tables, plan)
        assert "mention_entity_chunk_idx" in indexes, indexes
        assert "contradiction_relation_a_idx" in indexes, indexes
        assert "contradiction_relation_b_idx" in indexes, indexes
    finally:
        db.rollback()
