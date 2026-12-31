"""#3085: a reply pays only for new words. Every name and text here is invented."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from conftest import fake_embeddings, reseed

from brain import function_assign as fa
from brain import llm, reuse, route_guard
from brain.config import get_settings
from brain.extract import decisions as dec
from brain.extract import flat
from brain.intake import ingest, retract
from brain.intake.passwords import PASSWORD_REMOVED, Removed

LATE = "Dana: We will accept the late blue sample this one time. The garden team waits."
PLAIN = "Dana: This rule says every crate of lamps gets a green label."
QUIET = "The rule about crates did not change."  # a real "nothing found" in every step
REPLY = "Robin: Thanks, we will approve the photo of the label tomorrow."
QUOTE = "We will accept the late blue sample this one time"
STEPS = ("labels", "names", "area", "decisions")

Call = tuple[str, str]


class Models:
    """Answers all four steps and notes which passage each call was about."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.passages = [LATE, PLAIN, QUIET, REPLY]
        self.finish: str | None = "stop"
        self.answered_by: str | None = None
        self.also: list[dict[str, Any]] = []  # more names in every answer
        self.title = "Late sample accepted"

    def _about(self, step: str, text: str) -> str:
        passage = next(p for p in self.passages if p in text)
        self.calls.append((step, passage))
        return passage

    def _chat(self, reply: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": self.finish}]
        }
        return {**body, "model": self.answered_by} if self.answered_by else body

    def label(self, text: str, _questions: Any, **_: Any) -> dict[str, Any]:
        self._about("labels", text)
        return {"answers": {"passage_kind": {"choice": "rule", "probabilities": {"rule": 0.9}}}}

    def area(self, text: str, questions: dict[str, Any], **_: Any) -> dict[str, Any]:
        self._about("area", text)
        key = next(iter(questions["primary_function"]["criteria"]))
        return {"answers": {"primary_function": {"probabilities": {key: 0.7}}}}

    def names(self, messages: list[dict[str, Any]], _settings: Any) -> dict[str, Any]:
        passage = self._about("names", messages[0]["content"])
        found = [{"text": n, "type": "Person", "confidence": 0.9} for n in ("Dana", "Robin")]
        return self._chat({"entities": [f for f in found if f["text"] in passage] + self.also})

    def decisions(self, messages: list[dict[str, Any]], _s: Any, _stage: str) -> dict[str, Any]:
        passage = self._about("decisions", messages[0]["content"])
        item = {
            "kind": "decision", "title": self.title, "summary": "A late sample was accepted.",
            "quote": QUOTE, "confidence": 0.9, "decider": "Dana", "subject": "blue sample",
        }
        return self._chat({"decisions": [item] if QUOTE in passage else []})

    def take(self) -> set[Call]:
        """The calls since the last look; none is ever made twice."""
        calls, self.calls = self.calls, []
        assert len(calls) == len(set(calls))
        return set(calls)


@pytest.fixture()
def models(db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch) -> Models:
    del db, storage
    fake = Models()
    monkeypatch.setenv("BRAIN_FLAT_MODEL", "test/flat")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "test/messages")
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "test/labels")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    get_settings.cache_clear()
    fake_embeddings(monkeypatch)
    monkeypatch.setattr(flat, "post_decision", fake.label)
    monkeypatch.setattr(flat, "_post_chat", fake.names)
    monkeypatch.setattr(fa, "post_decision", fake.area)
    monkeypatch.setattr(dec, "_post_chat", fake.decisions)
    reseed()
    yield fake
    get_settings.cache_clear()


def guard(db: Any, stage: str | None, model: str = "", provider: str | None = None) -> None:
    """Set the lasting guard that sends ``model`` to test/stand-in, or clear all."""
    db.execute("UPDATE cmap.model_route_guard SET active = false")
    if stage:
        [(url, _key), *_] = llm.provider_chain(model, get_settings())
        db.execute(
            "INSERT INTO cmap.model_route_guard (stage, provider, primary_model, fallback_model, "
            "reason, error_message) VALUES (%s, %s, %s, 'test/stand-in', 'content_refusal', 'x')",
            (stage, provider or llm.provider_name(url), model),
        )
    db.commit()
    route_guard.clear_cache()


def _version(
    db: Any, texts: list[str], old: str | None = None, *, day: int = 1, thread: str = "talk"
) -> str:
    """The conversation's next version, whose messages were sent on ``day``."""
    n = db.execute("SELECT count(*) FROM cmap.source").fetchone()[0]
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, effective_date, "
        "read_state, origin, external_ref, map_eligible) VALUES ('transcript', 'Samples', %s, %s, "
        "10, %s, 'extracting', 'email', %s, true) RETURNING id::text",
        (f"test/{n}", f"sha-{n}", f"2026-03-{day:02}", thread),
    ).fetchone()[0]
    for ordinal, text in enumerate(texts):
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, 10)",
            (source, ordinal, json.dumps({"t0": f"2026-03-{day:02}T15:00:00+00:00"}), text),
        )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "VALUES ('email', %s, 'kept', 1, %s) ON CONFLICT (origin, thread_key) "
        "DO UPDATE SET source_id = EXCLUDED.source_id",
        (thread, source),
    )
    if old:
        db.execute(
            "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
            "VALUES (%s, %s, 'intake_update', now())",
            (source, old),
        )
    db.commit()
    return source


