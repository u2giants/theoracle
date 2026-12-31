"""#3085: message facts of an unchanged window are not paid for twice. All text is invented."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from conftest import fake_embeddings
from test_relations_job_paths import _round_of
from test_reuse import CLOSED, EMBER, OTHERS, OVER_OPENROUTER, _reused, _version, guard

from brain import reuse
from brain.config import get_settings
from brain.extract import relations as rel
from brain.intake import ingest
from brain.intake.passwords import PASSWORD_REMOVED, Removed
from brain.llm_batch import BatchItem, BatchResult

A, B, C, D, E, F, G, H = (f"Dana: Approve spec {letter}." for letter in "ABCDEFGH")
NOTHING = "Robin: Nothing to report here."


class Model:
    """Answers the three passes and notes which window each call was about."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []
        self.finish: str | None = "stop"
        self.by: dict[int, str] = {}  # pass -> the model that answers it
        self.people = "- Dana Moss: designer"
        self.down: set[str] = set()
        self.before_reply: Any = lambda: None

    def chat(self, messages: list[dict[str, Any]], *_: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        number = _round_of(prompt)
        window = "".join(dict.fromkeys(re.findall(r"Approve spec (\w)\.", prompt)))
        self.calls.append((number, window))
        self.before_reply()
        if self.down & set(window):
            raise rel.RelationsError("the provider is down")
        body: dict[str, Any] = {
            "choices": [{
                "message": {"content": json.dumps(self.reply(window))},
                "finish_reason": self.finish,
            }],
        }
        return {**body, "model": self.by[number]} if number in self.by else body

    @staticmethod
    def reply(window: str) -> dict[str, Any]:
        return {
            "relations": [
                {
                    "from": f"x{letter}", "to": "m1", "type": "APPLIES_TO", "stance": "report",
                    "description": f"Spec {letter} is approved.", "confidence": 0.9,
                    "quote": f"Approve spec {letter}.",
                }
                for letter in window
            ],
            "new_mentions": [
                {"key": f"x{letter}", "type": "Decision", "name": f"dec {letter}",
                 "quote": f"Approve spec {letter}."}
                for letter in window
            ],
        }

    def take(self) -> list[str]:
        """The windows whose first pass was asked for since the last look."""
        calls, self.calls = self.calls, []
        return sorted(window for number, window in calls if number == 1)


@pytest.fixture()
def model(db: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Model]:
    del db
    fake = Model()
    fake_embeddings(monkeypatch)
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "test/messages")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(rel, "_post_chat", fake.chat)
    monkeypatch.setattr(rel, "_people_context", lambda _source: fake.people)
    monkeypatch.setattr(rel.read_state, "BACKOFF_SECONDS", 0)
    # Two passages make a window.
    monkeypatch.setattr(rel, "MESSAGE_INTACT_MAX_CHUNKS", 1)
    monkeypatch.setattr(rel, "MESSAGE_SPLIT_MAX_CHUNKS", 2)
    get_settings.cache_clear()
    yield fake
    get_settings.cache_clear()


def _talk(
    db: Any, texts: list[str], old: str | None = None, *, names: tuple[str, ...] = ("Dana",),
    **more: Any,
) -> str:
    """The next version, with the names an earlier step found in its passages."""
    source = _version(db, texts, old, **more)
    for name in names:
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote) "
            "SELECT id, 'Person', %s, lower(%s), %s FROM cmap.chunk WHERE source_id = %s "
            "AND text LIKE 'Dana%%'",
            (name, name, name, source),
        )
    db.commit()
    return source


def _read(source: str) -> None:
    rel.handle_relations({"payload": {"source_id": source}})


def _made(db: Any, source: str) -> dict[str, list[Any]]:
    """Everything the step wrote for this version, without ids and clock times."""
    of = "JOIN cmap.chunk c ON c.id = x.chunk_id WHERE c.source_id = %s"
    queries = {
        "names": f"SELECT c.ordinal, x.entity_type, x.surface_name, x.normalized_name, x.quote, x.embedding::text FROM cmap.mention x {of}",
        "facts": "SELECT c.ordinal, f.normalized_name, t.normalized_name, fc.ordinal, tc.ordinal, x.rel_type, x.description, x.stance, x.confidence, x.quote, x.status, x.retracted_at, x.valid_from, x.valid_to "
        "FROM cmap.relation x JOIN cmap.mention f ON f.id = x.from_mention_id JOIN cmap.chunk fc ON fc.id = f.chunk_id "
        f"JOIN cmap.mention t ON t.id = x.to_mention_id JOIN cmap.chunk tc ON tc.id = t.chunk_id {of}",
        "answers": f"SELECT c.ordinal, x.model, x.error, (x.payload - ARRAY['reused_from', 'grouped_into', 'relation_ids', 'facts', 'names', 'passages'])::text, jsonb_array_length(x.payload->'facts'), jsonb_array_length(x.payload->'names'), jsonb_array_length(x.payload->'passages'), jsonb_array_length(x.payload->'relation_ids') FROM cmap.extraction x {of} AND x.stage = 'relations'",
        "notes": "SELECT read_state, read_notes->'drop_reasons' FROM cmap.source WHERE id = %s",
    }
    rows = {name: sorted(db.execute(q, (source,)).fetchall(), key=str) for name, q in queries.items()}
    db.commit()
    return rows


