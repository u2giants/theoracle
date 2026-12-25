"""Held email copies: the comparison and the release on fresh proof (#2271)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from brain.intake import collect, held_copies, ingest, mail_copies

T0 = datetime(2026, 12, 1, tzinfo=UTC)
PRIVATE = ("Priya", "zebra", "example.test", "box-", "secret-host", "Subjectline")


@pytest.mark.parametrize(
    ("a", "b", "kind"),
    [
        ("a b", "a b\r\n", "same"),
        ("a  b", "a b", "spacing"),
        ("see https://x.co/1 ok", "see <https://y.co/2?z> ok", "links"),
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
        ("pay 100", "pay 900", False),
        ("Pay", "pay", False),
    ],
)
def test_only_a_link_address_may_differ(a: str, b: str, same: bool) -> None:
    assert mail_copies.same_text(a, b) is mail_copies.same_text(b, a) is same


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
    db.execute("TRUNCATE cmap.mail_occurrence, cmap.intake_item, cmap.intake_thread")
    item = _copy(db, "m", "a", "zebra https://t1.co/a", "all https://t1.co/a")
    assert _copy(db, "m", "b", text, history) == item
    assert db.execute(
        "SELECT restricted_review FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone() == (held,)


@pytest.fixture
def boxes(db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What each mailbox answers; ``asked`` lists the requests."""
    db.execute(
        "TRUNCATE cmap.mail_occurrence, cmap.mailbox_freshness, "
        "cmap.intake_item, cmap.intake_thread"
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
            return httpx.Response(200, json={"value": hits})
        if "gone" in path:
            return httpx.Response(404, json={"error": {"message": "box-gone@example.test"}})
        if "broken" in path:
            raise httpx.ConnectError("secret-host box-broken@example.test")
        if "box-hook@" in path and world.get("hook"):
            world["hook"]()
        text = "zebra <https://t9.co/z>"
        if "words" in path:
            text = "zebra changed <https://t9.co/z>"
        full = "zebra other" if "longer" in path else "zebra <https://t9.co/z> history"
        who = "Priya.new@example.test" if "renamed" in path else "PRIYA@example.test"
        return httpx.Response(
            200,
            json={
                "parentFolderId": "deleteditems" if "trash" in path else "inbox",
                "from": {"emailAddress": {"name": "Priya", "address": who}},
                "uniqueBody": {"content": text},
                "body": {"content": full},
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
        _held(db, "trashed", ["trash"]): ["removed_by_owner"],
    }
    withdrawn = _held(db, "withdrawn", ["a"])
    db.execute(
        "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
        "VALUES ('tenant-test', 'box-denied@example.test', 'denied')"
    )
    db.execute("DELETE FROM cmap.mail_occurrence WHERE provider_id = 'nocopy-a'")
    db.execute("UPDATE cmap.intake_item SET retracted_at = now() WHERE id = %s", (withdrawn,))
    db.execute("DELETE FROM cmap.job")
    db.commit()
    with caplog.at_level(logging.INFO):
        _run(limit=100)
    saved = _saved(db)
    assert sorted(saved["released"]) == sorted(good)
    assert saved["held"] == bad
    assert _still_held(db) == {*bad, withdrawn}
    stamped = db.execute(
        "SELECT id::text FROM cmap.intake_item WHERE withdrawal_evidence ? 'held_copy_released'"
    ).fetchall()
    queued = db.execute(
        "SELECT payload->>'thread_prefix' FROM cmap.job WHERE kind = 'intake_ingest' ORDER BY 1"
    ).fetchall()
    db.commit()
    assert sorted(r[0] for r in stamped) == sorted(good)
    assert queued == [("full",), ("good",)]
    assert all(r.method == "GET" and "denied@" not in r.url.path for r in boxes["asked"])
    for text in (json.dumps(saved), caplog.text):
        assert "text:more_after" in text
        assert not [word for word in PRIVATE if word.lower() in text.lower()]


def test_a_released_conversation_is_usable_again(db: Any, boxes: dict[str, Any]) -> None:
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
    _run()
    assert ingest.ingest_thread(db, "email", "back", "t", T0)[0] == "versioned"
    assert db.execute(
        "SELECT s.retracted_at IS NULL FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id"
    ).fetchone() == (True,)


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
    _run()
    assert _saved(db)["held"] == {item: ["changed_meanwhile"]}
    assert _still_held(db) == {item}


def test_release_continues_in_batches_and_stops_on_time(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = sorted(_held(db, f"m{n}", ["a"]) for n in range(5))
    _run(limit=2)
    first = _saved(db)
    assert (first["released"], first["last_id"]) == (ids[:2], ids[1])
    monkeypatch.setattr(held_copies, "RELEASE_SECONDS", -1.0)
    _run(after=first["last_id"])
    stopped = _saved(db)
    assert (stopped["released"], stopped["last_id"]) == ([], ids[1])
    assert stopped["stopped_early"] is True
    monkeypatch.undo()
    assert _still_held(db) == set(ids[2:])


def test_an_email_the_hold_withdrew_comes_back_only_when_told_to(
    db: Any, boxes: dict[str, Any]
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
    assert _saved(db, mode)["held"] == {lost: ["removed_by_owner"]}
    assert _still_held(db) == {item, erased, lost}
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone() == (0,)
    with pytest.raises(ValueError):
        _run(mode=mode, act=True, skip=[item[:8]])
    _run(mode=mode, act=True, skip=[item.upper()])
    assert _saved(db, mode)["held"][item] == ["skipped"]
    assert _still_held(db) == {item, erased, lost}
    _run(mode=mode, act=True)
    assert _saved(db, mode)["released"] == [item]
    assert _still_held(db) == {erased, lost}
    assert ingest.ingest_thread(db, "email", "w", "t", T0)[0] == "versioned"
    assert _usable_thread(db, "w")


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
        ("deleteditems", "zebra", "box-a@example.test", ["not_found", "removed_by_owner"]),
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
                }
            ]
        }
    with caplog.at_level(logging.INFO):
        _run(mode=mode)
    counted = _saved(db, mode)
    assert (counted["would_release"], counted["held"]) == (
        ([], {item: kinds}) if kinds else ([item], {})
    )
    assert db.execute("SELECT count(*) FROM cmap.mail_occurrence").fetchone() == (0,)
    assert not _usable_thread(db, "m")
    for shown in (json.dumps(counted), caplog.text):
        assert not [word for word in PRIVATE if word.lower() in shown.lower()]
    _run(mode=mode, act=True)
    ingest.ingest_thread(db, "email", "m", "t", T0)
    assert _usable_thread(db, "m") is (not kinds)
    assert _saved(db, mode).get("released") == ([] if kinds else [item])