def _read(source: str) -> dict[str, Any]:
    flat.handle_classify_extract({"payload": {"source_id": source}})
    fa.assign_sources_functions([source])
    return dec.extract_source(source)


def _all(passage: str) -> set[Call]:
    return {(step, passage) for step in STEPS}


def _made(db: Any, source: str) -> dict[str, list[Any]]:
    """Everything the four steps wrote for this version, without ids and clock times."""
    of = "JOIN cmap.chunk c ON c.id = x.chunk_id WHERE c.source_id = %s"
    queries = {
        "names": f"SELECT c.ordinal, x.entity_type, x.surface_name, x.normalized_name, x.quote, x.embedding::text FROM cmap.mention x {of}",
        "labels": f"SELECT c.ordinal, x.passage_kind FROM cmap.chunk_kind x {of}",
        "area": f"SELECT c.ordinal, x.function_id::text, x.weight, x.origin FROM cmap.chunk_function x {of}",
        "source area": "SELECT function_id::text, weight, origin FROM cmap.source_function WHERE source_id = %s",
        "decisions": f"SELECT c.ordinal, x.kind, x.title, x.summary, x.quote, x.decided_at, x.decided_at_precision, x.decider_text, x.subject_text, x.function_id::text, x.authority_tier, x.snapshot_timing, x.lifecycle_state, x.embedding::text FROM cmap.decision_record x {of}",
        "repeats": f"SELECT c.ordinal, x.quote, x.seen_at FROM cmap.decision_repeat x {of}",
        "answers": f"SELECT c.ordinal, x.stage, x.prompt_hash, x.model, (x.payload - 'reused_from')::text, x.error FROM cmap.extraction x {of}",
        "notes": "SELECT read_notes->'decisions' FROM cmap.source WHERE id = %s",
    }
    rows = {name: sorted(db.execute(q, (source,)).fetchall(), key=str) for name, q in queries.items()}
    db.commit()
    return rows


def _reused(db: Any, source: str) -> list[tuple[str, str]]:
    """Which version each reused answer of this one came from, by step."""
    rows = db.execute(
        "SELECT e.stage, d.source_id::text FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "JOIN cmap.extraction o ON o.id = (e.payload->>'reused_from')::uuid "
        "JOIN cmap.chunk d ON d.id = o.chunk_id WHERE c.source_id = %s ORDER BY 1",
        (source,),
    ).fetchall()
    db.commit()
    return rows


# ------------------------------------------------------------ what a reply costs


def test_a_reply_pays_only_for_its_own_words(db: Any, models: Models) -> None:
    old = _version(db, [LATE, PLAIN, QUIET])
    _read(old)
    assert models.take() == _all(LATE) | _all(PLAIN) | _all(QUIET)

    new = _version(db, [REPLY, LATE, PLAIN, QUIET], old, day=5)
    stats = _read(new)
    assert models.take() == _all(REPLY)
    assert (stats["asked"], stats["reused"]) == (1, 3)

    # The same rows as a conversation read afresh: its own places, days and counts.
    fresh = _version(db, [REPLY, LATE, PLAIN, QUIET], day=5, thread="other")
    _read(fresh)
    assert models.take() == _all(REPLY) | _all(LATE) | _all(PLAIN) | _all(QUIET)
    made = _made(db, new)
    assert made == _made(db, fresh)
    assert [str(row[5])[:10] for row in made["decisions"]] == ["2026-03-05"]

    # Reading it once more asks nothing and adds nothing.
    _read(new)
    assert models.take() == set()
    assert {k: v for k, v in _made(db, new).items() if k != "notes"} == {
        k: v for k, v in made.items() if k != "notes"
    }

    # And the version after it goes on from the reused answers.
    _read(_version(db, [LATE, PLAIN, QUIET], new, day=6))
    assert models.take() == set()


def test_each_step_says_how_much_it_reused(db: Any, models: Models) -> None:
    old = _version(db, [LATE])
    _read(old)
    new = _version(db, [LATE], old)
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('classify_extract', '{}') RETURNING id"
    ).fetchone()[0]
    db.commit()
    flat.handle_classify_extract({"id": job, "payload": {"source_id": new}})
    usage = db.execute("SELECT payload->'usage' FROM cmap.job WHERE id = %s", (job,)).fetchone()[0]
    assert (usage["names_reused"], usage["labels_reused"]) == (1, 1)
    assert not usage.keys() & {"frontier_calls", "decision_classify_calls"}
    assert fa.assign_sources_functions([new])["reused"] == 1
    assert dec.extract_source(new)["reused"] == 1
    db.commit()