def _quotes(db: Any, source: str) -> list[str]:
    return [row[9] for row in _made(db, source)["facts"]]


# ------------------------------------------------------------ what a reply costs


def test_only_the_changed_windows_are_paid_for(db: Any, model: Model) -> None:
    old = _talk(db, [A, B, NOTHING, NOTHING, C])
    _read(old)
    assert model.take() == ["", "AB", "C"]
    texts = [A, B, NOTHING, NOTHING, C, D]
    versions = [old]
    for day in (2, 3, 4):
        # What the daily work does to older versions says nothing about the reading.
        db.execute("UPDATE cmap.mention SET entity_id = gen_random_uuid()")
        db.execute("UPDATE cmap.relation SET observed_at = now(), valid_to = now(), stance = 'policy'")
        db.commit()
        versions.append(_talk(db, texts, versions[-1], day=day))
        _read(versions[-1])
        assert model.take() == (["CD"] if day == 2 else [])
    assert {source for _, source in _reused(db, versions[3])} == {versions[2]}
    # The same rows as a conversation read afresh.
    fresh = _talk(db, texts, day=4, thread="other")
    _read(fresh)
    assert model.take() == ["", "AB", "CD"]
    made = _made(db, versions[3])
    assert made == _made(db, fresh)
    assert len(made["facts"]) == 4 and made["notes"][0][0] == "read"
    _read(versions[3])
    assert model.take() == [] and _made(db, versions[3])["facts"] == made["facts"]


def test_the_job_says_how_much_it_reused(db: Any, model: Model) -> None:
    old = _talk(db, [A, B, C])
    _read(old)
    new = _talk(db, [A, B, C, D], old)
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload) VALUES ('relations', '{}') RETURNING id"
    ).fetchone()[0]
    db.commit()
    rel.handle_relations({"id": job, "payload": {"source_id": new}})
    usage = db.execute("SELECT payload->'usage' FROM cmap.job WHERE id = %s", (job,)).fetchone()[0]
    db.commit()
    assert (usage["windows_reused"], usage["frontier_calls"]) == (1, 3)


def test_dropped_facts_are_counted_as_after_a_reading(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    def misquote(window: str) -> dict[str, Any]:
        answer = Model.reply(window)
        for item in answer["relations"]:
            item["quote"] = "Nobody wrote this sentence."
        return answer

    monkeypatch.setattr(model, "reply", misquote)
    old = _talk(db, [A, B, C])
    _read(old)
    new = _talk(db, [A, B, C, D], old)
    _read(new)
    fresh = _talk(db, [A, B, C, D], thread="other")
    _read(fresh)
    notes = _made(db, new)["notes"]
    assert notes == _made(db, fresh)["notes"] and notes[0][1]["quote_mismatch"] == 4


# ------------------------------------------------------------ another question


def _changed(texts: list[str]) -> Any:
    return lambda _model, _patch: {"texts": texts}


def _new_instruction(_model: Any, patch: pytest.MonkeyPatch) -> None:
    same = rel.message_relations_prompt_hash()
    text = rel.load_message_relations_audit_prompt() + "\nMore."
    patch.setattr(rel, "load_message_relations_audit_prompt", lambda: text)
    # The fingerprint alone must tell, not only the instruction version of the row.
    patch.setattr(rel, "message_relations_prompt_hash", lambda: same)


@pytest.mark.parametrize(
    ("change", "asked"),
    [
        (_changed([A, "Dana: Approve spec E.", C, D]), ["AE"]),
        (_changed([A.replace("Dana", "Robin"), B, C, D]), ["AB"]),
        (_changed([A.replace("Dana:", "Dana (4 May, 10:15):"), B, C, D]), ["AB"]),
        (_changed([E, A, B, C, D]), ["BC", "D", "EA"]),
        (lambda m, _: setattr(m, "people", "- Dana Moss: buyer"), ["AB", "CD"]),
        (lambda _m, _p: {"names": ("Dana", "Dana Moss")}, ["AB", "CD"]),
        (_new_instruction, ["AB", "CD"]),
        (lambda _m, p: p.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "test/another"), ["AB", "CD"]),
    ],
    ids=["neighbour", "sender", "time", "window edges", "people list", "name list", "instruction", "model"],
)
def test_a_changed_question_is_asked_again(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch, change: Any, asked: list[str]
) -> None:
    old = _talk(db, [A, B, C, D])
    _read(old)
    model.take()
    new = change(model, monkeypatch) or {}
    get_settings.cache_clear()
    _read(_talk(db, new.get("texts", [A, B, C, D]), old, names=new.get("names", ("Dana",))))
    assert model.take() == asked


