"""Held email copies: the comparison and the release on fresh proof (#2271)."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from conftest import fake_embeddings

from brain import storage as storage_mod
from brain.chain import run_ensure_chain
from brain.config import get_settings
from brain.db import run_sql
from brain.intake import collect, held_copies, ingest, mail_copies
from brain.intake.private_talk import Cut
from brain.intake.retract import queue_thread_reassembly
from brain.migrate import SQL_DIR
from brain.read.pipeline import handle_read_source

T0 = datetime(2026, 12, 1, tzinfo=UTC)
PRIVATE = ("Priya", "zebra", "example.test", "box-", "secret-host", "Subjectline")


@pytest.mark.parametrize(
    ("a", "b", "kind"),
    [
        ("a b", "a b\r\n", "same"),
        ("a  b", "a b", "spacing"),
        ("see https://x.co/1 ok", "see <https://y.co/2?z> ok", "links"),
        ("see HTTPS://x.co/1 ok", "see <https://y.co/2?z> ok", "links"),
        ("Hi, Bo", "hi Bo.", "punctuation"),
        ("ok thanks", "ok thanks From: x", "more_after"),
        ("ok thanks", "Caution: ok thanks", "more_before"),
        ("ok thanks", "Caution: ok thanks. Bye", "more_around"),
        ("pay 100 now", "pay 900 now", "words_60"),
        ("pay 100", "pay 1000", "words_50"),
        ("", "x", "one_empty"),
    ],
)
def test_the_mildest_difference_is_named(a: str, b: str, kind: str) -> None:
    assert held_copies.compare(a, b) == held_copies.compare(b, a) == kind


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("see <https://t1.co/abc> now", "see  <HTTP://t2.co/xyz?u=9>\r\nnow", True),
        ("see <https://t.co/a>now", "see <https://t.co/b>never", False),
        ("see https://t.co/a", "see", False),
        (f"use {mail_copies.PASSWORD_REMOVED} now", "use https://t.co/a now", False),
        (f"use {mail_copies.PASSWORD_REMOVED} now", "use Blue42x now", True),
        ("pay 100", "pay 900", False),
        ("Pay", "pay", False),
    ],
)
def test_only_a_link_address_may_differ(a: str, b: str, same: bool) -> None:
    assert mail_copies.same_text(a, b) is mail_copies.same_text(b, a) is same


REMOVED = mail_copies.PASSWORD_REMOVED


@pytest.mark.parametrize(
    ("a", "b", "other"),
    [
        # Only the recipient's own part differs.
        ("https://t1.co/ls/click?upn=a1", "https://t2.co/ls/click?upn=b2", False),
        ("https://x.co/unsubscribe/a1", "https://x.co/unsubscribe/b2", False),
        ("https://x.co/invoice/12?token=a", "https://x.co/invoice/12?token=b", False),
        (
            "https://n1.safe.co/?url=https%3A%2F%2Fx.co%2Finvoice%2F12&data=a",
            "https://n2.safe.co/?url=https%3A%2F%2Fx.co%2Finvoice%2F12&data=b",
            False,
        ),
        ("see https://x.co/invoice/12.", "see https://x.co/invoice/12", False),
        # Another invoice, payment page or document.
        ("https://x.co/invoice/12", "https://x.co/invoice/13", True),
        ("https://x.co/invoice?id=12", "https://x.co/invoice?id=13", True),
        ("https://x.co/click?id=12", "https://x.co/click?id=13", False),
        (
            "https://n.safe.co/?url=https%3A%2F%2Fx.co%2Finvoice%2F12",
            "https://n.safe.co/?url=https%3A%2F%2Fy.co%2Finvoice%2F12",
            True,
        ),
        ("https://x.co/view?invoice_id=12&u=a", "https://x.co/view?invoice_id=13&u=a", True),
        ("https://x.co/pay/a1", "https://x.co/pay/b2", True),
        ("https://x.co/docs/a1/edit", "https://x.co/docs/b2/edit", True),
        (
            "https://n.safe.co/?url=https%3A%2F%2Fx.co%2Finvoice%2F12",
            "https://n.safe.co/?url=https%3A%2F%2Fx.co%2Finvoice%2F13",
            True,
        ),
        # A removed password does not hide it.
        (f"{REMOVED} https://x.co/pay/1", "Blue42x https://x.co/pay/2", True),
        ("https://x.co/pay/1", "none", False),
        ("http://[bad/pay/1", "http://[bad/pay/2", False),
    ],
)
def test_a_link_to_another_document_is_told_from_a_tracking_link(
    a: str, b: str, other: bool
) -> None:
    assert mail_copies.other_document(a, b) is mail_copies.other_document(b, a) is other


@pytest.mark.parametrize(
    "stored", ["zebra <HTTPS://t1.co/a>", f"{REMOVED} <https://t1.co/a>"]
)
def test_neither_capitals_nor_a_removed_password_hide_another_site(
    db: Any, boxes: dict[str, Any], stored: str
) -> None:
    same, other = _held(db, "same", ["a", "b"]), _held(db, "other", ["a", "othersite"])
    db.execute(
        "UPDATE cmap.intake_item SET raw = jsonb_set(raw, '{uniqueBody,content}', %s::jsonb)",
        (json.dumps(stored),),
    )
    db.commit()
    _run(act=True, ids=[same, other])
    saved = _saved(db)
    assert saved["released"] == [same]
    assert saved["held"] == {other: ["links_other_site"]}


def test_an_email_whose_copies_open_different_invoices_stays_held(
    db: Any, boxes: dict[str, Any]
) -> None:
    item = _held(db, "bill", ["a", "billed"])
    db.execute(
        "UPDATE cmap.intake_item SET raw = jsonb_set(raw, '{uniqueBody,content}', "
        "'\"zebra <https://t1.co/invoice/1>\"') WHERE id = %s",
        (item,),
    )
    db.commit()
    _run(act=True, ids=[item])
    assert "links_other_document" in _saved(db)["held"][item]
    assert _still_held(db) == {item}


def _copy(db: Any, name: str, box: str, text: str, history: str | None = None) -> str:
    raw: dict[str, Any] = {"id": f"{name}-{box}", "uniqueBody": {"content": text}}
    if history is not None:
        raw["body"] = {"contentType": "text", "content": history}
    return str(
        mail_copies.record_occurrence(
            db,
            tenant_id="tenant-test",
            mailbox=f"box-{box}@example.test",
            provider_id=f"{name}-{box}",
            internet_id=f"<{name}@example.test>",
            thread_key=name,
            sender="Priya@example.test",
            subject="Subjectline",
            sent_at=T0,
            body_text=text,
            folder_id="inbox",
            allowed_employee_ids=[],
            observed_at=T0,
            raw=raw,
        )
    )


def test_mail_copy_revisions_keep_only_accepted_screened_changes(db: Any) -> None:
    db.execute("TRUNCATE cmap.mail_occurrence, cmap.intake_item, cmap.intake_thread CASCADE")
    item = _copy(db, "m", "a", "zebra")
    _copy(db, "m", "a", "zebra", "zebra and all")
    fuller = "zebra and all PO-98441202 password: synthetic,part;tail"
    _copy(db, "m", "a", fuller)
    _copy(db, "m", "a", fuller)
    _copy(db, "m", "b", "contradiction")
    rows = db.execute(
        "SELECT revision_no, body_text, raw, redacted_credential_spans "
        "FROM cmap.intake_item_revision WHERE intake_item_id = %s ORDER BY revision_no",
        (item,),
    ).fetchall()
    assert [row[:2] for row in rows] == [
        (1, "zebra"),
        (2, "zebra"),
        (3, "zebra and all PO-98441202 [credential redacted]"),
    ]
    assert "body" not in rows[0][2]
    assert rows[1][2]["body"]["content"] == "zebra and all"
    assert rows[2][3] == 2 and "tail" not in repr(rows)


@pytest.mark.parametrize(
    ("first", "second", "held"),
    [
        ("https://x.co/invoice/1?token=a", "https://x.co/invoice/1?token=b", False),
        ("https://x.co/unsubscribe/a", "https://x.co/unsubscribe/b", False),
        ("https://x.co/invoice/1", "https://x.co/invoice/2", True),
        (
            "https://x.co/invoice/1?return_url=https%3A%2F%2Fx.co%2Fhome",
            "https://x.co/invoice/2?return_url=https%3A%2F%2Fx.co%2Fhome",
            True,
        ),
        (
            "https://x.co/view?invoice_id=1&return_url=https://x.co/docs/a",
            "https://x.co/view?invoice_id=1&return_url=https://x.co/docs/b",
            False,
        ),
        ("https://x.co/pay/a1", "https://x.co/pay/b2", True),
    ],
)
@pytest.mark.parametrize("where", ["reply", "history"])
def test_a_copy_that_opens_another_invoice_is_held(
    db: Any, first: str, second: str, held: bool, where: str
) -> None:
    db.execute("TRUNCATE cmap.mail_occurrence, cmap.intake_item, cmap.intake_thread CASCADE")
    texts = [
        ("zebra", f"all {link}") if where == "history" else (f"zebra {link}", "all")
        for link in (first, second)
    ]
    item = _copy(db, "m", "a", *texts[0])
    assert _copy(db, "m", "b", *texts[1]) == item
    assert db.execute(
        "SELECT restricted_review FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone() == (held,)


@pytest.mark.parametrize(
    ("first", "second", "after"),
    [
        # Only Microsoft's cut of the reply changed: the stored whole text has it all.
        (("zebra", "zebra and all"), ("zebra and", "zebra and all"), ("zebra", "zebra and all")),
        (("", None), ("zebra", "zebra and all"), ("zebra", "zebra and all")),
        (("zebra", None), ("zebra", "zebra and all"), ("zebra", "zebra and all")),
        (("zebra", "zebra and"), ("zebra now", "zebra and all"), ("zebra now", "zebra and all")),
        (("zebra", "zebra and all"), ("zebra now", "zebra and"), ("zebra", "zebra and all")),
        (("zebra 1", "zebra 1 all"), ("zebra 2", "zebra 2 all"), ("zebra 1", "zebra 1 all")),
        (
            (f"use {mail_copies.PASSWORD_REMOVED} now", None),
            ("use ab cd now please", None),
            (f"use {mail_copies.PASSWORD_REMOVED} now", None),
        ),
    ],
)
def test_one_copy_read_twice_is_not_held_and_the_fuller_text_stays(
    db: Any,
    first: tuple[str, str | None],
    second: tuple[str, str | None],
    after: tuple[str, str | None],
) -> None:
    db.execute("TRUNCATE cmap.mail_occurrence, cmap.intake_item, cmap.intake_thread CASCADE")
    item = _copy(db, "m", "a", *first)
    if not first[0]:
        db.execute("UPDATE cmap.intake_item SET drop_reason = 'empty' WHERE id = %s", (item,))
    assert _copy(db, "m", "a", *second) == item
    assert db.execute(
        "SELECT restricted_review, retracted_at, drop_reason, body_text, "
        "raw->'uniqueBody'->>'content', raw->'body'->>'content', "
        "content_hash = encode(sha256(convert_to(body_text, 'UTF8')), 'hex') "
        "FROM cmap.intake_item WHERE id = %s",
        (item,),
    ).fetchone() == (False, None, None, after[0], *after, True)


@pytest.mark.parametrize(
    ("box", "reread"),
    [("a", "invoice https://x.co/invoice/1 and more"), ("b", "invoice https://x.co/invoice/2")],
)
def test_changed_reread_of_one_of_two_matching_copies_is_held(
    db: Any, box: str, reread: str
) -> None:
    original = "invoice https://x.co/invoice/1"
    item = _copy(db, "m", "a", original, original)
    assert _copy(db, "m", "b", original, original) == item
    query = (
        "SELECT restricted_review, body_text, raw->'body'->>'content' "
        "FROM cmap.intake_item WHERE id = %s"
    )
    assert db.execute(query, (item,)).fetchone() == (False, original, original)
    assert _copy(db, "m", box, reread, reread) == item
    assert db.execute(query, (item,)).fetchone() == (True, original, original)


@pytest.mark.parametrize("why", ["secret", "sender", "removed", "other mailbox"])
def test_a_second_reading_is_still_held_for_a_real_contradiction(db: Any, why: str) -> None:
    db.execute("TRUNCATE cmap.mail_occurrence, cmap.intake_item, cmap.intake_thread CASCADE")
    item = _copy(db, "m", "a", "zebra")
    if why == "sender":
        db.execute("UPDATE cmap.intake_item SET author_ref = 'other@example.test'")
    if why == "removed":
        db.execute("UPDATE cmap.mail_occurrence SET removed_at = now()")
    text = "password: Zebra-1234" if why == "secret" else "zebra and more"
    assert _copy(db, "m", "b" if why == "other mailbox" else "a", text) == item
    assert db.execute(
        "SELECT restricted_review, body_text FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone() == (True, "zebra")


@pytest.mark.parametrize(
    ("text", "history", "held"),
    [
        ("zebra https://t2.co/b", "all https://t2.co/b", False),
        ("zebra changed https://t2.co/b", "all https://t2.co/b", True),
        ("zebra https://t2.co/b", "all changed https://t2.co/b", True),
    ],
)
def test_a_copy_with_its_own_tracking_links_is_not_a_conflict(
    db: Any, text: str, history: str, held: bool
) -> None:
    db.execute("TRUNCATE cmap.mail_occurrence, cmap.intake_item, cmap.intake_thread CASCADE")
    item = _copy(db, "m", "a", "zebra https://t1.co/a", "all https://t1.co/a")
    assert _copy(db, "m", "b", text, history) == item
    assert db.execute(
        "SELECT restricted_review FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone() == (held,)


@pytest.fixture
def privacy_checks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The private-talk check finds nothing; the origins it was asked about."""
    asked: list[str] = []

    def nothing_private(_conn: Any, turns: list[Any], origin: str) -> Cut:
        asked.append(origin)
        return Cut(turns, 0)

    monkeypatch.setattr(ingest, "drop_private", nothing_private)
    return asked


