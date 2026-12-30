"""Repair plan C1 gate: the curated business-function list (``cmap.function``).

The seed lands the 13 owner-proposal functions, clustered from Department
evidence (see ``sql/022_functions.sql``); the admin API renames, adds, merges
and retires them and nothing else — no approval queues, no permissions beyond
login + admin. Re-running the migration never duplicates or clobbers rows.

Repair C2 gates (assignment) live at the bottom of this file: a hand-off
entity in two functions, admin rows surviving a re-run, and the department
hint as a prior rather than an override.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from conftest import reseed
from psycopg.errors import ForeignKeyViolation
from psycopg.types.json import Json

from brain.config import get_settings
from brain.function_assign import backfill_eval_functions, handle_function_assign

SEEDED = [
    ("sales-customer-accounts", "Sales & Customer Accounts"),
    ("licensing", "Licensing"),
    ("product-design-development", "Product Design & Development"),
    ("sourcing-vendor-management", "Sourcing & Vendor Management"),
    ("sampling", "Sampling"),
    ("production-quality", "Production & Quality"),
    ("logistics-shipping", "Logistics & Shipping"),
    ("compliance-testing", "Compliance & Testing"),
    ("finance-accounting", "Finance & Accounting"),
    ("it-systems", "IT & Systems"),
    ("hr-administration", "HR & Administration"),
    ("china-office-operations", "China Office Operations"),
    ("executive-company-wide", "Executive/Company-wide"),
]


def _list(client: Any, headers: dict[str, str]) -> list[dict[str, Any]]:
    return client.get("/functions", headers=headers).json()["functions"]


def _by_key(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    return next(row for row in rows if row["key"] == key)


@pytest.fixture()
def seeded(client: Any, admin_headers: dict[str, str]) -> list[dict[str, Any]]:
    """Land the C1 seed after the per-test truncate."""
    reseed()
    return _list(client, admin_headers)


def test_seed_and_edit_roundtrip(
    seeded: list[dict[str, Any]],
    client: Any,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    """The 13 seeded functions land; rename, add, merge and retire round-trip
    through the API; re-migration is idempotent and preserves owner edits."""
    assert [(row["key"], row["name"]) for row in seeded] == SEEDED

    sampling = _by_key(seeded, "sampling")
    denied = client.put(
        f"/functions/{sampling['id']}",
        json={"name": "Sampling & Fit"},
        headers=user_headers,
    )
    assert denied.status_code == 403

    renamed = client.put(
        f"/functions/{sampling['id']}",
        json={"name": "Sampling & Fit"},
        headers=admin_headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Sampling & Fit"
    assert renamed.json()["key"] == "sampling"  # the key stays stable

    added = client.post(
        "/functions",
        json={
            "key": "purchasing-quotes",
            "name": "Purchasing Quotes",
            "description": "Quote follow-up with suppliers.",
            "aliases": ["Purchasing"],
        },
        headers=admin_headers,
    )
    assert added.status_code == 200
    assert added.json()["sort"] == 140
    assert (
        client.post(
            "/functions",
            json={"key": "purchasing-quotes", "name": "Dup"},
            headers=admin_headers,
        ).status_code
        == 409
    )

    merged = client.post(
        f"/functions/{added.json()['id']}/merge",
        json={"into": "sourcing-vendor-management"},
        headers=admin_headers,
    )
    assert merged.status_code == 200
    body = merged.json()
    assert body["merged"]["active"] is False
    assert body["merged"]["parent_id"] == body["into"]["id"]
    assert "Purchasing Quotes" in body["into"]["aliases"]
    assert "Purchasing" in body["into"]["aliases"]

    retired = client.post(f"/functions/{sampling['id']}/retire", headers=admin_headers)
    assert retired.status_code == 200
    assert retired.json()["active"] is False

    rows = _list(client, admin_headers)
    assert _by_key(rows, "sampling")["active"] is False
    assert _by_key(rows, "sampling")["name"] == "Sampling & Fit"
    assert _by_key(rows, "purchasing-quotes")["active"] is False
    assert "Purchasing Quotes" in _by_key(rows, "sourcing-vendor-management")["aliases"]

    # Idempotent re-seed: no duplicate keys, and the owner's edits survive.
    reseed()
    reseed()
    rows = _list(client, admin_headers)
    assert len(rows) == len(SEEDED) + 1
    assert _by_key(rows, "sampling")["name"] == "Sampling & Fit"
    assert _by_key(rows, "sampling")["active"] is False
    assert _by_key(rows, "purchasing-quotes")["active"] is False


def test_reseed_is_idempotent(seeded: list[dict[str, Any]], db: Any) -> None:
    """Re-running the seed twice keeps exactly the seeded 13 rows."""
    del seeded
    reseed()
    reseed()
    rows = db.execute("SELECT key FROM cmap.function ORDER BY sort").fetchall()
    assert [row[0] for row in rows] == [key for key, _ in SEEDED]


def test_functions_require_token_and_admin(
    client: Any, user_headers: dict[str, str]
) -> None:
    """The vocabulary is readable by any employee; every mutation is
    login + admin (401 without the token, 403 for non-admins)."""
    assert client.get("/functions").status_code == 401
    assert (
        client.get("/functions", headers={"x-brain-token": "wrong"}).status_code == 401
    )
    assert client.get("/functions", headers=user_headers).status_code == 200

    for call in (
        lambda headers: client.post(
            "/functions", json={"key": "x", "name": "X"}, headers=headers
        ),
        lambda headers: client.put(
            "/functions/00000000-0000-4000-8000-000000000001",
            json={"name": "X"},
            headers=headers,
        ),
        lambda headers: client.post(
            "/functions/00000000-0000-4000-8000-000000000001/merge",
            json={"into": "sampling"},
            headers=headers,
        ),
        lambda headers: client.post(
            "/functions/00000000-0000-4000-8000-000000000001/retire",
            headers=headers,
        ),
    ):
        assert call({}).status_code == 401
        assert call({"x-brain-token": "wrong"}).status_code == 401
        assert call(user_headers).status_code == 403


def test_seed_aliases_match_department_evidence(
    seeded: list[dict[str, Any]],
) -> None:
    """Aliases carry the Department names the seed was clustered from
    (cmap_s8_base mention names, fixture entities, department_hint values)."""
    evidence = {
        "sales-customer-accounts": {"Sales Team", "Sales", "sales"},
        "licensing": {"Licensing Team", "Licensed Team", "license team"},
        "product-design-development": {
            "Creative",
            "creative team",
            "Technical Design",
            "design team",
        },
        "sourcing-vendor-management": {"Sourcing", "采购部"},
        "sampling": {"Sample Room"},
        "production-quality": {"Production Team", "production"},
        "china-office-operations": {"China team", "Sales China team"},
        "executive-company-wide": {"POP Creations", "New York office"},
    }
    for key, names in evidence.items():
        assert names <= set(_by_key(seeded, key)["aliases"]), key
    # No employee names in the seeded vocabulary.
    for row in seeded:
        assert "Jessica" not in row["aliases"]
        assert row["description"]


# ------------------------------------------------------------- C2 assignment


@pytest.fixture()
def assign_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The flat seat must name a model for the assignment job to run."""
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _fake_classifier(
    monkeypatch: pytest.MonkeyPatch, responses: dict[str, dict[str, Any]]
) -> None:
    """Replay function classification, matched on the passage text."""
    from brain import function_assign as fa_mod

    def _post_chat(
        messages: list[dict[str, Any]],
        settings: Any,
        max_tokens: int = 2000,
    ) -> dict[str, Any]:
        del settings, max_tokens
        prompt = str(messages[-1]["content"])
        passage = prompt.split("PASSAGE:\n<<<\n", 1)[-1].split("\n>>>", 1)[0]
        payload: dict[str, Any] = {"functions": []}
        for match, answer in responses.items():
            if match in passage:
                payload = answer
                break
        return {
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {"total_tokens": 10},
        }

    monkeypatch.setattr(fa_mod, "_post_chat", _post_chat)