def test_the_writers_department_comes_from_the_new_version(db: Any, models: Models) -> None:
    """Stored weights hold the first writer's department; the model's answer does not."""
    old = _version(db, [LATE])
    db.execute("UPDATE cmap.source SET department_hint = 'licensing' WHERE id = %s", (old,))
    db.commit()
    _read(old)
    assert len(_made(db, old)["area"]) == 2
    new = _version(db, [LATE], old)
    models.take()
    _read(new)
    assert models.take() == set()
    assert len(_made(db, new)["area"]) == 1


def test_a_passage_that_disappears_and_returns_uses_the_newest_answer(
    db: Any, models: Models
) -> None:
    first = _version(db, [LATE])
    _read(first)
    second = _version(db, [REPLY], first)
    _read(second)
    models.take()
    third = _version(db, [LATE], second)
    _read(third)
    assert models.take() == set()
    assert {source for _, source in _reused(db, third)} == {first}
    fourth = _version(db, [LATE], third)
    _read(fourth)
    assert _reused(db, fourth) == [(stage, third) for stage in ("decision", "flat", "flat", "function")]


def _next(db: Any, models: Models, old: str | None, new_words: list[str], day: int) -> str:
    """One more version with ``new_words`` on top; only those may be paid for."""
    before = []
    if old:
        before = [r[0] for r in db.execute(
            "SELECT text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (old,)
        ).fetchall()]
    models.passages += [w for w in new_words if w not in models.passages]
    source = _version(db, new_words + before, old, day=day)
    models.take()
    _read(source)
    return source


REPLIES = [f"Robin: Reply number {word} about the lamps." for word in ("two", "three", "four", "five")]


def _repairs(db: Any, source: str, step: str) -> None:
    """Take away what this step found in the late sample's passage of one version."""
    table = {"names": "mention", "area": "chunk_function", "decisions": "decision_record"}[step]
    gone = db.execute(
        f"DELETE FROM cmap.{table} x USING cmap.chunk c WHERE c.id = x.chunk_id "
        f"AND c.source_id = %s AND c.text = %s",
        (source, LATE),
    ).rowcount
    db.commit()
    assert gone


def test_every_later_version_goes_on_reusing(db: Any, models: Models) -> None:
    source = _next(db, models, None, [LATE], 1)
    assert models.take() == _all(LATE)
    versions = [source]
    for day, reply in enumerate(REPLIES[:3], 2):
        # What the daily work does to older versions says nothing about the reading.
        db.execute("UPDATE cmap.mention SET entity_id = gen_random_uuid(), waits_since = NULL")
        db.execute("UPDATE cmap.decision_record SET subject_text = 'x', embedding = NULL")
        db.commit()
        source = _next(db, models, source, [reply], day)
        assert models.take() == _all(reply)
        versions.append(source)
        made = _made(db, source)
        assert [r[2] for r in made["names"] if r[2] == "Dana"] == ["Dana"]
        assert len(made["decisions"]) == 1 and len(made["area"]) == day
    # Each copy says which one it came from.
    assert {s for _, s in _reused(db, versions[3])} == {versions[2]}


@pytest.mark.parametrize("step", ["names", "area", "decisions"])
@pytest.mark.parametrize("cleaned", [0, 1, 2], ids=["the fresh one", "a copy", "the newest"])
def test_a_clean_up_counts_until_the_next_fresh_answer(
    db: Any, models: Models, step: str, cleaned: int
) -> None:
    versions: list[str] = []
    for day, words in enumerate([LATE, *REPLIES[:2]], 1):
        versions.append(_next(db, models, versions[-1] if versions else None, [words], day))
    _repairs(db, versions[cleaned], step)
    # Read afresh once ...
    versions.append(_next(db, models, versions[-1], [REPLIES[2]], 4))
    assert models.take() == _all(REPLIES[2]) | {(step, LATE)}
    # ... and from then on that answer serves, whatever happened before it or happens there.
    versions.append(_next(db, models, versions[-1], [REPLIES[3]], 5))
    assert models.take() == _all(REPLIES[3])
    _repairs(db, versions[0 if cleaned else 1], step)
    _next(db, models, versions[-1], [PLAIN], 6)
    assert models.take() == _all(PLAIN)


def test_a_copy_whose_fresh_answer_is_withdrawn_is_not_used(db: Any, models: Models) -> None:
    first = _next(db, models, None, [LATE], 1)
    second = _next(db, models, first, [REPLIES[0]], 2)
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (first,))
    db.commit()
    third = _next(db, models, second, [REPLIES[1]], 3)
    assert models.take() == _all(REPLIES[1]) | _all(LATE)
    _next(db, models, third, [REPLIES[2]], 4)
    assert models.take() == _all(REPLIES[2])


# ------------------------------------------------------------ another question