@pytest.mark.parametrize("number", [1, 2, 3])
def test_a_pass_by_a_passing_stand_in_spoils_the_window(db: Any, model: Model, number: int) -> None:
    """An outage or one refused call: no guard is active, so its answer never counts."""
    old = _talk(db, [A, B])
    model.by = {number: "test/stand-in"}
    _read(old)
    stored = db.execute("SELECT model, payload ? 'question' FROM cmap.extraction").fetchall()
    db.commit()
    both = ["test/messages", "test/stand-in"]
    assert set(stored) == {(" + ".join(both[::-1] if number == 1 else both), False)}
    model.by = {}
    model.take()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


@pytest.mark.parametrize(
    ("first", "later"),
    [(OVER_OPENROUTER, "muse-ember-1.1"), ("muse-ember-1.1", OVER_OPENROUTER)],
    ids=["OpenRouter first", "direct first"],
)
def test_the_same_model_over_another_route_is_reused(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch, first: str, later: str
) -> None:
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", EMBER)
    get_settings.cache_clear()
    old = _talk(db, [A, B])
    model.by = dict.fromkeys((1, 2, 3), first)
    _read(old)
    assert model.take() == ["AB"]
    model.by = dict.fromkeys((1, 2, 3), later)
    new = _talk(db, [A, B, C, D], old)
    _read(new)
    assert model.take() == ["CD"]
    assert {row[1] for row in _made(db, new)["answers"]} == {EMBER}


