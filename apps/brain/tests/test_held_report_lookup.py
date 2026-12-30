"""#1920 (sql/178): a report's questions are found by ``why`` first, then entities."""

from typing import Any
from uuid import uuid4

from brain.intake import private_reports
from brain.migrate import build_concurrent_indexes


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