def _seed_source(
    db: Any, title: str = "Handoff notes", department_hint: str | None = None
) -> str:
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
        "department_hint) VALUES ('text', %s, %s, %s, 10, %s) RETURNING id::text",
        (title, f"cmap/test/{title}", f"sha-{title}", department_hint),
    ).fetchone()
    db.commit()
    return str(row[0])


def _seed_chunk(
    db: Any,
    source_id: str,
    text: str,
    ordinal: int = 0,
    locator: dict[str, Any] | None = None,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, %s, %s, %s, 5) RETURNING id::text",
        (source_id, ordinal, Json(locator or {}), text),
    ).fetchone()
    db.commit()
    return str(row[0])


def _seed_entity(db: Any, name: str = "Sample approval") -> str:
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) "
        "VALUES ('Step', %s) RETURNING id::text",
        (name,),
    ).fetchone()
    db.commit()
    return str(row[0])


def _seed_mention(
    db: Any, chunk_id: str, entity_id: str, name: str = "Sample approval"
) -> None:
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "VALUES (%s, 'Step', %s, %s, 'the quoted hand-off step', %s)",
        (chunk_id, name, name.lower(), entity_id),
    )
    db.commit()


def _function_rows(
    db: Any, table: str, column: str, item_id: str
) -> dict[str, tuple[float, str]]:
    rows = db.execute(
        f"SELECT f.key, x.weight, x.origin FROM cmap.{table} x "
        f"JOIN cmap.function f ON f.id = x.function_id "
        f"WHERE x.{column} = %s ORDER BY f.key",
        (item_id,),
    ).fetchall()
    return {str(key): (float(weight), str(origin)) for key, weight, origin in rows}


