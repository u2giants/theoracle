"""A report on a conversation that lost a message to Junk or Deleted Items waits (#1921).

It stays off view until the conversation is rebuilt, then loses only the lines that
rest on the deleted message and nothing that remains. Every line here is invented.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from brain import visibility
from brain.intake import ingest, mail_copies, private_reports
from brain.intake.private_talk import PrivateTalkError
from tests.test_intake_screen import T0
from tests.test_mail_copies_b1 import BOX_A, BOX_B, EMP_A, EMP_B, TENANT

JUNK = {"folder": "junk_or_deleted"}
STAYS = "Order 4471 ships Friday."
ONLY = "The buyer refused the blue sample."
TOLD_TWICE = "The price is 12 dollars."
HEAD = "Order news."


@pytest.fixture()
def store(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    files: dict[str, bytes] = {}

    class Store:
        def upload(self, path: str, data: bytes, _type: str) -> None:
            files[path] = data

        def download(self, path: str) -> bytes:
            return files[path]

    monkeypatch.setattr(ingest.storage_mod, "get_storage", Store)
    db.execute("INSERT INTO cmap.worker_setting (id) VALUES (true) ON CONFLICT DO NOTHING")
    db.execute("UPDATE cmap.worker_setting SET private_talk_since = 'infinity' WHERE id")
    db.execute("DELETE FROM cmap.held_report")
    db.execute("DELETE FROM cmap.job WHERE kind = 'check_held_reports'")
    db.commit()


@pytest.fixture()
def judge(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A model that knows the invented facts; the questions it was sent."""
    prompts: list[str] = []

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        prompts.append(prompt)
        if "\nREPORT LINE:\n<<<" in prompt and "\nREMAINING LINES:\n<<<" not in prompt:
            removed = prompt.split("\nDELETED LINES:\n<<<\n")[1].split("\n>>>")[0]
            line = prompt.split("\nREPORT LINE:\n<<<\n")[1].split("\n>>>")[0]
            reply = {"tells": any(f in removed and f in line for f in (ONLY, TOLD_TWICE))}
        elif "\nREMAINING LINES:\n<<<" in prompt:
            line = prompt.split("\nREPORT LINE:\n<<<\n")[1].split("\n>>>")[0]
            rest = prompt.split("\nREMAINING LINES:\n<<<\n")[1].split("\n>>>")[0]
            facts = [f for f in (ONLY, TOLD_TWICE) if f in line]
            reply: dict[str, Any] = {"said": all(f in rest for f in facts), "quote": facts[0]}
        else:
            removed = prompt.split("\nDELETED LINES:\n<<<\n")[1].split("\n>>>")[0]
            shown = prompt.split("\nREPORT LINES:\n<<<\n")[1].split("\n>>>")[0]
            found = []
            for number, fact in enumerate(removed.split("\n"), 1):
                for line in shown.split("\n"):
                    for told in (ONLY, TOLD_TWICE):
                        if told in fact and told in line:
                            at = int(line[1:].split("]")[0])
                            found.append(
                                {"line": at, "removed": number, "deleted": told, "repeats": told}
                            )
            reply = {"found": found}
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(private_reports, "stage_chat", chat)
    return prompts


def _mail(db: Any, key: str, pid: str, body: str, box: str = BOX_A, emp: str = EMP_A) -> None:
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=box,
        provider_id=f"{key}-{pid}-{box}",
        internet_id=f"<{key}-{pid}@example.test>",
        thread_key=key,
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text=body,
        folder_id="inbox",
        allowed_employee_ids=[emp],
        observed_at=T0,
    )


def _conversation(db: Any, *bodies: str) -> str:
    key = f"removed-{uuid4()}"
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
        "VALUES ('email', %s, 't', 'kept')",
        (key,),
    )
    for n, body in enumerate(bodies):
        _mail(db, key, str(n), body)
    ingest.ingest_thread(db, "email", key, "t", T0)
    db.commit()
    return key


def _current(db: Any, key: str) -> str:
    return db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
    ).fetchone()[0]