@pytest.fixture
def boxes(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, privacy_checks: list[str]
) -> dict[str, Any]:
    """What each mailbox answers; ``asked`` lists the requests."""
    monkeypatch.setattr(get_settings(), "brain_intake_collect_enabled", True)
    db.execute(
        "TRUNCATE cmap.mail_occurrence, cmap.mailbox_freshness, "
        "cmap.intake_item, cmap.intake_thread CASCADE"
    )
    db.execute(
        "INSERT INTO cmap.connector_state (origin) VALUES ('email') ON CONFLICT DO NOTHING"
    )
    db.commit()
    world: dict[str, Any] = {"asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        world["asked"].append(request)
        path = request.url.path
        if "/mailFolders/" in path:
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1]})
        if path.endswith("/messages"):
            hits = world.get("found", {}).get(path.split("/")[-2], [])
            wanted = request.url.params.get("$filter", "")
            if "ep/value" in wanted:
                if path.split("/")[-2] == "box-refused@example.test":
                    return httpx.Response(400, json={"error": {"code": "ErrorInvalidUrlQuery"}})
                # Graph compares a number only when it is told that it is one.
                asked = re.search(r"cast\(ep/value, Edm\.Int32\) eq (\d)\)$", wanted)
                if not asked:
                    return httpx.Response(400, json={"error": {"code": "ErrorInvalidUrlQuery"}})
                value = asked[1]
                hits = [h for h in hits if h["singleValueExtendedProperties"][0]["value"] == value]
            return httpx.Response(200, json={"value": hits})
        if "gone" in path:
            return httpx.Response(404, json={"error": {"message": "box-gone@example.test"}})
        if "broken" in path:
            raise httpx.ConnectError("secret-host box-broken@example.test")
        if "box-hook@" in path and world.get("hook"):
            world["hook"]()
        text = "zebra <https://t9.co/z>" if "othersite" in path else "zebra <https://t1.co/z>"
        if "billed" in path:
            text = "zebra <https://t1.co/invoice/2>"
        if "words" in path:
            text = "zebra changed <https://t1.co/z>"
        full = "zebra other" if "longer" in path else "zebra <https://t1.co/z> history"
        if "othertail" in path:
            full = "zebra <https://t9.co/z> history"
        if "plain" in path:
            full = text
        who = "Priya.new@example.test" if "renamed" in path else "PRIYA@example.test"
        mark = "2" if "secretly" in path else "0"
        return httpx.Response(
            200,
            json={
                "parentFolderId": "deleteditems" if "trash" in path else "inbox",
                "isDraft": "draft" in path,
                "from": {"emailAddress": {"name": "Priya", "address": who}},
                "uniqueBody": {"content": text},
                "body": {"content": full},
                "singleValueExtendedProperties": (
                    [] if "unmarked" in path else [{"id": "Integer 0x36", "value": mark}]
                ),
            },
        )

    real = httpx.Client
    monkeypatch.setattr(
        collect.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer))
    )
    return world