def test_rollups_apply_auto_diffs_without_touching_admin_rows(
    db: Any, seeded: list[dict[str, Any]]
) -> None:
    from brain.function_assign import _aggregate_entities, _aggregate_sources

    known = {row[0]: row[1] for row in db.execute("SELECT key, id::text FROM cmap.function")}
    source = _seed_source(db, "Diff rollup")
    chunk = _seed_chunk(db, source, "Current assignment")
    entity = _seed_entity(db, "Diff rollup entity")
    _seed_mention(db, chunk, entity)
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.8, 'auto'), (%s, %s, 0.6, 'auto')",
        (chunk, known["product-design-development"], chunk, known["sampling"]),
    )
    db.execute(
        "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.4, 'auto'), (%s, %s, 0.7, 'auto'), "
        "(%s, %s, 0.2, 'admin')",
        (
            source,
            known["product-design-development"],
            source,
            known["finance-accounting"],
            source,
            known["licensing"],
        ),
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.4, 'auto'), (%s, %s, 0.7, 'auto'), "
        "(%s, %s, 0.2, 'admin')",
        (
            entity,
            known["product-design-development"],
            entity,
            known["finance-accounting"],
            entity,
            known["licensing"],
        ),
    )

    _aggregate_sources(db, known)
    _aggregate_entities(db)

    source_rows = _function_rows(db, "source_function", "source_id", source)
    entity_rows = _function_rows(db, "entity_function", "entity_id", entity)
    expected = {
        "product-design-development": (pytest.approx(0.8), "auto"),
        "sampling": (pytest.approx(0.6), "auto"),
        "licensing": (pytest.approx(0.2), "admin"),
    }
    assert source_rows == expected
    assert entity_rows == expected


@pytest.mark.parametrize("scenario", ["chunk_only", "both", "fallback", "raised_weight"])
def test_aggregate_sources_preserves_concurrent_intake_assignment(
    db: Any, seeded: list[dict[str, Any]], scenario: str
) -> None:
    """Overlapping intake classification after a chunk range was scanned must
    survive diff cleanup and never be replaced with the company-wide fallback (#1862)."""
    from brain.db import get_pool
    from brain.function_assign import _aggregate_sources

    del seeded
    known = {row[0]: row[1] for row in db.execute("SELECT key, id::text FROM cmap.function")}
    source = _seed_source(db, "Concurrent intake source")
    chunk_id = "01000000-0000-0000-0000-000000000099"
    db.execute(
        "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, %s, 0, %s, 'licensing approval', 2)",
        (chunk_id, source, Json({})),
    )
    if scenario == "raised_weight":
        db.execute(
            "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.4, 'auto')",
            (chunk_id, known["licensing"]),
        )
    if scenario in ("fallback", "raised_weight"):
        key = "licensing" if scenario == "raised_weight" else "executive-company-wide"
        db.execute(
            "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
            "VALUES (%s, %s, 0.3, 'auto')",
            (source, known[key]),
        )
    db.commit()

    class _OverlappingConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self._injected = False

        def execute(self, sql: str, params: Any = None) -> Any:
            result = self._inner.execute(sql, params)
            # Intake commits the chunk first and may not have reached the source yet.
            if (
                not self._injected
                and "FROM cmap.chunk ch JOIN cmap.chunk_function cf" in sql
            ):
                self._injected = True
                with get_pool().connection() as intake_conn:
                    intake_conn.execute(
                        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
                        "VALUES (%s, %s, 0.9, 'auto') ON CONFLICT (chunk_id, function_id) "
                        "DO UPDATE SET weight = EXCLUDED.weight",
                        (chunk_id, known["licensing"]),
                    )
                    intake_conn.commit()
                    if scenario != "chunk_only":
                        intake_conn.execute(
                            "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
                            "VALUES (%s, %s, 0.9, 'auto') ON CONFLICT (source_id, function_id) "
                            "DO UPDATE SET weight = EXCLUDED.weight",
                            (source, known["licensing"]),
                        )
            return result

    _aggregate_sources(_OverlappingConn(db), known)
    db.commit()
    assert _function_rows(db, "source_function", "source_id", source) == {
        "licensing": (pytest.approx(0.9), "auto"),
    }


def test_pending_chunks_skips_classified_ids_and_honors_limit(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain import function_assign as fa_mod
    from brain.function_assign import _pending_chunks

    starts = iter([0, 0x11, 0x12])
    monkeypatch.setattr(fa_mod.random, "randrange", lambda _count: next(starts))

    source = _seed_source(db, "Pending range scan")
    ids = (
        "01000000-0000-0000-0000-000000000001",
        "09000000-0000-0000-0000-000000000001",
        "11000000-0000-0000-0000-000000000001",
    )
    for index, chunk_id in enumerate(ids):
        db.execute(
            "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, %s, %s, %s, 1)",
            (chunk_id, source, index, Json({}), f"pending {index}"),
        )
    db.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'function', 'same-prompt', 'test-model', '{}'::jsonb)",
        (ids[0],),
    )
    db.commit()

    rows = _pending_chunks(db, "same-prompt", limit=1)
    assert [row["chunk_id"] for row in rows] == [ids[1]]
    assert rows[0]["text"] == "pending 1"
    # A run that starts further on reaches the last ids first, then wraps round.
    assert [r["chunk_id"] for r in _pending_chunks(db, "same-prompt", limit=1)] == [ids[2]]
    assert {r["chunk_id"] for r in _pending_chunks(db, "same-prompt")} == set(ids[1:])


