"""A report on a conversation that lost a message to Junk or Deleted Items waits (#1921).

It stays off view until the conversation is rebuilt, then loses only the lines that
rest on the deleted message and nothing that remains. Every line here is invented.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from brain.config import get_settings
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
        if "\nREMAINING LINES:\n<<<" in prompt:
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


def test_a_summary_that_rests_on_it_blanks(db: Any, store: None, judge: list[str]) -> None:
    key = _conversation(db, STAYS, ONLY)
    report = _report(db, STAYS, head=ONLY)
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"blank": 1}
    assert _shown(db, report) is None and _waiting(db) == 0


def test_an_unanswered_check_blanks(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise PrivateTalkError("no answer")

    monkeypatch.setattr(private_reports, "stage_chat", down)
    key = _conversation(db, STAYS, f"{ONLY} {uuid4()}")
    report = _report(db, STAYS)
    _junk(db, key, "1")
    _rebuild(db, key)
    assert _run(db) == {"blank": 1}
    assert _shown(db, report) is None


def test_no_replacement_stays_held(db: Any, store: None, judge: list[str]) -> None:
    key = _conversation(db, ONLY)
    report = _report(db, ONLY)
    _junk(db, key, "0")
    _rebuild(db, key)
    assert _shown(db, report) is None and _waiting(db) == 1 and _checks_queued(db) == 0
    # Another reason to run the check leaves it where it is, asking nothing.
    db.execute("INSERT INTO cmap.job (kind, payload) VALUES ('check_held_reports', '{}')")
    assert _run(db) == {"waiting": 1}
    assert _shown(db, report) is None and _waiting(db) == 1 and not judge


def test_a_rebuilt_version_deleted_from_again_waits_for_the_next(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, STAYS, ONLY, TOLD_TWICE)
    report = _report(db, STAYS, ONLY, TOLD_TWICE)
    _junk(db, key, "1")
    _rebuild(db, key)
    _junk(db, key, "2")
    assert _run(db) == {"waiting": 1}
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


def test_report_citing_an_earlier_version_is_checked_after_rebuild(
    db: Any, store: None, judge: list[str]
) -> None:
    key = _conversation(db, STAYS, ONLY)
    report = _report(db, STAYS, ONLY)
    old = _current(db, key)
    _mail(db, key, "2", TOLD_TWICE)
    _rebuild(db, key)
    assert _current(db, key) != old
    _junk(db, key, "1")
    assert _waiting(db) == 1
    _rebuild(db, key)
    assert _run(db) == {"cut": 1}
    text = _shown(db, report)
    assert text and STAYS in text and ONLY not in text


def test_mailbox_denial_after_deletion_drops_waiting_report(db: Any, store: None) -> None:
    key = _conversation(db, STAYS, ONLY)
    report = _report(db, STAYS)
    _junk(db, key, "1")
    assert _waiting(db) == 1
    mail_copies.record_failure(db, TENANT, BOX_A, kind="grant_lost", at=T0)
    assert _waiting(db) == 0 and _shown(db, report) is None


def test_only_conversation_sources_are_exempt_from_cleanup(db: Any, store: None) -> None:
    key = _conversation(db, STAYS, ONLY)
    conversation = _current(db, key)
    attachment = str(uuid4())
    _report(db, STAYS)
    mixed = _report(db, ONLY, others={ONLY: attachment})
    private_reports.hold_removed(db, [conversation])
    assert _waiting(db) == 2
    mail_copies.invalidate_reports(
        db, source_ids=[conversation, attachment], keep_held=[conversation]
    )
    assert _waiting(db) == 1
    assert not db.execute(
        "SELECT 1 FROM cmap.held_report WHERE community_id = %s", (mixed,)
    ).fetchone()


def test_number_only_cache_is_not_read_as_line_pairs(
    db: Any, store: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    report, lines = [str(uuid4())], [ONLY]
    legacy = [
        private_reports.PROMPT_PATH.read_text(encoding="utf-8"),
        private_reports._numbered(lines),
        private_reports._numbered(report),
    ]
    private_reports._cached(legacy, False, lambda: ([0], 0.0))
    monkeypatch.setattr(private_reports, "names", lambda *_: ([(0, 0)], 0.0))
    assert private_reports._asked(get_settings(), report, lines, False) == [(0, 0)]
