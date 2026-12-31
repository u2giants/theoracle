"""A number taken for a password comes back from the mailbox; a password does not."""

from __future__ import annotations

from typing import Any

import pytest

from brain.intake import ingest, numbers_back
from brain.intake.passwords import PASSWORD_REMOVED, Removed
from tests.test_held_copies import _copy, _run, _saved
from tests.test_held_copies import boxes as boxes
from tests.test_held_copies import privacy_checks as privacy_checks
from tests.test_intake_screen import T0

CUT = f"{PASSWORD_REMOVED} <https://t1.co/z>"
WHOLE = "zebra <https://t1.co/z>"  # what the mailbox answers


def _cut(db: Any, name: str, box: str, text: str = CUT) -> str:
    item = _copy(db, name, box, text, f"{text} history")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', %s, 'kept', 1)",
        (name,),
    )
    db.commit()
    return item


def _text(db: Any, item: str) -> str:
    row = db.execute("SELECT body_text FROM cmap.intake_item WHERE id = %s", (item,)).fetchone()
    db.commit()
    return row[0]


def test_only_the_named_email_gets_its_number_back(db: Any, boxes: dict[str, Any]) -> None:
    item, other = _cut(db, "one", "a"), _cut(db, "two", "a")
    ingest.ingest_thread(db, "email", "one", "t", T0)
    db.commit()
    _run(mode="numbers_back", ids=[item])
    assert _saved(db, "numbers_back")["would_put_back"] == [item] and _text(db, item) == CUT
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["put_back"] == [item]
    assert _text(db, item) == WHOLE and _text(db, other) == CUT
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'intake_ingest' "
        "AND payload->>'thread_prefix' = 'one' AND state = 'queued'"
    ).fetchone() == (1,)
    assert ingest.ingest_thread(db, "email", "one", "t", T0)[0] == "versioned"
    db.commit()


@pytest.mark.parametrize(
    ("box", "text", "why"),
    [
        ("words", CUT, "text:"),
        ("a", CUT.replace("/z>", "/other>"), "links"),
        ("a", CUT.replace("/z>", "/z?utm_source=b>"), "links"),
        ("trash", CUT, "deleted_by_someone"),
        ("gone", CUT, "unreadable"),
        ("secretly", CUT, "marked_private"),
        ("a", WHOLE, "nothing_removed"),
    ],
)
def test_any_other_difference_leaves_the_email_alone(
    db: Any, boxes: dict[str, Any], box: str, text: str, why: str
) -> None:
    item = _cut(db, "m", box, text)
    _run(mode="numbers_back", ids=[item], act=True)
    assert any(kind.startswith(why) for kind in _saved(db, "numbers_back")["held"][item])
    assert _text(db, item) == text


def test_a_real_password_stays_out(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut_again(rows: list[dict[str, Any]], _conn: Any) -> Removed:
        for row in rows:
            row["body_text"] = CUT
            row["raw"] = row["raw"] | {
                "uniqueBody": {"content": CUT},
                "body": {"content": f"{CUT} history"},
            }
        return Removed(1, False)

    item = _cut(db, "m", "a")
    monkeypatch.setattr(numbers_back, "strip_passwords", cut_again)
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["still_removed"]}
    assert _text(db, item) == CUT


X = PASSWORD_REMOVED