def test_handoff_entity_in_two_functions(
    db: Any, monkeypatch: pytest.MonkeyPatch, assign_env: None
) -> None:
    """A hand-off step mentioned in two functions' passages carries both."""
    from brain import function_assign as fa_mod

    del assign_env
    monkeypatch.setattr(fa_mod, "ENTITY_FUNCTION_BATCH_SIZE", 1)
    reseed()
    source = _seed_source(db)
    chunk_a = _seed_chunk(db, source, "The licensing team signs off the package.", 0)
    chunk_b = _seed_chunk(db, source, "The sample room reviews the physical sample.", 1)
    entity = _seed_entity(db)
    _seed_mention(db, chunk_a, entity)
    _seed_mention(db, chunk_b, entity)
    _fake_classifier(
        monkeypatch,
        {
            "licensing team signs off": {
                "functions": [{"key": "licensing", "weight": 0.9}]
            },
            "sample room reviews": {"functions": [{"key": "sampling", "weight": 0.8}]},
        },
    )
    handle_function_assign({})
    rows = _function_rows(db, "entity_function", "entity_id", entity)
    assert set(rows) == {"licensing", "sampling"}
    assert rows["licensing"] == (pytest.approx(0.9), "auto")
    assert rows["sampling"] == (pytest.approx(0.8), "auto")
    source_rows = _function_rows(db, "source_function", "source_id", source)
    assert set(source_rows) == {"licensing", "sampling"}
    # The map page reads these instead of counting on each visit (#1920).
    stored = dict(
        db.execute("SELECT key, entity_counts FROM cmap.function WHERE active").fetchall()
    )
    assert stored["licensing"]["entities"] == stored["sampling"]["entities"] == 1
    assert None not in stored.values()


