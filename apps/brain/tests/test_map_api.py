"""Company Map read endpoints over the projected fixture map (plan step 10).

The map is built by ``tests/map_seed.py`` from the frozen fixtures with every
model call replayed; the endpoints are exercised the way the ``/map`` pages
call them through the proxy.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from map_seed import (
    CONTRADICTION_SUMMARY,
    INTERVIEW_OPEN,
    LICENSING_TITLE,
    seed_contradictions,
    seed_map,
)

from brain.api.map import LINKS_TIMED_OUT


@pytest.fixture()
def seeded(db: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return seed_map(db, monkeypatch)


@pytest.fixture()
def seeded_with_issues(db: Any, seeded: dict[str, Any]) -> dict[str, Any]:
    """The map plus the D3 rows the card issues compose from: one open
    conflict over entities assigned to licensing (the browser seed's set) and
    one gap row carrying the function name in ``department``."""
    seed_contradictions(db)
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, department, "
        "source_ids) VALUES (%s, 'Sources disagree: fixture', '{}', 'open', %s, "
        "ARRAY[%s]::uuid[])",
        (INTERVIEW_OPEN, LICENSING_TITLE, seeded["pdf_id"]),
    )
    db.commit()
    return seeded


def test_company_and_community_cards(
    seeded: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    company = client.get("/map/company", headers=user_headers).json()["company"]
    assert company["title"] == "Company overview"
    assert company["summary"]
    assert 0 < len(company["issues"]) <= 10
    assert all(issue["sources"] for issue in company["issues"])
    cards = client.get("/communities?level=1", headers=user_headers).json()[
        "communities"
    ]
    licensing = [
        card for card in cards if card["id"] == seeded["licensing_community_id"]
    ]
    assert licensing and licensing[0]["title"] == LICENSING_TITLE
    assert licensing[0]["finding_count"] >= 1
    assert licensing[0]["summary"]


def test_community_detail_has_findings_and_graph(
    seeded: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    body = client.get(
        f"/communities/{seeded['licensing_community_id']}", headers=user_headers
    ).json()
    assert body["title"] == LICENSING_TITLE
    stances = {finding["stance"] for finding in body["findings"]}
    assert stances <= {"policy", "practice", "report", "inference"}
    chips = {
        source["id"] for finding in body["findings"] for source in finding["sources"]
    }
    assert chips
    node_ids = {node["id"] for node in body["graph"]["nodes"]}
    assert seeded["jessica_id"] in node_ids
    assert body["graph"]["edges"]
    for edge in body["graph"]["edges"]:
        assert edge["source"] in node_ids and edge["target"] in node_ids
        assert edge["weight"] >= 1
    assert body["graph"]["truncated"] is False


def test_community_page_opens_when_its_links_time_out(
    seeded: dict[str, Any],
    client: TestClient,
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1243: a cancelled link read costs the links, never the whole page."""

    def slow(conn: Any, entity_ids: list[str]) -> list[dict[str, Any]]:
        conn.execute("SELECT pg_sleep(30)")
        raise AssertionError("the link read was not cancelled")

    monkeypatch.setattr("brain.api.map.GRAPH_LINKS_TIMEOUT", "100ms")
    monkeypatch.setattr("brain.api.map._load_edges", slow)
    response = client.get(
        f"/communities/{seeded['licensing_community_id']}", headers=user_headers
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == LICENSING_TITLE
    assert body["findings"]
    assert body["graph"]["nodes"] and body["graph"]["edges"] == []
    assert body["graph"]["notice"] == LINKS_TIMED_OUT


def test_community_detail_hides_children_with_no_text(
    seeded: dict[str, Any], db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    parent = seeded["licensing_community_id"]
    for title, text in (("kept", "# kept\n\nbody"), ("blank", None)):
        db.execute(
            "INSERT INTO cmap.community (level, parent_id, title, report_md, "
            "findings, entity_ids, graph_version) "
            "VALUES (0, %s, %s, %s, '[]', '{}', 1)",
            (parent, title, text),
        )
    db.commit()
    body = client.get(f"/communities/{parent}", headers=user_headers).json()
    titles = {child["title"] for child in body["children"]}
    assert "kept" in titles and "blank" not in titles


def test_entity_neighbours_quote_the_transcript(
    seeded: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    body = client.get(f"/entities/{seeded['jessica_id']}", headers=user_headers).json()
    assert body["canonical_name"] == seeded["jessica_name"]
    assert body["type"] == "Person"
    assert body["aliases"]
    assert seeded["transcript_id"] in {source["id"] for source in body["sources"]}
    quotes = [
        quote
        for group in body["neighbours"].values()
        for neighbour in group
        for quote in neighbour["quotes"]
    ]
    assert any(quote["source_id"] == seeded["transcript_id"] for quote in quotes)
    chunks = client.get(
        f"/sources/{seeded['transcript_id']}/chunks", headers=user_headers
    ).json()
    texts = {chunk["id"]: chunk["text"] for chunk in chunks["chunks"]}
    for quote in quotes:
        if quote["source_id"] == seeded["transcript_id"]:
            assert quote["quote"] in texts[quote["chunk_id"]]


def test_tied_relations_keep_one_order(
    seeded: dict[str, Any], db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    """Relations equal on type and source title come back by id, whatever order
    the rows are stored in (the "Mark as wrong" list swapped on reload)."""
    for n in (3, 2, 1):
        db.execute(
            "INSERT INTO cmap.relation (id, chunk_id, from_mention_id, to_mention_id, "
            "rel_type, description, stance, confidence, quote) "
            "SELECT %s::uuid, r.chunk_id, r.from_mention_id, r.to_mention_id, 'OWNS', "
            "r.description, r.stance, r.confidence, %s FROM cmap.relation r "
            "JOIN cmap.mention m ON m.id = r.from_mention_id "
            "WHERE m.entity_id = %s AND r.rel_type = 'PERFORMS' ORDER BY r.id LIMIT 1",
            (f"00000000-0000-4000-8000-00000000000{n}", f"tied {n}", seeded["jessica_id"]),
        )
    db.commit()
    body = client.get(f"/entities/{seeded['jessica_id']}", headers=user_headers).json()
    (neighbour,) = body["neighbours"]["OWNS"]
    assert [q["quote"] for q in neighbour["quotes"]] == ["tied 1", "tied 2", "tied 3"]


def test_source_chunks_in_order(
    seeded: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    body = client.get(
        f"/sources/{seeded['pdf_id']}/chunks", headers=user_headers
    ).json()
    assert body["source"]["kind"] == "pdf"
    ordinals = [chunk["ordinal"] for chunk in body["chunks"]]
    assert ordinals == sorted(ordinals) and ordinals
    assert all(chunk["locator"] is not None for chunk in body["chunks"])


def test_search_finds_entity_source_and_community(
    seeded: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    body = client.get("/search?q=jessica", headers=user_headers).json()
    assert seeded["jessica_id"] in {item["id"] for item in body["entities"]}
    body = client.get("/search?q=teams-approval", headers=user_headers).json()
    assert seeded["transcript_id"] in {item["id"] for item in body["sources"]}
    body = client.get("/search?q=licensing", headers=user_headers).json()
    assert seeded["licensing_community_id"] in {
        item["id"] for item in body["communities"]
    }


def test_search_scope_entities_skips_source_and_community_queries(
    seeded: dict[str, Any],
    client: TestClient,
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    from brain.api import map as map_api

    real_pool = map_api.get_pool()
    executed_sql: list[str] = []

    class _SpyConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, params: Any = None) -> Any:
            executed_sql.append(sql)
            return self._inner.execute(sql, params)

    class _SpyPool:
        @contextmanager
        def connection(self) -> Any:
            with real_pool.connection() as conn:
                yield _SpyConn(conn)

    monkeypatch.setattr(map_api, "get_pool", lambda: _SpyPool())

    body = client.get("/search?q=jessica&scope=entities", headers=user_headers).json()
    assert seeded["jessica_id"] in {item["id"] for item in body["entities"]}
    assert body["sources"] == []
    assert body["communities"] == []
    assert len(executed_sql) == 1
    assert "cmap.community" not in executed_sql[0]
    assert "FROM cmap.source" not in executed_sql[0]

    executed_sql.clear()
    source_hit = client.get(
        "/search?q=teams-approval&scope=entities", headers=user_headers
    ).json()
    assert source_hit["sources"] == []
    assert source_hit["communities"] == []
    assert len(executed_sql) == 1

    executed_sql.clear()
    comm_hit = client.get(
        "/search?q=licensing&scope=entities", headers=user_headers
    ).json()
    assert comm_hit["sources"] == []
    assert comm_hit["communities"] == []
    assert len(executed_sql) == 1

    assert (
        client.get("/search?q=jessica&scope=invalid", headers=user_headers).status_code
        == 422
    )


def test_unknown_ids_are_404(client: TestClient, user_headers: dict[str, str]) -> None:
    for path in (
        "/communities/not-a-uuid",
        "/entities/00000000-0000-4000-8000-000000000000",
        "/sources/00000000-0000-4000-8000-000000000000/chunks",
        "/map/functions/not-a-function",
    ):
        assert client.get(path, headers=user_headers).status_code == 404


def test_reads_need_the_token(client: TestClient) -> None:
    assert client.get("/map/company").status_code == 401
    assert client.get("/map/functions").status_code == 401
    assert client.get("/map/functions/licensing").status_code == 401


def test_function_cards_carry_counts_and_top_issues(
    seeded_with_issues: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    """Repair C5: the map page's centre column is one card per function with
    counts and the open issues known today (D3 conflicts and gaps — no F6
    coverage score yet)."""
    seeded = seeded_with_issues
    body = client.get("/map/functions", headers=user_headers).json()
    cards = [card for card in body["functions"] if card["key"] == "licensing"]
    assert len(cards) == 1
    card = cards[0]
    assert card["name"] == LICENSING_TITLE
    # C3: the level-1 report row id is the function id, so the card links to
    # the same stable id the community page uses.
    assert card["report_id"] == seeded["licensing_function_id"]
    assert card["report_id"] == seeded["licensing_community_id"]
    assert card["summary"]
    assert card["source_count"] == 3  # transcript, pdf and flowchart all assigned
    assert card["process_count"] >= 1
    assert card["person_count"] >= 1  # Jessica
    assert card["entity_count"] >= card["process_count"] + card["person_count"]
    assert card["open_contradictions"] == 1
    assert card["open_gaps"] == 1
    assert any(
        issue["kind"] == "contradiction" and issue["text"] == CONTRADICTION_SUMMARY
        for issue in card["top_issues"]
    )
    assert any(
        issue["kind"] == "gap" and issue["text"] == INTERVIEW_OPEN
        for issue in card["top_issues"]
    )


def test_a_department_card_keeps_its_newest_text_after_a_newer_build(
    seeded: dict[str, Any], db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    """#1921: a build that writes no department report must not empty the cards."""

    def cards() -> dict[str, str]:
        body = client.get("/map/functions", headers=user_headers).json()
        return {c["key"]: c["summary"] for c in body["functions"] if c["summary"]}

    before = cards()
    assert before
    db.execute("UPDATE cmap.community SET graph_version = graph_version - 1 WHERE level = 1")
    db.commit()
    assert cards() == before

    # Not once something it rests on is closed to the company.
    db.execute(
        "UPDATE cmap.community SET source_ids = ARRAY[%s::uuid] WHERE level = 1",
        (seeded["transcript_id"],),
    )
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s",
        (seeded["transcript_id"],),
    )
    db.commit()
    assert cards() == {}

    # Unless the text was asked about that source and kept.
    db.execute(
        "UPDATE cmap.community SET cleared_ids = ARRAY[%s::uuid] WHERE level = 1",
        (seeded["transcript_id"],),
    )
    db.commit()
    assert cards() == before


def test_function_cards_read_the_stored_name_counts(
    seeded_with_issues: dict[str, Any],
    db: Any,
    client: TestClient,
    user_headers: dict[str, str],
) -> None:
    """#1920: counting on each visit read two whole tables."""
    del seeded_with_issues
    db.execute(
        "UPDATE cmap.function SET entity_counts = CASE key WHEN 'licensing' THEN "
        "'{\"entities\": 70, \"processes\": 8, \"people\": 9}'::jsonb ELSE '{}' END"
    )
    db.commit()
    cards = client.get("/map/functions", headers=user_headers).json()["functions"]
    card = next(c for c in cards if c["key"] == "licensing")
    assert (card["entity_count"], card["process_count"], card["person_count"]) == (70, 8, 9)
    assert (card["source_count"], card["open_contradictions"], card["open_gaps"]) == (3, 1, 1)
    assert all(c["entity_count"] == 0 for c in cards if c["key"] != "licensing")


def test_function_cards_hide_restricted_conflicts(
    seeded_with_issues: dict[str, Any],
    db: Any,
    client: TestClient,
    user_headers: dict[str, str],
) -> None:
    """#2081: cards are shared, so a conflict with a closed side leaves the count
    and the summary; the function's gaps stay."""
    del seeded_with_issues
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', allowed_employee_ids = "
        "ARRAY['00000000-0000-4000-8000-0000000000a1']::uuid[] WHERE title = 'Ownership memo'"
    )
    db.commit()
    response = client.get("/map/functions", headers=user_headers)
    assert CONTRADICTION_SUMMARY not in response.text
    card = next(c for c in response.json()["functions"] if c["key"] == "licensing")
    assert card["open_contradictions"] == 0
    assert card["open_gaps"] == 1


def test_function_detail_composes_the_function_page(
    seeded_with_issues: dict[str, Any], client: TestClient, user_headers: dict[str, str]
) -> None:
    """Repair C5: one function's page — its report, its processes linking to
    their sources (E5 flow pages are not landed), its sub-topics, its people,
    its open gaps and the open conflicts touching it."""
    seeded = seeded_with_issues
    body = client.get("/map/functions/licensing", headers=user_headers).json()
    assert body["function"]["key"] == "licensing"
    assert body["function"]["id"] == seeded["licensing_function_id"]
    assert body["report"]["title"] == LICENSING_TITLE
    assert body["report"]["findings"]
    assert body["report"]["summary"]
    processes = {item["name"]: item for item in body["processes"]}
    assert seeded["licensing_process_name"] in processes
    process = processes[seeded["licensing_process_name"]]
    assert seeded["transcript_id"] in {source["id"] for source in process["sources"]}
    assert any(item["id"] == seeded["jessica_id"] for item in body["people"])
    assert INTERVIEW_OPEN in {gap["question"] for gap in body["gaps"]}
    conflicts = [
        row for row in body["contradictions"] if row["summary"] == CONTRADICTION_SUMMARY
    ]
    assert conflicts and conflicts[0]["status"] == "open"
    assert {conflicts[0]["source_a_title"], conflicts[0]["source_b_title"]} == {
        "Ownership memo",
        "Team standup notes",
    }
    # The id form resolves too, and a retired-looking ref is a 404.
    by_id = client.get(
        f"/map/functions/{seeded['licensing_function_id']}", headers=user_headers
    )
    assert by_id.status_code == 200
    assert by_id.json()["function"]["key"] == "licensing"


def test_rebuild_is_admin_only_and_queues_resolve_once(
    client: TestClient,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
    db: Any,
) -> None:
    assert client.post("/map/rebuild", headers=user_headers).status_code == 403
    first = client.post("/map/rebuild", headers=admin_headers).json()
    second = client.post("/map/rebuild", headers=admin_headers).json()
    assert first["queued"] is True
    assert second["queued"] is False
    kinds = [row[0] for row in db.execute("SELECT kind FROM cmap.job").fetchall()]
    assert kinds == ["resolve"]


def test_name_search_matches_names_aliases_and_hides_unseen(db: Any) -> None:
    """#1920: name, alias and visibility rules hold; best source count first."""
    from brain.api.map import _entity_search_sql

    def entity(name: str, sources: int) -> str:
        return str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name, source_count) "
                "VALUES ('Rule', %s, %s) RETURNING id",
                (name, sources),
            ).fetchone()[0]
        )

    def seen_in(entity_id: str, external_ref: str, scope: str) -> None:
        source = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, visibility_scope) "
            "VALUES ('text', %s, 'x', %s, 1, %s) RETURNING id",
            (external_ref, external_ref, scope),
        ).fetchone()[0]
        chunk = db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 1, '{}', 'x', 1) RETURNING id",
            (source,),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, entity_id) VALUES (%s, 'Rule', 'x', 'x', 'x', %s)",
            (chunk, entity_id),
        )

    low = entity("Blue Kettle", 1)
    high = entity("KETTLE handle", 5)
    aliased = entity("Pot", 3)
    long_name = entity("kettle " + "z" * 2100, 2)
    hidden = entity("Kettle secret", 9)
    for number, entity_id in enumerate((low, high, aliased, long_name)):
        seen_in(entity_id, f"open-{number}", "workspace")
    seen_in(hidden, "closed", "restricted")
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_type, normalized_name, entity_id) "
        "VALUES ('Rule', 'old kettle', %s)",
        (aliased,),
    )
    sql = _entity_search_sql("s.visibility_scope = 'workspace'")
    rows = db.execute(sql, ["%kettle%"] * 3).fetchall()
    assert [str(row[0]) for row in rows] == [high, aliased, long_name, low]
    assert [str(row[0]) for row in db.execute(sql, ["%po%"] * 3).fetchall()] == [aliased]


