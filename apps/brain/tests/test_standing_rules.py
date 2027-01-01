"""#768: a repeated notice is one standing rule; a real decision stays a decision.

Synthetic text and names only.
"""

from __future__ import annotations

import json
import uuid
from contextlib import nullcontext
from typing import Any
from unittest.mock import Mock

import psycopg
import pytest
from conftest import ADMIN_AUTH_USER_ID, EMPLOYEE_AUTH_USER_ID, TEST_TOKEN

from brain.api.decisions import exception_rollup
from brain.config import get_settings
from brain.extract import decisions as dec
from brain.extract import standing_rules as rules
from brain.extract.decision_check import _folded
from brain.intake import retract
from brain.intake.retract import retract_or_delete_source_data
from brain.visibility import _set_visibility

LINE = "Every garden sample must carry the green label before it leaves the factory"
NOTICE = f"Please note:\n* {LINE}.\n* Thank you."
EMPLOYEE = "00000000-0000-4000-8000-0000000000b1"
TEXTS = {_folded(LINE): "r1", _folded(f"{LINE} and one photo of the label is sent to us"): "r2"}


# ------------------------------------------------------------ which quote is a repeat


@pytest.mark.parametrize(
    ("kind", "quote", "passage", "rule"),
    [
        ("decision", LINE, NOTICE, "r1"),
        ("decision", LINE.upper() + ".", NOTICE.upper(), "r1"),
        # An unbroken part of the notice, also over the end of a line.
        ("decision", "must carry the green label before it leaves", NOTICE, "r1"),
        ("decision", "the factory, and one photo of the label", "from the factory, and one photo of the label.", "r2"),
        # A real decision that quotes or changes the notice.
        ("decision", LINE.replace("green", "blue"), NOTICE.replace("green", "blue"), None),
        ("decision", LINE.replace("must", "must not"), NOTICE.replace("must", "must not"), None),
        ("decision", f"From now on {LINE}", f"From now on {LINE}.", None),
        ("decision", LINE, f"We no longer ask this: {LINE}.", None),
        ("decision", LINE, f"{LINE}. From now on we send a photo instead.", None),
        ("exception", LINE, NOTICE, None),
        ("override", LINE, NOTICE, None),
        # Too little to know it by.
        ("decision", "the green label", NOTICE, None),
    ],
)
def test_only_the_notice_itself_is_a_repeat(kind: str, quote: str, passage: str, rule: str | None) -> None:
    assert rules.rule_of(kind, quote, passage, TEXTS) == rule
    assert rules.rule_of(kind, quote, passage, {}) is None


@pytest.mark.parametrize("prefix", ["Never", "Do not", "Don't", "You must not"])
def test_a_fragment_cannot_drop_a_negation(prefix: str) -> None:
    order = "ship samples before receiving buyer approval"
    prohibition = f"{prefix} {order}"
    texts = {_folded(prohibition): "r1"}
    assert rules.rule_of("decision", order, order, texts) is None
    assert rules.rule_of("decision", prohibition, prohibition, texts) == "r1"
    assert rules.rule_of("decision", order, prohibition, {order: "r2"}) is None


def test_chinese_notices_are_known_by_their_characters() -> None:
    text = "所有花园样品出厂前必须贴绿色标签"
    texts = {_folded(text): "r1"}
    assert rules.rule_of("decision", text, f"请注意：{text}。", texts) == "r1"
    assert rules.rule_of("decision", text, f"不再要求：{text}。", texts) is None


# ------------------------------------------------------------ in the database


@pytest.fixture()
def models(monkeypatch: pytest.MonkeyPatch) -> None:
    def embed(texts: list[str], _: Any) -> list[list[float]]:
        return [[0.001] * 1024 for _ in texts]

    monkeypatch.setattr(dec, "embed_texts", embed)
    monkeypatch.setattr(rules, "embed_texts", embed)


def _message(db: Any, day: int, text: str = NOTICE, speaker: str = "Pat", thread: str = "") -> tuple[str, str]:
    name = f"mail-{uuid.uuid4()}"
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, effective_date, read_state, "
        "external_ref, map_eligible) VALUES ('transcript', %s, %s, %s, 10, %s, 'read', %s, true) RETURNING id::text",
        (name, f"cmap/test/{name}", name, f"2026-03-{day:02}", thread or name),
    ).fetchone()[0]
    return source, _passage(db, source, f"{speaker}: {text}")