def test_map_counts_follow_admin_changes(
    seeded: list[dict[str, Any]], db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    from brain.function_assign import _store_entity_counts

    def recount() -> None:
        _store_entity_counts(db)
        db.commit()

    def assign(entity: str, key: str) -> None:
        response = client.put(
            f"/entities/{entity}/functions",
            json={"functions": [{"key": key, "weight": 1.0}]},
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text

    def counts() -> dict[str, tuple[int, int]]:
        cards = client.get("/map/functions", headers=admin_headers).json()["functions"]
        return {c["key"]: (c["entity_count"], c["process_count"]) for c in cards}

    source = _seed_entity(db)
    dest = _seed_entity(db, "Approve sample")
    assign(source, "sampling")
    assign(dest, "licensing")
    recount()
    assign(source, "licensing")
    cards = counts()
    assert cards["sampling"] == (0, 0)
    assert cards["licensing"] == (2, 0)

    recount()
    response = client.post(
        f"/entities/{source}/merge", headers=admin_headers, json={"into": dest}
    )
    assert response.status_code == 200, response.text
    assert counts()["licensing"] == (1, 0)

    recount()
    response = client.post(
        f"/entities/{dest}/type", headers=admin_headers, json={"entity_type": "Process"}
    )
    assert response.status_code == 200, response.text
    assert counts()["licensing"] == (1, 1)


def test_admin_assignment_survives_rerun(
    db: Any,
    monkeypatch: pytest.MonkeyPatch,
    assign_env: None,
    client: Any,
    admin_headers: dict[str, str],
) -> None:
    """origin='admin' rows set on the source and entity pages are never
    overwritten by a re-run; only the auto rows are recomputed."""
    del assign_env
    reseed()
    source = _seed_source(db, "Spec")
    chunk_a = _seed_chunk(db, source, "Design rework on the specification.", 0)
    entity = _seed_entity(db, "Spec rework")
    _seed_mention(db, chunk_a, entity, "Spec rework")
    _fake_classifier(
        monkeypatch,
        {
            "Design rework": {
                "functions": [{"key": "product-design-development", "weight": 0.7}]
            },
            "Production run": {
                "functions": [{"key": "production-quality", "weight": 0.6}]
            },
        },
    )
    handle_function_assign({})
    for path, entries in (
        (
            f"/sources/{source}/functions",
            [
                {"key": "licensing", "weight": 0.9},
                {"key": "product-design-development", "weight": 0.4},
            ],
        ),
        (f"/entities/{entity}/functions", [{"key": "licensing", "weight": 0.8}]),
    ):
        response = client.put(path, json={"functions": entries}, headers=admin_headers)
        assert response.status_code == 200, response.text

    # A new passage lands; the re-run recomputes the auto rows only.
    _seed_chunk(db, source, "Production run at the factory.", 1)
    handle_function_assign({})

    source_rows = _function_rows(db, "source_function", "source_id", source)
    assert source_rows["licensing"] == (pytest.approx(0.9), "admin")
    assert source_rows["product-design-development"] == (pytest.approx(0.4), "admin")
    assert source_rows["production-quality"] == (pytest.approx(0.6), "auto")
    entity_rows = _function_rows(db, "entity_function", "entity_id", entity)
    assert entity_rows["licensing"] == (pytest.approx(0.8), "admin")
    assert entity_rows["product-design-development"] == (pytest.approx(0.7), "auto")
    chunk_rows = _function_rows(db, "chunk_function", "chunk_id", chunk_a)
    assert chunk_rows["product-design-development"] == (pytest.approx(0.7), "auto")


def test_hint_is_prior_not_override(
    db: Any, monkeypatch: pytest.MonkeyPatch, assign_env: None
) -> None:
    """department_hint and the speaker's profile department are strong priors:
    they add and lift, but never remove or cap the passage's own evidence."""
    del assign_env
    reseed()
    db.execute(
        "INSERT INTO public.employees (id, email, name, role) "
        "VALUES ('00000000-0000-4000-8000-0000000000c1', 'ada@test.invalid', 'Ada', '') "
        "ON CONFLICT (id) DO NOTHING"
    )
    db.execute(
        "INSERT INTO cmap.employee_flags (employee_id, department) "
        "VALUES ('00000000-0000-4000-8000-0000000000c1', 'Sample Room') "
        "ON CONFLICT (employee_id) DO NOTHING"
    )
    db.commit()
    source = _seed_source(db, "Mixed notes", department_hint="Licensing")
    others = _seed_chunk(
        db,
        source,
        "Ada: See below.\nBo: The truck is late.",
        2,
        locator={"turn": 3, "speaker": "Ada"},
    )
    chunk_a = _seed_chunk(db, source, "The sample room reviews the physical sample.", 0)
    chunk_b = _seed_chunk(
        db,
        source,
        "Ada hands the file back.",
        1,
        locator={"turn": 2, "speaker": "Ada"},
    )
    _fake_classifier(
        monkeypatch,
        {
            "sample room reviews": {"functions": [{"key": "sampling", "weight": 0.9}]},
            "hands the file back": {"functions": []},
            "truck is late": {"functions": []},
        },
    )
    handle_function_assign({})
    row_a = _function_rows(db, "chunk_function", "chunk_id", chunk_a)
    # The evidence wins: the sampling passage keeps its function at its weight,
    # and the Licensing hint joins below it as a prior.
    assert row_a["sampling"] == (pytest.approx(0.9), "auto")
    assert row_a["licensing"] == (pytest.approx(0.5), "auto")
    assert row_a["sampling"][0] > row_a["licensing"][0]
    row_b = _function_rows(db, "chunk_function", "chunk_id", chunk_b)
    # The model found nothing here; the two priors supply the functions.
    assert row_b["sampling"] == (pytest.approx(0.5), "auto")
    assert row_b["licensing"] == (pytest.approx(0.5), "auto")
    # Not all of this passage is Ada's, so her department says nothing about it.
    assert set(_function_rows(db, "chunk_function", "chunk_id", others)) == {"licensing"}
    source_rows = _function_rows(db, "source_function", "source_id", source)
    assert set(source_rows) == {"licensing", "sampling"}


def test_eval_question_functions_backfilled(db: Any) -> None:
    """eval_question.function is pre-filled from the B1 question metadata,
    idempotently, and an admin's later edit is never clobbered."""
    reseed()
    data = json.loads(
        (Path(__file__).resolve().parents[1] / "eval" / "questions.b1.json").read_text(
            encoding="utf-8"
        )
    )
    item = next(q for q in data["questions"] if q.get("functions"))
    db.execute(
        "INSERT INTO cmap.eval_question (question, expected_points, "
        "expected_source_titles, author) VALUES (%s, ARRAY['a','b','c'], "
        "ARRAY[]::text[], 'seed')",
        (item["question"],),
    )
    db.commit()
    assert backfill_eval_functions(db) == 1
    db.commit()
    row = db.execute(
        "SELECT function FROM cmap.eval_question WHERE question = %s",
        (item["question"],),
    ).fetchone()
    assert list(row[0]) == item["functions"]
    assert backfill_eval_functions(db) == 0  # idempotent
    db.commit()
    db.execute(
        "UPDATE cmap.eval_question SET function = ARRAY['Edited'] WHERE question = %s",
        (item["question"],),
    )
    db.commit()
    assert backfill_eval_functions(db) == 0
    db.commit()
    row = db.execute(
        "SELECT function FROM cmap.eval_question WHERE question = %s",
        (item["question"],),
    ).fetchone()
    assert list(row[0]) == ["Edited"]


def test_eval_question_is_never_linked_to_an_inactive_department(db: Any) -> None:
    """#2191: a retired or merged department cannot approve a question."""
    db.execute(
        "INSERT INTO cmap.function (key, name, active, parent_id) "
        "SELECT 'live-2191', 'Live 2191', true, NULL::uuid"
    )
    db.execute(
        "INSERT INTO cmap.function (key, name, active, parent_id) VALUES "
        "('retired-2191', 'Retired 2191', false, NULL), "
        "('merged-2191', 'Merged 2191', false, "
        " (SELECT id FROM cmap.function WHERE key = 'live-2191'))"
    )
    for name in ("retired-2191", "Merged 2191", "live-2191"):
        db.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, "
            "expected_source_titles, author, function) "
            "VALUES (%s, ARRAY['a','b','c'], ARRAY[]::text[], 'seed', %s)",
            (name, [name]),
        )
    backfill_eval_functions(db)
    assert db.execute(
        "SELECT question FROM cmap.eval_question WHERE function_id IS NOT NULL"
    ).fetchall() == [("live-2191",)]


def test_eval_question_naming_one_department_is_linked_to_it(db: Any) -> None:
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name) VALUES ('link-2104', 'Link 2104') "
            "RETURNING id"
        ).fetchone()[0]
    )
    for question, names in (
        ("one department", ["link 2104"]),
        ("two departments", ["Link 2104", "Other"]),
    ):
        db.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, "
            "expected_source_titles, author, function) "
            "VALUES (%s, ARRAY['a','b','c'], ARRAY[]::text[], 'seed', %s)",
            (question, names),
        )
    backfill_eval_functions(db)
    assert dict(
        db.execute(
            "SELECT question, function_id::text FROM cmap.eval_question"
        ).fetchall()
    ) == {"one department": function_id, "two departments": None}