def test_function_detail_only_loads_department_flows(
    seeded: dict[str, Any],
    db: Any,
    client: TestClient,
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2666: GET /map/functions/{ref} scopes load_main_flows to this department's
    process flows, skips it when there are none, and hides flows with no visible steps."""
    import brain.api.map as map_api

    def make_process(name: str, function_id: str | None) -> str:
        eid = str(
            db.execute(
                "INSERT INTO cmap.entity (entity_type, canonical_name, source_count) "
                "VALUES ('Process', %s, 10) RETURNING id::text",
                (name,),
            ).fetchone()[0]
        )
        chunk_id = db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s LIMIT 1",
            (seeded["transcript_id"],),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, entity_id) VALUES (%s, 'Process', %s, %s, 'q', %s)",
            (chunk_id, name, name.lower(), eid),
        )
        if function_id is not None:
            db.execute(
                "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
                "VALUES (%s, %s, 1.0, 'admin')",
                (eid, function_id),
            )
        return eid

    def make_flow(proc_id: str, title: str, *, visible: bool) -> str:
        src_id = seeded["transcript_id"]
        if not visible:
            src_id = str(
                db.execute(
                    "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
                    "visibility_scope) VALUES ('text', %s, 'x', %s, 1, 'restricted') "
                    "RETURNING id::text",
                    (f"hidden-{title}", f"sha-{title}"),
                ).fetchone()[0]
            )
        chunk_id = db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "SELECT %s, COALESCE(max(ordinal), 0) + 1, '{}', 'step', 1 "
            "FROM cmap.chunk WHERE source_id = %s RETURNING id",
            (src_id, src_id),
        ).fetchone()[0]
        mention_id = str(
            db.execute(
                "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
                "normalized_name, quote, entity_id) VALUES (%s, 'Step', 's', 's', 'q', %s) "
                "RETURNING id::text",
                (chunk_id, proc_id),
            ).fetchone()[0]
        )
        step = {
            "n": 1,
            "name": "Step 1",
            "performer_id": None,
            "system_id": None,
            "input": "",
            "output": "",
            "decision": "",
            "branch_of": None,
            "branch_label": "",
            "ends_process": False,
            "evidence_ids": [mention_id],
        }
        import json

        return str(
            db.execute(
                "INSERT INTO cmap.process_flow (process_entity_id, title, scope, main_steps) "
                "VALUES (%s, %s, 'process', %s::jsonb) RETURNING id::text",
                (proc_id, title, json.dumps([step])),
            ).fetchone()[0]
        )

    other_fn = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description) "
            "VALUES ('other-dept', 'Other Dept', '') RETURNING id::text"
        ).fetchone()[0]
    )
    empty_fn = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description) "
            "VALUES ('empty-dept', 'Empty Dept', '') RETURNING id::text"
        ).fetchone()[0]
    )
    del empty_fn
    no_flow_fn = str(
        db.execute(
            "INSERT INTO cmap.function (key, name, description) "
            "VALUES ('noflow-dept', 'NoFlow Dept', '') RETURNING id::text"
        ).fetchone()[0]
    )
    dept_visible_proc = make_process("Visible Licensing Flow", seeded["licensing_function_id"])
    dept_hidden_proc = make_process("Hidden Licensing Flow", seeded["licensing_function_id"])
    other_proc = make_process("Other Dept Flow", other_fn)
    make_process("No Flow Process", no_flow_fn)
    dept_visible_flow = make_flow(dept_visible_proc, "Visible Flow", visible=True)
    dept_hidden_flow = make_flow(dept_hidden_proc, "Hidden Flow", visible=False)
    other_flow = make_flow(other_proc, "Other Flow", visible=True)
    db.commit()

    calls: list[list[str] | None] = []
    real_load = map_api.load_main_flows

    def spy_load(conn: Any, employee_id: str | None = None, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append(kwargs.get("flow_ids"))
        return real_load(conn, employee_id, **kwargs)

    monkeypatch.setattr(map_api, "load_main_flows", spy_load)

    body = client.get("/map/functions/licensing", headers=user_headers).json()
    assert len(calls) == 1
    assert calls[0] is not None
    assert set(calls[0]) == {dept_visible_flow, dept_hidden_flow}
    assert other_flow not in calls[0]
    procs = {p["id"]: p for p in body["processes"]}
    assert procs[dept_visible_proc]["flow_id"] == dept_visible_flow
    assert procs[dept_hidden_proc]["flow_id"] is None

    calls.clear()
    assert client.get("/map/functions/empty-dept", headers=user_headers).status_code == 200
    assert calls == []

    assert client.get("/map/functions/noflow-dept", headers=user_headers).status_code == 200
    assert calls == []


def test_function_entities_caps_sources_in_sql(
    seeded: dict[str, Any], db: Any
) -> None:
    """#2666: _function_entities returns at most FUNCTION_SOURCES_PER_ENTITY rows per
    entity directly from Postgres, ordered by hit count DESC then title ASC."""
    from brain.api.map import FUNCTION_SOURCES_PER_ENTITY, _function_entities

    fn_id = seeded["licensing_function_id"]
    eid = str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, source_count) "
            "VALUES ('Process', 'Cap Check Process', 5) RETURNING id::text"
        ).fetchone()[0]
    )
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) "
        "VALUES (%s, %s, 1.0, 'admin')",
        (eid, fn_id),
    )
    specs = [
        ("Alpha", 3),
        ("Bravo", 2),
        ("Charlie", 2),
        ("Delta", 1),
        ("Echo", 1),
    ]
    expected_ids: dict[str, str] = {}
    for title, hits in specs:
        src_id = str(
            db.execute(
                "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
                "visibility_scope) VALUES ('text', %s, 'x', %s, 1, 'workspace') "
                "RETURNING id::text",
                (title, f"sha-cap-{title}"),
            ).fetchone()[0]
        )
        expected_ids[title] = src_id
        for ord_idx in range(hits):
            chunk_id = db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, '{}', 't', 1) RETURNING id",
                (src_id, ord_idx),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
                "normalized_name, quote, entity_id) "
                "VALUES (%s, 'Process', 'cap', 'cap', 'q', %s)",
                (chunk_id, eid),
            )
    db.commit()

    class _SpyConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.source_row_count: int | None = None

        def execute(self, sql: str, params: Any = None) -> Any:
            cur = self._inner.execute(sql, params)
            if "ROW_NUMBER()" in sql:
                rows = cur.fetchall()
                self.source_row_count = len(rows)

                class _Res:
                    def fetchall(self_inner) -> list[Any]:
                        return rows

                return _Res()
            return cur

    spy = _SpyConn(db)
    items = _function_entities(spy, fn_id, ("Process",), True, None)
    by_id = {item["id"]: item for item in items}
    assert eid in by_id
    assert [s["title"] for s in by_id[eid]["sources"]] == ["Alpha", "Bravo", "Charlie"]
    assert [s["id"] for s in by_id[eid]["sources"]] == [
        expected_ids["Alpha"],
        expected_ids["Bravo"],
        expected_ids["Charlie"],
    ]
    assert spy.source_row_count is not None
    assert spy.source_row_count <= len(items) * FUNCTION_SOURCES_PER_ENTITY