def _new_model(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "test/another")
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("change", "asked"),
    [
        (lambda db, m: m.setitem(flat.ENTITY_TYPES, "Garden", "A garden."), {"names"}),
        (lambda db, m: m.setattr(flat, "load_flat_prompt", lambda: "New: {{chunk_text}}"), {"names"}),
        (lambda db, m: m.setattr(flat, "CLASSIFY_LABELS", flat.CLASSIFY_LABELS[:-1]), {"labels", "names"}),
        (lambda db, m: m.setattr(dec, "load_prompt", lambda: "New: {{chunk_text}}"), {"decisions"}),
        (lambda db, m: m.setattr(fa, "load_function_assign_prompt", lambda: "New"), {"area"}),
        (lambda db, m: db.execute("UPDATE cmap.function SET description = 'Other' WHERE key = 'licensing'"), {"area"}),
        (lambda db, m: _new_model(m, "BRAIN_FLAT_MODEL"), {"names"}),
        (lambda db, m: _new_model(m, "BRAIN_MESSAGE_RELATIONS_MODEL"), {"decisions"}),
        (lambda db, m: _new_model(m, "BRAIN_DECISION_MODEL"), {"labels", "area"}),
    ],
    ids=[
        "name types", "names instruction", "labels", "decisions instruction", "area instruction",
        "department list", "names model", "decisions model", "label model",
    ],
)
def test_a_changed_question_is_asked_again(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch, change: Any, asked: set[str]
) -> None:
    old = _version(db, [LATE])
    _read(old)
    models.take()
    change(db, monkeypatch)
    db.commit()
    _read(_version(db, [LATE], old))
    assert models.take() == {(step, LATE) for step in asked}


@pytest.mark.parametrize(
    "spoiled",
    [{"finish": "length"}, {"finish": None}, {"answered_by": "test/stand-in"}],
    ids=["cut off", "nobody knows", "a stand-in answered"],
)
def test_an_answer_that_may_not_be_whole_is_not_reused(
    db: Any, models: Models, spoiled: dict[str, Any]
) -> None:
    old = _version(db, [LATE])
    for name, value in spoiled.items():
        setattr(models, name, value)
    _read(old)
    models.finish, models.answered_by = "stop", None
    models.take()
    _read(_version(db, [LATE], old))
    assert models.take() == {("names", LATE), ("decisions", LATE)}


EMBER = "meta-direct/muse-ember-1.1"
OVER_OPENROUTER = "meta/muse-ember-1.1"
OTHERS = ["test/stand-in", "meta/muse-ember", "meta/muse-ember-1.1-20261201"]


@pytest.fixture()
def ember(models: Models, monkeypatch: pytest.MonkeyPatch) -> Models:
    """Ember reads the names, the decisions and, without the label model, the area."""
    for name in ("BRAIN_FLAT_MODEL", "BRAIN_MESSAGE_RELATIONS_MODEL"):
        monkeypatch.setenv(name, EMBER)
    monkeypatch.setattr(fa, "decisions_available", lambda _settings: False)
    get_settings.cache_clear()

    def area(messages: list[dict[str, Any]], _settings: Any) -> dict[str, Any]:
        models._about("area", messages[0]["content"])
        return models._chat({"functions": [{"key": "licensing", "weight": 0.9}]})

    monkeypatch.setattr(fa, "_post_chat", area)
    return models


@pytest.mark.parametrize(
    ("first", "later"),
    [(OVER_OPENROUTER, "muse-ember-1.1"), ("muse-ember-1.1", OVER_OPENROUTER)],
    ids=["OpenRouter first", "direct first"],
)
def test_the_same_model_over_another_route_is_reused(
    db: Any, ember: Models, first: str, later: str
) -> None:
    old = _version(db, [LATE])
    ember.answered_by = first
    _read(old)
    assert {("names", LATE), ("area", LATE), ("decisions", LATE)} <= ember.take()
    ember.answered_by = later
    new = _version(db, [LATE, PLAIN], old)
    _read(new)
    asked = ember.take()
    assert ("names", PLAIN) in asked and LATE not in {passage for _, passage in asked}
    # What each route answered serves the version after it.
    _read(_version(db, [LATE, PLAIN], new))
    assert ember.take() == set()


@pytest.mark.parametrize("other", OTHERS)
def test_another_model_over_openrouter_is_not_reused(db: Any, ember: Models, other: str) -> None:
    old = _version(db, [LATE])
    ember.answered_by = other
    _read(old)
    ember.answered_by = OVER_OPENROUTER
    ember.take()
    _read(_version(db, [LATE], old))
    assert ember.take() == {("names", LATE), ("area", LATE), ("decisions", LATE)}