def _held(db: Any, name: str, boxes: list[str], history: str | None = None) -> str:
    """One conversation whose only message is held and whose source went with it."""
    item = ""
    for box in boxes:
        item = _copy(db, name, box, "zebra <https://t1.co/a>", history)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', %s, 'kept', 1)",
        (name,),
    )
    db.execute(
        "UPDATE cmap.intake_item SET restricted_review = true WHERE id = %s", (item,)
    )
    db.commit()
    return item


def _run(**payload: Any) -> None:
    collect.handle_intake_collect({"payload": {"mode": "held_copy_release"} | payload})


def _saved(db: Any, name: str = "held_copy_release") -> dict[str, Any]:
    report = db.execute(
        "SELECT cursor->%s FROM cmap.connector_state WHERE origin = 'email'", (name,)
    ).fetchone()[0]
    db.commit()
    return report


def _still_held(db: Any) -> set[str]:
    rows = db.execute("SELECT id::text FROM cmap.intake_item WHERE restricted_review").fetchall()
    db.commit()
    return {r[0] for r in rows}


def _all(db: Any) -> list[str]:
    return sorted(_still_held(db))


@pytest.mark.parametrize("mode", ["held_copy_release", "withdrawn_copy_release"])
@pytest.mark.parametrize("ids", [None, [str(uuid4()) for _ in range(51)]])
def test_a_restore_needs_a_short_list_of_ids(
    db: Any, boxes: dict[str, Any], mode: str, ids: list[str] | None
) -> None:
    item = _held(db, "good", ["a"])
    _run(mode=mode, ids=ids)  # a count may run without
    with pytest.raises(ValueError, match="50 ids"):
        _run(mode=mode, act=True, ids=ids)
    assert _still_held(db) == {item}


