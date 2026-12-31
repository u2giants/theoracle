"""#1920: a report's question lists only the entries its words name (sql/203).
Which report it belongs to is the fingerprint of all the report's members, so a
list that is short or empty never decides what is held, hidden or kept."""

from typing import Any
from uuid import uuid4

import pytest

from brain.contradictions import question_shown_sql
from brain.graph import communities
from brain.intake import private_reports
from brain.migrate import SQL_DIR

VERDICT = {"importance": 3, "person": "", "department": "", "answered": False}


def _entity(db: Any, name: str, alias: str | None = None) -> str:
    entity = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES ('Organization', %s) "
        "RETURNING id::text",
        (name,),
    ).fetchone()[0]
    if alias:
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name) "
            "VALUES (%s, 'Organization', %s)",
            (entity, alias),
        )
    return str(entity)


def _source(db: Any) -> str:
    name = str(uuid4())
    return str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state) "
            "VALUES ('text', %s, %s, %s, 10, 'read') RETURNING id::text",
            (name, f"cmap/test/{name}", f"sha-{name}"),
        ).fetchone()[0]
    )


def _report(db: Any, title: str, members: list[str], source: str) -> str:
    report = str(uuid4())
    db.execute(
        "INSERT INTO cmap.community (id, level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (%s, 0, %s, 'Orders ship.', '[]', %s::uuid[], 1, 'h', %s::uuid[])",
        (report, title, members, [source]),
    )
    return report


def _ask(db: Any, title: str, question: str, members: list[str], source: str) -> None:
    communities._insert_open_questions(
        db, {"title": title}, members, [source], [(question, VERDICT)]
    )


def _column(db: Any, question: str, column: str) -> Any:
    return db.execute(
        f"SELECT {column} FROM cmap.open_question q WHERE question = %s",  # noqa: S608
        (question,),
    ).fetchone()[0]


def _shown(db: Any) -> list[str]:
    shown, params = question_shown_sql("q")
    return [
        r[0]
        for r in db.execute(
            f"SELECT question FROM cmap.open_question q WHERE {shown}",  # noqa: S608
            params,
        ).fetchall()
    ]


def test_a_question_lists_only_the_members_its_words_name(db: Any) -> None:
    named = _entity(db, "Northwind Traders")
    by_alias = _entity(db, "Contoso Holdings", alias="contoso")
    plural = _entity(db, "Sample Room")
    silent = _entity(db, "Fabrikam")
    short = _entity(db, "Al")
    part = _entity(db, "Wind")
    outsider = _entity(db, "Adventure Works")
    members = [named, by_alias, plural, silent, short, part]
    text = "Do Northwind Traders, Contoso and Al use the sample rooms at Adventure Works?"

    _ask(db, "Title", text, members, _source(db))

    assert set(map(str, _column(db, text, "entity_ids"))) == {named, by_alias, plural}
    assert outsider not in members
    assert db.execute(
        "SELECT k.list_key = md5(%s::uuid[]::text)::uuid FROM cmap.question_list_key k "
        "JOIN cmap.open_question q ON q.id = k.question_id WHERE q.question = %s",
        (members, text),
    ).fetchone()[0]


def test_a_question_names_twenty_at_most(db: Any) -> None:
    members = [_entity(db, f"Vendor{n:02d}") for n in range(25)]
    text = "Who buys from " + " ".join(f"Vendor{n:02d}" for n in range(25)) + "?"
    _ask(db, "Title", text, members, _source(db))
    assert len(_column(db, text, "entity_ids")) == 20