def _passage(db: Any, source: str, text: str) -> str:
    return db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count, passage_kind) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 20, 'rule') RETURNING id::text",
        (source, text),
    ).fetchone()[0]


def _copy(db: Any, source: str, chunk: str, day: int, quote: str = LINE) -> str:
    record = db.execute(
        "INSERT INTO cmap.decision_record (kind, title, summary, source_id, chunk_id, quote, confidence, "
        "decided_at, subject_text, decider_text, prompt_hash) "
        "VALUES ('decision', 't', 's', %s, %s, %s, 0.9, %s, '', '', 'old') RETURNING id::text",
        (source, chunk, quote, f"2026-03-{day:02}T17:00:00+00:00"),
    ).fetchone()[0]
    db.commit()
    return record


def _rule(db: Any, days: tuple[int, ...] = (1, 2, 3)) -> tuple[str, list[str]]:
    """One rule carried by a message on each of these days; its id and the sources."""
    carriers = [(*_message(db, day), day) for day in days]
    records = [_copy(db, *carrier) for carrier in carriers]
    dec.handle_decisions({"payload": {"standing_rule": {"records": records[:1]}}})
    [rule_id] = db.execute("SELECT id::text FROM cmap.standing_rule").fetchone()
    db.commit()
    return rule_id, [source for source, _, _ in carriers]


def _any_job() -> None:
    dec.handle_decisions({"payload": {"source_id": str(uuid.uuid4())}})


def _shown(db: Any) -> tuple[Any, ...]:
    row = db.execute(
        "SELECT source_id::text, (decided_at AT TIME ZONE 'UTC')::date::text, retracted_at IS NULL, embedding IS NOT NULL "
        "FROM cmap.decision_record WHERE kind = 'rule'"
    ).fetchone()
    db.commit()
    return row


def _listed(client: Any, user: str) -> dict[str, Any] | None:
    headers = {"x-brain-token": TEST_TOKEN, "x-user-id": user}
    rows = client.get("/decisions?kind=rule", headers=headers).json()["decisions"]
    assert len(rows) <= 1
    return rows[0] if rows else None


def test_approving_makes_one_rule_and_leaves_the_copies(models, db) -> None:
    rule_id, sources = _rule(db)
    assert _shown(db) == (sources[0], "2026-03-01", True, True)
    assert db.execute(
        "SELECT count(*) FROM cmap.decision_repeat WHERE rule_id = %s", (rule_id,)
    ).fetchone()[0] == 3
    assert db.execute(
        "SELECT count(*) FROM cmap.decision_record WHERE kind = 'decision' AND lifecycle_state = 'active' "
        "AND standing_rule_id IS NULL"
    ).fetchone()[0] == 3


@pytest.mark.parametrize("state", ["reverted", "superseded"])
def test_retired_rules_stop_matching_until_reactivated(models, db, state) -> None:
    rule_id, _ = _rule(db)
    db.execute("UPDATE cmap.decision_record SET lifecycle_state = %s WHERE kind = 'rule'", (state,))
    assert rules.rule_of("decision", LINE, NOTICE, rules.load(db)) is None
    db.execute("UPDATE cmap.decision_record SET lifecycle_state = 'active' WHERE kind = 'rule'")
    assert rules.rule_of("decision", LINE, NOTICE, rules.load(db)) == rule_id


def test_the_same_job_twice_makes_one_rule(models, db) -> None:
    rule_id, _ = _rule(db)
    record = db.execute("SELECT id::text FROM cmap.decision_record WHERE kind = 'decision'").fetchone()[0]
    db.commit()
    dec.handle_decisions({"payload": {"standing_rule": {"records": [record]}}})
    assert db.execute("SELECT id::text FROM cmap.standing_rule").fetchall() == [(rule_id,)]
    assert db.execute("SELECT count(*) FROM cmap.decision_record WHERE kind = 'rule'").fetchone()[0] == 1


SHORT = "A sample without the label is sent back to the factory"
LONG = f"{LINE}. {SHORT}"


def _held(db: Any) -> dict[str, list[str]]:
    held: dict[str, list[str]] = {}
    for words, quote in db.execute(
        "SELECT d.quote, p.quote FROM cmap.decision_repeat p JOIN cmap.decision_record d "
        "ON d.standing_rule_id = p.rule_id AND d.kind = 'rule' ORDER BY 1, 2"
    ).fetchall():
        held.setdefault(words, []).append(quote)
    db.commit()
    return held