def test_only_an_email_whose_every_copy_matches_is_released(
    db: Any, boxes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    good = [
        _held(db, "good", ["a", "b"]),
        _held(db, "full", ["a", "b"], "zebra <https://t1.co/a> history"),
    ]
    bad = {
        _held(db, "words", ["a", "words"]): ["text:more_after"],
        _held(db, "whole", ["a", "longer"], "zebra <https://t1.co/a> history"): ["full:words_50"],
        _held(db, "sender", ["a", "renamed"]): ["sender"],
        _held(db, "gone", ["a", "gone"]): ["unreadable"],
        _held(db, "broken", ["a", "broken"]): ["unreadable"],
        _held(db, "denied", ["a", "denied"]): ["denied"],
        _held(db, "nocopy", ["a"]): ["no_copy"],
        _held(db, "trashed", ["trash"]): ["deleted_by_someone"],
        _held(db, "half", ["a", "trash"]): ["deleted_by_someone"],
        _held(db, "half2", ["a", "b"]): ["deleted_by_someone"],
        _held(db, "marked", ["a", "secretly"]): ["marked_private"],
        _held(db, "nomark", ["a", "unmarked"]): ["mark_unknown"],
        _held(db, "histories", ["a", "longer"]): ["full:copies_words_50"],
        _held(db, "unsent", ["a", "draft"]): ["draft"],
        _held(db, "site", ["a", "othersite"]): ["links_other_site"],
        _held(db, "tails", ["a", "othertail"]): ["links_other_site"],
        _held(db, "tail", ["a", "othertail"], "zebra <https://t1.co/a> history"): [
            "links_other_site"
        ],
    }
    withdrawn = _held(db, "withdrawn", ["a"])
    db.execute(
        "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
        "VALUES ('tenant-test', 'box-denied@example.test', 'denied')"
    )
    db.execute("DELETE FROM cmap.mail_occurrence WHERE provider_id = 'nocopy-a'")
    db.execute(
        "UPDATE cmap.mail_occurrence SET removed_at = now() WHERE provider_id = 'half2-b'"
    )
    db.execute("UPDATE cmap.intake_item SET retracted_at = now() WHERE id = %s", (withdrawn,))
    db.execute("DELETE FROM cmap.job")
    queue_thread_reassembly(db, "email", "good")  # already waits in the main line
    db.commit()
    with caplog.at_level(logging.INFO):
        _run(limit=100, act=True, ids=_all(db))
    saved = _saved(db)
    assert sorted(saved["released"]) == sorted(good)
    assert saved["held"] == bad
    assert _still_held(db) == {*bad, withdrawn}
    stamped = db.execute(
        "SELECT id::text FROM cmap.intake_item WHERE withdrawal_evidence ? 'held_copy_released'"
    ).fetchall()
    queued = db.execute(
        "SELECT payload->>'thread_prefix', lane FROM cmap.job "
        "WHERE kind = 'intake_ingest' ORDER BY 1"
    ).fetchall()
    db.commit()
    assert sorted(r[0] for r in stamped) == sorted(good)
    assert queued == [("full", "intake_backfill"), ("good", "intake_backfill")]
    assert all(r.method == "GET" and "denied@" not in r.url.path for r in boxes["asked"])
    for text in (json.dumps(saved), caplog.text):
        assert "text:more_after" in text
        assert not [word for word in PRIVATE if word.lower() in text.lower()]


def test_a_released_conversation_is_usable_again(
    db: Any, boxes: dict[str, Any], privacy_checks: list[str]
) -> None:
    """The live state: the source went with a withdrawal that was later disproved."""
    item = _held(db, "back", ["a"])
    db.execute("UPDATE cmap.intake_item SET restricted_review = false WHERE id = %s", (item,))
    ingest.ingest_thread(db, "email", "back", "t", T0)
    db.execute("UPDATE cmap.source SET retracted_at = now()")
    db.execute(
        "UPDATE cmap.intake_item SET restricted_review = true, withdrawal_evidence = "
        "jsonb_build_object('restored_retractions', jsonb_build_array(now())) WHERE id = %s",
        (item,),
    )
    db.commit()
    assert ingest.ingest_thread(db, "email", "back", "t", T0) == ("empty", 0)
    db.commit()
    _run(act=True, ids=_all(db))
    assert privacy_checks == []
    assert ingest.ingest_thread(db, "email", "back", "t", T0)[0] == "versioned"
    assert privacy_checks == ["email"]
    assert db.execute(
        "SELECT s.retracted_at IS NULL FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id"
    ).fetchone() == (True,)


@pytest.mark.parametrize("mode", ["held_copy_release", "withdrawn_copy_release"])
def test_only_the_named_emails_are_released(db: Any, boxes: dict[str, Any], mode: str) -> None:
    named, other = _held(db, "named", ["a"]), _held(db, "other", ["a"])
    wrong = _held(db, "wrong", ["words"])
    if mode == "withdrawn_copy_release":
        db.execute(
            "UPDATE cmap.intake_item SET retracted_at = now(), "
            "withdrawal_reason = 'unknown_legacy'"
        )
        db.execute("UPDATE cmap.intake_thread SET verdict = 'pending'")
        db.commit()
    _run(mode=mode, act=True, ids=[])
    assert _still_held(db) == {named, other, wrong}
    _run(mode=mode, act=True, ids=[named, wrong])
    assert _saved(db, mode)["released"] == [named]
    assert list(_saved(db, mode)["held"]) == [wrong]
    assert _still_held(db) == {other, wrong}


@pytest.mark.parametrize(
    ("scope", "reason", "retracted", "held"),
    [
        ("workspace", None, False, False),
        ("workspace", None, True, False),
        ("restricted", "private_paper", False, True),
        ("restricted", "private_paper", True, True),
        ("quarantined", "no_usable_mail_copy", False, True),
        ("restricted", None, False, True),
    ],
)
def test_a_closed_conversation_keeps_its_email_closed(
    db: Any, boxes: dict[str, Any], scope: str, reason: str | None, retracted: bool, held: bool
) -> None:
    item = _held(db, "x", ["a"])
    db.execute(
        "WITH s AS (INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref, visibility_scope, quarantine_reason, retracted_at) VALUES ('transcript', "
        "'t', 'p', 'p', 1, 'email', 'x', %s, %s, CASE WHEN %s THEN now() END) RETURNING id) "
        "UPDATE cmap.intake_thread SET source_id = s.id FROM s",
        (scope, reason, retracted),
    )
    db.commit()
    _run()
    assert _saved(db)["held"] == ({item: ["conversation_closed"]} if held else {})


def test_a_copy_that_arrives_during_the_check_stops_the_release(
    db: Any, boxes: dict[str, Any]
) -> None:
    item = _held(db, "late", ["hook"])

    def arrive() -> None:
        _copy(db, "late", "new", "zebra another text")
        db.execute(
            "UPDATE cmap.intake_item SET retracted_at = NULL, withdrawal_reason = NULL "
            "WHERE id = %s",
            (item,),
        )
        db.commit()

    boxes["hook"] = arrive
    _run(act=True, ids=_all(db))
    assert _saved(db)["held"] == {item: ["changed_meanwhile"]}
    assert _still_held(db) == {item}


def test_release_continues_in_batches_and_stops_on_time(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = sorted(_held(db, f"m{n}", ["a"]) for n in range(5))
    _run(limit=2, act=True, ids=_all(db))
    first = _saved(db)
    assert (first["released"], first["last_id"]) == (ids[:2], ids[1])
    monkeypatch.setattr(held_copies, "RELEASE_SECONDS", -1.0)
    _run(after=first["last_id"], act=True, ids=_all(db))
    stopped = _saved(db)
    assert (stopped["released"], stopped["last_id"]) == ([], ids[1])
    assert stopped["stopped_early"] is True
    monkeypatch.undo()
    assert _still_held(db) == set(ids[2:])


def test_an_email_the_hold_withdrew_comes_back_only_when_told_to(
    db: Any, boxes: dict[str, Any], privacy_checks: list[str]
) -> None:
    mode = "withdrawn_copy_release"
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'w', 'kept', 1)"
    )
    item = _copy(db, "w", "a", "zebra <https://t1.co/a>")
    ingest.ingest_thread(db, "email", "w", "t", T0)
    db.commit()
    assert _copy(db, "w", "b", "zebra other words") == item  # held and withdrawn
    erased = _held(db, "erased", ["a"])
    lost = _held(db, "lost", ["trash"])
    for other, reason in ((erased, "mandatory_erasure"), (lost, "unknown_legacy")):
        db.execute(
            "UPDATE cmap.intake_item SET retracted_at = now(), withdrawal_reason = %s "
            "WHERE id = %s",
            (reason, other),
        )
    db.execute("DELETE FROM cmap.job")
    db.commit()
    assert not _usable_thread(db, "w")
    _run(mode=mode)
    assert _saved(db, mode)["would_release"] == [item]
    assert _saved(db, mode)["held"] == {lost: ["deleted_by_someone", "source_gone"]}
    assert _still_held(db) == {item, erased, lost}
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone() == (0,)
    with pytest.raises(ValueError):
        _run(mode=mode, act=True, ids=_all(db), skip=[item[:8]])
    _run(mode=mode, act=True, ids=_all(db), skip=[item.upper()])
    assert _saved(db, mode)["held"][item] == ["skipped"]
    assert _still_held(db) == {item, erased, lost}
    _run(mode=mode, act=True, ids=_all(db))
    assert _saved(db, mode)["released"] == [item]
    assert _still_held(db) == {erased, lost}
    assert privacy_checks == []
    assert ingest.ingest_thread(db, "email", "w", "t", T0)[0] == "versioned"
    assert privacy_checks == ["email"]
    assert _usable_thread(db, "w")