def _report(db: Any, *lines: str, others: dict[str, str] | None = None, head: str = HEAD) -> str:
    """A topic report citing the current version; ``others`` adds a source to a line."""
    source = others or {}
    first = db.execute(
        "SELECT source_id::text FROM cmap.intake_thread ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()[0]
    findings = [
        {"text": line, "source_ids": [first] + ([source[line]] if line in source else [])}
        for line in lines
    ]
    text = f"# Orders\n\n{head}\n\n## Findings\n" + "\n".join(f"- {line}" for line in lines)
    row = db.execute(
        "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (0, 'Orders', %s, %s::jsonb, '{}', 1, md5(%s), %s::uuid[]) RETURNING id::text",
        (text, json.dumps(findings), text, [first, *source.values()]),
    ).fetchone()[0]
    db.commit()
    return row


def _junk(db: Any, key: str, pid: str, box: str = BOX_A, reason: str = "folder_removal") -> None:
    mail_copies.remove_occurrence(
        db,
        TENANT,
        box,
        f"{key}-{pid}-{box}",
        reason=reason,
        evidence=JUNK if reason == "folder_removal" else {"probe": 403},
    )
    db.commit()


def _rebuild(db: Any, key: str) -> None:
    ingest.ingest_thread(db, "email", key, "t", T0)
    db.commit()


def _run(db: Any) -> dict[str, int]:
    job = db.execute(
        "SELECT id::text FROM cmap.job WHERE kind = 'check_held_reports' AND state = 'queued'"
    ).fetchone()[0]
    db.commit()
    private_reports.handle_check_held_reports({"id": job})
    out = db.execute("SELECT payload->'report' FROM cmap.job WHERE id = %s", (job,)).fetchone()[0]
    db.execute("DELETE FROM cmap.job WHERE id = %s", (job,))
    db.commit()
    return out


def _shown(db: Any, report: str) -> str | None:
    return db.execute(
        "SELECT report_md FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()[0]


def _waiting(db: Any) -> int:
    return db.execute("SELECT count(*) FROM cmap.held_report").fetchone()[0]


def _checks_queued(db: Any) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'check_held_reports' AND state = 'queued'"
    ).fetchone()[0]


def test_only_what_rested_on_the_deleted_message_is_left_out(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, STAYS, f"{ONLY}\n{TOLD_TWICE}", f"As agreed: {TOLD_TWICE}")
    old = _current(db, key)
    report = _report(db, STAYS, ONLY, TOLD_TWICE)

    _junk(db, key, "1")
    assert _shown(db, report) is None and _waiting(db) == 1
    assert _checks_queued(db) == 0 and not judge

    _rebuild(db, key)
    assert _checks_queued(db) == 1 and _shown(db, report) is None
    assert _run(db) == {"cut": 1}
    text = _shown(db, report)
    assert text is not None and STAYS in text and TOLD_TWICE in text and ONLY not in text
    cited = db.execute(
        "SELECT source_ids::text[] FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()[0]
    assert cited == [_current(db, key)] and old not in cited and _waiting(db) == 0


def test_a_fact_another_cited_source_says_stays(
    db: Any, store: None, judge: list[str]
) -> None:
    other = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, map_eligible, "
        "visibility_scope) VALUES ('text', 'o', %s, md5(random()::text), 1, true, 'workspace') "
        "RETURNING id::text",
        (f"test/{uuid4()}",),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, token_count, text) "
        "VALUES (%s, 0, '{}', 1, %s)",
        (other, ONLY),
    )
    key = _conversation(db, STAYS, ONLY)
    report = _report(db, STAYS, ONLY, others={ONLY: other})
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"kept": 1}
    assert ONLY in str(_shown(db, report))


def _naming(monkeypatch: pytest.MonkeyPatch, quote: str, repeats: str) -> list[str]:
    """A first answer that names the line holding ``repeats``; every later one says no."""
    prompts: list[str] = []

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        prompts.append(prompt)
        reply: dict[str, Any] = {"said": False} if "REMAINING LINES:\n<<<" in prompt else {}
        if "\nREPORT LINES:\n<<<" in prompt:
            removed = prompt.split("\nDELETED LINES:\n<<<\n")[1].split("\n>>>")[0].split("\n")
            shown = prompt.split("\nREPORT LINES:\n<<<\n")[1].split("\n>>>")[0].split("\n")
            at = [int(line[1:].split("]")[0]) for line in shown if repeats in line]
            number = [n for n, line in enumerate(removed, 1) if quote in line]
            reply = {
                "found": [
                    {"line": a, "removed": number[0], "deleted": quote, "repeats": repeats}
                    for a in at
                    if number
                ]
            }
        elif "REPORT LINE:\n<<<" in prompt and not reply:
            reply = {"tells": False}
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(private_reports, "stage_chat", chat)
    return prompts