@pytest.mark.parametrize("other", OTHERS)
def test_another_model_over_openrouter_is_not_reused(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", EMBER)
    get_settings.cache_clear()
    old = _talk(db, [A, B])
    model.by = {2: other}
    _read(old)
    model.by = {}
    model.take()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


@pytest.mark.parametrize("finish", ["length", None])
def test_an_answer_that_may_be_cut_off_is_not_reused(
    db: Any, model: Model, finish: str | None
) -> None:
    old = _talk(db, [A, B])
    model.finish = finish
    _read(old)
    model.finish = "stop"
    model.take()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


def test_a_reply_without_the_expected_list_is_not_reused(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _talk(db, [A, B])
    with monkeypatch.context() as odd:
        odd.setattr(model, "reply", lambda _window: {"note": "nothing"})
        _read(old)
    model.take()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


def test_answers_from_before_this_change_are_not_reused(db: Any, model: Model) -> None:
    old = _talk(db, [A, B])
    _read(old)
    model.take()
    db.execute("UPDATE cmap.extraction SET payload = payload - 'question'")
    db.commit()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


def test_a_row_that_names_another_model_is_not_reused(db: Any, model: Model) -> None:
    old = _talk(db, [A, B])
    _read(old)
    model.take()
    db.execute("UPDATE cmap.extraction SET model = 'test/another' WHERE payload ? 'question'")
    db.commit()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


# ------------------------------------------------------------ the model that answers now


def test_the_stand_in_of_a_lasting_guard_is_reused_while_it_lasts(db: Any, model: Model) -> None:
    old = _talk(db, [A, B])
    _read(old)
    model.take()
    # The guard comes between two versions: read afresh once.
    guard(db, "relations_messages", "test/messages")
    model.by = dict.fromkeys((1, 2, 3), "test/stand-in")
    second = _talk(db, [A, B], old)
    _read(second)
    assert model.take() == ["AB"]
    third = _talk(db, [A, B], second)
    _read(third)
    assert model.take() == []
    assert {row[1] for row in _made(db, third)["answers"]} == {"test/stand-in"}
    # Cleared: the seat's own model answers now, and its own earlier answer still stands.
    guard(db, None)
    model.by = {}
    fourth = _talk(db, [A, B], third)
    _read(fourth)
    assert model.take() == [] and {row[1] for row in _made(db, fourth)["answers"]} == {"test/messages"}


def test_a_cleared_guard_means_a_fresh_reading(db: Any, model: Model) -> None:
    guard(db, "relations_messages", "test/messages")
    model.by = dict.fromkeys((1, 2, 3), "test/stand-in")
    old = _talk(db, [A, B])
    _read(old)
    model.take()
    guard(db, None)
    model.by = {}
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


@pytest.mark.parametrize("comes", [True, False], ids=["comes", "goes"])
def test_a_guard_that_changes_during_the_job_stores_nothing(
    db: Any, model: Model, comes: bool
) -> None:
    """The model is read once at the start; what another one answers later is not kept."""
    if not comes:
        guard(db, "relations_messages", "test/messages")

    def change() -> None:
        guard(db, "relations_messages" if comes else None, "test/messages")
        model.by = dict.fromkeys((1, 2, 3), "test/stand-in" if comes else "test/messages")
        model.before_reply = lambda: None

    model.before_reply = change
    old = _talk(db, [A, B])
    _read(old)
    assert db.execute("SELECT count(*) FROM cmap.extraction WHERE payload ? 'question'").fetchone() == (0,)
    db.commit()
    model.take()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


# ------------------------------------------------------------ closed, withdrawn, corrected


@pytest.mark.parametrize("closed", CLOSED)
@pytest.mark.parametrize("which", ["old", "new"])
def test_a_closed_version_gives_and_takes_nothing(
    db: Any, model: Model, closed: str, which: str
) -> None:
    old = _talk(db, [A, B])
    _read(old)
    new = _talk(db, [A, B], old)
    model.take()
    db.execute(f"UPDATE cmap.source SET {closed} WHERE id = %s", ({"old": old, "new": new}[which],))
    db.commit()
    _read(new)
    assert _reused(db, new) == []


def test_another_conversation_gives_nothing(db: Any, model: Model) -> None:
    _read(_talk(db, [A, B], thread="one"))
    model.take()
    _read(_talk(db, [A, B], thread="two"))
    assert model.take() == ["AB"]


FACT = "(SELECT id FROM cmap.relation WHERE quote = 'Approve spec A.' LIMIT 1)"
DISPUTE = (
    "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, status, resolved_by) "
    "SELECT {0}, r.id, 'true_contradiction', 'x', '{1}', {2} FROM cmap.relation r "
    "WHERE r.quote = 'Approve spec B.'"
)
FLAG = (
    "INSERT INTO cmap.review_flag (item_type, item_id, action) SELECT 'relation', "
    "f.entity_id || ':' || t.entity_id || ':' || r.rel_type, {} FROM cmap.relation r "
    "JOIN cmap.mention f ON f.id = r.from_mention_id JOIN cmap.mention t ON t.id = r.to_mention_id "
    "WHERE r.quote = 'Approve spec A.'"
)
CORRECTION = (
    "INSERT INTO cmap.correction (target_kind, target_key, action, active) "
    "VALUES ('relation', 'dec a|Decision|APPLIES_TO|dana|Person', '{}', {})"
)


@pytest.mark.parametrize(
    ("what", "asked"),
    [
        (f"DELETE FROM cmap.relation WHERE id = {FACT}", True),
        ("DELETE FROM cmap.mention WHERE surface_name = 'dec A'", True),
        ("UPDATE cmap.relation SET retracted_at = now() WHERE quote = 'Approve spec A.'", True),
        (DISPUTE.format(FACT, "open", "NULL"), True),
        (DISPUTE.format(FACT, "resolved", f"'{uuid4()}'"), True),
        (DISPUTE.format(FACT, "explained", "NULL"), False),  # looked at, no dispute
        (FLAG.format("NULL"), True),
        (FLAG.format("'reject'"), True),
        (FLAG.format("'confirm'"), False),
        (CORRECTION.format("reject", "true"), True),
        (CORRECTION.format("edit", "true"), True),
        (CORRECTION.format("reject", "false"), False),
        (CORRECTION.format("confirm", "true"), False),
        ("UPDATE cmap.chunk SET text = 'Dana: Approve [removed].' WHERE text LIKE '%spec A.'", True),
    ],
    ids=[
        "fact removed", "name removed", "fact withdrawn", "disputed", "decided by a person",
        "no dispute", "called wrong", "rejected on the review page", "flag cleared", "rejected",
        "edited", "correction undone", "confirmed", "words of the first passage changed",
    ],
)
def test_what_was_taken_back_does_not_return(
    db: Any, model: Model, what: str, asked: bool
) -> None:
    first = _talk(db, [A, B])
    _read(first)
    second = _talk(db, [A, B], first)
    _read(second)
    model.take()
    db.execute("UPDATE cmap.mention SET entity_id = gen_random_uuid()")
    db.execute(what)
    db.commit()
    _read(_talk(db, [A, B], second))
    assert model.take() == (["AB"] if asked else [])


def test_a_fact_another_window_wrote_is_watched_too(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same sentence in two windows is one fact; its removal counts for both."""
    monkeypatch.setattr(rel, "CONCURRENCY", 1)  # one window is saved before the next
    texts = [A, NOTHING, A.replace("Dana:", "Dana again:"), B]
    old = _talk(db, texts)
    _read(old)
    assert model.take() == ["A", "AB"] and _quotes(db, old).count("Approve spec A.") == 1
    new = _talk(db, texts, old)
    _read(new)
    assert model.take() == [] and _quotes(db, new) == _quotes(db, old)
    db.execute("DELETE FROM cmap.relation WHERE quote = 'Approve spec A.'")
    db.commit()
    _read(_talk(db, texts, new))
    assert model.take() == ["A", "AB"]


def test_a_removed_name_without_a_fact_does_not_come_back(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = Model.reply("AB")
    del answer["relations"][0]
    monkeypatch.setattr(model, "reply", lambda _window: answer)
    old = _talk(db, [A, B])
    _read(old)
    model.take()
    assert db.execute("DELETE FROM cmap.mention WHERE surface_name = 'dec A'").rowcount == 1
    db.commit()
    _read(_talk(db, [A, B], old))
    assert model.take() == ["AB"]


def test_a_removed_password_does_not_come_back(
    db: Any, storage: Any, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It stood in the first passage of the window; the row is on the last one."""
    del storage
    secret, line = "Tulip-4471", "Dana: Approve spec A. Word {}."
    with monkeypatch.context() as telling:
        answer = Model.reply("AB")
        answer["relations"][0]["quote"] = f"Word {secret}."
        telling.setattr(model, "reply", lambda _window: answer)
        old = _talk(db, [line.format(secret), B])
        _read(old)
    assert secret in str(_made(db, old))
    ingest._clean_versions(db, "email", "talk", Removed(1, False, (secret,)))
    db.commit()
    model.take()
    new = _talk(db, [line.format(PASSWORD_REMOVED), B], old)
    _read(new)
    assert model.take() == ["AB"]
    assert secret not in str(_made(db, new)) + str(_made(db, old))


def test_a_cut_private_line_does_not_come_back(db: Any, model: Model) -> None:
    private = f"{A}\nDana: My knee hurts. Approve spec K."
    old = _talk(db, [private, B])
    _read(old)
    assert "Approve spec K." in _quotes(db, old)
    db.execute("UPDATE cmap.chunk SET text = %s WHERE source_id = %s AND ordinal = 0", (A, old))
    db.commit()
    model.take()
    new = _talk(db, [A, B], old)
    _read(new)
    assert model.take() == ["AB"] and "Approve spec K." not in _quotes(db, new)


# ------------------------------------------------------------ while it is being written


@pytest.mark.parametrize("held", [False, True], ids=["withdrawn", "being withdrawn"])
def test_a_version_withdrawn_before_the_writing_leaves_nothing(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    old = _talk(db, [A, B])
    _read(old)
    new = _talk(db, [A, B], old)
    model.take()
    real = reuse.confirm
    with psycopg.connect(get_settings().database_url) as other:

        def withdraw_first(conn: Any, **more: Any) -> None:
            other.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (old,))
            if not held:
                other.commit()
            conn.execute("SET LOCAL lock_timeout = '2s'")  # it must not wait for ``other``
            try:
                real(conn, **more)
            finally:
                other.commit()

        monkeypatch.setattr(reuse, "confirm", withdraw_first)
        _read(new)
    assert model.take() == ["AB"] and _reused(db, new) == []
    # The fresh answer found the same facts, and they were written.
    assert _quotes(db, new) == ["Approve spec A.", "Approve spec B."]


@pytest.mark.parametrize("where", ["both", "the old", "the new"])
@pytest.mark.parametrize("passage", [0, 1], ids=["first", "last"])
def test_words_taken_out_during_the_reading_are_not_asked_about(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch, where: str, passage: int
) -> None:
    old = _talk(db, [A, B])
    _read(old)
    new = _talk(db, [A, B], old)
    model.take()
    real = reuse.confirm

    def clean_first(conn: Any, **more: Any) -> None:
        db.execute(
            "UPDATE cmap.chunk SET text = 'Dana: Approve spec Z.' "
            "WHERE source_id = ANY(%s::uuid[]) AND ordinal = %s",
            ({"both": [old, new], "the old": [old], "the new": [new]}[where], passage),
        )
        db.commit()
        real(conn, **more)

    monkeypatch.setattr(reuse, "confirm", clean_first)
    _read(new)
    now = "AB" if where == "the old" else ("ZB", "AZ")[passage]
    assert model.take() == [now]
    assert _quotes(db, new) == [f"Approve spec {letter}." for letter in now]


def test_a_failed_window_is_not_hidden_by_reused_ones(db: Any, model: Model) -> None:
    old = _talk(db, [A, B])
    _read(old)
    new = _talk(db, [A, B, C], old)
    model.down = {"C"}
    with pytest.raises(rel.RelationsError, match="all 1 relations chunks failed"):
        _read(new)
    assert _quotes(db, new) == ["Approve spec A.", "Approve spec B."]
    model.down = set()
    model.take()
    _read(new)  # tried again, it asks only for what is missing
    assert model.take() == ["C"] and len(_quotes(db, new)) == 3


# ------------------------------------------------------------ read again on request


def test_a_source_or_window_read_again_is_really_read(db: Any, model: Model) -> None:
    old = _talk(db, [A, B, C, D])
    _read(old)
    second = _talk(db, [A, B, C, D], old)
    _read(second)
    model.take()
    db.execute(
        "UPDATE cmap.extraction e SET prompt_hash = 'read_again' FROM cmap.chunk c "
        "WHERE c.id = e.chunk_id AND c.source_id = %s AND c.ordinal = 1",
        (second,),
    )
    db.commit()
    _read(second)
    assert model.take() == ["AB"]
    db.execute(
        "UPDATE cmap.source SET read_notes = read_notes || jsonb_build_object('read_again', now()) "
        "WHERE id = %s",
        (second,),
    )
    db.commit()
    _read(_talk(db, [A, B, C, D], second))
    assert model.take() == ["AB", "CD"]


# ------------------------------------------------------------ the bundle path


def test_windows_read_in_a_bundle_are_reused_and_only_new_ones_are_bundled(
    db: Any, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai-direct/gpt-6-luna")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr("brain.seats.shared_model_routes", lambda _: {"gpt-6-luna": "openai-direct"})
    monkeypatch.setenv("BRAIN_RELATIONS_FLEX", "true")
    get_settings.cache_clear()
    rounds: list[list[str]] = []

    def misquoted(window: str) -> dict[str, Any]:
        answer = Model.reply(window)
        answer["relations"][0]["quote"] = "Nobody wrote this sentence."
        return answer

    def flex(_model: str, items: list[BatchItem], **_: Any) -> dict[str, BatchResult]:
        windows = [
            "".join(dict.fromkeys(re.findall(r"Approve spec (\w)\.", item.prompt))) for item in items
        ]
        rounds.append(windows)
        return {
            item.custom_id: BatchResult(item.custom_id, "ok", misquoted(window))
            for item, window in zip(items, windows, strict=True)
        }

    monkeypatch.setattr(rel, "run_flex", flex)
    old = _talk(db, [A, B, C, D])
    _read(old)
    assert rounds == [["AB", "CD"]] * 3
    rounds.clear()
    new = _talk(db, [A, B, C, D, E, F], old)
    _read(new)
    assert rounds == [["EF"]] * 3 and model.take() == []
    assert len(_quotes(db, new)) == 3
    # What was dropped from the reused windows and from the bundle is counted together.
    assert _made(db, new)["notes"][0][1]["quote_mismatch"] == 3
    # Under a guard on another route the direct account may still answer: not kept.
    guard(db, "relations_messages", "gpt-6-luna", provider="openai")
    rounds.clear()
    third = _talk(db, [A, B], new)
    _read(third)
    assert rounds == [["AB"]] * 3
    assert db.execute(
        "SELECT count(*) FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "WHERE c.source_id = %s AND e.payload ? 'question'", (third,)
    ).fetchone() == (0,)
    db.commit()