def test_an_email_withdrawn_while_it_was_read_is_read_again_after_its_restore(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#520: the hourly check skips the withdrawn source, never the restored email."""
    fake_embeddings(monkeypatch)
    monkeypatch.setenv("BRAIN_INTAKE_ENABLED", "true")
    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'w', 'kept', 1)"
    )
    item = _copy(db, "w", "a", "zebra <https://t1.co/a>")
    ingest.ingest_thread(db, "email", "w", "t", T0)
    old = db.execute(
        "UPDATE cmap.source SET read_state = 'extracting' RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    assert _copy(db, "w", "b", "zebra other words") == item  # held and withdrawn
    db.execute("DELETE FROM cmap.job")
    db.commit()
    assert db.execute(
        "SELECT read_state, retracted_at IS NOT NULL FROM cmap.source WHERE id = %s", (old,)
    ).fetchone() == ("extracting", True)
    db.commit()
    assert run_ensure_chain()["classify_extract"] == 0

    _run(mode="withdrawn_copy_release", act=True, ids=[item])
    rebuild = db.execute("SELECT payload FROM cmap.job WHERE kind = 'intake_ingest'").fetchone()[0]
    db.commit()
    ingest.handle_intake_ingest({"id": None, "payload": rebuild})
    new = db.execute(
        "SELECT payload->>'source_id' FROM cmap.job WHERE kind = 'read_source' AND state = 'queued'"
    ).fetchone()[0]
    db.commit()
    assert new != old
    handle_read_source({"id": None, "payload": {"source_id": new}})
    assert db.execute(
        "SELECT s.read_state, s.retracted_at IS NULL, count(c.id) > 0, "
        "EXISTS (SELECT 1 FROM cmap.job j WHERE j.kind = 'classify_extract' "
        " AND j.state = 'queued' AND j.payload->>'source_id' = s.id::text) "
        "FROM cmap.source s LEFT JOIN cmap.chunk c ON c.source_id = s.id "
        "WHERE s.id = %s GROUP BY s.id",
        (new,),
    ).fetchone() == ("extracting", True, True, True)
    db.commit()
    assert _usable_thread(db, "w")
    get_settings.cache_clear()


def _usable_thread(db: Any, key: str) -> bool:
    row = db.execute(
        "SELECT s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
        "FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id "
        "WHERE t.thread_key = %s",
        (key,),
    ).fetchone()
    db.commit()
    return bool(row and row[0])


@pytest.mark.parametrize(
    ("folder", "text", "address", "kinds"),
    [
        ("inbox", "zebra", "box-a@example.test", []),
        ("inbox", "zebra", "list@elsewhere.test", []),
        ("deleteditems", "zebra", "box-a@example.test", ["deleted_by_someone", "not_found"]),
        ("inbox", "zebra changed", "box-a@example.test", ["not_found", "text:more_after"]),
        (None, "", "box-a@example.test", ["not_found"]),
        (None, "", "list@elsewhere.test", ["names_no_mailbox", "not_found"]),
    ],
)
def test_a_closed_email_reopens_only_when_its_copy_is_found(
    db: Any,
    boxes: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    folder: str | None,
    text: str,
    address: str,
    kinds: list[str],
) -> None:
    from brain.intake.retract import quarantine_or_revoke_source

    mode = "missing_copy_lookup"
    db.execute("DELETE FROM cmap.intake_roster")
    employee = db.execute(
        "INSERT INTO public.employees (id) VALUES (gen_random_uuid()) RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, active) "
        "VALUES (%s, 'box-a@example.test', 'Priya', '{email}', true)",
        (employee,),
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'm', 'kept', 1)"
    )
    item = _copy(db, "m", "a", "zebra")
    db.execute(
        "UPDATE cmap.intake_item SET raw = raw || %s::jsonb WHERE id = %s",
        (
            json.dumps(
                {
                    "internetMessageId": "<m@example.test>",
                    "toRecipients": [{"emailAddress": {"address": address}}],
                }
            ),
            item,
        ),
    )
    ingest.ingest_thread(db, "email", "m", "t", T0)
    db.execute("DELETE FROM cmap.mail_occurrence")
    old = db.execute("SELECT id::text FROM cmap.source WHERE external_ref = 'm'").fetchone()[0]
    quarantine_or_revoke_source(db, old, "b1_no_mailbox_copy")
    db.execute("DELETE FROM cmap.job")
    db.commit()
    if folder:
        boxes["found"] = {
            "box-a@example.test": [
                {
                    "id": "new-id",
                    "internetMessageId": "<m@example.test>",
                    "parentFolderId": folder,
                    "sentDateTime": "2026-12-01T00:00:00Z",
                    "from": {"emailAddress": {"address": "priya@example.test"}},
                    "uniqueBody": {"content": text},
                    "body": {"content": text},
                    "singleValueExtendedProperties": [{"id": "Integer 0x36", "value": "0"}],
                }
            ]
        }
    with caplog.at_level(logging.INFO):
        _run(mode=mode)
    counted = _saved(db, mode)
    assert (counted["found"], counted["held"]) == (
        ([], {item: kinds}) if kinds else ([item], {})
    )
    assert db.execute("SELECT count(*) FROM cmap.mail_occurrence").fetchone() == (0,)
    assert not _usable_thread(db, "m")
    for shown in (json.dumps(counted), caplog.text):
        assert not [word for word in PRIVATE if word.lower() in shown.lower()]
    _run(mode=mode, act=True)  # this lookup can only count
    assert _saved(db, mode) == counted
    assert db.execute("SELECT count(*) FROM cmap.mail_occurrence").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone() == (0,)
    assert not _usable_thread(db, "m")