# ------------------------------------ Step 2.5 Decisions & message sorting


def _seed_message_source(
    db: Any,
    title: str = "PM chat thread",
    origin: str = "teams_chat",
    department_hint: str | None = None,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
        "origin, external_ref, department_hint) "
        "VALUES ('transcript', %s, %s, %s, 20, %s, %s, %s) RETURNING id::text",
        (title, f"cmap/msg/{title}", f"sha-msg-{title}", origin, f"ext-{title}", department_hint),
    ).fetchone()
    db.commit()
    return str(row[0])


def test_decision_criteria_built_from_function_table(
    seeded: list[dict[str, Any]],
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
) -> None:
    """OpenRouter Decisions criteria come live from active cmap.function rows
    (key -> rubric), so page edits take effect without any code change."""
    from brain.function_assign import decision_function_criteria, load_functions

    initial = decision_function_criteria(load_functions(db))
    assert list(initial) == [key for key, _ in SEEDED]
    assert "Licensing Team" in initial["licensing"]
    assert "Licensor submissions" in initial["licensing"]

    # Owner renames description/aliases on one function, adds a new function, and retires one.
    sampling = _by_key(seeded, "sampling")
    assert (
        client.put(
            f"/functions/{sampling['id']}",
            json={
                "name": sampling["name"],
                "description": "Fit and pre-production physical prototype sign-off.",
                "aliases": ["Sample Room", "Proto Lab"],
            },
            headers=admin_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/functions",
            json={
                "key": "project-management",
                "name": "Project Management",
                "description": "Cross-functional schedule tracking and handoff coordination.",
                "aliases": ["PM Team"],
            },
            headers=admin_headers,
        ).status_code
        == 200
    )
    hr = _by_key(seeded, "hr-administration")
    assert (
        client.post(f"/functions/{hr['id']}/retire", headers=admin_headers).status_code
        == 200
    )

    updated = decision_function_criteria(load_functions(db))
    assert "hr-administration" not in updated
    assert "project-management" in updated
    assert "PM Team" in updated["project-management"]
    assert "Proto Lab" in updated["sampling"]
    assert "Fit and pre-production" in updated["sampling"]


def test_decision_scores_become_weights_top_three(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decisions scores above threshold become weights, capped to the strongest three."""
    from brain import function_assign as fa_mod

    reseed()
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    monkeypatch.setenv("BRAIN_DECISION_FUNCTION_THRESHOLD", "0.25")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    get_settings.cache_clear()

    seen_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_decision(
        state: str, questions: dict[str, Any], **_kw: Any
    ) -> dict[str, Any]:
        seen_calls.append((state, questions))
        return {
            "answers": {
                "primary_function": {
                    "choice": "licensing",
                    "probabilities": {
                        "licensing": 0.91,
                        "sampling": 0.74,
                        "product-design-development": 0.62,
                        "production-quality": 0.45,
                        "logistics-shipping": 0.12,
                        "unknown-function": 0.99,
                    },
                }
            }
        }

    monkeypatch.setattr(fa_mod, "post_decision", fake_decision)
    source = _seed_message_source(db, "Top3 thread")
    chunk = _seed_chunk(db, source, "Concept art, sample check, licensor review, factory run.", 0)
    handle_function_assign({})
    get_settings.cache_clear()

    assert len(seen_calls) == 1
    _, q = seen_calls[0]
    assert "licensing" in q["primary_function"]["criteria"]
    rows = _function_rows(db, "chunk_function", "chunk_id", chunk)
    assert set(rows) == {"licensing", "sampling", "product-design-development"}
    assert rows["licensing"] == (pytest.approx(0.91), "auto")
    assert rows["sampling"] == (pytest.approx(0.74), "auto")
    assert rows["product-design-development"] == (pytest.approx(0.62), "auto")


def test_decision_failure_falls_back_to_model(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Decisions failure falls back automatically to the message-seat model
    (and never a frontier model when relations_messages is seated, rule L9)."""
    from brain import function_assign as fa_mod

    reseed()
    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "frontier/forbidden-model")
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "openai/gpt-6-luna")
    get_settings.cache_clear()

    decision_attempts: list[int] = []

    def failing_decision(
        state: str, questions: dict[str, Any], **_kw: Any
    ) -> dict[str, Any]:
        del state, questions
        decision_attempts.append(1)
        raise fa_mod.FunctionAssignError("decision 503 outage")

    chat_models_used: list[str] = []

    def fake_post_rescue(payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        chat_models_used.append(str(payload["model"]))
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"functions": [{"key": "sourcing-vendor-management", "weight": 0.85}]}
                        )
                    }
                }
            ],
            "usage": {"total_tokens": 12},
        }

    monkeypatch.setattr(fa_mod, "post_decision", failing_decision)
    monkeypatch.setattr("brain.llm.post_chat_with_rescue", fake_post_rescue)

    source = _seed_message_source(db, "Fallback thread")
    chunk = _seed_chunk(db, source, "Factory quote came back from vendor.", 0)
    handle_function_assign({})
    get_settings.cache_clear()

    assert len(decision_attempts) == 1
    assert chat_models_used == ["openai/gpt-6-luna"]
    rows = _function_rows(db, "chunk_function", "chunk_id", chunk)
    assert rows["sourcing-vendor-management"] == (pytest.approx(0.85), "auto")