def test_a_stand_in_for_the_department_model_is_not_reused(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat model answers when the label model fails; its answer stays its own."""
    old = _version(db, [LATE])
    reply = models._chat({"functions": [{"key": "licensing", "weight": 0.9}]})
    monkeypatch.setattr(fa, "_post_chat", lambda *_: reply)
    with monkeypatch.context() as failing:
        failing.setattr(fa, "_call_decision_classify", lambda *_: None)
        fa.assign_sources_functions([old])
    new = _version(db, [LATE], old)
    fa.assign_sources_functions([new])
    assert models.take() == {("area", LATE)}
    # Where no label model is set, the chat model is the seat's own.
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "")
    get_settings.cache_clear()
    db.execute("DELETE FROM cmap.extraction")
    db.commit()
    fa.assign_sources_functions([new])
    monkeypatch.setattr(fa, "_post_chat", lambda *_: pytest.fail("asked again"))
    assert fa.assign_sources_functions([_version(db, [LATE], new)])["reused"] == 1


@pytest.mark.parametrize(
    ("stage", "seat", "step"),
    [("flat", "test/flat", "names"), ("relations_messages", "test/messages", "decisions")],
)
def test_the_stand_in_of_a_lasting_guard_is_reused_while_it_lasts(
    db: Any, models: Models, stage: str, seat: str, step: str
) -> None:
    guard(db, stage, seat)
    models.answered_by = "test/stand-in"
    second = _version(db, [LATE])
    _read(second)
    models.take()
    third = _version(db, [LATE], second)
    _read(third)
    assert (step, LATE) not in models.take()
    written_by = db.execute(
        "SELECT e.model FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "WHERE c.source_id = %s AND e.payload->>'reused_from' IS NOT NULL", (third,)
    ).fetchall()
    assert ("test/stand-in",) in written_by
    guard(db, None)
    models.answered_by = None
    _read(_version(db, [LATE], third))
    assert (step, LATE) in models.take()


def test_the_guard_of_the_department_model_counts_too(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "")
    get_settings.cache_clear()
    calls: list[int] = []
    reply = models._chat({"functions": [{"key": "licensing", "weight": 0.9}]})

    def chat(*_: Any) -> dict[str, Any]:
        calls.append(1)
        return {**reply, "model": "test/stand-in"}

    monkeypatch.setattr(fa, "_post_chat", chat)
    source = None
    # Without a guard the stand-in only passes; with one its answer serves until it ends.
    for guarded, asked in ((False, 1), (False, 2), (True, 3), (True, 3), (False, 4)):
        stage, seat = fa.message_function_seat(get_settings())
        guard(db, stage if guarded else None, seat or "")
        source = _version(db, [LATE], source)
        fa.assign_sources_functions([source])
        assert len(calls) == asked


def test_answers_from_before_this_change_and_failed_ones_are_not_reused(
    db: Any, models: Models
) -> None:
    for spoil in ("payload = payload - 'question'", "error = 'HTTP 500'"):
        old = _version(db, [LATE], thread=spoil)
        _read(old)
        models.take()
        db.execute(f"UPDATE cmap.extraction SET {spoil}")
        db.commit()
        _read(_version(db, [LATE], old, thread=spoil))
        assert models.take() == _all(LATE)


# ------------------------------------------------------------ closed, withdrawn, corrected


CLOSED = [
    "retracted_at = now()",
    "visibility_scope = 'restricted', map_eligible = false",
    "visibility_scope = 'quarantined', quarantine_reason = 'held', map_eligible = false",
    "quarantine_reason = 'private_paper'",
    "map_eligible = false",
    "visibility_scope = 'restricted'",
]


@pytest.mark.parametrize("closed", CLOSED)
def test_a_closed_version_gives_nothing(db: Any, models: Models, closed: str) -> None:
    old = _version(db, [LATE])
    _read(old)
    models.take()
    db.execute(f"UPDATE cmap.source SET {closed} WHERE id = %s", (old,))
    db.commit()
    new = _version(db, [LATE], old)
    _read(new)
    assert models.take() == _all(LATE) and _reused(db, new) == []


@pytest.mark.parametrize("closed", CLOSED)
def test_a_closed_version_takes_nothing(db: Any, models: Models, closed: str) -> None:
    old = _version(db, [LATE])
    _read(old)
    new = _version(db, [LATE], old)
    db.execute(f"UPDATE cmap.source SET {closed} WHERE id = %s", (new,))
    db.commit()
    chunk = db.execute("SELECT id::text FROM cmap.chunk WHERE source_id = %s", (new,)).fetchone()[0]
    for stage, prompt, model, asked in db.execute(
        "SELECT e.stage, e.prompt_hash, e.model, e.payload->>'question' FROM cmap.extraction e"
    ).fetchall():
        assert reuse.find(db, stage, prompt, model, {chunk: (LATE, asked)}, lambda _: set()) == {}
    db.commit()


def test_another_conversation_gives_nothing(db: Any, models: Models) -> None:
    old = _version(db, [LATE], thread="one")
    _read(old)
    models.take()
    _read(_version(db, [LATE], thread="two"))
    assert models.take() == _all(LATE)
    _read(_version(db, [LATE], thread="one"))  # not linked to the version before it
    assert models.take() == _all(LATE)


@pytest.mark.parametrize("origin", ["auto_title", "auto_similarity", "admin"])
def test_a_proposed_match_is_no_version(db: Any, models: Models, origin: str) -> None:
    old = _version(db, [LATE])
    _read(old)
    models.take()
    new = _version(db, [LATE], old)
    db.execute("UPDATE cmap.source_version SET origin = %s, decided_at = NULL", (origin,))
    db.commit()
    _read(new)
    assert models.take() == _all(LATE)


def test_a_text_two_conversations_share_serves_both(db: Any, models: Models) -> None:
    """It is stored under the first one's name, and its link stays open (#3209)."""
    past = _version(db, [PLAIN], thread="one")
    _read(past)
    shared = _version(db, [LATE], past, thread="one")
    _read(shared)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "VALUES ('email', 'two', 'kept', 1, %s)", (shared,),
    )
    ours = _version(db, [LATE, PLAIN], shared, thread="two")
    theirs = _version(db, [LATE, PLAIN], shared, thread="one")
    db.execute(
        "UPDATE cmap.source_version SET decided_at = NULL WHERE supersedes_source_id = %s", (shared,)
    )
    db.commit()
    models.take()
    # The past of the first conversation is not ours: its answer is not used.
    _read(ours)
    assert models.take() == _all(PLAIN)
    assert {s for _, s in _reused(db, ours)} == {shared}
    _read(theirs)
    assert models.take() == set()
    # Closed for the other conversation, it is closed for ours.
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (shared,))
    db.commit()
    _read(_version(db, [LATE], shared, thread="two", day=2))
    assert models.take() == _all(LATE)


