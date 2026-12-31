"""#1920: a report's questions are found by ``why`` (sql/178), then by a
fingerprint of their entity list (sql/197, 198), never by comparing the lists."""

from typing import Any
from uuid import uuid4

from brain.intake import private_reports
from brain.migrate import SQL_DIR, build_concurrent_indexes


def _question(db: Any, question: str, why: str, entity: str, source: str) -> None:
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, source_ids) "
        "VALUES (%s, %s, %s::uuid[], 'open', %s::uuid[])",
        (question, why, [entity], [source]),
    )


def test_only_the_reports_own_questions_are_read_and_held(db: Any) -> None:
    report, old, new, other, entity = (str(uuid4()) for _ in range(5))
    title = f"Report {report}"
    db.execute(
        "INSERT INTO cmap.community (id, level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (%s, 0, %s, 'Orders ship.', '[]', %s::uuid[], 1, 'h', %s::uuid[])",
        (report, title, [entity], [old]),
    )
    _question(db, "Mine?", title, entity, other)
    _question(db, "Other entities?", title, str(uuid4()), other)
    _question(db, "Other report?", f"Report {uuid4()}", entity, other)

    private_reports.hold(db, {old: new}, removed=[old])

    cites = dict(
        db.execute(
            "SELECT question, %s::uuid = ANY(source_ids) FROM cmap.open_question "
            "WHERE entity_ids && %s::uuid[] OR why = %s",
            (old, [entity], title),
        ).fetchall()
    )
    assert cites == {"Mine?": True, "Other entities?": False, "Other report?": False}
    lines = private_reports._texts(db, report)[1]
    assert "Mine?" in lines
    assert not {"Other entities?", "Other report?"} & set(lines)


def test_the_lookup_reads_the_why_index_and_takes_a_long_why(db: Any) -> None:
    db.commit()
    build_concurrent_indexes()
    db.execute("SET LOCAL enable_seqscan = off")
    plan = "\n".join(
        r[0]
        for r in db.execute(
            "EXPLAIN (COSTS OFF) " + private_reports._ASKED, (str(uuid4()),)
        ).fetchall()
    )
    assert "open_question_why_idx" in plan
    assert not any("Cond:" in line and "entity_ids" in line for line in plan.splitlines())
    # Random text does not compress: a btree on why would refuse this row.
    long_why = " ".join(str(uuid4()) for _ in range(200))
    _question(db, "Long?", long_why, str(uuid4()), str(uuid4()))


def _report(db: Any, title: str, entity: str, source: str) -> str:
    report = str(uuid4())
    db.execute(
        "INSERT INTO cmap.community (id, level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (%s, 0, %s, 'Orders ship.', '[]', %s::uuid[], 1, 'h', %s::uuid[])",
        (report, title, [entity], [source]),
    )
    return report


def _stale_keys(db: Any) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.open_question q LEFT JOIN cmap.question_list_key k "
        "ON k.question_id = q.id "
        "WHERE k.list_key IS DISTINCT FROM md5(q.entity_ids::text)::uuid"
    ).fetchone()[0]


def test_every_question_keeps_the_fingerprint_of_its_list(db: Any) -> None:
    _question(db, "Kept?", "Title", str(uuid4()), str(uuid4()))
    assert _stale_keys(db) == 0
    db.execute(
        "UPDATE cmap.open_question SET entity_ids = %s::uuid[]", ([str(uuid4())],)
    )
    assert _stale_keys(db) == 0
    db.execute("DELETE FROM cmap.question_list_key")
    db.execute((SQL_DIR / "198_question_list_key_fill.sql").read_text(encoding="utf-8"))
    assert _stale_keys(db) == 0


def test_a_question_without_a_fingerprint_is_still_held_with_its_report(
    db: Any,
) -> None:
    old, new, entity = (str(uuid4()) for _ in range(3))
    report = _report(db, "Unkeyed report", entity, old)
    _question(db, "Early?", "Unkeyed report", entity, str(uuid4()))
    db.execute("DELETE FROM cmap.question_list_key")

    private_reports.hold(db, {old: new}, removed=[old])

    assert db.execute(
        "SELECT %s::uuid = ANY(source_ids) FROM cmap.open_question", (old,)
    ).fetchone()[0]
    assert "Early?" in private_reports._texts(db, report)[1]


def test_a_question_that_cites_the_old_version_is_not_written_again(db: Any) -> None:
    old, new, entity = (str(uuid4()) for _ in range(3))
    _report(db, "Twice report", entity, old)
    _question(db, "Once?", "Twice report", entity, str(uuid4()))
    private_reports.hold(db, {old: new}, removed=[old])
    first = db.execute("SELECT ctid::text FROM cmap.open_question").fetchone()[0]

    private_reports.hold(db, {old: new}, removed=[old])

    assert (
        db.execute("SELECT ctid::text FROM cmap.open_question").fetchone()[0] == first
    )