def test_a_line_named_only_for_shared_words_stays(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = "Photos need measuring proof."
    prompts = _naming(monkeypatch, "You need pics?", "Photos need")
    key = _conversation(db, STAYS, "You need pics?")
    report = _report(db, STAYS, line)
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"kept": 1}
    assert line in str(_shown(db, report))
    assert not any("REMAINING LINES:\n<<<" in p for p in prompts)


def test_a_long_deleted_sentence_word_for_word_needs_no_second_look(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _naming(monkeypatch, ONLY, ONLY)
    key = _conversation(db, STAYS, ONLY)
    report = _report(db, STAYS, ONLY)
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"cut": 1}
    assert ONLY not in str(_shown(db, report))


def test_a_summary_that_rests_on_it_blanks(
    db: Any, store: None, judge: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    key = _conversation(db, STAYS, ONLY)
    report = _report(db, STAYS, head=ONLY)
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"blank": 1}
    assert _shown(db, report) is None and _waiting(db) == 0
    assert f"{report} stays blank: title" in caplog.text


def test_an_unanswered_check_waits_and_is_asked_again(
    db: Any, store: None, judge: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    known = private_reports.stage_chat

    def down(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise PrivateTalkError("no answer")

    monkeypatch.setattr(private_reports, "stage_chat", down)
    key = _conversation(db, STAYS, f"{ONLY} {uuid4()}")
    report = _report(db, STAYS)
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"waiting_answer": 1}
    assert _shown(db, report) is None and _waiting(db) == 1
    monkeypatch.setattr(private_reports, "stage_chat", known)
    db.execute("INSERT INTO cmap.job (kind, payload) VALUES ('check_held_reports', '{}')")
    assert _run(db) == {"kept": 1}
    assert STAYS in str(_shown(db, report))


def test_no_money_after_a_deletion_waits(
    db: Any, store: None, judge: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(private_reports, "_money_left", lambda *_: False)
    key = _conversation(db, f"{ONLY} {uuid4()}")
    other = _other_source(db, STAYS)
    report = _report(db, STAYS, others={STAYS: other})

    _junk(db, key, "0")

    assert _run(db) == {"waiting_money": 1}
    assert _shown(db, report) is None and _waiting(db) == 1 and not judge


@pytest.mark.parametrize("unreadable,outcome", [(1, "cut"), (2, "blank")])
def test_a_reply_that_cannot_be_read_is_asked_for_once_more(
    db: Any,
    store: None,
    judge: list[str],
    monkeypatch: pytest.MonkeyPatch,
    unreadable: int,
    outcome: str,
) -> None:
    known = private_reports.stage_chat
    bad = [unreadable]

    def first(*a: Any, **k: Any) -> dict[str, Any]:
        if "\nREPORT LINES:\n<<<" in a[1][0]["content"] and bad[0]:
            bad[0] -= 1
            return {"choices": [{"message": {"content": "not json"}}]}
        return known(*a, **k)

    monkeypatch.setattr(private_reports, "stage_chat", first)
    monkeypatch.setattr(private_reports, "PIECE_THREADS", 1)
    key = _conversation(db, f"{ONLY} {uuid4()}")
    other = _other_source(db, STAYS)
    _report(db, STAYS, ONLY, others={STAYS: other})

    _junk(db, key, "0")

    assert _run(db) == {outcome: 1}
    assert bad == [0]


def _other_source(db: Any, said: str) -> str:
    """A source of its own that says ``said``."""
    other = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, map_eligible, "
        "visibility_scope) VALUES ('text', 'o', %s, md5(random()::text), 1, true, 'workspace') "
        "RETURNING id::text",
        (f"other/{uuid4()}",),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) VALUES (%s, 0, '{}', %s, 1)",
        (other, said),
    )
    db.commit()
    return other