@pytest.mark.parametrize(
    ("before", "after", "stays_out"),
    [
        (f"I received two DHL code:\n{X}\n\n{X}\n\nOk?", "I received two DHL code:\r\n481516\r\n002342\r\nOk?",
         {"481516", "002342"}),
        (f"Order {X} is ready.\nThe password is:\n{X}", "Order 2AB345 is ready.\nThe password is:\nGarden",
         {"Garden"}),
        (f"Your login: {X}", "Your login: 2AB345", {"2AB345"}),
        (f"shop.test/\nme@pop.test<mailto:me@pop.test>\n{X}", "shop.test/\nme@pop.test<mailto:me@pop.test>\nGarden",
         {"Garden"}),
        (f"me@pop.test\n{X}", "me@pop.test\n2AB345", set()),
        *(
            (f"{label}: {X}", f"{label}: 7325538", {"7325538"})
            for label in (
                "Last digits of your ID card", "Identity number", "身份证号码", "Passport",
                "Social Security", "SSN", "Tax ID", "Taxpayer number", "EIN", "TIN", "税号",
                "Bank account", "Account number", "Routing", "IBAN", "SWIFT", "银行",
            )
        ),
        *((f"{label}\n{X}", f"{label}\n7325538", {"7325538"}) for label in ("TIN", "Bank acct:", "Acct:")),
        # A tin sign is a product, not a tax number.
        (f"license tin sign\n{X}", "license tin sign\n7325538", set()),
        # A mark is no word for a password itself, nor is one that stands far above.
        (f"PO {X} and {X}", "PO 2AB345 and AB12CDEF01", set()),
        (f"Password help\na\nb\nc\n{X}", "Password help\na\nb\nc\n2AB345", set()),
        (f"Codes: {X} {X}", "Codes: 2AB345 ABCDEF20-ABCDEF-123456", set()),
        (f"password {X} for {X}", f"password {X} for 2AB345", {"2AB345"}),
        (f"see {X} now", "see 2AB345 later", None),
    ],
)
def test_a_value_beside_a_word_for_a_secret_is_named(
    before: str, after: str, stays_out: set[str] | None
) -> None:
    marks = numbers_back._compare_marks(before, after)
    assert (marks and marks[1]) == stays_out


def test_the_report_names_the_places_that_stay_out(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """By number, never the value: in the history the value stays out, above it comes back."""

    def cut_history(rows: list[dict[str, Any]], _conn: Any) -> Removed:
        for row in rows:
            row["raw"] = row["raw"] | {"body": {"content": f"{CUT} history"}}
        return Removed(1, False)

    item = _cut(db, "m", "a")
    monkeypatch.setattr(numbers_back, "strip_passwords", cut_history)
    _run(mode="numbers_back", ids=[item])
    assert _saved(db, "numbers_back")["proved_by"] == {f"some_left {item} {{'body': [1]}}": 1}


def test_a_password_the_check_misses_stays_out(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _cut(db, "m", "a")
    monkeypatch.setattr(numbers_back, "beside_secret_word", lambda value, *_: value == "zebra")
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["still_removed"]}
    assert _text(db, item) == CUT


def test_a_value_that_is_still_there_is_not_taken_out(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _cut(db, "m", "a")
    monkeypatch.setattr(
        numbers_back, "strip_passwords", lambda *_: Removed(1, False, ("history",))
    )
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["takes_more_out"]}
    assert _text(db, item) == CUT


def test_a_number_is_back_in_the_conversation_too(
    db: Any, boxes: dict[str, Any], storage: Any
) -> None:
    """Not the older version with the same words: its number was taken out since."""

    def ingested() -> tuple[str, str]:
        outcome = ingest.ingest_thread(db, "email", "m", "t", T0)[0]
        source = db.execute(
            "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'm'"
        ).fetchone()[0]
        db.commit()
        return outcome, source

    item = _cut(db, "m", "a", WHOLE)
    first = ingested()[1]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 5)",
        (first, WHOLE),
    )
    ingest._clean_versions(db, "email", "m", Removed(1, False, ("zebra",)))
    assert "zebra" not in storage.objects[f"cmap/{first}/thread.json"].decode()
    db.execute(
        "UPDATE cmap.intake_item SET body_text = %s, "
        "raw = replace(raw::text, 'zebra', %s)::jsonb WHERE id = %s",
        (CUT, PASSWORD_REMOVED, item),
    )
    assert ingested()[0] == "versioned"

    _run(mode="numbers_back", ids=[item], act=True)
    assert _text(db, item) == WHOLE
    outcome, back = ingested()
    assert outcome == "versioned" and back != first
    stored = storage.objects[f"cmap/{back}/thread.json"].decode()
    assert "zebra" in stored and f'"reassembled_from": "{first}"' in stored
    assert ingested() == ("unchanged", back)


def _read_conversation(db: Any) -> Any:
    """A stored conversation with one passage; the id of the passage."""
    _cut(db, "m", "a", WHOLE)
    ingest.ingest_thread(db, "email", "m", "t", T0)
    return db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT source_id, 0, '{}'::jsonb, 'x', 5 FROM cmap.intake_thread "
        "WHERE thread_key = 'm' RETURNING id"
    ).fetchone()[0]