def test_no_restore_acts_unless_told_to(db: Any, boxes: dict[str, Any]) -> None:
    item = _held(db, "good", ["a", "b"])
    db.execute("DELETE FROM cmap.job")
    db.commit()
    for payload in ({}, {"act": False}, {"act": "yes"}):
        _run(**payload)
        assert _saved(db)["would_release"] == [item]
        assert _saved(db)["proved_by"] == {"only_links": 1}
        assert _still_held(db) == {item}
        assert db.execute("SELECT count(*) FROM cmap.job").fetchone() == (0,)
        db.commit()


@pytest.mark.parametrize("withdrawn", [False, True])
@pytest.mark.parametrize("sibling", [False, True])
def test_undo_takes_a_restored_email_out_of_search_answers_and_pages(
    db: Any, boxes: dict[str, Any], withdrawn: bool, sibling: bool
) -> None:
    from test_answer import _direction

    from brain.answer import answer as answer_mod
    from brain.embed import vector_literal

    item = _held(db, "u", ["a", "b"])
    if sibling:
        mail_copies.record_occurrence(
            db,
            tenant_id="tenant-test",
            mailbox="box-a@example.test",
            provider_id="u-reply",
            internet_id="<reply@example.test>",
            thread_key="u",
            sender="bo@example.test",
            subject="Subjectline",
            sent_at=T0,
            body_text="quokka",
            folder_id="inbox",
            allowed_employee_ids=[],
            observed_at=T0,
            raw={"id": "u-reply", "uniqueBody": {"content": "quokka"}},
        )
    db.commit()
    mode = "withdrawn_copy_release" if withdrawn else "held_copy_release"
    if withdrawn:
        db.execute(
            "WITH s AS (INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
            "origin, external_ref, retracted_at) VALUES ('transcript', 't', 'old', 'old', 1, "
            "'email', 'u', now()) RETURNING id) "
            "UPDATE cmap.intake_thread SET source_id = s.id FROM s"
        )
        db.execute(
            "UPDATE cmap.intake_item SET retracted_at = now(), suppress_recollect = true, "
            "withdrawal_reason = 'unknown_legacy' WHERE id = %s",
            (item,),
        )
        db.commit()
    _run(mode=mode, act=True, ids=_all(db))
    assert _saved(db, mode)["released"] == [item]
    ingest.ingest_thread(db, "email", "u", "t", T0)
    source = db.execute("SELECT source_id::text FROM cmap.intake_thread").fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count, embedding) "
        "VALUES (%s, 0, '{}'::jsonb, 'zebra countersignature', 10, %s::vector)",
        (source, vector_literal(_direction(0.0))),
    )
    db.execute(
        "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (2, 'zebra', '# zebra', '[]'::jsonb, '{}', 1, 'h', %s::uuid[])",
        ([source],),
    )
    db.commit()

    def seen() -> tuple[bool, bool, bool]:
        """What the vector and word search give the answer, and what a page shows."""
        near = answer_mod._select_chunks(_direction(0.0), [], False, None, "unrelated", [])
        word = answer_mod._select_chunks(_direction(1.5), [], False, None, "countersignature", [])
        page = db.execute(
            "SELECT string_agg(concat_ws(' ', title, report_md, findings::text), ' ') "
            "FROM cmap.community"
        ).fetchone()[0]
        db.commit()
        return bool(near), bool(word), "zebra" in (page or "")

    assert _usable_thread(db, "u")
    assert seen() == (True, True, True)
    _run(mode="restore_undo")
    assert _saved(db, "restore_undo")["would_undo"] == [item]
    assert seen() == (True, True, True)
    db.execute("DELETE FROM cmap.job WHERE kind = 'intake_ingest'")
    db.commit()
    _run(mode="restore_undo", act=True)
    assert _saved(db, "restore_undo")["undone"] == [item]
    assert seen() == (False, False, False)
    waiting = "SELECT DISTINCT lane FROM cmap.job WHERE kind = 'intake_ingest'"
    assert db.execute(waiting).fetchall() == ([("intake_backfill",)] if sibling else [])
    db.commit()
    assert not _usable_thread(db, "u")
    assert _still_held(db) == {item}
    # Later rebuilds keep it out, and so does the next restore.
    outcome = ingest.ingest_thread(db, "email", "u", "t", T0)[0]
    db.commit()
    assert (outcome in ("created", "versioned")) is sibling
    if sibling:
        path = db.execute(
            "SELECT s.storage_path FROM cmap.intake_thread t "
            "JOIN cmap.source s ON s.id = t.source_id"
        ).fetchone()[0]
        text = storage_mod.get_storage().download(path).decode()
        assert "quokka" in text and "zebra" not in text
    for again in ("held_copy_release", "withdrawn_copy_release"):
        _run(mode=again, act=True, ids=_all(db))
        assert _saved(db, again)["released"] == []