def _cited(db: Any, report: str) -> list[str]:
    return db.execute(
        "SELECT source_ids::text[] FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()[0]


def test_a_conversation_with_nothing_left_is_asked_about_at_once(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, f"{ONLY}\n{TOLD_TWICE}")
    gone = _current(db, key)
    other = _other_source(db, TOLD_TWICE)
    report = _report(db, STAYS, ONLY, TOLD_TWICE, others={STAYS: other, TOLD_TWICE: other})
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, source_ids) "
        "VALUES ('Who ships?', 'Orders', '{}', 'open', %s::uuid[])",
        ([gone, other],),
    )

    _junk(db, key, "0")

    assert _shown(db, report) is None and _checks_queued(db) == 1
    assert _run(db) == {"cut": 1}
    text = str(_shown(db, report))
    assert STAYS in text and TOLD_TWICE in text and ONLY not in text
    assert set(_cited(db, report)) == {other} and _waiting(db) == 0
    findings, rewrite = db.execute(
        "SELECT findings, rewrite_sources::text[] FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()
    assert {f["text"] for f in findings} == {STAYS, TOLD_TWICE}
    assert all(f["source_ids"] == [other] for f in findings)
    assert gone in rewrite  # erasing it later still finds the report
    assert db.execute(
        "SELECT source_ids::text[] FROM cmap.open_question WHERE question = 'Who ships?'"
    ).fetchone()[0] == [other]


def test_a_line_only_the_emptied_conversation_backs_goes_whatever_the_model_says(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(private_reports, "_judged", lambda *_a: [])
    key = _conversation(db, ONLY)
    other = _other_source(db, STAYS)
    report = _report(db, STAYS, ONLY, others={STAYS: other})
    db.execute(
        "UPDATE cmap.community SET findings = jsonb_set(findings, '{0,source_ids}', "
        "jsonb_build_array(%s::text)) WHERE id = %s",
        (other, report),
    )
    db.commit()

    _junk(db, key, "0")

    assert _run(db) == {"cut": 1}
    text = str(_shown(db, report))
    assert STAYS in text and ONLY not in text


def test_a_report_on_nothing_but_the_emptied_conversation_stays_blank_unasked(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, ONLY)
    report = _report(db, ONLY)

    _junk(db, key, "0")

    assert _run(db) == {"blank": 1}
    assert _shown(db, report) is None and _waiting(db) == 0 and not judge


@pytest.mark.parametrize("rebuilt_between", [False, True])
def test_every_message_deleted_one_after_the_other_ends_the_same_way(
    db: Any, store: None, judge: list[str], rebuilt_between: bool
) -> None:
    key = _conversation(db, ONLY, TOLD_TWICE)
    other = _other_source(db, STAYS)
    report = _report(db, STAYS, ONLY, TOLD_TWICE, others={STAYS: other})

    _junk(db, key, "0")
    if rebuilt_between:
        _rebuild(db, key)
    else:
        db.execute("INSERT INTO cmap.job (kind, payload) VALUES ('check_held_reports', '{}')")
        assert _run(db) == {"waiting_rebuild": 1}
    _junk(db, key, "1")

    assert _run(db) == {"cut": 1}
    text = str(_shown(db, report))
    assert STAYS in text and ONLY not in text and TOLD_TWICE not in text
    assert set(_cited(db, report)) == {other}


def test_a_report_also_waiting_for_a_rebuild_still_waits_for_that_one(
    db: Any, store: None, judge: list[str]
) -> None:
    emptied = _conversation(db, ONLY)
    kept = _conversation(db, STAYS, TOLD_TWICE)
    second = _current(db, kept)
    report = _report(db, STAYS, ONLY, TOLD_TWICE)
    db.execute(
        "UPDATE cmap.community SET source_ids = %s::uuid[] WHERE id = %s",
        ([_current(db, emptied), second], report),
    )
    db.commit()
    _junk(db, kept, "1")

    _junk(db, emptied, "0")

    assert _run(db) == {"waiting_rebuild": 1}
    assert _shown(db, report) is None and not judge
    _rebuild(db, kept)
    assert _run(db) == {"cut": 1}
    text = str(_shown(db, report))
    assert STAYS in text and ONLY not in text and TOLD_TWICE not in text
    assert _cited(db, report) == [_current(db, kept)]


def test_a_rebuilt_version_deleted_from_again_waits_for_the_next(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, STAYS, ONLY, TOLD_TWICE)
    report = _report(db, STAYS, ONLY, TOLD_TWICE)
    _junk(db, key, "1")
    _rebuild(db, key)
    _junk(db, key, "2")
    assert _run(db) == {"waiting_rebuild": 1}
    assert _shown(db, report) is None and not judge

    _rebuild(db, key)
    assert _run(db) == {"cut": 1}
    text = str(_shown(db, report))
    assert STAYS in text and ONLY not in text and TOLD_TWICE not in text


def test_a_deletion_while_the_model_answers_keeps_it_held(
    db: Any, store: None, judge: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _conversation(db, STAYS, ONLY, TOLD_TWICE)
    report = _report(db, STAYS, ONLY)
    _junk(db, key, "1")
    _rebuild(db, key)
    known = private_reports.stage_chat

    def meanwhile(*a: Any, **k: Any) -> dict[str, Any]:
        _junk(db, key, "2")
        return known(*a, **k)

    monkeypatch.setattr(private_reports, "stage_chat", meanwhile)
    monkeypatch.setattr(private_reports, "PIECE_THREADS", 1)
    assert _run(db) == {"again": 1}
    assert _shown(db, report) is None and _waiting(db) == 1


@pytest.mark.parametrize("reason", ["permission_loss", "mandatory_erasure"])
@pytest.mark.parametrize("after_junk", [False, True])
def test_lost_access_and_erasure_never_wait(
    db: Any, store: None, judge: list[str], reason: str, after_junk: bool
) -> None:
    key = _conversation(db, STAYS, ONLY)
    _mail(db, key, "1", ONLY, BOX_B, EMP_B)
    db.commit()
    report = _report(db, STAYS)
    if after_junk:
        _junk(db, key, "0")
    else:
        _junk(db, key, "1")  # another copy is left: nothing is withdrawn
        assert _shown(db, report) is not None
    _junk(db, key, "1", BOX_B, reason)
    assert _shown(db, report) is None
    # After a deletion, losing one of two copies withdraws nothing more.
    if not after_junk or reason == "mandatory_erasure":
        assert _waiting(db) == 0


def _attach(db: Any, *keys: str) -> str:
    """One file the first message of each conversation carries."""
    file_id = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, "
        "origin, provider_item_type) VALUES ('pdf', 'attachment', 'a.pdf', %s, %s, 1, 'email', "
        "'attachment') RETURNING id::text",
        (f"test/{uuid4()}", str(uuid4())),
    ).fetchone()[0]
    for key in keys:
        db.execute(
            "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, parent_type, "
            "parent_id, surface) SELECT %s::uuid, 'email', 'graph', 'message', external_id, "
            "'email_attachment' FROM cmap.intake_item WHERE thread_key = %s "
            "ORDER BY external_id LIMIT 1",
            (file_id, key),
        )
    db.commit()
    return file_id


def _file_report(db: Any, file_id: str) -> str:
    """A topic report that cites only the file."""
    row = db.execute(
        "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (0, 'Sheet', %s, '[]'::jsonb, '{}', 1, 'h', %s::uuid[]) RETURNING id::text",
        (STAYS, [file_id]),
    ).fetchone()[0]
    db.commit()
    return row


def test_a_file_another_message_still_carries_keeps_its_reports(
    db: Any, store: None, judge: list[str]
) -> None:
    gone, kept = _conversation(db, ONLY), _conversation(db, STAYS)
    report = _file_report(db, _attach(db, gone, kept))
    _junk(db, gone, "0")
    assert _shown(db, report) == STAYS


def _also_junked(db: Any, key: str) -> None:
    _junk(db, key, "0")


def _closed_as_private(db: Any, key: str) -> None:
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false "
        "WHERE id = %s",
        (_current(db, key),),
    )
    db.commit()


def _access_lost(db: Any, key: str) -> None:
    db.execute(
        "UPDATE cmap.mail_occurrence SET removed_at = now(), removal_reason = 'permission_loss' "
        "WHERE provider_id LIKE %s",
        (f"{key}-%",),
    )
    db.commit()


@pytest.mark.parametrize("before", [_also_junked, _closed_as_private, _access_lost])
def test_a_file_whose_other_message_is_not_live_blanks_as_before(
    db: Any, store: None, judge: list[str], before: Any
) -> None:
    gone, other = _conversation(db, ONLY), _conversation(db, STAYS)
    file_id = _attach(db, gone, other)
    before(db, other)
    report = _file_report(db, file_id)
    _junk(db, gone, "0")
    assert _shown(db, report) is None


def test_a_file_only_the_deleted_message_carries_blanks_as_before(
    db: Any, store: None, judge: list[str]
) -> None:
    gone = _conversation(db, ONLY)
    report = _file_report(db, _attach(db, gone))
    _junk(db, gone, "0")
    assert _shown(db, report) is None


def test_a_shared_file_narrowed_afterwards_still_blanks(
    db: Any, store: None, judge: list[str]
) -> None:
    gone, kept = _conversation(db, ONLY), _conversation(db, STAYS)
    file_id = _attach(db, gone, kept)
    report = _file_report(db, file_id)
    _junk(db, gone, "0")
    visibility.close_private_paper(db, file_id)
    db.commit()
    assert _shown(db, report) is None


@pytest.mark.parametrize("reason", ["permission_loss", "mandatory_erasure"])
def test_lost_access_and_erasure_still_blank_a_shared_file(
    db: Any, store: None, judge: list[str], reason: str
) -> None:
    gone, kept = _conversation(db, ONLY), _conversation(db, STAYS)
    report = _file_report(db, _attach(db, gone, kept))
    _junk(db, gone, "0", reason=reason)
    assert _shown(db, report) is None


def test_a_report_citing_an_earlier_version_returns_after_rebuild(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, STAYS, ONLY)
    first = _current(db, key)
    report = _report(db, STAYS, ONLY)
    _mail(db, key, "2", TOLD_TWICE)
    _rebuild(db, key)
    assert _current(db, key) != first
    _junk(db, key, "1")
    assert _waiting(db) == 1
    _rebuild(db, key)
    assert _run(db) == {"cut": 1}
    text = _shown(db, report)
    assert text is not None and STAYS in text and ONLY not in text


def test_a_held_report_also_citing_a_withdrawn_attachment_is_discarded(
    db: Any, store: None
) -> None:
    key = _conversation(db, ONLY, STAYS)
    attachment = _attach(db, key)
    report = _report(db, STAYS, ONLY, others={ONLY: attachment})
    _junk(db, key, "0")
    assert _shown(db, report) is None and _waiting(db) == 0


def test_mailbox_denial_discards_a_report_waiting_on_an_earlier_deletion(
    db: Any, store: None
) -> None:
    key = _conversation(db, ONLY, STAYS)
    report = _report(db, STAYS)
    _junk(db, key, "0")
    assert _waiting(db) == 1
    mail_copies.record_failure(db, TENANT, BOX_A, kind="grant_lost", at=T0)
    assert _shown(db, report) is None and _waiting(db) == 0


@pytest.mark.parametrize("money,queued", [(True, 1), (False, 0)])
def test_the_full_build_queues_one_check_for_waiting_reports(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch, money: bool, queued: int
) -> None:
    jobs = "SELECT count(*) FROM cmap.job WHERE kind = 'check_held_reports' AND state = 'queued'"
    private_reports.queue_nightly(db)
    assert db.execute(jobs).fetchone() == (0,)  # nothing waits

    key = _conversation(db, f"{ONLY} {uuid4()}")
    other = _other_source(db, STAYS)
    _report(db, STAYS, others={STAYS: other})
    _junk(db, key, "0")
    db.execute("DELETE FROM cmap.job WHERE kind = 'check_held_reports'")
    monkeypatch.setattr(private_reports, "_money_left", lambda *_: money)

    private_reports.queue_nightly(db)
    private_reports.queue_nightly(db)

    assert db.execute(jobs).fetchone() == (queued,)


@pytest.mark.parametrize("delay,jobs", [("5 minutes", 1), ("20 days", 2)])
def test_only_a_job_that_runs_soon_stands_for_a_new_check(
    db: Any, store: None, delay: str, jobs: int
) -> None:
    db.execute(
        "INSERT INTO cmap.job (kind, payload, run_after) "
        "VALUES ('check_held_reports', '{}', now() + %s::interval)",
        (delay,),
    )

    private_reports._queue(db)

    count = "SELECT count(*) FROM cmap.job WHERE kind = 'check_held_reports' AND state = 'queued'"
    assert db.execute(count).fetchone() == (jobs,)


def test_a_confirmation_that_fails_waits_instead_of_cutting(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _naming(monkeypatch, "refused", "refused")
    named = private_reports.stage_chat

    def down(*a: Any, **k: Any) -> dict[str, Any]:
        prompt = a[1][0]["content"]
        if "\nREPORT LINE:\n<<<" in prompt and "\nREMAINING LINES:\n<<<" not in prompt:
            raise PrivateTalkError("no answer")
        return named(*a, **k)

    monkeypatch.setattr(private_reports, "stage_chat", down)
    key = _conversation(db, "The buyer refused the blue sample on Monday.")
    other = _other_source(db, STAYS)
    report = _report(db, STAYS, "Blue sample refused.", others={STAYS: other})

    _junk(db, key, "0")

    assert _run(db) == {"waiting_answer": 1}
    assert _shown(db, report) is None and _waiting(db) == 1