@pytest.mark.parametrize("booked_twice", [False, True])
def test_a_notice_inside_the_wording_of_another_rule_gets_its_copies_back(models, db, booked_twice) -> None:
    """Live 2026-12-31: 1,767 copies stood under two rules, one showing the other's words."""
    text = f"Please note: {LONG}."
    short = _copy(db, *_message(db, 1, text), 1, SHORT)
    both = _message(db, 2, text)
    _copy(db, *both, 2, LINE)
    _copy(db, *both, 2, SHORT)
    long = _copy(db, *_message(db, 3, text), 3, LONG)

    dec.handle_decisions({"payload": {"standing_rule": {"records": [long]}}})
    assert list(_held(db)) == [SHORT]  # the only rule so far: it holds every copy
    if booked_twice:
        db.execute("INSERT INTO cmap.standing_rule DEFAULT VALUES")
        db.execute(
            "INSERT INTO cmap.standing_rule_text (words, rule_id) SELECT %s, id FROM cmap.standing_rule "
            "WHERE id NOT IN (SELECT rule_id FROM cmap.standing_rule_text)",
            (_folded(SHORT),),
        )
        db.commit()
    for _ in range(2):
        dec.handle_decisions({"payload": {"standing_rule": {"records": [short]}}})
        assert _held(db) == {LINE: [LINE, LONG], SHORT: [SHORT, SHORT]}
    assert db.execute("SELECT count(*) FROM cmap.standing_rule").fetchone()[0] == 2
    assert db.execute(
        "SELECT count(*) FROM cmap.decision_record WHERE kind = 'rule' AND embedding IS NOT NULL"
    ).fetchone()[0] == 2


def _items(*quotes: str) -> list[dict[str, Any]]:
    return [
        {"kind": "decision", "title": q, "summary": q, "quote": q, "confidence": 0.9}
        for q in quotes
    ]


@pytest.mark.parametrize("quotes", [(LINE, SHORT), (SHORT, LINE)])
def test_approval_splits_fresh_copies_without_stored_decisions(db, models, monkeypatch, quotes) -> None:
    long = _copy(db, *_message(db, 1, LONG), 1, LONG)
    short = _copy(db, *_message(db, 2, SHORT), 2, SHORT)
    first = rules.decide(db, [long])
    source, chunk = _message(db, 3, LONG)
    db.commit()
    monkeypatch.setattr(dec, "call_model", lambda *_: (_items(*quotes), "mock"))
    assert dec.extract_source(source)["repeated"] == 2
    assert db.execute(
        "SELECT quote FROM cmap.decision_record WHERE chunk_id = %s", (chunk,)
    ).fetchall() == []
    second = rules.decide(db, [short])
    assert dict(db.execute(
        "SELECT rule_id::text, quote FROM cmap.decision_repeat WHERE chunk_id = %s", (chunk,)
    ).fetchall()) == {first: LINE, second: SHORT}


@pytest.mark.parametrize("held, missing", [("first", SHORT), ("second", LINE)])
def test_offline_restore_other_notice(monkeypatch, held, missing) -> None:
    conn = Mock()
    texts = {_folded(LONG): "first", _folded(SHORT): "second"}
    monkeypatch.setattr(rules, "load", lambda _: texts)
    conn.execute.return_value.fetchall.side_effect = [
        [("chunk", LONG, {}, "source", None, None, None, [held], _items(LINE, SHORT))],
        [],
    ]
    save = Mock()
    monkeypatch.setattr(rules, "record_repeat", save)
    rules._restore_other_notices(conn)
    save.assert_called_once_with(conn, rules.rule_of("decision", missing, LONG, texts),
                                 "chunk", "source", missing, None, "date_only")