@pytest.mark.parametrize("held", [False, True], ids=["withdrawn", "being withdrawn"])
def test_a_version_withdrawn_before_the_writing_leaves_nothing(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    old = _version(db, [LATE])
    _read(old)
    models.take()
    new = _version(db, [LATE], old)
    real = reuse.confirm
    with psycopg.connect(get_settings().database_url) as other:
        other.execute("SET lock_timeout = '2s'")
        other.commit()

        def withdraw_first(*args: Any) -> None:
            other.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (old,))
            if not held:
                other.commit()
            args[0].execute("SET LOCAL lock_timeout = '2s'")  # it must not wait for ``other``
            try:
                real(*args)
            except reuse.DonorGoneError:
                args[0].rollback()  # as the writing step does
                raise
            finally:
                other.execute("UPDATE cmap.source SET retracted_at = NULL WHERE id = %s", (old,))
                other.commit()  # open again, so that every step finds it

        monkeypatch.setattr(reuse, "confirm", withdraw_first)
        stats = _read(new)
    assert models.take() == _all(LATE) and _reused(db, new) == []
    assert (stats["asked"], stats["reused"], stats["written"]) == (1, 0, 1)
    made = _made(db, new)
    assert [len(made[k]) for k in ("names", "labels", "decisions", "answers")] == [1, 1, 1, 4]


@pytest.mark.parametrize("stage", ["flat", "function", "decision"])
@pytest.mark.parametrize("where", ["both", "the old", "the new"])
def test_words_taken_out_during_the_reading_are_not_asked_about(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch, where: str, stage: str
) -> None:
    """Also when the two passages still agree: the quotes at hand are from before."""
    old = _version(db, [LATE])
    _read(old)
    models.take()
    new = _version(db, [LATE], old)
    clean = LATE.replace("garden", "[removed]")
    models.passages.append(clean)
    real = reuse.confirm
    refused: list[str] = []

    def clean_first(conn: Any, step: str, *args: Any) -> None:
        if step == stage and not refused:
            db.execute(
                "UPDATE cmap.chunk SET text = %s WHERE source_id = ANY(%s::uuid[])",
                (clean, {"both": [old, new], "the old": [old], "the new": [new]}[where]),
            )
            db.commit()
        try:
            real(conn, step, *args)
        except reuse.DonorGoneError:
            refused.append(step)
            raise

    monkeypatch.setattr(reuse, "confirm", clean_first)
    _read(new)
    assert refused == [stage]
    now = LATE if where == "the old" else clean
    later = {"flat": STEPS, "function": ("area", "decisions"), "decision": ("decisions",)}[stage]
    assert models.take() == {(step, now) for step in later}