def test_priors_still_apply_on_decision_path(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """merge_priors and the company-wide source fallback behave identically on
    the OpenRouter Decisions path."""
    from brain import function_assign as fa_mod

    reseed()
    db.execute(
        "INSERT INTO public.employees (id, email, name, role) "
        "VALUES ('00000000-0000-4000-8000-0000000000d2', 'carlos@test.invalid', 'Carlos', '') "
        "ON CONFLICT (id) DO NOTHING"
    )
    db.execute(
        "INSERT INTO cmap.employee_flags (employee_id, department) "
        "VALUES ('00000000-0000-4000-8000-0000000000d2', 'Sample Room') "
        "ON CONFLICT (employee_id) DO NOTHING"
    )
    db.commit()

    monkeypatch.setenv("BRAIN_DECISION_MODEL", "liquid/d1.3-ultra")
    monkeypatch.setenv("BRAIN_DECISION_FUNCTION_THRESHOLD", "0.3")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    get_settings.cache_clear()

    def fake_decision(
        state: str, questions: dict[str, Any], **_kw: Any
    ) -> dict[str, Any]:
        del questions
        if "freight booking" in state:
            return {
                "answers": {
                    "primary_function": {
                        "choice": "logistics-shipping",
                        "probabilities": {"logistics-shipping": 0.88, "licensing": 0.35},
                    }
                }
            }
        return {
            "answers": {
                "primary_function": {
                    "choice": "logistics-shipping",
                    "probabilities": {"logistics-shipping": 0.05},
                }
            }
        }

    monkeypatch.setattr(fa_mod, "post_decision", fake_decision)

    src_priors = _seed_message_source(db, "Priors msg", department_hint="Licensing")
    ch_strong = _seed_chunk(
        db,
        src_priors,
        "Confirm freight booking for the container.",
        0,
        locator={"turn": 1, "speaker": "Carlos"},
    )
    src_empty = _seed_message_source(db, "Unmatched msg")
    _seed_chunk(db, src_empty, "Quick ping.", 0)

    handle_function_assign({})
    get_settings.cache_clear()

    chunk_rows = _function_rows(db, "chunk_function", "chunk_id", ch_strong)
    # Evidence kept uncapped (0.88), weak Licensing score lifted to PRIOR_WEIGHT (0.5),
    # and speaker department prior (Sample Room -> sampling 0.5) added.
    assert chunk_rows["logistics-shipping"] == (pytest.approx(0.88), "auto")
    assert chunk_rows["licensing"] == (pytest.approx(0.5), "auto")
    assert chunk_rows["sampling"] == (pytest.approx(0.5), "auto")

    # Source with zero chunk functions still gets executive-company-wide fallback.
    fallback_rows = _function_rows(db, "source_function", "source_id", src_empty)
    assert fallback_rows == {"executive-company-wide": (pytest.approx(0.3), "auto")}


def test_assign_sources_functions_scoped_and_preserves_admin(
    db: Any, assign_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """assign_sources_functions classifies only requested source_ids and leaves other sources/admin rows untouched."""
    from brain import function_assign as fa_mod

    del assign_env
    reseed()
    _fake_classifier(
        monkeypatch,
        {
            "packaging artwork proof": {
                "functions": [{"key": "product-design-development", "weight": 0.84}]
            },
            "freight booking": {
                "functions": [{"key": "logistics-shipping", "weight": 0.91}]
            },
        },
    )

    s_target = _seed_source(db, "Target doc")
    c_target = _seed_chunk(db, s_target, "Review packaging artwork proof before print.", 0)
    s_other = _seed_source(db, "Other doc")
    c_other = _seed_chunk(db, s_other, "Confirm freight booking container.", 0)

    # Admin override on s_target must survive per-source rollup.
    lic_id = db.execute("SELECT id FROM cmap.function WHERE key = 'licensing'").fetchone()[0]
    db.execute(
        "INSERT INTO cmap.source_function (source_id, function_id, weight, origin) "
        "VALUES (%s, %s, 0.95, 'admin')",
        (s_target, lic_id),
    )
    db.commit()

    stats = fa_mod.assign_sources_functions([s_target, s_target])
    assert stats == {"classified": 1, "sources": 1}

    assert _function_rows(db, "chunk_function", "chunk_id", c_target) == {
        "product-design-development": (pytest.approx(0.84), "auto")
    }
    assert _function_rows(db, "source_function", "source_id", s_target) == {
        "licensing": (pytest.approx(0.95), "admin"),
        "product-design-development": (pytest.approx(0.84), "auto"),
    }
    # Unrelated source stays untouched.
    assert _function_rows(db, "chunk_function", "chunk_id", c_other) == {}
    assert _function_rows(db, "source_function", "source_id", s_other) == {}

    # #1117: a failure on the second source leaves the first one rolled up.
    s_third = _seed_source(db, "Third doc")
    _seed_chunk(db, s_third, "Review packaging artwork proof again.", 0)
    db.commit()
    real, seen = fa_mod._classify_and_write, []

    def second_fails(item: Any, *args: Any) -> bool:
        seen.append(item["source_id"])
        if len(seen) == 2:
            raise RuntimeError("provider down")
        return real(item, *args)

    monkeypatch.setattr(fa_mod, "_classify_and_write", second_fails)
    with pytest.raises(RuntimeError, match="provider down"):
        fa_mod.assign_sources_functions([s_other, s_third])
    assert _function_rows(db, "source_function", "source_id", seen[0])
    assert _function_rows(db, "source_function", "source_id", seen[1]) == {}

    # No-op cleanly when model is unconfigured.
    monkeypatch.delenv("BRAIN_FRONTIER_MODEL", raising=False)
    monkeypatch.delenv("BRAIN_FLAT_MODEL", raising=False)
    monkeypatch.delenv("BRAIN_DECISION_MODEL", raising=False)
    get_settings.cache_clear()
    assert fa_mod.assign_sources_functions([s_other]) == {"classified": 0, "sources": 0}



def test_a_passage_removed_after_listing_is_skipped(
    seeded: list[dict[str, Any]], assign_env: None, db: Any, monkeypatch: Any
) -> None:
    """#1921: a source rebuilt mid-run must not fail the whole job."""
    import brain.function_assign as fa_mod

    source = _seed_source(db, "Rebuilt doc")
    kept = _seed_chunk(db, source, "Sketch the new concept.", 0)
    gone = _seed_chunk(db, source, "Confirm the freight booking.", 1)
    db.commit()

    def classify(text: str, functions: Any, *_: Any, **__: Any) -> Any:
        if "freight" in text:
            db.execute("DELETE FROM cmap.chunk WHERE id = %s", (gone,))
            db.commit()
        return {functions[0]["key"]: 0.8}, "test-model"

    monkeypatch.setattr(fa_mod, "_classify_chunk_with_model", classify)
    stats = fa_mod.run_function_assign()

    assert (stats["classified"], stats["skipped"]) == (1, 1)
    assert _function_rows(db, "chunk_function", "chunk_id", kept)
    assert _function_rows(db, "source_function", "source_id", source)

    # A missing function is still a real error.
    with pytest.raises(ForeignKeyViolation):
        fa_mod._write_chunk_functions(
            db, kept, {"x": 1.0}, {"x": str(uuid4())}, "h", "m", {}
        )
    db.rollback()


def test_sorting_sends_the_stage_that_supplied_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused sorting call must use the backup of the seat it ran on (#2101)."""
    from brain import function_assign as fa_mod
    from brain.config import Settings

    seats: dict[str, str] = {"flat": "test/flat"}
    sent: list[tuple[str, str]] = []

    def record(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        sent.append((payload["model"], kwargs["stage"]))
        content = json.dumps({"functions": [{"key": "k", "weight": 0.9}]})
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(fa_mod, "stage_model", lambda _s, stage: seats.get(stage))
    monkeypatch.setattr(fa_mod, "message_relations_chosen", lambda _s: "relations_messages" in seats)
    monkeypatch.setattr(fa_mod, "screen_only", lambda _s: False)
    monkeypatch.setattr(fa_mod, "_call_decision_classify", lambda *_: None)
    monkeypatch.setattr("brain.llm.post_chat_with_rescue", record)

    def classify(origin: str | None) -> None:
        functions = [{"key": "k", "id": "1", "name": "K", "description": "d"}]
        fa_mod._classify_chunk_with_model("text", functions, {}, Settings(), origin=origin)

    classify(None)
    classify("teams")
    seats["relations_messages"] = "test/relations"
    classify("teams")
    seats["message_function"] = "test/message"
    classify("teams")
    classify(None)
    assert sent == [
        ("test/flat", "flat"),
        ("test/flat", "flat"),
        ("test/relations", "relations_messages"),
        ("test/message", "message_function"),
        ("test/flat", "flat"),
    ]


@pytest.mark.parametrize(
    ("reply_model", "recorded"),
    [
        ("meta-direct/muse-ember-1.1", "meta-direct/muse-ember-1.1"),
        ("gpt-6-luna", "openai-direct/gpt-6-luna"),
        (None, "openai-direct/gpt-6-luna"),
    ],
)
def test_sorting_records_the_model_that_answered(
    monkeypatch: pytest.MonkeyPatch, reply_model: str | None, recorded: str
) -> None:
    from brain import function_assign as fa_mod
    from brain.config import Settings

    reply: dict[str, Any] = {"choices": [{"message": {"content": '{"functions": []}'}}]}
    if reply_model:
        reply["model"] = reply_model
    monkeypatch.setattr(fa_mod, "stage_model", lambda *_: "openai-direct/gpt-6-luna")
    monkeypatch.setattr(fa_mod, "_call_decision_classify", lambda *_: None)
    monkeypatch.setattr(fa_mod, "_post_chat", lambda *_: reply)
    functions = [{"key": "k", "id": "1", "name": "K", "description": "d"}]
    assert fa_mod._classify_chunk_with_model("text", functions, {}, Settings())[1] == recorded