def test_offline_approval_during_extraction_updates_the_assignment(monkeypatch) -> None:
    conn = Mock()
    monkeypatch.setattr(dec, "get_pool", lambda: Mock(connection=lambda: nullcontext(conn)))
    src = dec.SourceInfo("source", None, None, None, "standard", False)
    monkeypatch.setattr(dec, "_load_source", lambda *_: src)
    chunk = dec.ChunkRow("chunk", LONG, {}, "rule")
    monkeypatch.setattr(dec, "eligible_chunks", lambda *_: [chunk])
    texts = {_folded(LONG): "first"}
    monkeypatch.setattr(rules, "load", lambda _: texts.copy())

    def answer(*args):
        texts[_folded(SHORT)] = "second"
        return _items(SHORT), "mock"

    monkeypatch.setattr(dec, "call_model", answer)
    save = Mock(return_value=0)
    monkeypatch.setattr(dec, "write_chunk", save)
    monkeypatch.setattr(dec, "_record_drops", Mock())
    assert dec.extract_source("source")["repeated"] == 1
    assert save.call_args.args[-1][0][0] == "second"
    conn.execute.assert_called_with("SELECT pg_advisory_xact_lock_shared(hashtext('cmap.standing_rule'))")


def test_two_approvals_wait_for_each_other(models, db) -> None:
    record = _copy(db, *_message(db, 1), 1)
    with psycopg.connect(get_settings().database_url) as other:
        rules.decide(other, [record])
        db.execute("SET LOCAL lock_timeout = '200ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            rules.decide(db, [record])
        db.rollback()


def test_a_new_copy_is_a_repeat_and_a_change_is_a_decision(models, db, monkeypatch) -> None:
    rule_id, _ = _rule(db)
    change = "Garden samples carry a blue label from May"
    source, chunk = _message(db, 9, f"{NOTICE}\n{'-' * 90}\n{change}.")
    db.commit()

    def reply(messages: Any, settings: Any, stage: str) -> dict[str, Any]:
        items = [
            {"kind": "decision", "title": q, "summary": q, "quote": q, "confidence": 0.9} for q in (LINE, change)
        ]
        return {"choices": [{"message": {"content": json.dumps({"decisions": items})}}]}

    monkeypatch.setattr(dec, "_post_chat", reply)
    stats = dec.extract_source(source)
    assert (stats["written"], stats["repeated"]) == (1, 1)
    for _ in range(2):  # reading the passage again changes nothing
        assert db.execute(
            "SELECT quote FROM cmap.decision_record WHERE chunk_id = %s", (chunk,)
        ).fetchall() == [(change,)]
        assert db.execute(
            "SELECT rule_id::text, (seen_at AT TIME ZONE 'UTC')::date::text FROM cmap.decision_repeat WHERE chunk_id = %s", (chunk,)
        ).fetchall() == [(rule_id, "2026-03-09")]
        db.execute("DELETE FROM cmap.extraction")
        db.commit()
        dec.extract_source(source)


@pytest.mark.parametrize("how", ["withdrawn", "deleted", "closed"])
def test_the_rule_moves_on_in_the_step_that_closes_its_message(models, db, how) -> None:
    _, sources = _rule(db)
    for gone, left in ((0, 1), (1, 2)):
        if how == "closed":
            _set_visibility(db, sources[gone], "restricted", [EMPLOYEE], "private", False)
        else:
            retract_or_delete_source_data(db, [sources[gone]], hard_delete=how == "deleted")
        db.commit()
        # The same words, so its search vector stays.
        assert _shown(db) == (sources[left], f"2026-03-0{left + 1}", True, True)
    if how == "closed":
        _set_visibility(db, sources[2], "restricted", [EMPLOYEE], "private", False)
    else:
        retract_or_delete_source_data(db, [sources[2]], hard_delete=how == "deleted")
    db.commit()
    row = _shown(db)
    assert row is None or row[2:] == (False, False)


@pytest.mark.parametrize("hard", [False, True])
@pytest.mark.parametrize("missed", ["locked", "out of time"])
def test_a_missed_move_leaves_no_words_and_the_next_job_makes_it(models, db, monkeypatch, hard, missed) -> None:
    rule_id, sources = _rule(db)
    with psycopg.connect(get_settings().database_url) as other:
        if missed == "locked":
            other.execute("SELECT 1 FROM cmap.standing_rule WHERE id = %s FOR KEY SHARE", (rule_id,))
        else:
            monkeypatch.setattr(rules, "settle", lambda conn: conn.execute("SELECT pg_sleep(1)"))
            monkeypatch.setattr(retract, "AT_ONCE_MS", 50)
        retract_or_delete_source_data(db, [sources[0]], hard_delete=hard)
        db.commit()
    row = _shown(db)
    assert row is None if hard else row[2:] == (False, False)
    monkeypatch.undo()
    monkeypatch.setattr(rules, "embed_texts", lambda texts, _: [[0.001] * 1024 for _ in texts])
    _any_job()
    assert _shown(db) == (sources[1], "2026-03-02", True, True)


def test_the_sender_of_an_approved_notice_is_no_decider(models, db, monkeypatch) -> None:
    _rule(db)
    source, chunk = _message(db, 9)
    db.commit()
    item = {"kind": "exception", "title": "t", "summary": "s", "quote": LINE, "confidence": 0.9, "decider": "Pat"}
    reply = {"choices": [{"message": {"content": json.dumps({"decisions": [item]})}}]}
    monkeypatch.setattr(dec, "_post_chat", lambda *_: reply)
    dec.extract_source(source)
    assert db.execute(
        "SELECT kind, decider_text FROM cmap.decision_record WHERE chunk_id = %s", (chunk,)
    ).fetchall() == [("exception", "")]


def test_a_rule_without_an_open_message_comes_back_with_the_next(models, db) -> None:
    rule_id, sources = _rule(db, (1,))
    retract_or_delete_source_data(db, sources)
    source, chunk = _message(db, 5)
    rules.record_repeat(db, rule_id, chunk, source, LINE, "2026-03-05T17:00:00+00:00", "date_only")
    db.commit()
    _any_job()
    assert _shown(db) == (source, "2026-03-05", True, True)


def test_a_passage_read_again_does_not_lose_the_rule(models, db) -> None:
    _, sources = _rule(db)
    db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (sources[0],))
    db.commit()
    assert _shown(db) is None  # it went with the passage it was quoted from
    _any_job()
    assert _shown(db) == (sources[1], "2026-03-02", True, True)