def test_rebuild_waits_in_the_main_line_when_collection_is_off(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "brain_intake_collect_enabled", False)
    _held(db, "x", ["a"])
    _run(act=True, ids=_all(db))
    lanes = db.execute("SELECT lane FROM cmap.job WHERE kind = 'intake_ingest'").fetchall()
    db.commit()
    assert lanes == [("main",)]


def test_undo_by_id_works_after_the_stamp_is_gone(db: Any, boxes: dict[str, Any]) -> None:
    item, other = _held(db, "x", ["a"]), _held(db, "y", ["a"])
    _run(act=True, ids=_all(db))
    db.execute("UPDATE cmap.intake_item SET withdrawal_evidence = NULL")
    db.commit()
    _run(mode="restore_undo", act=True)
    assert _saved(db, "restore_undo")["undone"] == []
    _run(mode="restore_undo", act=True, ids=[item])
    assert _saved(db, "restore_undo")["undone"] == [item]
    assert _still_held(db) == {item} and other not in _still_held(db)


def test_marked_mail_is_counted_without_reading_it(
    db: Any, boxes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    db.execute("DELETE FROM cmap.intake_roster")
    for box in ("box-a", "box-b", "box-off", "box-refused"):
        employee = db.execute(
            "INSERT INTO public.employees (id) VALUES (gen_random_uuid()) RETURNING id"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins, active) "
            "VALUES (%s, %s, 'Priya', '{email}', true)",
            (employee, f"{box}@example.test"),
        )
    _copy(db, "known", "a", "zebra")
    _copy(db, "closed", "a", "zebra")
    for name, reason in (("known", None), ("closed", "b1_no_mailbox_copy")):
        db.execute(
            "WITH s AS (INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
            "origin, external_ref, quarantine_reason, visibility_scope) VALUES ('transcript', "
            "'t', %(n)s, %(n)s, 1, 'email', %(n)s, %(r)s::text, CASE WHEN %(r)s::text IS NULL "
            "THEN 'workspace' ELSE 'quarantined' END) RETURNING id) "
            "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
            "SELECT 'email', %(n)s, 'kept', 1, id FROM s",
            {"n": name, "r": reason},
        )
    db.commit()

    def mail(name: str, mark: str, sender: str, to: str) -> dict[str, Any]:
        return {
            "id": name,
            "internetMessageId": f"<{name}@example.test>",
            "receivedDateTime": "2026-11-05T00:00:00Z",
            "from": {"emailAddress": {"address": sender}},
            "toRecipients": [{"emailAddress": {"address": to}}],
            "singleValueExtendedProperties": [{"id": "Integer 0x36", "value": mark}],
        }

    plain = mail("plain", "0", "x@out.test", "box-a@example.test")
    known = mail("known", "2", "x@out.test", "box-a@example.test")
    new = mail("new", "3", "box-b@example.test", "x@out.test")
    inside = mail("in", "1", "box-b@example.test", "box-a@example.test")
    closed = mail("closed", "2", "x@out.test", "box-a@example.test")
    softer = mail("known", "1", "x@out.test", "box-a@example.test")
    boxes["found"] = {
        "box-a@example.test": [plain, known, inside, closed],
        "box-b@example.test": [plain, softer, new],
    }
    with caplog.at_level(logging.INFO):
        _run(mode="private_mark_count")
    report = _saved(db, "private_mark_count")
    assert report == {
        "mailboxes": 4,
        # box-off: not even normal mail, so its zero proves nothing
        "no_answer": {"no_normal_mail": 1, "400 ErrorInvalidUrlQuery": 1},
        "in_oracle": {"private incoming 2026-11": 1},
        "not_in_oracle": {
            "confidential outgoing 2026-11": 1,
            "personal internal 2026-11": 1,
            "private incoming 2026-11": 1,
        },
    }
    for request in boxes["asked"]:
        assert "ody" not in request.url.params["$select"]
        assert "subject" not in request.url.params["$select"]
    for shown in (json.dumps(report), caplog.text):
        assert not [word for word in PRIVATE if word.lower() in shown.lower()]


