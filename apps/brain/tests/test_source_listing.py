"""#1920: the passage listing reads documents from source_listing_idx alone."""

from __future__ import annotations

import uuid
from typing import Any

from brain.answer import answer as A
from brain.db import run_sql
from brain.migrate import SQL_DIR
from brain.visibility import source_visible_sql


def _source(db: Any, tag: str, **columns: Any) -> str:
    values = {
        "kind": "text",
        "title": tag,
        "storage_path": f"test/{tag}.txt",
        "sha256": uuid.uuid4().hex,
        "bytes": 1,
        **columns,
    }
    row = db.execute(
        f"INSERT INTO cmap.source ({', '.join(values)}) "
        f"VALUES ({', '.join(['%s'] * len(values))}) RETURNING id::text",
        list(values.values()),
    ).fetchone()
    return str(row[0])


def test_long_errors_and_long_employee_lists_never_break_the_index(db: Any) -> None:
    run_sql(SQL_DIR / "186_source_listing_idx.sql")
    long = _source(db, "long", read_error="é" * 4000)
    _source(
        db,
        "shared",
        visibility_scope="restricted",
        allowed_employee_ids=[uuid.uuid4() for _ in range(500)],
    )
    db.execute(
        "UPDATE cmap.source SET read_error = %s WHERE id = %s", ("x" * 9000, long)
    )
    db.commit()
    kept = db.execute(
        "SELECT length(read_error) FROM cmap.source WHERE id = %s", (long,)
    ).fetchone()[0]
    assert kept == 500


def test_the_listing_form_shows_each_person_the_same_documents(db: Any) -> None:
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    _source(db, "open")
    for tag, who in (("first", first), ("second", second)):
        _source(db, tag, visibility_scope="restricted", allowed_employee_ids=[who])
    _source(db, "nobody", visibility_scope="restricted")
    db.commit()
    for employee in (first, second, str(uuid.uuid4()), None):
        where, params = source_visible_sql("s", employee)
        listing = A._listing_where(where)
        # visibility.py and answer.py must word the restricted test alike.
        assert ("own.allowed_employee_ids" in listing) == (employee is not None)
        query = "SELECT s.title FROM cmap.source s WHERE {} ORDER BY 1"
        assert (
            db.execute(query.format(listing), params).fetchall()
            == db.execute(query.format(where), params).fetchall()
        )


def test_the_listing_needs_no_document_rows(db: Any) -> None:
    run_sql(SQL_DIR / "186_source_listing_idx.sql")
    db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, ingest_tier) "
        "SELECT 'text', 'm' || n, 'test/m' || n, md5(n::text) || n, 1, "
        "CASE WHEN n % 20 = 0 THEN 'full' ELSE 'rag_only' END "
        "FROM generate_series(1, 4000) n"
    )
    db.commit()
    db.autocommit = True
    db.execute("VACUUM ANALYZE cmap.source")
    db.execute("SET enable_seqscan = off")
    where, params = source_visible_sql("s", str(uuid.uuid4()))
    plan = "\n".join(
        row[0]
        for row in db.execute(
            "EXPLAIN SELECT s.id FROM cmap.source s WHERE s.ingest_tier != 'rag_only' "
            "AND " + A._listing_where(where),
            params,
        ).fetchall()
    )
    assert "Index Only Scan using source_listing_idx" in plan, plan