def test_a_limited_message_gives_others_neither_words_nor_count(models, db, client) -> None:
    _, sources = _rule(db)
    _set_visibility(db, sources[0], "restricted", [EMPLOYEE], "private", False)
    db.commit()
    member, admin = _listed(client, EMPLOYEE_AUTH_USER_ID), _listed(client, ADMIN_AUTH_USER_ID)
    assert member and admin
    assert (member["repeats"]["conversations"], member["repeats"]["first"][:10]) == (3, "2026-03-01")
    assert (admin["repeats"]["conversations"], admin["repeats"]["first"][:10]) == (2, "2026-03-02")
    assert admin["repeats"]["last"][:10] == "2026-03-03"
    assert admin["source_id"] == member["source_id"] == sources[1]
    # Even before the rule has moved on, a closed message shows nothing.
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted', allowed_employee_ids = '{}'")
    db.commit()
    assert _listed(client, ADMIN_AUTH_USER_ID) is None


def test_a_rule_is_not_counted_as_a_decision(models, db) -> None:
    _rule(db)
    db.execute("UPDATE cmap.decision_record SET decided_at = now() - interval '2 days'")
    db.execute("UPDATE cmap.decision_record SET standing_rule_id = (SELECT id FROM cmap.standing_rule) "
               "WHERE id = (SELECT id FROM cmap.decision_record WHERE kind = 'decision' ORDER BY id LIMIT 1)")
    db.commit()
    assert sum(c["population"] for c in exception_rollup(db, None)["cells"]) == 2


# ------------------------------------------------------------ proposing


def _many(db: Any, conversations: int, speakers: int, quote: str = LINE) -> list[str]:
    records = []
    for n in range(conversations):
        source, chunk = _message(db, 1 + n % 28, f"{quote}.", speaker=f"Person {'ABCDEFGHIJKLMNOPQRST'[n % speakers]}")
        records.append(_copy(db, source, chunk, 1 + n % 28, quote))
    return records


@pytest.mark.parametrize(
    ("conversations", "speakers", "found"), [(20, 12, 1), (19, 12, 0), (20, 11, 0)]
)
def test_only_many_speakers_in_many_conversations_are_proposed(db, conversations, speakers, found) -> None:
    _many(db, conversations, speakers)
    assert len(rules.propose(db)) == found
    assert db.execute("SELECT count(*) FROM cmap.standing_rule").fetchone()[0] == 0


