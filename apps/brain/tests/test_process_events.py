"""Object-centric event log, qualified links, OCEL 2.0 and coverage (Step 2.3).

Every identifier below is synthetic: no real staff, customers, vendors or SKUs.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Json

from brain.extract.events import (
    EventError,
    coverage_ledger,
    export_ocel,
    journey,
    ocel_sets,
    ocel_version,
    upsert_event,
)
from brain.extract.structured import extract_clickup_header, map_tabular_source
from brain.intake.clickup import header_text
from brain.intake.retract import retract_or_delete_source_data
from brain.read.chunk import Chunk
from brain.read.pipeline import _store_chunks
from brain.read.transcript import Turn, pack_turns

CREATED_MS = 1767225600000  # 2026-01-01T00:00:00Z
T0 = datetime(2026, 1, 3, 12, tzinfo=UTC)


def _task(status: str) -> dict[str, Any]:
    return {
        "id": "tsk900",
        "team_id": "team42",
        "date_created": str(CREATED_MS),
        "name": "Ship sample mug",
        "list": {"id": "list7", "name": "Synthetic Ops"},
        "status": {"status": status},
        "assignees": [{"username": "Zed Example"}],
        "due_date": "",
        "dependencies": [],
    }


def _clickup_version(db: Any, status: str, observed: datetime) -> tuple[str, str, str]:
    """One stored version of the synthetic task thread; returns (source, chunk, text)."""
    task = _task(status)
    chunk = pack_turns([Turn(speaker="ClickUp", t0=None, text=header_text(task))])[0]
    digest = hashlib.sha256(f"{status}{observed}".encode()).hexdigest()
    source_id = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
            "created_at) VALUES ('transcript', 'ClickUp: synthetic', 'test/cu', %s, 1, "
            "'clickup', %s) RETURNING id",
            (digest, observed),
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, source_id) "
        "VALUES ('clickup', 'tsk900', 'synthetic', %s) ON CONFLICT (origin, thread_key) "
        "DO UPDATE SET source_id = EXCLUDED.source_id",
        (source_id,),
    )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, body_text, raw) "
        "VALUES ('clickup', 'task:tsk900:header', 'tsk900', %s, %s) "
        "ON CONFLICT (origin, external_id) DO UPDATE SET raw = EXCLUDED.raw",
        (chunk.text, Json(task)),
    )
    chunk_id = str(
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, %s, %s, %s) RETURNING id",
            (source_id, Json(chunk.locator), chunk.text, chunk.token_count),
        ).fetchone()[0]
    )
    db.commit()
    return source_id, chunk_id, chunk.text


def _events(db: Any) -> list[tuple]:
    return db.execute(
        "SELECT activity, occurred_at, occurred_at_lower, occurred_at_upper, "
        "attributes->>'timestamp_semantics', quote FROM cmap.process_event "
        "ORDER BY occurred_at, activity"
    ).fetchall()


def test_clickup_status_transition_emits_bounded_ocel_event_and_coverage(db: Any):
    created = datetime(2026, 1, 1, tzinfo=UTC)
    s1, c1, text1 = _clickup_version(db, "open", T0)
    extract_clickup_header(db, s1, c1, text1)
    db.commit()
    events = _events(db)
    assert [e[0] for e in events] == ["Task created", "Status: open"]
    assert events[0][1] == created and events[0][4] == "exact"
    # First observation: bounded by creation and this poll, never exact.
    assert events[1][1:5] == (T0, created, T0, "poll_bounded")
    assert all(e[5] in text1 for e in events)
    cov = db.execute(
        "SELECT scope_key, completeness_kind, observed_from, observed_to, "
        "assumptions->'event_log_assumptions'->>'timestamp_semantics' "
        "FROM cmap.process_coverage WHERE object_type = 'task'"
    ).fetchall()
    assert cov[0][:4] == ("clickup:team:team42", "partial_snapshot", created, T0)
    assert "no exact transition time" in cov[0][4]

    # Duplicate delivery of the same version changes nothing.
    extract_clickup_header(db, s1, c1, text1, force=True)
    db.commit()
    assert _events(db) == events

    # The next poll sees a new status: bounded by the two observations.
    t1 = T0 + timedelta(hours=20)
    s2, c2, text2 = _clickup_version(db, "shipped", t1)
    extract_clickup_header(db, s2, c2, text2)
    db.commit()
    latest = _events(db)[-1]
    assert latest[0] == "Status: shipped"
    assert latest[1:5] == (t1, T0, t1, "poll_bounded")
    assert db.execute(
        "SELECT completeness_kind, observed_to FROM cmap.process_coverage "
        "WHERE object_type = 'task'"
    ).fetchone() == ("prospective_poll", t1)
    assert db.execute(
        "SELECT attributes->>'previous_status' FROM cmap.process_event "
        "WHERE activity = 'Status: shipped'"
    ).fetchone() == ("open",)
    assert not any("duration" in json.dumps(e[4] or "") for e in _events(db))


# ----------------------------------------------------------------- CSV

CSV_TEXT = (
    "Row,Order,Line,SKU,Revision,Sample,Shipment,Customer,Milestone,Date\n"
    "r1,ORD-1,1,SKU-9,A,,,Acme Example,Order line booked,2026-03-01\n"
    "r2,ORD-2,1,SKU-9,B,,,Acme Example,Order line booked,2026-03-02\n"
    "r3,,,SKU-9,A,SMP-A,,,Sample approved,2026-02-20\n"
    "r4,,,SKU-9,B,SMP-B,,,Sample approved,2026-02-21\n"
    "r5,ORD-1,1,SKU-9,A,,SHP-1,,Shipped,2026-03-10\n"
    "r6,ORD-1,1,SKU-9,A,,SHP-2,,Shipped,2026-03-15\n"
    "r7,ORD-3,1,SKU-7,,,,,Order line booked,2026-03-03\n"
    "r8,,,SKU-7,,SMP-X,,,Sample approved,2026-02-01\n"
    "r9,,,SKU-7,,SMP-Y,,,Sample approved,2026-02-02\n"
    "r10,ORD-1,2,SKU-5,,,,,,2026-03-01\n"
)
EVENT_MAPPING = {
    "name": "synthetic-orders",
    "match_filename_pattern": "*orders*.csv",
    "primary_entity_type": "Product",
    "key_col": "SKU",
    "column_map": {},
    "event_col_map": {
        "namespace": "synthetic-erp",
        "activity_col": "Milestone",
        "timestamp_col": "Date",
        "row_key_col": "Row",
        "revision_col": "Revision",
        "object_cols": {
            "order": "Order",
            "order_line": "Line",
            "sku": "SKU",
            "sample": "Sample",
            "shipment": "Shipment",
            "customer": "Customer",
        },
        "links": [
            {"from": "order_line", "to": "order", "qualifier": "part_of"},
            {"from": "order_line", "to": "sku", "qualifier": "requests"},
            {"from": "shipment", "to": "order_line", "qualifier": "fulfills"},
            {"from": "sample", "to": "sku", "qualifier": "represents"},
            {"from": "order", "to": "customer", "qualifier": "placed_by"},
        ],
    },
}


def _seed_csv(db: Any, text: str = CSV_TEXT, filename: str = "Orders 2026.csv") -> str:
    from brain.read.office import read_delimited

    data = text.encode()
    source_id = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, original_filename, storage_path, "
            "sha256, bytes) VALUES ('text', %s, %s, 'test/orders.csv', %s, %s) "
            "RETURNING id",
            (filename, filename, hashlib.sha256(data).hexdigest(), len(data)),
        ).fetchone()[0]
    )
    for ordinal, chunk in enumerate(read_delimited(text, "csv")):
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, %s)",
            (source_id, ordinal, Json(chunk.locator), chunk.text, chunk.token_count),
        )
    db.commit()
    return source_id


def _add(client: Any, admin_headers: dict[str, str], body: dict) -> Any:
    response = client.post("/structured-mappings", json=body, headers=admin_headers)
    assert response.status_code == 200, response.text
    return response


def test_csv_milestone_links_order_sku_sample(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    _add(client, admin_headers, EVENT_MAPPING)
    source_id = _seed_csv(db)
    totals = map_tabular_source(db, source_id)
    assert totals["events"] == 9  # r10 has no milestone: reported, not guessed
    notes = db.execute(
        "SELECT read_notes->'structured_mapping'->'errors' FROM cmap.source WHERE id = %s",
        (source_id,),
    ).fetchone()[0]
    assert any("event row needs" in e["reason"] for e in notes)

    j = journey(db, "synthetic-erp", "ORD-1")
    assert [line["order_line"] for line in j["lines"]] == ["ORD-1#1"]
    line = j["lines"][0]
    assert [s["sku"] for s in line["skus"]] == ["SKU-9@rev:A"]
    # The revision ties exactly one sample; revision B's sample never appears.
    assert [a["from_key"] for a in line["skus"][0]["artifacts"]] == ["SMP-A"]
    assert sorted(s["from_key"] for s in line["shipments"]) == ["SHP-1", "SHP-2"]
    assert [p["to_key"] for p in line["parties"]] == ["Acme Example"]
    text = db.execute(
        "SELECT string_agg(text, E'\\n') FROM cmap.chunk WHERE source_id = %s",
        (source_id,),
    ).fetchone()[0]
    flat = json.dumps(j)
    assert "ORD-2" not in flat and "SMP-B" not in flat  # no shared-SKU/customer hop
    for edge in [*line["evidence"], *line["shipments"], *line["skus"][0]["evidence"]]:
        assert edge["quote"] in text and edge["source_id"] == source_id

    # Same SKU without a revision and two samples: ambiguous, so unknown.
    j3 = journey(db, "synthetic-erp", "ORD-3")
    assert j3["lines"][0]["skus"][0]["artifacts"] == "unknown"

    ledger = {r["object_type"]: r for r in coverage_ledger(db)}
    assert ledger["order"]["has_full_export"] is True
    assert ledger["order"]["qualifies"] is False  # far below 30 cases


def test_event_requires_matching_chunk_source_pair_and_updates_on_correction(db: Any):
    source_a = _seed_csv(db)
    source_b = _seed_csv(db, CSV_TEXT + "r11,ORD-4,1,SKU-1,,,,,Shipped,2026-04-01\n")
    chunk_a, text_a = db.execute(
        "SELECT id::text, text FROM cmap.chunk WHERE source_id = %s", (source_a,)
    ).fetchone()
    quote = next(ln for ln in text_a.split("\n") if "r5" in ln)
    common = {
        "origin": "csv_export",
        "scope": "synthetic-erp",
        "external_event_key": "k1",
        "activity": "Shipped",
        "objects": [("shipment", "SHP-1", "subject")],
    }
    with pytest.raises(EventError, match="does not belong"):
        upsert_event(
            db,
            **common,
            occurred_at=T0,
            source_id=source_b,
            chunk_id=chunk_a,
            quote=quote,
        )
    with pytest.raises(EventError, match="quote"):
        upsert_event(
            db,
            **common,
            occurred_at=T0,
            source_id=source_a,
            chunk_id=chunk_a,
            quote="invented text",
        )
    # The database itself refuses a mismatched pair.
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "INSERT INTO cmap.process_event (activity, occurred_at, origin, source_id, "
            "chunk_id, external_event_key, quote) VALUES ('x', now(), 'csv_export', "
            "%s, %s, 'k2', 'x')",
            (source_b, chunk_a),
        )
    db.rollback()

    first = upsert_event(
        db, **common, occurred_at=T0, source_id=source_a, chunk_id=chunk_a, quote=quote
    )
    db.commit()
    seen = db.execute("SELECT observed_at FROM cmap.process_event").fetchone()[0]
    again = upsert_event(
        db, **common, occurred_at=T0, source_id=source_a, chunk_id=chunk_a, quote=quote
    )
    db.commit()
    assert again == first
    assert (
        db.execute("SELECT observed_at FROM cmap.process_event").fetchone()[0] == seen
    )
    # Corrected evidence (a later timestamp) updates the same event.
    corrected = upsert_event(
        db,
        **common,
        occurred_at=T0 + timedelta(days=1),
        source_id=source_a,
        chunk_id=chunk_a,
        quote=quote,
    )
    db.commit()
    assert corrected == first
    assert db.execute(
        "SELECT count(*), max(occurred_at) FROM cmap.process_event"
    ).fetchone() == (1, T0 + timedelta(days=1))


def test_ocel_journey_roundtrip_and_retraction(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    _add(client, admin_headers, EVENT_MAPPING)
    source_id = _seed_csv(db)
    map_tabular_source(db, source_id)
    doc = export_ocel(db, "synthetic-erp")
    sets = ocel_sets(json.loads(json.dumps(doc)))  # re-import from JSON
    fulfills = {x for x in sets["object_links"] if x[2] == "fulfills"}
    assert fulfills == {
        (
            "synthetic-erp|shipment|SHP-1",
            "synthetic-erp|order_line|ORD-1#1",
            "fulfills",
        ),
        (
            "synthetic-erp|shipment|SHP-2",
            "synthetic-erp|order_line|ORD-1#1",
            "fulfills",
        ),
    }
    assert all(
        o["type"] in {"order", "order_line", "sku", "sample", "shipment", "customer"}
        for o in doc["objects"]
    )
    version = ocel_version(doc)

    # Rebuild from the source: identical links, none lost or invented.
    db.execute(
        "DELETE FROM cmap.extraction WHERE chunk_id IN "
        "(SELECT id FROM cmap.chunk WHERE source_id = %s)",
        (source_id,),
    )
    db.execute("DELETE FROM cmap.process_event WHERE source_id = %s", (source_id,))
    db.execute(
        "DELETE FROM cmap.process_object_link WHERE source_id = %s", (source_id,)
    )
    db.commit()
    map_tabular_source(db, source_id)
    rebuilt = ocel_sets(export_ocel(db, "synthetic-erp"))
    assert rebuilt == sets

    # A second, independent export corroborates one link as its own row.
    second = _seed_csv(
        db,
        "Row,Order,Line,SKU,Revision,Sample,Shipment,Customer,Milestone,Date\n"
        "x1,ORD-1,1,SKU-9,A,,SHP-1,,Shipped,2026-03-10\n",
        "Orders 2026 correction.csv",
    )
    map_tabular_source(db, second)
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_object_link WHERE from_key = 'SHP-1' "
            "AND qualifier = 'fulfills'"
        ).fetchone()[0]
        == 2
    )

    # Retracting the original export keeps only what the correction supports.
    retract_or_delete_source_data(db, [source_id])
    db.commit()
    after = export_ocel(db, "synthetic-erp")
    after_sets = ocel_sets(after)
    assert {x for x in after_sets["object_links"] if x[2] == "fulfills"} == {
        ("synthetic-erp|shipment|SHP-1", "synthetic-erp|order_line|ORD-1#1", "fulfills")
    }
    assert ocel_version(after) != version
    assert journey(db, "synthetic-erp", "ORD-2")["lines"] == []
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_coverage WHERE object_key = 'ORD-2'"
        ).fetchone()[0]
        == 0
    )
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.job WHERE kind = 'project' AND state = 'queued'"
        ).fetchone()[0]
        == 1
    )


def test_replace_chunks_preserves_other_sources(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    _add(client, admin_headers, EVENT_MAPPING)
    target = _seed_csv(db)
    other = _seed_csv(
        db,
        "Row,Order,Line,SKU,Revision,Sample,Shipment,Customer,Milestone,Date\n"
        "x1,ORD-1,1,SKU-9,A,,SHP-1,,Shipped,2026-01-10\n",
        "Independent orders.csv",
    )
    for source in (target, other):
        map_tabular_source(db, source)

    target_chunk = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s", (target,)
    ).fetchone()[0]
    other_chunk = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s", (other,)
    ).fetchone()[0]
    shared, exclusive = [
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, mention_count, source_count) "
            "VALUES ('Product', %s, %s, %s) RETURNING id",
            (name, count, count),
        ).fetchone()[0]
        for name, count in (("Shared product", 2), ("Target product", 1))
    ]
    for chunk_id, entity_id, name in (
        (target_chunk, shared, "Shared product"),
        (target_chunk, exclusive, "Target product"),
        (other_chunk, shared, "Shared product"),
    ):
        db.execute(
            "INSERT INTO cmap.mention "
            "(chunk_id, entity_id, entity_type, surface_name, normalized_name, quote) "
            "VALUES (%s, %s, 'Product', %s, %s, 'ORD-1')",
            (chunk_id, entity_id, name, name.lower()),
        )
    db.commit()

    def evidence(source_id, old_chunk_id):
        return (
            db.execute(
                "SELECT * FROM cmap.mention WHERE chunk_id = %s ORDER BY id",
                (old_chunk_id,),
            ).fetchall(),
            db.execute(
                "SELECT * FROM cmap.process_event WHERE source_id = %s ORDER BY id",
                (source_id,),
            ).fetchall(),
            db.execute(
                "SELECT * FROM cmap.process_object_link WHERE source_id = %s ORDER BY id",
                (source_id,),
            ).fetchall(),
        )

    other_chunks = db.execute(
        "SELECT * FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (other,)
    ).fetchall()
    other_evidence = evidence(other, other_chunk)
    assert other_chunks and all(other_evidence)
    assert all(evidence(target, target_chunk))

    replacement = [
        Chunk({"page": 1}, "Replacement passage", 2),
        Chunk({"page": 2}, "More replacement evidence", 3),
    ]
    pairs = _store_chunks(target, replacement)

    assert [text for _, text in pairs] == [chunk.text for chunk in replacement]
    assert all(chunk_id != str(target_chunk) for chunk_id, _ in pairs)
    assert db.execute(
        "SELECT id::text, text, locator, token_count FROM cmap.chunk "
        "WHERE source_id = %s ORDER BY ordinal",
        (target,),
    ).fetchall() == [
        (chunk_id, text, chunk.locator, chunk.token_count)
        for (chunk_id, text), chunk in zip(pairs, replacement, strict=True)
    ]
    assert evidence(target, target_chunk) == ([], [], [])
    from brain.resolve.resolve import refresh_marked_counts

    refresh_marked_counts()  # counted after the clean-up, not inside it (#1920)
    assert db.execute(
        "SELECT id, mention_count, source_count FROM cmap.entity WHERE id = ANY(%s)",
        ([shared, exclusive],),
    ).fetchall() == [(shared, 1, 1)]
    assert db.execute(
        "SELECT * FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal", (other,)
    ).fetchall() == other_chunks
    assert evidence(other, other_chunk) == other_evidence


def test_object_links_projected_to_graph(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    from brain.graph.project import connect, run_project

    _add(client, admin_headers, EVENT_MAPPING)
    map_tabular_source(db, _seed_csv(db))
    stats = run_project()
    assert stats["object_links"] >= 8
    result = connect().query(
        "MATCH (a:ProcessObject)-[r:OBJECT_LINK {qualifier: 'fulfills'}]->(b) "
        "RETURN a.key, b.key ORDER BY a.key"
    )
    assert result.result_set == [["SHP-1", "ORD-1#1"], ["SHP-2", "ORD-1#1"]]


def test_event_col_map_validated(client: Any, admin_headers: dict[str, str]):
    bad = json.loads(json.dumps(EVENT_MAPPING))
    del bad["event_col_map"]["namespace"]
    response = client.post("/structured-mappings", json=bad, headers=admin_headers)
    assert response.status_code == 422 and "namespace" in response.text


def test_headers_mapped_before_step_2_3_get_events_once(db: Any):
    from brain.extract import structured

    s1, c1, text1 = _clickup_version(db, "open", T0)
    db.execute("UPDATE cmap.source SET read_state = 'read' WHERE id = %s", (s1,))
    extract_clickup_header(db, s1, c1, text1)
    # Simulate a header mapped by Step 2.1, before the event log existed.
    db.execute("DELETE FROM cmap.process_event")
    db.execute("UPDATE cmap.extraction SET payload = payload - 'events_version'")
    db.commit()
    stats = structured.backfill_clickup_headers()
    assert stats == {"chunks": 1, "mapped": 0, "relations": {}, "events_only": 1}
    assert db.execute("SELECT count(*) FROM cmap.process_event").fetchone()[0] == 2
    assert structured.backfill_clickup_headers()["chunks"] == 0


def test_coverage_cleanup_runs_once_and_survives_a_failure(
    db: Any, client: Any, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1653: a failed cleanup is retried although every chunk is already saved."""
    from brain.extract import events

    _add(client, admin_headers, EVENT_MAPPING)
    source_id = _seed_csv(db)
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT source_id, 99, locator, text, token_count FROM cmap.chunk "
        "WHERE source_id = %s",
        (source_id,),
    )
    db.commit()
    map_tabular_source(db, source_id)

    def covered() -> int:
        n = db.execute("SELECT count(*) FROM cmap.process_coverage").fetchone()[0]
        db.commit()
        return n

    assert covered() > 0

    # The new mapping writes no events, so every case loses its evidence.
    db.execute("UPDATE cmap.structured_mapping SET event_col_map = '{}'::jsonb")
    db.commit()
    prune = events.prune_coverage
    calls: list[str] = []

    def failing(conn: Any) -> None:
        calls.append("failed")
        raise psycopg.errors.QueryCanceled("statement timeout")

    monkeypatch.setattr(events, "prune_coverage", failing)
    with pytest.raises(psycopg.errors.QueryCanceled):
        map_tabular_source(db, source_id)
    db.rollback()
    assert calls == ["failed"]  # once for both chunks
    assert covered() > 0

    def working(conn: Any) -> None:
        calls.append("done")
        prune(conn)

    monkeypatch.setattr(events, "prune_coverage", working)
    assert map_tabular_source(db, source_id)["chunks"] == 0  # both already saved
    assert covered() == 0
    map_tabular_source(db, source_id)
    assert calls == ["failed", "done"]
