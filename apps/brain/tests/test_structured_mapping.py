"""Deterministic structured-to-graph mapping (plan_context_layer Step 2.1).

All names below are synthetic; no real staff, customers or vendors.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from psycopg.types.json import Json

from brain.directory_sync import apply_directory, seed_directory_entities
from brain.extract import flat
from brain.extract.structured import (
    MODEL,
    STRUCTURAL_REL_TYPES,
    extract_clickup_header,
    parse_clickup_header,
    parse_markdown_table,
)
from brain.intake.clickup import header_text
from brain.read.transcript import Turn, pack_turns

TASK = {
    "id": "tsk100",
    "name": "Approve sample lamp artwork",
    "list": {"name": "Licensing Approvals"},
    "status": {"status": "in review"},
    "assignees": [{"username": "Zed Example"}, {"username": "Quinn Sample"}],
    "due_date": "1767225600000",
    "dependencies": [
        {"task_id": "tsk100", "depends_on": "tsk099"},
        {"task_id": "tsk101", "depends_on": "tsk100"},
    ],
}


def _seed_clickup_source(db: Any, extra_turns: list[Turn]) -> tuple[str, list[str]]:
    """A ClickUp thread source chunked exactly as intake does; returns ids."""
    turns = [Turn(speaker="ClickUp", t0=None, text=header_text(TASK)), *extra_turns]
    chunks = pack_turns(turns)
    digest = hashlib.sha256(repr([c.text for c in chunks]).encode()).hexdigest()
    source_id = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin) "
            "VALUES ('transcript', 'ClickUp: synthetic', 'test/clickup', %s, 1, 'clickup') "
            "RETURNING id",
            (digest,),
        ).fetchone()[0]
    )
    db.execute(
        "DELETE FROM cmap.intake_thread WHERE origin = 'clickup' AND thread_key = 'tsk100'"
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, source_id) "
        "VALUES ('clickup', 'tsk100', 'synthetic', %s)",
        (source_id,),
    )
    ids = []
    for ordinal, chunk in enumerate(chunks):
        ids.append(
            str(
                db.execute(
                    "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                    "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (
                        source_id,
                        ordinal,
                        Json(chunk.locator),
                        chunk.text,
                        chunk.token_count,
                    ),
                ).fetchone()[0]
            )
        )
    db.commit()
    return source_id, ids


def _no_llm(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def boom(*_a: Any, **_k: Any) -> Any:
        calls.append("llm")
        raise AssertionError("a model was called")

    for name in (
        "_process_chunk",
        "_post_chat",
        "_frontier_flat",
        "_call_decision_classify",
    ):
        monkeypatch.setattr(flat, name, boom)
    monkeypatch.setattr(flat, "embed_texts", boom)
    monkeypatch.setattr(flat, "post_chat_with_rescue", boom)
    return calls


def _rows(db: Any, chunk_id: str) -> tuple[list[tuple], list[tuple], str]:
    mentions = db.execute(
        "SELECT entity_type, surface_name, quote FROM cmap.mention WHERE chunk_id = %s "
        "ORDER BY entity_type, surface_name",
        (chunk_id,),
    ).fetchall()
    relations = db.execute(
        "SELECT r.rel_type, fm.surface_name, tm.surface_name, r.quote, r.stance, r.confidence "
        "FROM cmap.relation r JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id WHERE r.chunk_id = %s "
        "ORDER BY 1, 2, 3",
        (chunk_id,),
    ).fetchall()
    text = db.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s", (chunk_id,)
    ).fetchone()[0]
    return mentions, relations, text


def test_parse_header_finds_prefixed_block_and_residual():
    text = (
        "ClickUp: " + header_text(TASK) + "\nZed Example: please check the base colour"
    )
    parsed = parse_clickup_header(text, "tsk100")
    assert parsed is not None
    assert parsed.fields["List"] == "Licensing Approvals"
    assert parsed.residual == "Zed Example: please check the base colour"
    assert parse_clickup_header("Zed Example: hello\nList: nope") is None


def test_clickup_header_extracted_without_llm(db: Any, monkeypatch: pytest.MonkeyPatch):
    calls = _no_llm(monkeypatch)
    source_id, (header_id, *_rest) = _seed_clickup_source(db, [])
    flat.handle_classify_extract({"payload": {"source_id": source_id}})
    assert calls == []

    mentions, relations, text = _rows(db, header_id)
    assert {(t, n) for t, n, _q in mentions} == {
        ("Artifact", "Approve sample lamp artwork"),
        ("Artifact", "tsk099"),
        ("Artifact", "tsk101"),
        ("Process", "Licensing Approvals"),
        ("Person", "Zed Example"),
        ("Person", "Quinn Sample"),
        ("System", "ClickUp"),
    }
    assert sorted((r[0], r[1], r[2]) for r in relations) == [
        ("DEPENDS_ON", "Approve sample lamp artwork", "tsk099"),
        ("DEPENDS_ON", "tsk101", "Approve sample lamp artwork"),
        ("PART_OF", "Approve sample lamp artwork", "Licensing Approvals"),
        ("PERFORMS", "Quinn Sample", "Approve sample lamp artwork"),
        ("PERFORMS", "Zed Example", "Approve sample lamp artwork"),
        ("USES", "Approve sample lamp artwork", "ClickUp"),
    ]
    lines = text.split("\n")
    for _t, _n, quote in mentions:
        assert quote in text and quote in lines
    for _rt, _f, _to, quote, stance, confidence in relations:
        assert quote in text and quote in lines
        assert stance == "report" and confidence == pytest.approx(1.0)
    ext = db.execute(
        "SELECT model, stage FROM cmap.extraction WHERE chunk_id = %s", (header_id,)
    ).fetchall()
    assert ext == [(MODEL, "flat")]

    # Idempotent: a second run writes nothing new and keeps the same rows.
    before = _rows(db, header_id)
    flat.handle_classify_extract({"payload": {"source_id": source_id}})
    with db.transaction():
        assert extract_clickup_header(db, source_id, header_id, text, force=True)
    assert _rows(db, header_id) == before
    assert calls == []
    structural = db.execute(
        "SELECT count(*) FROM cmap.relation WHERE chunk_id = %s AND rel_type = ANY(%s)",
        (header_id, list(STRUCTURAL_REL_TYPES)),
    ).fetchone()[0]
    assert structural == 5


def test_residual_text_goes_to_flat_and_relations_rerun_keeps_structured(
    db: Any, monkeypatch: pytest.MonkeyPatch
):
    seen: list[str] = []

    def fake_process(
        chunk_id: str, text: str, counters: Any, classify_done: Any
    ) -> Any:
        seen.append(text)
        return flat.ChunkOutcome(chunk_id=chunk_id)

    monkeypatch.setattr(flat, "_process_chunk", fake_process)
    comment = Turn(
        speaker="Quinn Sample", t0=None, text="Sent the revised artwork today."
    )
    source_id, (header_id, *_rest) = _seed_clickup_source(db, [comment])
    flat.handle_classify_extract({"payload": {"source_id": source_id}})
    assert seen == ["Quinn Sample: Sent the revised artwork today."]
    assert all("Task name:" not in t for t in seen)

    from brain.extract.relations import _clear_relations

    _clear_relations(source_id)
    _mentions, relations, _text = _rows(db, header_id)
    assert len(relations) == 6


def _dir_row(email: str, name: str, last: str, **extra: Any) -> dict[str, Any]:
    row = {
        "user_id": 1,
        "email": email,
        "name": name,
        "lastname": last,
        "status": "active",
        "level": None,
        "office_location": None,
        "roles": [],
    }
    row.update(extra)
    return row


def test_directory_sync_seeds_person_role_entities(db: Any):
    db.execute(
        "DELETE FROM public.employees WHERE email LIKE %s", ("%@example.invalid",)
    )
    rows = [
        _dir_row(
            "zed@example.invalid",
            "Zed",
            "Example",
            roles=["Art Director"],
            department="Licensing",
            title="Senior Designer",
        ),
        _dir_row("quinn@example.invalid", "Quinn", "Sample", roles=["Art Director"]),
        _dir_row("quinn2@example.invalid", "Quinn", "Other"),
        _dir_row("gone@example.invalid", "Gone", "Person", status="inactive"),
    ]
    apply_directory(db, rows)
    first = seed_directory_entities(db, rows)
    db.commit()
    ents = db.execute(
        "SELECT entity_type, canonical_name FROM cmap.entity ORDER BY 1, 2"
    ).fetchall()
    assert ents == [
        ("Department", "Licensing"),
        ("Person", "Quinn Other"),
        ("Person", "Quinn Sample"),
        ("Person", "Zed Example"),
        ("Role", "Art Director"),
        ("Role", "Senior Designer"),
    ]
    assert first["entities_created"] == 6
    aliases = dict(
        db.execute(
            "SELECT a.normalized_name, e.canonical_name FROM cmap.entity_alias a "
            "JOIN cmap.entity e ON e.id = a.entity_id "
            "WHERE a.entity_type = 'Person' AND a.source = 'directory'"
        ).fetchall()
    )
    # A unique first name resolves onto the exact directory person; an
    # ambiguous one ("quinn") is never aliased.
    assert aliases["zed"] == "Zed Example"
    assert "quinn" not in aliases

    # Re-running is idempotent.
    again = seed_directory_entities(db, rows)
    db.commit()
    assert again == {"entities_created": 0, "aliases_added": 0, "aliases_removed": 0}
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == 6

    # A chat mention "Zed" resolves through the directory alias.

    zed = db.execute(
        "SELECT entity_id FROM cmap.entity_alias WHERE entity_type='Person' "
        "AND normalized_name='zed'"
    ).fetchone()[0]
    person = db.execute(
        "SELECT entity_id FROM cmap.entity_alias WHERE entity_type='Person' "
        "AND normalized_name='zed example'"
    ).fetchone()[0]
    assert zed == person

    # Directory entities survive orphan cleanup although no mention names them.
    from brain.read.cleanup import drop_orphaned

    drop_orphaned(db, {str(person)})
    db.commit()
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == 6
    db.execute(
        "DELETE FROM public.employee_directory_roles WHERE employee_id IN "
        "(SELECT id FROM public.employees WHERE email LIKE '%@example.invalid')"
    )
    db.execute("DELETE FROM public.employees WHERE email LIKE '%@example.invalid'")
    db.commit()


def test_backfill_maps_headers_read_before_step_2_1(
    db: Any, monkeypatch: pytest.MonkeyPatch
):
    from brain.extract import structured

    calls = _no_llm(monkeypatch)
    source_id, (header_id, *_rest) = _seed_clickup_source(db, [])
    db.execute("UPDATE cmap.source SET read_state = 'read' WHERE id = %s", (source_id,))
    db.commit()
    assert structured.maybe_queue_structured_backfill() is True
    assert structured.maybe_queue_structured_backfill() is False  # one at a time
    stats = structured.backfill_clickup_headers()
    assert stats["mapped"] == 1
    assert stats["relations"] == {
        "USES": 1,
        "PART_OF": 1,
        "PERFORMS": 2,
        "DEPENDS_ON": 2,
    }
    assert structured.backfill_clickup_headers()["chunks"] == 0  # nothing left
    db.execute("DELETE FROM cmap.job WHERE kind = 'structured_backfill'")
    db.commit()
    assert structured.maybe_queue_structured_backfill() is False
    assert calls == []


# ------------------------------------------------------------ Step 2.2

CSV_TEXT = (
    "Item,Type,Vendor,Owner\n"
    "Lamp Base A1,Product,Sample Vendor Co,Zed Example\n"
    "Shade B2,,Other Supply Ltd,\n"
    ",Product,Missing Key Inc,Quinn Sample\n"
    "Plug C3,Gadget,Sample Vendor Co,Zed Example\n"
)
MAPPING = {
    "name": "synthetic-items",
    "match_filename_pattern": "*items*.csv",
    "entity_type_col": "Type",
    "primary_entity_type": "Product",
    "key_col": "Item",
    "column_map": {
        "Vendor": {
            "entity_type": "Vendor",
            "rel_type": "PRODUCES",
            "direction": "to_primary",
        },
        "Owner": {
            "entity_type": "Person",
            "rel_type": "OWNS",
            "direction": "to_primary",
        },
    },
}


def _seed_csv(
    db: Any, text: str = CSV_TEXT, filename: str = "Synthetic Items 2026.csv"
) -> str:
    from brain.read.office import read_delimited

    data = text.encode()
    source_id = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes) "
            "VALUES ('text', %s, %s, 'test/items.csv', %s, %s) RETURNING id",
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


def _add_mapping(client: Any, admin_headers: dict[str, str], body: dict) -> Any:
    return client.post("/structured-mappings", json=body, headers=admin_headers)


def test_csv_mapping_creates_entities_and_rejects_bad_rows(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    from brain.extract.structured import map_tabular_source

    assert _add_mapping(client, admin_headers, MAPPING).status_code == 200
    listed = client.get("/structured-mappings", headers=admin_headers).json()
    assert [m["name"] for m in listed["mappings"]] == ["synthetic-items"]
    source_id = _seed_csv(db)
    totals = map_tabular_source(db, source_id)
    assert totals["relations"] == {"PRODUCES": 2, "OWNS": 1}
    assert totals["errors"] == 2

    text = db.execute(
        "SELECT string_agg(text, E'\\n') FROM cmap.chunk WHERE source_id = %s",
        (source_id,),
    ).fetchone()[0]
    mentions = db.execute(
        "SELECT m.entity_type, m.surface_name, m.quote FROM cmap.mention m "
        "JOIN cmap.chunk c ON c.id = m.chunk_id WHERE c.source_id = %s ORDER BY 1, 2",
        (source_id,),
    ).fetchall()
    assert {(t, n) for t, n, _q in mentions} == {
        ("Product", "Lamp Base A1"),
        ("Product", "Shade B2"),
        ("Vendor", "Sample Vendor Co"),
        ("Vendor", "Other Supply Ltd"),
        ("Person", "Zed Example"),
    }
    assert all(q in text.split("\n") for _t, _n, q in mentions)
    rels = db.execute(
        "SELECT r.rel_type, fm.surface_name, tm.surface_name, r.quote, r.stance FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id ORDER BY 1, 2"
    ).fetchall()
    assert [(r[0], r[1], r[2]) for r in rels] == [
        ("OWNS", "Zed Example", "Lamp Base A1"),
        ("PRODUCES", "Other Supply Ltd", "Shade B2"),
        ("PRODUCES", "Sample Vendor Co", "Lamp Base A1"),
    ]
    assert all(r[3] in text and r[4] == "report" for r in rels)

    # Idempotent; a non-matching filename is untouched.
    assert map_tabular_source(db, source_id)["chunks"] == 0
    assert db.execute("SELECT count(*) FROM cmap.relation").fetchone()[0] == 3
    other = _seed_csv(db, CSV_TEXT + "Extra,Product,X,Y\n", "budget.csv")
    assert map_tabular_source(db, other)["chunks"] == 0

    # Delete through the admin route.
    mapping_id = listed["mappings"][0]["id"]
    assert client.delete(
        f"/structured-mappings/{mapping_id}", headers=admin_headers
    ).json() == {"deleted": mapping_id}
    bad = dict(MAPPING, primary_entity_type="Spaceship")
    assert _add_mapping(client, admin_headers, bad).status_code == 422


def test_csv_long_mentions_survive_covering_index_build_and_import(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    from brain.db import run_sql
    from brain.extract.relations import _load_mentions
    from brain.extract.structured import map_tabular_source
    from brain.migrate import SQL_DIR

    assert _add_mapping(client, admin_headers, MAPPING).status_code == 200
    for batch in ("before", "after"):
        # Two poorly compressible 1,800-byte copies would exceed a B-tree entry.
        name = hashlib.shake_256(batch.encode()).hexdigest(900)
        source_id = _seed_csv(db, f"Item,Type,Vendor,Owner\n{name},Product,Vendor A,\n")
        assert map_tabular_source(db, source_id)["errors"] == 0
        db.commit()
        if batch == "before":
            run_sql(SQL_DIR / "075_mention_chunk_short_names_index.sql")
            run_sql(SQL_DIR / "076_mention_chunk_long_names_index.sql")
        assert {
            (entity_type, surface, normalized)
            for mentions in _load_mentions(source_id).values()
            for _, entity_type, surface, normalized in mentions
        } == {("Product", name, name), ("Vendor", "Vendor A", "vendor a")}


def test_bad_csv_rows_rejected_cleanly(
    db: Any, client: Any, admin_headers: dict[str, str]
):
    from brain.extract.structured import map_tabular_source

    _add_mapping(client, admin_headers, MAPPING)
    source_id = _seed_csv(db)
    map_tabular_source(db, source_id)
    notes = db.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()[0]
    errors = notes["structured_mapping"]["errors"]
    assert sorted(e["reason"] for e in errors) == [
        "empty key column 'Item'",
        "unknown entity type 'Gadget'",
    ]
    assert all(e["mapping"] == "synthetic-items" for e in errors)


def test_metric_hook_runs_only_when_metric_def_exists(
    db: Any, client: Any, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    from brain.extract import structured

    seen: list[int] = []
    monkeypatch.setattr(structured, "_METRIC_HOOKS", [])
    structured.register_metric_hook(lambda conn, s, c, m, rows: seen.append(len(rows)))
    _add_mapping(client, admin_headers, MAPPING)
    source_id = _seed_csv(db)
    assert db.execute("SELECT to_regclass('cmap.metric_def')").fetchone()[0] is None
    structured.map_tabular_source(db, source_id)
    assert seen == []
    db.execute("CREATE TABLE cmap.metric_def (id int)")
    db.execute("DELETE FROM cmap.extraction")
    db.commit()
    try:
        structured.map_tabular_source(db, source_id)
        assert seen == [2]
    finally:
        db.execute("DROP TABLE cmap.metric_def")
        db.commit()


# ------------------------------------------------- review findings #789/#793


@pytest.mark.parametrize("already_mapped", [False, True])
def test_backfill_skips_rag_only_and_survives_a_bad_chunk(
    db: Any, monkeypatch: pytest.MonkeyPatch, already_mapped: bool
):
    from brain.extract import structured

    source_id, (header_id, *_rest) = _seed_clickup_source(db, [])
    db.execute(
        "UPDATE cmap.source SET read_state = 'read', map_eligible = false WHERE id = %s",
        (source_id,),
    )
    db.commit()
    assert structured.maybe_queue_structured_backfill() is False  # rag_only
    assert structured.backfill_clickup_headers()["chunks"] == 0
    db.execute("UPDATE cmap.source SET map_eligible = true WHERE id = %s", (source_id,))
    text = db.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s", (header_id,)
    ).fetchone()[0]
    if already_mapped:
        extract_clickup_header(db, source_id, header_id, text)
        db.execute(
            "UPDATE cmap.extraction SET payload = payload - 'events_version' WHERE chunk_id = %s",
            (header_id,),
        )
        original_rows = _rows(db, header_id)
    db.commit()

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(structured, "extract_clickup_header", boom)
        assert structured.backfill_clickup_headers()["failed"] == 1
    assert structured.backfill_clickup_headers()["chunks"] == 0  # never loops
    counts = extract_clickup_header(db, source_id, header_id, text)
    assert counts is not None
    if already_mapped:
        assert counts["skipped"] is True
        assert _rows(db, header_id) == original_rows
    else:
        assert counts["mentions"] > 0
        assert not counts.get("skipped")
    assert (
        db.execute(
            "SELECT payload ? 'failed' FROM cmap.extraction WHERE chunk_id = %s",
            (header_id,),
        ).fetchone()
        == (False,)
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, finished_at) "
        "VALUES ('structured_backfill', '{}', 'failed', now())"
    )
    db.execute("DELETE FROM cmap.extraction WHERE chunk_id = %s", (header_id,))
    db.commit()
    assert structured.maybe_queue_structured_backfill() is False  # cooldown


def test_deleted_header_relations_are_restored_on_rerun(db: Any):
    source_id, (header_id, *_rest) = _seed_clickup_source(db, [])
    text = db.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s", (header_id,)
    ).fetchone()[0]
    extract_clickup_header(db, source_id, header_id, text)
    db.commit()
    total = db.execute("SELECT count(*) FROM cmap.relation").fetchone()[0]
    db.execute("DELETE FROM cmap.relation")
    db.commit()
    assert extract_clickup_header(db, source_id, header_id, text).get("skipped") is None
    db.commit()
    assert db.execute("SELECT count(*) FROM cmap.relation").fetchone()[0] == total


def test_directory_seed_skips_legacy_twin_and_drops_ambiguous_alias(db: Any):
    rows = [
        _dir_row("pat.synth@popcre.com", "Patsynth", "One", title="-"),
        _dir_row("pat.synth@edgeho.me", "Patsynth", "Legacy"),
    ]
    seed_directory_entities(db, rows)
    db.commit()
    people = db.execute(
        "SELECT canonical_name FROM cmap.entity WHERE entity_type = 'Person'"
    ).fetchall()
    assert people == [("Patsynth One",)]  # the legacy twin is not seeded
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.entity_alias WHERE normalized_name = ''"
        ).fetchone()[0]
        == 0
    )
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.entity_alias WHERE normalized_name = 'patsynth'"
        ).fetchone()[0]
        == 1
    )
    # A second active person with the same first name: the alias is withdrawn.
    rows.append(_dir_row("pat.two@popcre.com", "Patsynth", "Two"))
    counts = seed_directory_entities(db, rows)
    db.commit()
    assert counts["aliases_removed"] == 1
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.entity_alias WHERE normalized_name = 'patsynth'"
        ).fetchone()[0]
        == 0
    )


def test_mapping_change_and_delete_leave_no_stale_rows(
    db: Any, client: Any, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    from brain.extract.structured import map_tabular_chunk

    mapping = _add_mapping(client, admin_headers, MAPPING)
    assert mapping.status_code == 200
    mapping_id = mapping.json()["id"]
    source_id = _seed_csv(db)
    payload = {"source_id": source_id}
    job_id = flat.enqueue_job("classify_extract", payload)
    job = {"id": job_id, "payload": payload}
    # Resume after the model-backed stage has already completed.
    db.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "SELECT id, 'flat', %s, 'test', '{}'::jsonb FROM cmap.chunk WHERE source_id = %s",
        (flat.extract_prompt_hash(), source_id),
    )
    db.commit()
    calls = _no_llm(monkeypatch)
    flat.handle_classify_extract(job)
    assert db.execute("SELECT count(*) FROM cmap.relation").fetchone()[0] == 3
    assert db.execute(
        "SELECT state FROM cmap.job WHERE kind = 'relations' AND payload->>'source_id' = %s",
        (source_id,),
    ).fetchone() == ("queued",)
    changed = json_copy(MAPPING)
    del changed["column_map"]["Owner"]
    del changed["column_map"]["Vendor"]["direction"]
    updated = _add_mapping(client, admin_headers, changed)
    assert updated.status_code == 200
    assert updated.json()["id"] == mapping_id
    flat.handle_classify_extract(job)
    assert calls == []
    chunk_id = db.execute(
        "SELECT id::text FROM cmap.chunk WHERE source_id = %s", (source_id,)
    ).fetchone()[0]
    mentions, relations, _ = _rows(db, chunk_id)
    assert len(mentions) == 4
    assert [(kind, frm, to) for kind, frm, to, *_ in relations] == [
        ("PRODUCES", "Lamp Base A1", "Sample Vendor Co"),
        ("PRODUCES", "Shade B2", "Other Supply Ltd"),
    ]
    assert (
        client.delete(
            f"/structured-mappings/{mapping_id}", headers=admin_headers
        ).status_code
        == 200
    )
    mentions, relations, _ = _rows(db, chunk_id)
    assert mentions == relations == []
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.extraction WHERE model = %s", (MODEL,)
        ).fetchone()[0]
        == 0
    )
    assert (
        client.delete(
            f"/structured-mappings/{mapping_id}", headers=admin_headers
        ).status_code
        == 404
    )

    # A matching filename with a missing key column produces a diagnostic.
    chunk = {
        "id": chunk_id,
        "text": "Summary line\n| A | B |\n| --- | --- |\n| 1 | 2 |\nfooter",
    }
    assert (
        map_tabular_chunk(
            db,
            {"id": source_id, "filename": "items.csv"},
            chunk,
            dict(MAPPING, name="k"),
        )
        is None
    )
    notes = db.execute(
        "SELECT read_notes->'structured_mapping'->'errors' FROM cmap.source WHERE id = %s",
        (source_id,),
    ).fetchone()[0]
    assert [e["reason"] for e in notes if e["mapping"] == "k"] == [
        "header has no key column 'Item'"
    ]


def test_parse_markdown_table_ignores_prose_and_preserves_escaped_pipes():
    row = r"| Lamp \| Shade | Vendor |"
    short_row = "| Incomplete |"
    header, rows = parse_markdown_table(
        f"Summary\n| Item | Vendor |\n| :--- | ---: |\n{row}\n{short_row}\nFooter"
    )
    assert header == ["Item", "Vendor"]
    assert rows == [(row, ["Lamp | Shade", "Vendor"]), (short_row, ["Incomplete"])]
    assert parse_markdown_table("| Item | Vendor |\nNo separator") == ([], [])


def test_mapping_api_rejects_unknown_function_and_strips_name(
    client: Any, admin_headers: dict[str, str]
):
    body = dict(MAPPING, function_id="00000000-0000-0000-0000-000000000001")
    assert _add_mapping(client, admin_headers, body).status_code == 422
    _add_mapping(client, admin_headers, dict(MAPPING, name=" synthetic-items "))
    _add_mapping(client, admin_headers, MAPPING)
    names = [
        m["name"]
        for m in client.get("/structured-mappings", headers=admin_headers).json()[
            "mappings"
        ]
    ]
    assert names == ["synthetic-items"]


def json_copy(value: Any) -> Any:
    import json

    return json.loads(json.dumps(value))