def test_a_proposal_carries_no_words_and_ends_when_decided(models, db, client) -> None:
    records = _many(db, 20, 12)
    headers = {"x-brain-token": TEST_TOKEN}
    reply = client.get("/decisions/rule-proposals", headers=headers)
    [found] = reply.json()["proposals"]
    assert (found["conversations"], found["speakers"], found["near_rule"]) == (20, 12, None)
    assert found["example_record_id"] in records and "label" not in reply.text and "Person" not in reply.text
    assert client.get("/decisions/rule-proposals").status_code == 401
    staff = {**headers, "x-user-id": EMPLOYEE_AUTH_USER_ID}
    assert client.get("/decisions/rule-proposals", headers=staff).status_code == 403
    dec.handle_decisions({"payload": {"standing_rule": {"records": records[:1], "decline": True}}})
    assert rules.propose(db) == []
    assert db.execute("SELECT count(*) FROM cmap.standing_rule").fetchone()[0] == 0


def test_a_near_copy_names_its_rule_and_becomes_one_more_wording(models, db) -> None:
    rule_id, _ = _rule(db)
    longer = f"{LINE} on Monday"
    records = _many(db, 20, 12, longer)
    assert [f["near_rule"] for f in rules.propose(db)] == [rule_id]
    db.commit()
    dec.handle_decisions({"payload": {"standing_rule": {"records": records[:1], "rule": rule_id}}})
    assert rules.propose(db) == []
    assert db.execute("SELECT count(*) FROM cmap.standing_rule").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM cmap.decision_repeat").fetchone()[0] == 23


def test_words_of_a_limited_message_never_become_a_rule(db) -> None:
    source, chunk = _message(db, 1)
    record = _copy(db, source, chunk, 1)
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted'")
    db.commit()
    with pytest.raises(ValueError, match="everybody may open"):
        dec.handle_decisions({"payload": {"standing_rule": {"records": [record]}}})
    assert db.execute("SELECT count(*) FROM cmap.standing_rule_text").fetchone()[0] == 0


def test_a_failed_search_vector_is_made_by_the_next_job(models, db, monkeypatch) -> None:
    monkeypatch.setattr(rules, "embed_texts", Mock(side_effect=ValueError("down")))
    _rule(db)
    assert _shown(db)[2:] == (True, False)
    monkeypatch.setattr(rules, "embed_texts", lambda texts, _: [[0.001] * 1024 for _ in texts])
    _any_job()
    assert _shown(db)[2:] == (True, True)


# ------------------------------------------------------------ the old copies

RECORD = (
    "SELECT id::text, kind, title, summary, quote, source_id::text, chunk_id::text, decided_at, "
    "confidence, prompt_hash, created_at, lifecycle_state, superseded_by, standing_rule_id, "
    "retracted_at, embedding::text FROM cmap.decision_record WHERE kind <> 'rule' ORDER BY id"
)


def _clean(db: Any, **chosen: Any) -> None:
    dec.handle_decisions({"payload": {"standing_rule": chosen}})
    db.commit()


def _replaced(db: Any) -> set[str]:
    rows = db.execute(f"SELECT d.id::text FROM cmap.decision_record d WHERE {rules.REPLACED_SQL}").fetchall()
    db.commit()
    return {record_id for (record_id,) in rows}


def test_a_rule_replaces_its_copies_up_to_the_limit_and_gives_them_back(models, db, client, monkeypatch) -> None:
    rule_id, _ = _rule(db, (1, 2, 3, 4, 5))
    db.execute(
        "UPDATE cmap.decision_record SET embedding = %s::vector WHERE kind = 'decision'",
        (rules.vector_literal([0.001] * 1024),),
    )
    db.commit()
    before = db.execute(RECORD).fetchall()
    texts = db.execute("SELECT id, text FROM cmap.chunk ORDER BY id").fetchall()
    monkeypatch.setattr(rules, "CLEAN_PAGE", 2)

    _clean(db, replace=3)
    assert len(_replaced(db)) == 3
    _clean(db, replace=100)
    _clean(db, replace=100)
    assert len(_replaced(db)) == 5
    after = db.execute(RECORD).fetchall()
    assert [row[:11] for row in after] == [row[:11] for row in before]  # every word and source is kept
    assert {(row[11], str(row[13]), row[15]) for row in after} == {("superseded", rule_id, None)}
    assert db.execute("SELECT id, text FROM cmap.chunk ORDER BY id").fetchall() == texts
    db.commit()
    headers = {"x-brain-token": TEST_TOKEN, "x-user-id": ADMIN_AUTH_USER_ID}
    listed = client.get("/decisions", headers=headers).json()["decisions"]
    assert [(row["kind"], row["repeats"]["conversations"]) for row in listed] == [("rule", 5)]
    asked = client.get("/decisions?lifecycle_state=superseded", headers=headers).json()["decisions"]
    assert len(asked) == 5

    _clean(db, restore=True, rule=str(uuid.uuid4()))
    assert len(_replaced(db)) == 5
    _clean(db, restore=True)
    assert db.execute(RECORD).fetchall() == before