def _mention(db: Any, chunk: Any, name: str, quote: str, entity: Any = None) -> Any:
    return db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "quote, entity_id) VALUES (%s, 'System', %s, lower(%s), %s, %s) RETURNING id",
        (chunk, name, name, quote, entity),
    ).fetchone()[0]


def _entry(db: Any, name: str, *spellings: str) -> Any:
    entity = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES ('System', %s) RETURNING id",
        (name,),
    ).fetchone()[0]
    for spelling in spellings:
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, source) "
            "VALUES (%s, 'System', %s, 'resolve')",
            (entity, spelling),
        )
    return entity


def _name(db: Any, mention: Any) -> Any:
    return db.execute(
        "SELECT surface_name, normalized_name, quote, entity_id FROM cmap.mention WHERE id = %s",
        (mention,),
    ).fetchone()


def test_a_removed_password_leaves_the_names_too(
    db: Any, boxes: dict[str, Any], storage: Any
) -> None:
    """A password that was read as a name; the real name beside it stays (#520)."""
    chunk = _read_conversation(db)
    portal = _entry(db, "Zebra7", "portal", "zebra7")
    other = _entry(db, "Login", "login")
    db.execute("UPDATE cmap.entity SET description = 'The code is Zebra7' WHERE id = %s", (other,))
    _mention(db, chunk, "Login", "Portal login is Zebra7", other)
    only = _entry(db, "Zebra8", "zebra8")
    kept = _mention(db, chunk, "Portal", "Portal login is Zebra7", portal)
    gone = _mention(db, chunk, "Zebra7", "Portal login is Zebra7", portal)
    _mention(db, chunk, "Zebra8", "or Zebra8", only)
    ingest._clean_versions(db, "email", "m", Removed(2, False, ("Zebra7", "Zebra8")))

    quote = f"Portal login is {PASSWORD_REMOVED}"
    assert _name(db, kept) == ("Portal", "portal", quote, portal)
    assert _name(db, gone) == (PASSWORD_REMOVED, "password removed", quote, None)
    shown = "SELECT canonical_name, description FROM cmap.entity WHERE id = %s"
    assert db.execute(shown, (portal,)).fetchone() == ("Portal", None)
    assert db.execute(shown, (other,)).fetchone() == ("Login", f"The code is {PASSWORD_REMOVED}")
    names = {n for (n,) in db.execute("SELECT normalized_name FROM cmap.entity_alias").fetchall()}
    assert "portal" in names and not any("zebra" in n for n in names)
    assert not db.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (only,)).fetchone()


def test_the_mentions_of_an_entry_that_keeps_its_name_are_not_counted(
    db: Any, boxes: dict[str, Any], storage: Any
) -> None:
    """Counting those of a large entry took over a minute, with the intake lock held (#520)."""
    chunk = _read_conversation(db)
    keeps, loses = _entry(db, "Login", "login"), _entry(db, "Zebra7", "portal", "zebra7")
    _mention(db, chunk, "Login", "Login is Zebra7", keeps)
    _mention(db, chunk, "Portal", "The Portal is up", loses)
    _mention(db, chunk, "Zebra7", "Login is Zebra7", loses)
    looked_up: dict[Any, Any] = {}

    class Conn:
        def execute(self, sql: str, *args: Any) -> Any:
            if "SELECT e.id, e.canonical_name" in sql:
                looked_up.update((row[0], row[3]) for row in db.execute(sql, *args).fetchall())
            return db.execute(sql, *args)

    ingest._clean_versions(Conn(), "email", "m", Removed(1, False, ("Zebra7",)))
    assert looked_up == {keeps: None, loses: "Portal"}


def test_an_ordinary_name_that_is_also_a_password_stays(
    db: Any, boxes: dict[str, Any], storage: Any
) -> None:
    chunk = _read_conversation(db)
    portal = _entry(db, "Portal", "portal")
    mention = _mention(db, chunk, "Portal", "The Portal is down", portal)
    ingest._clean_versions(db, "email", "m", Removed(1, False, (), (("Portal", "Portal"),)))
    assert _name(db, mention) == ("Portal", "portal", "The Portal is down", portal)


@pytest.mark.parametrize("count", [0, 51])
def test_it_needs_a_short_list(db: Any, boxes: dict[str, Any], count: int) -> None:
    with pytest.raises(ValueError, match="1 to 50"):
        _run(mode="numbers_back", ids=["x"] * count, act=True)