def test_a_question_that_names_nobody_still_goes_with_its_source(db: Any) -> None:
    """Held, restored and hidden by the report's fingerprint and the sources."""
    old, new, other = _source(db), _source(db), _source(db)
    members = [_entity(db, "Northwind"), _entity(db, "Fabrikam")]
    report = _report(db, "Shared title", members, old)
    _report(db, "Shared title", [_entity(db, "Contoso")], other)
    _ask(db, "Shared title", "How is it approved?", members, other)
    other_members = [str(i) for i in db.execute(
        "SELECT entity_ids FROM cmap.community WHERE id <> %s", (report,)
    ).fetchone()[0]]
    _ask(db, "Shared title", "Who checks it?", other_members, other)
    assert _column(db, "How is it approved?", "entity_ids") == []
    assert _column(db, "Who checks it?", "entity_ids") == []

    private_reports.hold(db, {old: new}, removed=[old])

    cites = "%s = ANY(source_ids::text[])"
    assert db.execute(
        f"SELECT question FROM cmap.open_question WHERE {cites}", (old,)  # noqa: S608
    ).fetchall() == [("How is it approved?",)]
    assert "How is it approved?" in private_reports._texts(db, report)[1]
    assert "Who checks it?" not in private_reports._texts(db, report)[1]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE cmap.source SET retracted_at = now() WHERE id = %s",
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s",
    ],
)
def test_a_question_that_names_nobody_is_hidden_with_its_source(
    db: Any, change: str
) -> None:
    source = _source(db)
    _ask(db, "Title", "How is it approved?", [_entity(db, "Northwind")], source)
    assert _shown(db) == ["How is it approved?"]

    db.execute(change, (source,))

    assert _shown(db) == []


def test_empty_lists_of_two_areas_never_count_as_one_area(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    from brain.config import get_settings
    from brain.resolve.resolve import _Frontier

    source = _source(db)
    kept_members = [_entity(db, "Northwind")]
    gone_members = [_entity(db, "Fabrikam")]
    kept = _report(db, "Kept", kept_members, source)
    _report(db, "Rewritten", gone_members, source)
    _ask(db, "Kept", "How is it approved?", kept_members, source)
    _ask(db, "Rewritten", "Who checks it?", gone_members, source)
    monkeypatch.setattr(
        communities,
        "_vet_question_groups",
        lambda conn, groups, *_, **__: [{q: VERDICT for q in qs} for qs, _people in groups],
    )
    monkeypatch.setattr(communities, "_worth_asking", lambda verdicts, _: list(verdicts))
    db.commit()
    now = db.execute("SELECT now() + interval '1 hour'").fetchone()[0]
    settings = get_settings()

    retired = communities._refresh_open_questions(
        db, now, {kept}, _Frontier(settings, "reports"), settings
    )

    assert retired == 1
    assert _column(db, "How is it approved?", "state") == "open"
    assert _column(db, "Who checks it?", "state") == "dismissed"


def test_waiting_long_lists_are_shortened_and_kept(db: Any) -> None:
    named = _entity(db, "Northwind")
    members = [named] + [_entity(db, f"Vendor{n:02d}") for n in range(24)]
    for question, why, state in (
        ("Does Northwind ship?", "Report", "open"),
        ("Closed, does Northwind ship?", "Report", "answered"),
        ("Which is right about Northwind?", "Sources disagree: dates", "open"),
    ):
        db.execute(
            "INSERT INTO cmap.open_question (question, why, entity_ids, state) "
            "VALUES (%s, %s, %s::uuid[], %s)",
            (question, why, members, state),
        )

    db.execute((SQL_DIR / "204_question_names.sql").read_text(encoding="utf-8"))

    lengths = dict(
        db.execute("SELECT question, cardinality(entity_ids) FROM cmap.open_question").fetchall()
    )
    assert lengths == {
        "Does Northwind ship?": 1,
        "Closed, does Northwind ship?": 25,
        "Which is right about Northwind?": 25,
    }
    # The fingerprint stays the report's, and the old list can be put back.
    assert db.execute(
        "SELECT k.list_key = md5(%s::uuid[]::text)::uuid FROM cmap.question_list_key k "
        "JOIN cmap.open_question q ON q.id = k.question_id WHERE q.question = %s",
        (members, "Does Northwind ship?"),
    ).fetchone()[0]
    saved = db.execute("SELECT entity_ids FROM cmap.question_list_before_names").fetchall()
    assert [[str(i) for i in row[0]] for row in saved] == [members]