def test_admin_must_restore_a_replaced_copy_before_editing(models, db, client, admin_headers) -> None:
    _rule(db)
    _clean(db, replace=1)
    [record_id] = _replaced(db)
    path = f"/decisions/{record_id}"
    for state in ("active", "reverted"):
        response = client.patch(path, headers=admin_headers, json={"lifecycle_state": state})
        assert response.status_code == 409
    assert _replaced(db) == {record_id}

    _clean(db, restore=True)
    assert not _replaced(db)
    response = client.patch(path, headers=admin_headers, json={"lifecycle_state": "reverted"})
    assert response.status_code == 200


def test_only_an_untouched_copy_of_a_visible_rule_is_replaced(models, db) -> None:
    _, sources = _rule(db, (1, 2))
    plain = {r for (r,) in db.execute("SELECT id::text FROM cmap.decision_record WHERE kind = 'decision'").fetchall()}
    changed = f"From now on {LINE}"
    kept = [
        _copy(db, *_message(db, 3, changed), 3),
        _copy(db, *_message(db, 4, "The blue label is fine for this order"), 4, "The blue label is fine for this order"),
        *(_copy(db, *_message(db, day), day) for day in (5, 6, 7, 8, 9)),
    ]
    approval, by_hand, reverted, named, newer = kept[2:]
    for sql, record in (
        ("kind = 'approval'", approval),
        ("prompt_hash = ''", by_hand),
        ("lifecycle_state = 'reverted'", reverted),
        (f"lifecycle_state = 'superseded', superseded_by = '{named}'", newer),
    ):
        db.execute(f"UPDATE cmap.decision_record SET {sql} WHERE id = %s", (record,))
    db.commit()
    db.execute(
        "INSERT INTO cmap.decision_repeat (rule_id, chunk_id, source_id, quote) SELECT r.id, d.chunk_id, "
        "d.source_id, d.quote FROM cmap.decision_record d, cmap.standing_rule r WHERE d.kind <> 'rule' "
        "ON CONFLICT DO NOTHING"
    )
    db.execute("UPDATE cmap.decision_record SET retracted_at = now() WHERE kind = 'rule'")
    db.commit()
    _clean(db, replace=100)
    assert _replaced(db) == set()  # a rule nobody sees stands for nothing
    db.execute("UPDATE cmap.decision_record SET retracted_at = NULL WHERE kind = 'rule'")
    db.commit()
    _clean(db, replace=100)
    assert _replaced(db) == plain


def test_a_withdrawn_copy_comes_back_without_a_search_vector(models, db) -> None:
    _, sources = _rule(db)
    _clean(db, replace=100)
    retract_or_delete_source_data(db, [sources[1]])
    db.commit()
    _clean(db, restore=True)
    rows = db.execute(
        "SELECT source_id::text, lifecycle_state, retracted_at IS NULL, embedding IS NOT NULL "
        "FROM cmap.decision_record WHERE kind = 'decision'"
    ).fetchall()
    assert {row[0]: row[1:] for row in rows} == {
        source: ("active", source != sources[1], source != sources[1]) for source in sources
    }


def test_a_replaced_copy_follows_its_words_to_another_rule(models, db) -> None:
    short = _copy(db, *_message(db, 1, LONG), 1, SHORT)
    long = _copy(db, *_message(db, 2, LONG), 2, LONG)
    first = rules.decide(db, [long])
    db.commit()
    _clean(db, replace=100)
    assert _replaced(db) == {short, long}
    other = _copy(db, *_message(db, 3, SHORT), 3, SHORT)
    second = rules.decide(db, [other])
    db.commit()
    assert dict(
        db.execute("SELECT id::text, standing_rule_id::text FROM cmap.decision_record WHERE kind = 'decision'").fetchall()
    ) == {short: second, long: first, other: None}
