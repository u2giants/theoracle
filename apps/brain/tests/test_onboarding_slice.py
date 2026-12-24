"""#768 Step 8.3 gate: zero-wiki employee onboarding slice.

Synthetic people and accounts only (``@test.invalid``).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from psycopg.types.json import Json
from test_flat import _seed_text

from brain.api.onboarding import _accounts, _threads, build_slice
from brain.extract.normalize import normalize_name

EMPLOYEE_ID = "00000000-0000-4000-8000-0000000000b1"  # 'Test Employee', non-admin
ADMIN_ID = "00000000-0000-4000-8000-0000000000a1"
EMAIL = "employee@test.invalid"


def _entity(db: Any, kind: str, name: str) -> str:
    entity_id = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES (%s, %s) "
            "RETURNING id::text",
            (kind, name),
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name) "
        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (entity_id, kind, normalize_name(name, kind)),
    )
    return entity_id


def _thread(db: Any, key: str, text: str, author: str, retracted: bool = False) -> str:
    key = f"{key}-{uuid4().hex[:8]}"
    source_id = _seed_text(db, text, key)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict, source_id, "
        "ended_at) VALUES ('email', %s, %s, 'kept', %s, now())",
        (key, f"Thread {key}", source_id),
    )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, "
        "body_text, raw) VALUES ('email', %s, %s, %s, %s, %s)",
        (f"{key}-1", key, author, text, Json({})),
    )
    if retracted:
        db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (source_id,))
    return source_id


def _mention(db: Any, source_id: str, entity_id: str, name: str) -> None:
    chunk_id = db.execute(
        "SELECT id FROM cmap.chunk WHERE source_id = %s", (source_id,)
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
        "quote, entity_id) SELECT %s, entity_type, %s, %s, %s, id FROM cmap.entity "
        "WHERE id = %s",
        (chunk_id, name, name.lower(), name, entity_id),
    )


def _seed(db: Any) -> dict[str, str]:
    db.execute("UPDATE public.employees SET department = 'Licensing' WHERE id = %s", (EMPLOYEE_ID,))
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description, aliases) "
            "VALUES ('licensing', 'Licensing', '', ARRAY['Licensing']) RETURNING id::text"
        ).fetchone()[0]
    )
    person = _entity(db, "Person", "Test Employee")
    role = _entity(db, "Role", "Licensing Coordinator")
    db.execute(
        "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
        "VALUES (%s, %s, 'directory')",
        (person, role),
    )
    acme = _entity(db, "Customer", "Acme Retail")
    globex = _entity(db, "Licensor", "Globex Studios")
    hidden = _entity(db, "Customer", "Hidden Account")
    mine = _thread(db, "t-mine", "Acme Retail wants the reorder.", EMAIL)
    _mention(db, mine, acme, "Acme Retail")
    _mention(db, mine, globex, "Globex Studios")
    gone = _thread(db, "t-gone", "Hidden Account update.", EMAIL, retracted=True)
    _mention(db, gone, hidden, "Hidden Account")
    other = _thread(db, "t-other", "Hidden Account for someone else.", "other@test.invalid")
    _mention(db, other, hidden, "Hidden Account")
    process = _entity(db, "Process", "Artwork approval")
    db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, function_id, title, sources) "
        "VALUES (%s, %s, 'Artwork approval', %s::uuid[])",
        (process, function_id, [mine]),
    )
    for state in ("deprecated", "superseded"):
        retired = _entity(db, "Process", f"{state} artwork process")
        db.execute(
            "INSERT INTO cmap.process_flow (process_entity_id, function_id, title, "
            "lifecycle_state) VALUES (%s, %s, %s, %s)",
            (retired, function_id, f"{state} artwork process", state),
        )
    db.execute(
        "INSERT INTO cmap.community (level, function_id, entity_ids, graph_version, report_md) "
        "VALUES (1, %s, %s::uuid[], 1, %s)",
        (function_id, [role], "Licensing report\n\nArtwork approval starts with Licensing."),
    )
    chunk = db.execute("SELECT id FROM cmap.chunk WHERE source_id = %s", (mine,)).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.decision_record (kind, title, summary, function_id, source_id, "
        "chunk_id, quote, confidence) VALUES ('decision', 'Licensor review moves to Tuesdays', "
        "'s', %s, %s, %s, 'q', 0.9)",
        (function_id, mine, chunk),
    )
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, target_employee_id) "
        "VALUES ('Who signs off on reorders?', 'unclear', %s::uuid[], %s)",
        ([role], EMPLOYEE_ID),
    )
    db.commit()
    return {"function": function_id, "role": role}


def test_slice_preloads_accounts_and_three_starter_flows(db: Any) -> None:
    ids = _seed(db)
    body = build_slice(db, EMPLOYEE_ID)
    assert body is not None
    assert body["employee"]["name"] == "Test Employee"
    assert body["role"] == {"id": ids["role"], "name": "Licensing Coordinator"}
    assert body["function"]["key"] == "licensing"
    assert [t["title"][:13] for t in body["threads"]] == ["Thread t-mine"]
    names = [a["name"] for a in body["accounts"]]
    assert set(names) == {"Acme Retail", "Globex Studios"}
    assert "Hidden Account" not in names  # retracted or someone else's thread
    assert [f["title"] for f in body["flows"]] == ["Artwork approval"]
    assert body["function_summary"] == "Artwork approval starts with Licensing."
    assert [d["title"] for d in body["decisions"]] == ["Licensor review moves to Tuesdays"]
    assert [q["question"] for q in body["open_questions"]] == ["Who signs off on reorders?"]
    prompts = body["starter_prompts"]
    assert [p["kind"] for p in prompts] == ["synthesis", "gap", "correction"]
    assert body["accounts"][0]["name"] in prompts[0]["prompt"]
    assert "Who signs off on reorders?" in prompts[1]["prompt"]
    assert "Licensor review moves to Tuesdays" in prompts[2]["prompt"]
    assert body["playbook_available"] is False


def test_accounts_skip_sources_retracted_after_thread_selection(db: Any) -> None:
    name = "Shared Account"
    account = _entity(db, "Customer", name)
    live = _thread(db, "t-live", name, EMAIL)
    gone = _thread(db, "t-gone", name, EMAIL)
    _mention(db, live, account, name)
    _mention(db, gone, account, name)
    source_ids = [thread["source_id"] for thread in _threads(db, EMAIL)]
    assert set(source_ids) == {live, gone}

    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))

    assert _accounts(db, source_ids) == [
        {"id": account, "name": name, "type": "Customer", "mentions": 1}
    ]


def test_slice_without_any_data_still_gives_three_prompts(db: Any) -> None:
    body = build_slice(db, ADMIN_ID)
    assert body is not None
    assert body["threads"] == [] and body["accounts"] == []
    assert len(body["starter_prompts"]) == 3
    assert all(p["prompt"].strip() for p in body["starter_prompts"])
    assert build_slice(db, str(uuid4())) is None


def test_slice_routes_respect_auth(
    db: Any, client: Any, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    _seed(db)
    mine = client.get("/onboarding/slice/me", headers=user_headers)
    assert mine.status_code == 200
    assert mine.json()["employee"]["id"] == EMPLOYEE_ID
    assert client.get("/onboarding/slice/me").status_code == 401
    other = f"/onboarding/slice/{EMPLOYEE_ID}"
    assert client.get(other, headers=user_headers).status_code == 403
    assert client.get(other, headers=admin_headers).json()["employee"]["id"] == EMPLOYEE_ID
    missing = client.get(f"/onboarding/slice/{uuid4()}", headers=admin_headers)
    assert missing.status_code == 404


def test_admin_sees_only_what_the_admin_may_read(
    db: Any, client: Any, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    """#2156: another person's slice is filtered for the administrator reading it."""
    _seed(db)
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = ARRAY[%s::uuid]",
        (EMPLOYEE_ID,),
    )
    db.commit()
    mine = client.get("/onboarding/slice/me", headers=user_headers).json()
    assert len(mine["threads"]) == 1 and mine["accounts"] and mine["decisions"] and mine["flows"]
    seen = client.get(f"/onboarding/slice/{EMPLOYEE_ID}", headers=admin_headers).json()
    for part in ("threads", "accounts", "decisions", "flows"):
        assert seen[part] == [], part
    prompts = " ".join(p["prompt"] for p in seen["starter_prompts"])
    for hidden in ("Acme Retail", "Artwork approval", "Licensor review"):
        assert hidden not in prompts


def test_slice_indexes_exist(db: Any) -> None:
    """The slice's three lookups each have an index (production took 7.6 s without)."""
    names = {
        r[0]
        for r in db.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'cmap'"
        ).fetchall()
    }
    assert {
        "mention_chunk_idx",
        "intake_item_author_lower_idx",
        "open_question_target_employee_idx",
        "open_question_entity_ids_gin_idx",
    } <= names
