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
from psycopg.types.json import Jsonb

from brain.api.map import (
    LINKS_TIMED_OUT,
    MAX_NEIGHBOURS_PER_REL_TYPE,
    MAX_QUOTES_PER_NEIGHBOUR,
    _entity_relations_query,
)
from brain.relation_lookup import relation_ids_touching
from brain.visibility import source_visible_sql


def seed_historical_reports(db: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Supply persisted reports for readers after retirement of the report builder."""
    ids = seed_map(db, monkeypatch)
    source_ids = [ids["transcript_id"], ids["pdf_id"], ids["flowchart_id"]]

    def findings(text: str) -> Jsonb:
        return Jsonb([
            {"text": text, "kind": "bottleneck", "stance": "practice", "source_ids": source_ids}
        ])

    db.execute(
        "UPDATE cmap.community SET findings = %s WHERE id = %s",
        (findings("Licensor sign-off is the bottleneck"), ids["licensing_community_id"]),
    )
    db.execute(
        "INSERT INTO cmap.community (graph_version, level, title, report_md, "
        "entity_ids, source_ids, findings) "
        "SELECT graph_version, 2, 'Company overview', %s, entity_ids, source_ids, %s "
        "FROM cmap.community WHERE id = %s "
        "AND NOT EXISTS (SELECT 1 FROM cmap.community WHERE level = 2)",
        (
            "# Company overview\n\nLicensing sign-off delays artwork release.",
            findings("Licensing sign-off stalls artwork release"),
            ids["licensing_community_id"],
        ),
    )
    db.commit()
    return ids


@pytest.fixture()
def seeded(db: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return seed_historical_reports(db, monkeypatch)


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
    assert stances == {"practice"}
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
    assert db.execute("SELECT payload ? 'reports_now' FROM cmap.job").fetchone()[0]  # #3070


def test_name_search_matches_names_aliases_and_hides_unseen(db: Any) -> None:
    """#1920: name, alias and visibility rules hold; best source count first."""
    from brain.api.map import _entity_search_sql
    from brain.visibility import alias_visible_sql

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
    sql = _entity_search_sql("s.visibility_scope = 'workspace'", alias_visible_sql("a")[0])
    rows = db.execute(sql, ["%kettle%"] * 5).fetchall()
    assert [str(row[0]) for row in rows] == [high, aliased, long_name, low]
    assert [str(row[0]) for row in db.execute(sql, ["%po%"] * 5).fetchall()] == [aliased]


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


def _seed_rel_fixture(
    db: Any,
    *,
    tag: str,
    title: str,
    scope: str = "workspace",
    allowed: list[str] | None = None,
    retracted: bool = False,
) -> tuple[str, str]:
    source_id = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, "
            "visibility_scope, allowed_employee_ids, retracted_at) "
            "VALUES ('text', %s, 'x', %s, 1, %s, %s::uuid[], "
            "CASE WHEN %s THEN now() ELSE NULL END) RETURNING id::text",
            (title, f"sha-2289-{tag}", scope, allowed or [], retracted),
        ).fetchone()[0]
    )
    chunk_id = str(
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 1, '{}', 'synthetic chunk', 2) RETURNING id::text",
            (source_id,),
        ).fetchone()[0]
    )
    return source_id, chunk_id


def _seed_entity(db: Any, name: str, entity_type: str = "System") -> str:
    return str(
        db.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name, source_count) "
            "VALUES (%s, %s, 1) RETURNING id::text",
            (entity_type, name),
        ).fetchone()[0]
    )


def _seed_mention(db: Any, chunk_id: str, entity_id: str, label: str = "m") -> str:
    return str(
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
            "normalized_name, quote, entity_id) VALUES (%s, 'System', %s, lower(%s), %s, %s) "
            "RETURNING id::text",
            (chunk_id, label, label, f"quote {label}", entity_id),
        ).fetchone()[0]
    )


def _seed_relation(
    db: Any,
    chunk_id: str,
    from_mention_id: str,
    to_mention_id: str,
    rel_type: str,
    quote: str,
    *,
    retracted: bool = False,
) -> str:
    return str(
        db.execute(
            "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
            "rel_type, description, stance, confidence, quote, retracted_at) "
            "VALUES (%s, %s, %s, %s, 'desc', 'policy', 0.9, %s, "
            "CASE WHEN %s THEN now() ELSE NULL END) RETURNING id::text",
            (chunk_id, from_mention_id, to_mention_id, rel_type, quote, retracted),
        ).fetchone()[0]
    )