def test_a_failed_new_passage_is_not_hidden_by_reused_ones(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _version(db, [LATE])
    _read(old)
    new = _version(db, [REPLY, LATE], old)
    flat.handle_classify_extract({"payload": {"source_id": new}})

    def down(*_: Any) -> Any:
        raise dec.DecisionsError("the provider is down")

    with monkeypatch.context() as outage:
        outage.setattr(dec, "_post_chat", down)
        with pytest.raises(dec.DecisionsError):
            dec.extract_source(new)
    assert ("decision", old) in _reused(db, new)
    models.take()
    # Tried again, the job asks only for what is still missing.
    assert dec.extract_source(new)["asked"] == 1
    assert models.take() == {("decisions", REPLY)}


def test_a_removed_password_does_not_come_back(db: Any, models: Models) -> None:
    secret, line = "Tulip-4471", "Dana: This rule needs the word {}."
    whole, clean = line.format("Tulip-4471"), line.format(PASSWORD_REMOVED)
    models.passages += [whole, clean]
    models.also = [{"text": secret, "type": "System", "confidence": 0.9}]
    old = _version(db, [whole])
    _read(old)
    ingest._clean_versions(db, "email", "talk", Removed(1, False, (secret,)))
    db.commit()
    models.take()
    models.also = []
    new = _version(db, [clean], old)
    _read(new)
    assert models.take() == _all(clean)
    assert secret not in str(_made(db, new)) + str(_made(db, old))


def test_a_cut_private_line_does_not_come_back(db: Any, models: Models) -> None:
    private = f"{PLAIN}\nDana: My knee hurts."
    models.passages.insert(0, private)
    models.also = [{"text": "knee", "type": "Issue", "confidence": 0.9}]
    old = _version(db, [private])
    _read(old)
    # Also when only the stored words were changed and the version stayed open.
    db.execute("UPDATE cmap.chunk SET text = %s WHERE source_id = %s", (PLAIN, old))
    db.commit()
    models.take()
    models.also = []
    new = _version(db, [PLAIN], old)
    _read(new)
    assert models.take() == _all(PLAIN)
    assert "knee" not in str(_made(db, new)["names"])


def test_a_removed_name_does_not_come_back(db: Any, models: Models) -> None:
    """Nor from an even older version, where it was never removed."""
    first = _version(db, [LATE])
    models.also = [{"text": "garden team", "type": "Department", "confidence": 0.9}]
    _read(first)
    second = _version(db, [LATE], first)
    _read(second)
    db.execute(
        "DELETE FROM cmap.mention m USING cmap.chunk c WHERE c.id = m.chunk_id "
        "AND c.source_id = %s AND m.surface_name = 'garden team'",
        (second,),
    )
    db.commit()
    models.take()
    models.also = []
    third = _version(db, [LATE], second)
    _read(third)
    assert models.take() == {("names", LATE)}
    assert "garden team" not in str(_made(db, third)["names"])


def test_a_picture_code_stored_as_a_name_does_not_come_back(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer from before #3189 names it; today's check runs on the reused answer."""
    text = f"{PLAIN} [cid:image001.png@01DD97BE.CE398740]"
    models.passages.insert(0, text)
    models.also = [{"text": "image001.png@01DD97BE.CE398740", "type": "Artifact", "confidence": 0.9}]
    old = _version(db, [text])
    with monkeypatch.context() as before:
        before.setattr(flat, "is_picture_code", lambda _: False)
        _read(old)
    assert len(_made(db, old)["names"]) == 2
    models.take()
    new = _version(db, [text], old)
    _read(new)
    assert models.take() == set()
    assert [row[2] for row in _made(db, new)["names"]] == ["Dana"]


@pytest.mark.parametrize(
    "corrected",
    [
        "UPDATE cmap.decision_record SET lifecycle_state = 'reverted'",
        "DELETE FROM cmap.decision_record",
        "UPDATE cmap.chunk_function SET origin = 'admin'",
    ],
)
def test_what_a_person_corrected_is_not_repeated(db: Any, models: Models, corrected: str) -> None:
    old = _version(db, [LATE])
    _read(old)
    models.take()
    db.execute(corrected)
    db.commit()
    _read(_version(db, [LATE], old))
    step = "area" if "chunk_function" in corrected else "decisions"
    assert models.take() == {(step, LATE)}


def test_a_decision_replaced_later_was_still_read_rightly(db: Any, models: Models) -> None:
    """Its next copy is what a fresh reading writes: active, with no link of its own."""
    old = _version(db, [LATE, PLAIN])
    _read(old)
    models.take()
    db.execute("UPDATE cmap.decision_record SET lifecycle_state = 'superseded'")
    db.commit()
    new = _version(db, [LATE, PLAIN], old, day=5)
    _read(new)
    assert models.take() == set()
    fresh = _version(db, [LATE, PLAIN], day=5, thread="other")
    _read(fresh)
    assert _made(db, new)["decisions"] == _made(db, fresh)["decisions"]
    assert [row[12] for row in _made(db, new)["decisions"]] == ["active"]


def test_a_notice_that_became_a_rule_is_a_repeat_when_reused(db: Any, models: Models) -> None:
    """#3178: the stored answer still calls it a decision."""
    old = _version(db, [LATE])
    _read(old)
    [record] = db.execute("SELECT id::text FROM cmap.decision_record").fetchone()
    db.commit()
    dec.handle_decisions({"payload": {"standing_rule": {"records": [record]}}})
    models.take()
    new = _version(db, [LATE], old, day=5)
    stats = _read(new)
    assert models.take() == set()
    assert (stats["reused"], stats["written"], stats["repeated"]) == (1, 0, 1)
    made = _made(db, new)
    assert made["decisions"] == []
    assert [(quote, str(at)[:10]) for _, quote, at in made["repeats"]] == [(QUOTE, "2026-03-05")]
    # The version after it: its donor made a repeat, not a decision.
    third = _version(db, [LATE], new, day=6)
    assert _read(third)["repeated"] == 1 and models.take() == set()


def test_a_rule_approved_before_a_reused_answer_is_written_makes_it_a_repeat(
    db: Any, models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3236: the rules are read again under the lock, for stored answers too."""
    old = _version(db, [LATE])
    _read(old)
    [record] = db.execute("SELECT id::text FROM cmap.decision_record").fetchone()
    new = _version(db, [LATE], old, day=5)
    models.take()
    find = dec.reuse.find
    approved: list[str] = []

    def approved_after(*args: Any) -> Any:
        found = find(*args)
        if args[1] == "decision" and not approved:
            approved.append(record)
            dec.handle_decisions({"payload": {"standing_rule": {"records": [record]}}})
        return found

    monkeypatch.setattr(dec.reuse, "find", approved_after)
    stats = _read(new)
    assert models.take() == set()
    assert (stats["reused"], stats["asked"], stats["written"], stats["repeated"]) == (1, 0, 0, 1)
    made = _made(db, new)
    assert made["decisions"] == [] and len(made["repeats"]) == 1


# ------------------------------------------------------------ read again on request


def test_a_source_read_again_is_really_read(
    db: Any, models: Models, client: Any, admin_headers: dict[str, str]
) -> None:
    old = _version(db, [LATE])
    _read(old)
    new = _version(db, [LATE], old)
    _read(new)
    models.take()
    assert client.post(f"/sources/{new}/reread", headers=admin_headers).json()["queued"]
    from brain.read.pipeline import _record_read_notes

    db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (new,))
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', %s, 10)",
        (new, LATE),
    )
    db.commit()
    _record_read_notes(new, [])  # the reading itself writes its notes in between
    _read(new)
    assert models.take() == _all(LATE)
    # Its new answer serves the next version; those from before the request do not.
    third = _version(db, [LATE], new)
    _read(third)
    assert models.take() == set() and {s for _, s in _reused(db, third)} == {new}
    db.execute(
        "UPDATE cmap.source SET read_notes = jsonb_build_object('read_again', now()) WHERE id = %s",
        (old,),
    )
    db.commit()
    _read(_version(db, [LATE], third))
    assert models.take() == _all(LATE)


@pytest.mark.parametrize("stage", ["flat", "function", "decision"])
def test_one_passage_read_again_is_really_read(db: Any, models: Models, stage: str) -> None:
    old = _version(db, [LATE, PLAIN])
    _read(old)
    new = _version(db, [LATE, PLAIN], old)
    _read(new)
    models.take()
    db.execute(
        "UPDATE cmap.extraction e SET prompt_hash = 'read_again' FROM cmap.chunk c "
        "WHERE c.id = e.chunk_id AND c.source_id = %s AND c.ordinal = 0 AND e.stage = %s "
        "AND e.prompt_hash <> %s",
        (new, stage, flat.classify_prompt_hash()),
    )
    db.commit()
    _read(new)
    step = {"flat": "names", "function": "area", "decision": "decisions"}[stage]
    assert models.take() == {(step, LATE)}
    left = "SELECT count(*) FROM cmap.extraction WHERE prompt_hash = 'read_again'"
    assert db.execute(left).fetchone() == (0,)


# ------------------------------------------------------------ erased later


def test_an_erased_message_leaves_no_carried_row(db: Any, models: Models) -> None:
    old = _version(db, [LATE])
    _read(old)
    new = _version(db, [LATE, REPLY], old)
    _read(new)
    assert _reused(db, new)
    message = str(uuid4())
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, body_text, sent_at, "
        "withdrawal_reason) VALUES ('email', %s, 'talk', %s, '2026-03-01', 'mandatory_erasure')",
        (message, LATE),
    )
    db.commit()
    assert retract.retract_intake_item(db, "email", message)
    db.commit()
    assert db.execute(
        "SELECT count(*) FILTER (WHERE retracted_at IS NULL) FROM cmap.source"
    ).fetchone() == (0,)
    assert db.execute(
        "SELECT count(*) FROM cmap.decision_record WHERE retracted_at IS NULL"
    ).fetchone() == (0,)
    db.commit()
    models.take()
    after = _version(db, [LATE], new)
    _read(after)
    assert models.take() == _all(LATE)
    retract.retract_or_delete_source_data(db, [old, new, after], hard_delete=True)
    db.commit()
    for table in ("extraction", "mention", "decision_record", "chunk_function"):
        assert db.execute(f"SELECT count(*) FROM cmap.{table}").fetchone() == (0,)