def test_a_changed_copy_during_the_check_stops_the_release(
    db: Any, boxes: dict[str, Any]
) -> None:
    """#2395: the same copy is recorded again, with other text, after it was read."""
    item = _held(db, "swap", ["hook"])

    def hook() -> None:
        _copy(db, "swap", "hook", "zebra other words")
        db.commit()

    boxes["hook"] = hook
    _run(act=True, ids=_all(db))
    assert _saved(db)["held"] == {item: ["changed_meanwhile"]}
    assert _still_held(db) == {item}


def test_undo_reaches_a_restored_email_that_lost_its_last_copy(
    db: Any, boxes: dict[str, Any]
) -> None:
    """#2419: the copy comes back later, and must not restore the email."""
    item = _held(db, "x", ["a"])
    _run(act=True, ids=_all(db))
    mail_copies.remove_occurrence(
        db, "tenant-test", "box-a@example.test", "x-a", reason="folder_removal", evidence={}
    )
    db.commit()
    _run(mode="restore_undo", act=True, ids=[item])
    assert _saved(db, "restore_undo")["undone"] == [item]
    _copy(db, "x", "a", "zebra <https://t1.co/a>")
    db.commit()
    assert _still_held(db) == {item}
    for mode in ("held_copy_release", "withdrawn_copy_release"):
        _run(mode=mode, act=True, ids=_all(db))
        assert _saved(db, mode)["released"] == []


@pytest.mark.parametrize(
    ("made", "ended", "sibling", "held"),
    [
        (-2, None, False, []),
        (-2, 0, False, []),  # withdrawn together with the email
        (1, None, False, ["no_source_then"]),  # made for a later reply (#2434)
        (-2, -1, False, ["no_source_then"]),  # an older version (#2456)
        (-2, 0, True, ["other_email_without_source"]),  # deleted after the hold
    ],
)
def test_a_possible_deletion_keeps_an_email_closed(
    db: Any,
    boxes: dict[str, Any],
    made: int,
    ended: int | None,
    sibling: bool,
    held: list[str],
) -> None:
    """An admin's deletion leaves a withdrawn email and no source that was live then."""
    item = _held(db, "x", ["a"])
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = now(), suppress_recollect = true, "
        "withdrawal_reason = 'unknown_legacy' WHERE id = %s",
        (item,),
    )
    if sibling:
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
            "raw, content_hash, retracted_at, withdrawal_reason) VALUES ('email', 'later', 'x', "
            "now(), 'x', '{}', 'h', now() + interval '1 hour', 'unknown_legacy')"
        )
    db.execute(
        "WITH s AS (INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
        "external_ref, created_at, retracted_at) VALUES ('transcript', 't', 'p', 'p', 1, 'email', "
        "'x', now() + %s * interval '1 hour', now() + %s::int * interval '1 hour') RETURNING id) "
        "UPDATE cmap.intake_thread SET source_id = s.id FROM s",
        (made, ended),
    )
    db.commit()
    _run(mode="withdrawn_copy_release")
    assert _saved(db, "withdrawn_copy_release")["held"] == ({item: held} if held else {})


@pytest.mark.parametrize("deleted", [False, True])
def test_an_older_version_does_not_hide_a_deletion(
    db: Any, boxes: dict[str, Any], deleted: bool
) -> None:
    """#2473: the version live at the hold outlives the deletion of a newer one."""
    from brain.intake.retract import retract_or_delete_source_data

    item = _held(db, "x", ["a"])
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = now(), suppress_recollect = true, "
        "withdrawal_reason = 'unknown_legacy' WHERE id = %s",
        (item,),
    )

    def version(name: str, hours: int, before: str | None) -> str:
        new = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
            "external_ref, created_at) VALUES ('transcript', 't', %s, %s, 1, 'email', 'x', "
            "now() + %s * interval '1 hour') RETURNING id::text",
            (name, name, hours),
        ).fetchone()[0]
        db.execute("UPDATE cmap.intake_thread SET source_id = %s", (new,))
        if before:
            db.execute(
                "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, "
                "decided_at) VALUES (%s, %s, 'intake_update', now())",
                (new, before),
            )
        return str(new)

    first = version("first", -2, None)
    second = version("second", 1, first)
    if deleted:
        retract_or_delete_source_data(db, [second], hard_delete=True)
    version("third", 2, None if deleted else second)
    db.commit()
    _run(mode="withdrawn_copy_release")
    held = _saved(db, "withdrawn_copy_release")["held"]
    assert held == ({item: ["no_source_then"]} if deleted else {})


def test_the_queries_do_not_read_whole_tables(db: Any) -> None:
    """#2271: both ran into the time limit on the live database."""
    # Start-up leaves CONCURRENTLY files to a background step; build it here.
    run_sql(SQL_DIR / "149_mail_occurrence_every_copy_index.sql")

    def plan(sql: str, params: Any) -> str:
        rows = db.execute("EXPLAIN " + sql, params).fetchall()
        return "\n".join(r[0] for r in rows)

    # Without a sort, only a plan that is free to walk the id index would do so.
    db.execute("SET LOCAL enable_sort = off")
    chosen = plan(
        held_copies._chosen_sql(held_copies._HELD[False]), {"after": None, "ids": None, "n": 300}
    )
    assert "intake_item_pkey" not in chosen
    db.execute(
        "WITH i AS (INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
        "body_text, raw, content_hash) SELECT 'email', n::text, n::text, now(), 'x', '{}', 'h' "
        "FROM generate_series(1, 3000) n RETURNING id, external_id) "
        "INSERT INTO cmap.mail_occurrence (tenant_id, mailbox, provider_id, intake_item_id) "
        "SELECT 'tenant-test', 'box', external_id, id FROM i"
    )
    db.execute("ANALYZE cmap.mail_occurrence")
    copies = plan(
        held_copies._COPIES_SQL + held_copies._HELD[False] + held_copies._COPIES_ORDER,
        ("00000000-0000-4000-8000-000000000001",),
    )
    assert "mail_occurrence_every_copy_idx" in copies
    db.rollback()