def _plan_walk_scans_and_indexes(node: dict[str, Any]) -> tuple[list[str], set[str]]:
    seq_tables: list[str] = []
    indexes: set[str] = set()
    if node.get("Node Type") == "Seq Scan" and node.get("Relation Name"):
        seq_tables.append(str(node["Relation Name"]))
    if "Index Name" in node:
        indexes.add(str(node["Index Name"]))
    for child in node.get("Plans") or ():
        child_scans, child_indexes = _plan_walk_scans_and_indexes(child)
        seq_tables.extend(child_scans)
        indexes |= child_indexes
    return seq_tables, indexes


def test_hidden_connection_is_neither_shown_nor_counted(
    db: Any,
    client: TestClient,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    """#2289: visibility runs before counting and capping, so hidden links never leak."""
    admin_id = "00000000-0000-4000-8000-0000000000a1"
    _, ws_chunk = _seed_rel_fixture(db, tag="hid-ws", title="Open guide")
    _, restricted_chunk = _seed_rel_fixture(
        db,
        tag="hid-restricted",
        title="Restricted note",
        scope="restricted",
        allowed=[admin_id],
    )
    _, quarantined_chunk = _seed_rel_fixture(
        db, tag="hid-quar", title="Quarantined note", scope="quarantined"
    )
    _, retracted_chunk = _seed_rel_fixture(
        db, tag="hid-retr", title="Retracted note", retracted=True
    )

    subject = _seed_entity(db, "Subject Role", "Role")
    m_ws = _seed_mention(db, ws_chunk, subject, "subject")
    m_res = _seed_mention(db, restricted_chunk, subject, "subject-res")
    m_quar = _seed_mention(db, quarantined_chunk, subject, "subject-quar")
    m_retr = _seed_mention(db, retracted_chunk, subject, "subject-retr")

    visible_count = MAX_NEIGHBOURS_PER_REL_TYPE + 1
    for i in range(visible_count):
        nb = _seed_entity(db, f"Visible Item {i:03d}")
        m_nb = _seed_mention(db, ws_chunk, nb, f"vis-{i}")
        _seed_relation(db, ws_chunk, m_ws, m_nb, "OWNS", f"open quote {i}")

    hidden_specs = (
        ("Hidden Restricted", restricted_chunk, m_res, "restricted-secret-quote"),
        ("Hidden Quarantined", quarantined_chunk, m_quar, "quarantined-secret-quote"),
        ("Hidden Retracted", retracted_chunk, m_retr, "retracted-secret-quote"),
    )
    hidden_ids: list[str] = []
    for name, chunk_id, subj_mention, quote in hidden_specs:
        hid = _seed_entity(db, name)
        hidden_ids.append(hid)
        m_hid = _seed_mention(db, chunk_id, hid, name)
        _seed_relation(db, chunk_id, subj_mention, m_hid, "OWNS", quote)

    only_hidden = _seed_entity(db, "Hidden Only Blocker")
    m_only_hidden = _seed_mention(db, restricted_chunk, only_hidden, "only-hidden")
    _seed_relation(
        db, restricted_chunk, m_res, m_only_hidden, "BLOCKS", "hidden-blocks-quote"
    )
    db.commit()

    emp_resp = client.get(f"/entities/{subject}", headers=user_headers)
    assert emp_resp.status_code == 200
    emp_body = emp_resp.json()
    for secret in (
        "Hidden Restricted",
        "Hidden Quarantined",
        "Hidden Retracted",
        "Hidden Only Blocker",
        "restricted-secret-quote",
        "quarantined-secret-quote",
        "retracted-secret-quote",
        "hidden-blocks-quote",
        only_hidden,
        *hidden_ids,
    ):
        assert secret not in emp_resp.text
    assert len(emp_body["neighbours"]["OWNS"]) == MAX_NEIGHBOURS_PER_REL_TYPE
    assert emp_body["neighbour_totals"]["OWNS"] == visible_count
    assert "BLOCKS" not in emp_body["neighbours"]
    assert "BLOCKS" not in emp_body["neighbour_totals"]

    admin_resp = client.get(f"/entities/{subject}", headers=admin_headers)
    assert admin_resp.status_code == 200
    admin_body = admin_resp.json()
    assert admin_body["neighbour_totals"]["OWNS"] == visible_count + 1
    assert admin_body["neighbour_totals"]["BLOCKS"] == 1
    assert "quarantined-secret-quote" not in admin_resp.text
    assert "retracted-secret-quote" not in admin_resp.text


def test_self_relation_appears_once(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    """#2289: UNION (never UNION ALL) keeps self-relations appearing once."""
    _, chunk_id = _seed_rel_fixture(db, tag="self", title="Self doc")
    target = _seed_entity(db, "Loop Process", "Process")
    m_first = _seed_mention(db, chunk_id, target, "loop-a")
    m_second = _seed_mention(db, chunk_id, target, "loop-b")
    rel_same = _seed_relation(db, chunk_id, m_first, m_first, "DEPENDS_ON", "same mention loop")
    rel_pair = _seed_relation(db, chunk_id, m_first, m_second, "DEPENDS_ON", "two mention loop")
    db.commit()

    rel_sql, rel_params = relation_ids_touching(target)
    ids = [str(row[0]) for row in db.execute(rel_sql, rel_params).fetchall()]
    assert len(ids) == 2
    assert set(ids) == {rel_same, rel_pair}

    body = client.get(f"/entities/{target}", headers=user_headers).json()
    assert body["neighbour_totals"] == {"DEPENDS_ON": 1}
    assert len(body["neighbours"]["DEPENDS_ON"]) == 1
    entry = body["neighbours"]["DEPENDS_ON"][0]
    assert entry["entity_id"] == target
    assert entry["direction"] == "out"
    assert sorted(q["quote"] for q in entry["quotes"]) == [
        "same mention loop",
        "two mention loop",
    ]


def test_entity_relations_same_as_before(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    """#2289: compare old OR query vs rewritten endpoint across all relation shapes."""
    _, ws_a = _seed_rel_fixture(db, tag="eq-ws-a", title="Doc A")
    _, ws_b = _seed_rel_fixture(db, tag="eq-ws-b", title="Doc B")
    _, hidden_chunk = _seed_rel_fixture(
        db, tag="eq-hid", title="Hidden Doc", scope="restricted"
    )

    center = _seed_entity(db, "Center Hub")
    left_peer = _seed_entity(db, "Left Peer")
    right_peer = _seed_entity(db, "Right Peer")
    isolated = _seed_entity(db, "Isolated Node")
    hidden_peer = _seed_entity(db, "Hidden Peer")

    mc_a = _seed_mention(db, ws_a, center, "c-a")
    mc_b = _seed_mention(db, ws_b, center, "c-b")
    mc_h = _seed_mention(db, hidden_chunk, center, "c-h")
    ml = _seed_mention(db, ws_a, left_peer, "left")
    mr = _seed_mention(db, ws_b, right_peer, "right")
    mi = _seed_mention(db, ws_a, isolated, "iso")
    del mi
    mh = _seed_mention(db, hidden_chunk, hidden_peer, "hid")

    # Left (center -> right_peer), right (left_peer -> center), both sides (center -> center),
    # hidden source, and retracted relation.
    _seed_relation(db, ws_b, mc_b, mr, "USES", "center uses right")
    _seed_relation(db, ws_a, ml, mc_a, "USES", "left uses center")
    _seed_relation(db, ws_a, mc_a, mc_a, "DEPENDS_ON", "center self")
    _seed_relation(db, hidden_chunk, mc_h, mh, "USES", "hidden link")
    _seed_relation(db, ws_a, mc_a, ml, "OWNS", "retracted link", retracted=True)
    db.commit()

    employee_id = "00000000-0000-4000-8000-0000000000b1"
    vis_sql, vis_params = source_visible_sql("s", employee_id)

    def old_grouped(entity_id: str) -> dict[str, dict[tuple[str, str], list[tuple[str, str, str]]]]:
        rows = db.execute(
            "SELECT r.rel_type, fm.entity_id, tm.entity_id, r.quote, r.chunk_id, "
            "ch.source_id, s.title "
            "FROM cmap.relation r "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            "WHERE (fm.entity_id = %s OR tm.entity_id = %s) "
            "AND fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
            f"AND r.retracted_at IS NULL AND {vis_sql} "
            "ORDER BY r.rel_type, s.title, r.id",
            [entity_id, entity_id, *vis_params],
        ).fetchall()
        out: dict[str, dict[tuple[str, str], list[tuple[str, str, str]]]] = {}
        for rel_type, from_id, to_id, quote, chunk_id, source_id, _title in rows:
            outgoing = str(from_id) == entity_id
            other = str(to_id) if outgoing else str(from_id)
            direction = "out" if outgoing else "in"
            bucket = out.setdefault(str(rel_type), {})
            quotes = bucket.setdefault((other, direction), [])
            if len(quotes) < MAX_QUOTES_PER_NEIGHBOUR:
                quotes.append((str(quote), str(chunk_id), str(source_id)))
        return out

    def new_grouped(
        entity_id: str,
    ) -> tuple[dict[str, dict[tuple[str, str], list[tuple[str, str, str]]]], dict[str, int]]:
        body = client.get(f"/entities/{entity_id}", headers=user_headers).json()
        out: dict[str, dict[tuple[str, str], list[tuple[str, str, str]]]] = {}
        for rel_type, group in body["neighbours"].items():
            out[rel_type] = {
                (item["entity_id"], item["direction"]): [
                    (q["quote"], q["chunk_id"], q["source_id"]) for q in item["quotes"]
                ]
                for item in group
            }
        return out, body["neighbour_totals"]

    for target in (center, left_peer, right_peer, isolated):
        expected = old_grouped(target)
        actual, totals = new_grouped(target)
        assert actual == expected
        assert totals == {rel_type: len(bucket) for rel_type, bucket in expected.items()}
    assert new_grouped(isolated) == ({}, {})


def test_entity_lookup_uses_indexes(db: Any) -> None:
    """#2289: EXPLAIN finds no Seq Scan on mention or relation and uses the right indexes."""
    from brain.db import run_sql
    from brain.migrate import SQL_DIR

    # Start-up skips CONCURRENTLY index files; apply them here as production has.
    db.rollback()
    run_sql(SQL_DIR / "073_mention_resolved_chunk_entity_index.sql")
    run_sql(SQL_DIR / "093_mention_entity_chunk_index.sql")
    run_sql(SQL_DIR / "167_retire_redundant_indexes.sql")

    # Spread the mentions across chunks so a chunk-first index cannot locate a
    # name by skipping over a single chunk key.
    source_id, _ = _seed_rel_fixture(db, tag="lookup", title="Lookup Doc")
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT %s::uuid, n + 1, '{}', 'synthetic chunk', 2 "
        "FROM generate_series(1, 100) AS ordinals(n)",
        (source_id,),
    )
    db.execute(
        "INSERT INTO cmap.entity (id, entity_type, canonical_name, source_count) "
        "SELECT ('00000000-0000-4000-9200-' || lpad(i::text, 12, '0'))::uuid, "
        "'System', 'Lookup Name ' || i::text, 1 FROM generate_series(1, 2000) AS g(i)"
    )
    db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "SELECT chunk.id, 'System', 'lk-' || i::text, 'lk-' || i::text, 'q', "
        "('00000000-0000-4000-9200-' || lpad((i %% 2000 + 1)::text, 12, '0'))::uuid "
        "FROM generate_series(1, 20000) AS g(i) JOIN cmap.chunk AS chunk "
        "ON chunk.source_id = %s::uuid AND chunk.ordinal = 1 + i %% 101",
        (source_id,),
    )
    db.execute("ANALYZE cmap.mention")

    entity_id = "00000000-0000-4000-8000-000000002289"
    rel_sql, rel_params = relation_ids_touching(entity_id)
    full_sql, full_params = _entity_relations_query(
        entity_id, "00000000-0000-4000-8000-0000000000b1"
    )

    try:
        db.execute("SET LOCAL enable_seqscan = off")
        for label, sql, params in (
            ("helper", rel_sql, rel_params),
            ("get_entity", full_sql, full_params),
        ):
            plan = db.execute("EXPLAIN (FORMAT JSON) " + sql, params).fetchone()[0][0]["Plan"]
            seq_tables, indexes = _plan_walk_scans_and_indexes(plan)
            assert "mention" not in seq_tables, (label, seq_tables, plan)
            assert "relation" not in seq_tables, (label, seq_tables, plan)
            assert "mention_entity_chunk_idx" in indexes, (label, indexes)
            assert "relation_from_mention_idx" in indexes, (label, indexes)
            assert "relation_to_mention_idx" in indexes, (label, indexes)
    finally:
        db.rollback()


def test_busy_name_is_limited_with_totals(
    db: Any, client: TestClient, user_headers: dict[str, str]
) -> None:
    """#2289: a synthetic name with 5,000 connections returns bounded payload under 1 MB."""
    import time

    _, ch_1 = _seed_rel_fixture(db, tag="busy-1", title="Busy Doc 1")
    _, ch_2 = _seed_rel_fixture(db, tag="busy-2", title="Busy Doc 2")
    _, ch_3 = _seed_rel_fixture(db, tag="busy-3", title="Busy Doc 3")
    busy_id = _seed_entity(db, "Busy Hub", "Role")
    m_busy_1 = _seed_mention(db, ch_1, busy_id, "busy-1")
    m_busy_2 = _seed_mention(db, ch_2, busy_id, "busy-2")
    m_busy_3 = _seed_mention(db, ch_3, busy_id, "busy-3")

    db.execute(
        "INSERT INTO cmap.entity (id, entity_type, canonical_name, source_count) "
        "SELECT ('00000000-0000-4000-9000-' || lpad(i::text, 12, '0'))::uuid, "
        "'System', 'Busy Neighbour ' || lpad(i::text, 4, '0'), 1 "
        "FROM generate_series(1, 5000) AS g(i)"
    )
    db.execute(
        "INSERT INTO cmap.mention (id, chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "SELECT ('00000000-0000-4000-9100-' || lpad(i::text, 12, '0'))::uuid, "
        "%s::uuid, 'System', 'nb-' || i::text, 'nb-' || i::text, "
        "'synthetic mention quote ' || i::text, "
        "('00000000-0000-4000-9000-' || lpad(i::text, 12, '0'))::uuid "
        "FROM generate_series(1, 5000) AS g(i)",
        (ch_1,),
    )
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
        "rel_type, description, stance, confidence, quote) "
        "SELECT %s::uuid, %s::uuid, "
        "('00000000-0000-4000-9100-' || lpad(i::text, 12, '0'))::uuid, "
        "'OWNS', 'synthetic relation', 'policy', 0.9, "
        "repeat('synthetic quote ', 6) || i::text "
        "FROM generate_series(1, 5000) AS g(i)",
        (ch_1, m_busy_1),
    )

    top_id = "00000000-0000-4000-9000-000000000001"
    second_id = "00000000-0000-4000-9000-000000000002"
    third_id = "00000000-0000-4000-9000-000000000003"
    m_top_2 = _seed_mention(db, ch_2, top_id, "top-2")
    m_top_3 = _seed_mention(db, ch_3, top_id, "top-3")
    m_second_2 = _seed_mention(db, ch_2, second_id, "second-2")
    m_third_1 = "00000000-0000-4000-9100-000000000003"
    for idx in range(9):
        chunk_id, busy_m, target_m = (
            (ch_2, m_busy_2, m_top_2) if idx < 5 else (ch_3, m_busy_3, m_top_3)
        )
        _seed_relation(db, chunk_id, busy_m, target_m, "OWNS", f"top extra quote {idx}")
    # second_id has 2 quotes across 2 docs; third_id has 4 quotes in 1 doc,
    # proving ranking uses distinct supporting documents rather than quote count.
    _seed_relation(db, ch_2, m_busy_2, m_second_2, "OWNS", "second doc quote")
    for idx in range(3):
        _seed_relation(db, ch_1, m_busy_1, m_third_1, "OWNS", f"third same-doc quote {idx}")
    db.commit()

    started = time.monotonic()
    resp = client.get(f"/entities/{busy_id}", headers=user_headers)
    elapsed = time.monotonic() - started
    assert resp.status_code == 200
    assert len(resp.content) < 1_000_000
    assert elapsed < 2.0, f"GET /entities/{{id}} took {elapsed:.3f}s"

    body = resp.json()
    owns = body["neighbours"]["OWNS"]
    assert len(owns) == MAX_NEIGHBOURS_PER_REL_TYPE
    assert body["neighbour_totals"]["OWNS"] == 5000
    assert owns[0]["entity_id"] == top_id
    assert len(owns[0]["quotes"]) == MAX_QUOTES_PER_NEIGHBOUR
    assert owns[1]["entity_id"] == second_id
    assert len(owns[1]["quotes"]) == 2
    assert third_id not in {owns[0]["entity_id"], owns[1]["entity_id"]}
    assert all(1 <= len(item["quotes"]) <= MAX_QUOTES_PER_NEIGHBOUR for item in owns)


def test_a_new_topic_without_text_is_no_card(
    client: TestClient,
    user_headers: dict[str, str],
    db: Any,
    seeded: dict[str, Any],
) -> None:
    """#3070: the blank row a repair writes later is not shown until it has text."""
    blank = db.execute(
        "INSERT INTO cmap.community (id, level, entity_ids, graph_version, incomplete, "
        "function_id) VALUES (gen_random_uuid(), 0, '{}', "
        "(SELECT max(graph_version) FROM cmap.community), true, %s) RETURNING id::text",
        (seeded["licensing_function_id"],),
    ).fetchone()[0]
    db.commit()

    cards = client.get("/communities?level=0", headers=user_headers).json()
    page = client.get("/map/functions/licensing", headers=user_headers).json()

    assert blank not in {card["id"] for card in cards["communities"]}
    assert blank not in {topic["id"] for topic in page["sub_topics"]}
