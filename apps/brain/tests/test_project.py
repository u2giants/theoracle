"""Graph projection into FalkorDB (plan step 7).

Seeds entities, mentions and source-level relations straight into Postgres,
rebuilds the ``company`` graph and reads it back through the exact query the
step's done-when names. One test runs the whole fixture pipeline (flat,
relations, resolve) before projecting. No test calls a real model.
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

import pytest
from conftest import fake_embeddings, fake_relations, fake_scaledown
from test_flat import TRANSCRIPT_FIXTURE, _seed_fixture, _seed_text
from test_resolve import _fake, _unit
from test_resolve import _mention as _unresolved_mention

from brain.config import get_settings
from brain.embed import vector_literal
from brain.extract.flat import handle_classify_extract
from brain.extract.relations import handle_relations
from brain.graph import project as project_mod
from brain.graph import query as query_mod
from brain.graph.project import ProjectionError, handle_project, run_project
from brain.resolve.resolve import handle_resolve


def _chunk_of(db: Any, source_id: str) -> str:
    return str(
        db.execute(
            "SELECT id FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal LIMIT 1",
            (source_id,),
        ).fetchone()[0]
    )


def _entity(
    db: Any,
    entity_type: str,
    name: str,
    *,
    description: str = "",
    mentions: int = 1,
    sources: int = 1,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
        "mention_count, source_count) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (entity_type, name, description, mentions, sources),
    ).fetchone()
    db.commit()
    return str(row[0])


def _mention(
    db: Any,
    source_id: str,
    entity_type: str,
    surface: str,
    entity_id: str,
) -> str:
    row = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, "
        "normalized_name, quote, entity_id) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (
            _chunk_of(db, source_id),
            entity_type,
            surface,
            surface.lower().strip(),
            f"{surface} was mentioned.",
            entity_id,
        ),
    ).fetchone()
    db.commit()
    return str(row[0])


def _relation(
    db: Any,
    source_id: str,
    from_mention: str,
    to_mention: str,
    rel_type: str,
    description: str,
    *,
    stance: str = "practice",
    confidence: float = 0.9,
    quote: str = "quoted line",
) -> None:
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
        "rel_type, description, stance, confidence, quote) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            _chunk_of(db, source_id),
            from_mention,
            to_mention,
            rel_type,
            description,
            stance,
            confidence,
            quote,
        ),
    )
    db.commit()


def _seed_approval_map(db: Any) -> dict[str, str]:
    """Two sources naming the same approval, one Person, one Step, one Issue."""
    procedure = _seed_text(db, "The Licensing Manager reviews the package.", "proc")
    transcript = _seed_text(db, "Jessica files the sign-off after the review.", "tx")
    jessica = _entity(
        db,
        "Person",
        "Jessica Smith (Licensing Manager)",
        description="Licensing manager.",
        mentions=2,
        sources=2,
    )
    step = _entity(db, "Step", "approval step", mentions=2, sources=2)
    issue = _entity(
        db, "Issue", "the approval step is the bottleneck", mentions=1, sources=1
    )
    j_m1 = _mention(db, procedure, "Person", "Jessica Smith", jessica)
    j_m2 = _mention(db, transcript, "Person", "Jessica", jessica)
    s_m1 = _mention(db, procedure, "Step", "approval step", step)
    s_m2 = _mention(db, transcript, "Step", "the approval step", step)
    i_m1 = _mention(
        db, transcript, "Issue", "the approval step is the bottleneck", issue
    )
    _relation(
        db,
        procedure,
        j_m1,
        s_m1,
        "PERFORMS",
        "Jessica reviews the package",
        stance="policy",
        confidence=0.9,
        quote="The Licensing Manager reviews the package.",
    )
    _relation(
        db,
        transcript,
        j_m2,
        s_m2,
        "PERFORMS",
        "Jessica records the sign-off",
        stance="practice",
        confidence=0.8,
        quote="Jessica files the sign-off after the review.",
    )
    _relation(
        db,
        transcript,
        j_m2,
        i_m1,
        "CAUSES",
        "Jessica's step is the stall",
        stance="report",
        confidence=0.75,
        quote="Jessica files the sign-off after the review.",
    )
    _relation(
        db,
        transcript,
        i_m1,
        s_m2,
        "BLOCKED_BY",
        "the bottleneck is the approval step",
        stance="report",
        confidence=0.7,
        quote="Jessica files the sign-off after the review.",
    )
    return {"jessica": jessica, "step": step, "issue": issue}


def test_rebuild_is_idempotent(db: Any) -> None:
    """A second rebuild replaces the graph; counts match the first pass."""
    _seed_approval_map(db)
    first = run_project()
    second = run_project()
    assert first["nodes"] == second["nodes"] == 3
    assert first["edges"] == second["edges"] == 3
    assert second["version"] == first["version"] + 1
    graph = project_mod.connect(get_settings())
    counts = graph.query(
        "MATCH (n:Entity) WITH count(n) AS nodes "
        "MATCH ()-[r]->() RETURN nodes, count(r)"
    ).result_set
    assert counts == [[3, 3]]


def test_edge_weight_counts_distinct_sources(db: Any) -> None:
    """Weight is the number of distinct sources behind the projected edge."""
    _seed_approval_map(db)
    run_project()
    graph = project_mod.connect(get_settings())
    result = graph.query(
        "MATCH (a:Entity)-[r:PERFORMS]->(b:Entity) RETURN r.weight, "
        "r.descriptions, r.stances, r.confidence_max, r.source_refs"
    ).result_set
    assert len(result) == 1
    weight, descriptions, stances, confidence_max, source_refs = result[0]
    assert weight == 2
    assert sorted(descriptions) == [
        "Jessica records the sign-off",
        "Jessica reviews the package",
    ]
    assert json.loads(stances) == {"practice": 1, "policy": 1}
    assert confidence_max == pytest.approx(0.9)
    refs = json.loads(source_refs)
    assert len(refs) == 2
    # Two relations in one source still weigh one.
    extra = _seed_text(db, "extra", "extra")
    jessica = str(
        db.execute(
            "SELECT id FROM cmap.entity WHERE canonical_name LIKE 'Jessica%'"
        ).fetchone()[0]
    )
    step = str(
        db.execute("SELECT id FROM cmap.entity WHERE entity_type = 'Step'").fetchone()[
            0
        ]
    )
    m1 = _mention(db, extra, "Person", "Jessica Smith", jessica)
    m2 = _mention(db, extra, "Step", "approval step", step)
    _relation(db, extra, m1, m2, "USES", "extra one")
    _relation(db, extra, m1, m2, "USES", "extra two")
    run_project()
    weight = graph.query(
        "MATCH (:Entity)-[r:USES]->(:Entity) RETURN r.weight"
    ).result_set
    assert [row[0] for row in weight] == [1]


def test_fixture_approval_neighborhood(db: Any) -> None:
    """Done-when: the named query returns the approval step and the Issue."""
    _seed_approval_map(db)
    run_project()
    graph = project_mod.connect(get_settings())
    rows = graph.query(
        "MATCH (p:Person {name:'Jessica Smith (Licensing Manager)'})-[r]-(x) "
        "RETURN type(r), x.name"
    ).result_set
    assert sorted(rows) == [
        ["CAUSES", "the approval step is the bottleneck"],
        ["PERFORMS", "approval step"],
    ]


def test_projects_transcript_fixture_graph(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """The full fixture pipeline projected: Jessica keeps her corpus links.

    The frozen step-4/5 recordings put the Issue one hop further from Jessica
    (Issue -BLOCKED_BY-> approval step, Person -PERFORMS-> Process/Role), so
    this asserts the corpus graph's real one-hop neighborhood while
    ``test_fixture_approval_neighborhood`` covers the done-when query itself.
    """
    monkeypatch.setenv("BRAIN_SCALEDOWN_ENABLED", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "test-scaledown-key")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    fake_embeddings(monkeypatch)
    fake_scaledown(monkeypatch, "transcript.json")
    fake_relations(monkeypatch)
    transcript = _seed_fixture(db, TRANSCRIPT_FIXTURE, "transcript")
    handle_classify_extract({"payload": {"source_id": transcript}})
    handle_relations({"payload": {"source_id": transcript}})
    # Same embedding placement as test_resolve's fixture join, so the
    # resolved Person is the one the done-when query names.
    for (mention_id,) in db.execute("SELECT id FROM cmap.mention").fetchall():
        db.execute(
            "UPDATE cmap.mention SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_unit(str(mention_id))), mention_id),
        )
    db.commit()
    flowchart = _seed_text(
        db,
        'FLOWCHART. n4 "Record sign-off (Jessica)". Licensing approval is recorded by J. '
        "Jessica Smith owns the licensing manager's sign-off.",
        "flowchart",
    )
    _unresolved_mention(
        db, flowchart, "Person", "Jessica Smith", _unit("jessica smith")
    )
    _unresolved_mention(db, flowchart, "Person", "J.", _unit("j initial"))
    _fake(monkeypatch, names={"Person": "Jessica Smith (Licensing Manager)"})
    handle_resolve({"payload": {}})
    stats = run_project()
    assert stats["nodes"] >= 3
    assert stats["edges"] >= 2
    graph = project_mod.connect(get_settings())
    rows = graph.query(
        "MATCH (p:Person {name:'Jessica Smith (Licensing Manager)'})-[r]-(x) "
        "RETURN DISTINCT x.name"
    ).result_set
    names = sorted(str(row[0]) for row in rows)
    assert any("approval" in name.lower() for name in names), names
    assert any("licensing manager" in name.lower() for name in names), names


def test_project_rejects_unknown_labels(db: Any) -> None:
    """Ontology-unlisted entity and relation types never reach Cypher labels."""
    source = _seed_text(db, "bogus", "bogus")
    bad = _entity(db, "Wizard", "Gandalf")
    _mention(db, source, "Wizard", "Gandalf", bad)
    with pytest.raises(ProjectionError, match="unknown entity type"):
        run_project()
    db.execute("UPDATE cmap.entity SET entity_type = 'Person'")
    db.commit()
    good = _entity(db, "Person", "Frodo")
    m1 = _mention(db, source, "Person", "Gandalf", bad)
    m2 = _mention(db, source, "Person", "Frodo", good)
    _relation(db, source, m1, m2, "AVERTS", "bogus relation")
    with pytest.raises(ProjectionError, match="unknown relation type"):
        run_project()


def test_handle_project_records_usage_and_queues_communities(db: Any) -> None:
    """The job wrapper stores counts on the job row and queues step 8."""
    _seed_approval_map(db)
    row = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) "
        "VALUES ('project', '{}', 'running') RETURNING id"
    ).fetchone()
    job_id = str(row[0])
    db.commit()
    handle_project({"id": job_id, "payload": {}})
    payload = db.execute(
        "SELECT payload->'usage' FROM cmap.job WHERE id = %s", (job_id,)
    ).fetchone()[0]
    assert payload["nodes"] == 3
    assert payload["edges"] == 3
    assert isinstance(payload["version"], int)
    queued = db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'communities' AND state = 'queued'"
    ).fetchone()[0]
    assert queued == 1


def test_query_templates(db: Any) -> None:
    """neighbors, path, by_type and search_name answer over the projected graph."""
    ids = _seed_approval_map(db)
    run_project()
    found = query_mod.search_name("Jessica")
    assert [node["name"] for node in found] == ["Jessica Smith (Licensing Manager)"]
    nearby = query_mod.neighbors(ids["jessica"], depth=1)
    assert "approval step" in [node["name"] for node in nearby]
    routes = query_mod.path(ids["jessica"], ids["issue"], max_len=4)
    assert routes and routes[0]["names"][0] == "Jessica Smith (Licensing Manager)"
    assert routes[0]["names"][-1] == "the approval step is the bottleneck"
    people = query_mod.by_type("Person")
    assert [node["name"] for node in people] == ["Jessica Smith (Licensing Manager)"]
    with pytest.raises(ValueError, match="unknown entity type"):
        query_mod.by_type("Wizard")


def test_zero_mention_entities_not_projected(db: Any) -> None:
    """Repair A7: an entity nothing mentions any more is left off the map."""
    from brain.graph.project import _load_entities

    _seed_approval_map(db)
    ghost = _entity(db, "System", "Retired Tracker", mentions=3, sources=1)
    db.commit()
    names = {node["name"] for node in _load_entities(db)}
    assert "Retired Tracker" not in names
    assert "approval step" in names
    stats = run_project()
    assert stats["nodes"] == len(names)
    assert db.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (ghost,)).fetchone()


def test_reread_and_delete_remove_orphaned_entities_and_aliases(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    """Repair A7: when a source's passages go away, entities left with no
    mention and aliases only that source used go with them."""
    from test_flat import _seed_text

    from brain.read.pipeline import _store_chunks

    only = _seed_text(db, "The Sample Room logs every swatch.", "only")
    other = _seed_text(db, "Licensing signs the artwork.", "other")
    solo = _entity(db, "Department", "Sample Room", mentions=1, sources=1)
    shared = _entity(db, "Department", "Licensing", mentions=2, sources=2)
    _mention(db, only, "Department", "Sample Room", solo)
    _mention(db, only, "Department", "Licensing Dept", shared)
    _mention(db, other, "Department", "Licensing", shared)
    for entity_id, name in (
        (solo, "sample room"),
        (shared, "licensing dept"),
        (shared, "licensing"),
    ):
        db.execute(
            "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
            "VALUES (%s, 'Department', %s, 'en', 'resolve')",
            (entity_id, name),
        )
    db.execute("UPDATE cmap.mention SET normalized_name = lower(surface_name)")
    db.commit()

    _store_chunks(only, [])  # what a re-read does first: replace the passages
    db.commit()
    assert (
        db.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (solo,)).fetchone()
        is None
    )
    aliases = {
        row[0]
        for row in db.execute(
            "SELECT normalized_name FROM cmap.entity_alias WHERE entity_id = %s",
            (shared,),
        ).fetchall()
    }
    assert aliases == {"licensing"}
    from brain.resolve.resolve import refresh_marked_counts

    refresh_marked_counts()  # counted after the clean-up, not inside it (#1920)
    assert db.execute(
        "SELECT mention_count, source_count FROM cmap.entity WHERE id = %s", (shared,)
    ).fetchone() == (1, 1)

    response = client.delete(f"/sources/{other}", headers=admin_headers)
    assert response.status_code == 200, response.text
    db.commit()
    assert db.execute("SELECT count(*) FROM cmap.entity").fetchone()[0] == 0


def test_run_project_creates_indexes_before_nodes_and_edges(monkeypatch: Any) -> None:
    """Indexes on Entity(id, name, type) must exist before node/edge MATCH batches."""
    calls: list[str] = []

    class _FakePool:
        def connection(self) -> Any:
            class _Ctx:
                def __enter__(self) -> Any:
                    return self

                def __exit__(self, *args: Any) -> None:
                    return None

                def commit(self) -> None:
                    return None

            return _Ctx()

    monkeypatch.setattr(project_mod, "get_pool", lambda: _FakePool())
    monkeypatch.setattr(project_mod, "recompute_relation_status", lambda conn: None)
    monkeypatch.setattr(project_mod, "bulk_read", lambda conn: contextlib.nullcontext())
    monkeypatch.setattr(project_mod, "load_corrections", lambda conn: None)
    monkeypatch.setattr(project_mod, "apply_renames", lambda conn, c: None)
    monkeypatch.setattr(project_mod, "apply_entity_edits", lambda conn, c: None)
    monkeypatch.setattr(project_mod, "expire_exclusive_relations", lambda conn: {})
    monkeypatch.setattr(project_mod, "_load_entities", lambda conn: [{"id": "e1"}])
    monkeypatch.setattr(
        project_mod, "_load_edges", lambda conn: [{"from": "e1", "to": "e1"}]
    )
    monkeypatch.setattr(project_mod, "_load_object_links", lambda conn: [])
    monkeypatch.setattr(
        project_mod, "_create_object_links", lambda graph, links: calls.append("links")
    )
    monkeypatch.setattr(project_mod, "_client", lambda cfg: object())
    monkeypatch.setattr(
        project_mod,
        "_drop",
        lambda client: (calls.append("drop"), object())[1],
    )
    monkeypatch.setattr(
        project_mod,
        "_create_indexes",
        lambda graph: calls.append("indexes"),
    )
    monkeypatch.setattr(
        project_mod,
        "_create_nodes",
        lambda graph, nodes: calls.append("nodes"),
    )
    monkeypatch.setattr(
        project_mod,
        "_create_edges",
        lambda graph, edges: calls.append("edges"),
    )
    monkeypatch.setattr(project_mod, "_record_version", lambda conn, n, e: 52)

    stats = run_project()
    assert stats == {"nodes": 1, "edges": 1, "object_links": 0, "version": 52}
    assert calls == ["drop", "indexes", "nodes", "edges", "links"]


def test_map_eligible_false_excluded_from_projection(db: Any) -> None:
    """#607 phase 1: rag_only sources (map_eligible=false) never project into the Company Map."""
    eligible_src = _seed_text(db, "Licensing approves SKU A.", "elig")
    rag_only_src = _seed_text(db, "Routine status ping SKU B.", "rag")
    db.execute(
        "UPDATE cmap.source SET ingest_tier = 'rag_only', map_eligible = false WHERE id = %s",
        (rag_only_src,),
    )
    e_keep = _entity(db, "Process", "Licensing Approval")
    e_rag = _entity(db, "Product", "SKU B Routine")
    m_keep_a = _mention(db, eligible_src, "Process", "Licensing Approval", e_keep)
    m_keep_b = _mention(db, eligible_src, "Role", "Buyer", e_keep)
    _relation(db, eligible_src, m_keep_a, m_keep_b, "DEPENDS_ON", "kept edge")

    m_rag_a = _mention(db, rag_only_src, "Product", "SKU B", e_rag)
    m_rag_b = _mention(db, rag_only_src, "Product", "SKU B status", e_rag)
    _relation(db, rag_only_src, m_rag_a, m_rag_b, "APPLIES_TO", "rag only edge")

    nodes = {n["id"]: n for n in project_mod._load_entities(db)}
    edges = project_mod._load_edges(db)
    assert e_keep in nodes
    assert e_rag not in nodes
    assert [e["descriptions"] for e in edges] == [["kept edge"]]


def test_edge_load_raises_statement_timeout_only_for_its_query(db: Any) -> None:
    """#1165: the whole-corpus edge read outlived the 2-minute role limit."""
    source = _seed_text(db, "Buyer approves the licensing step.", "tmo")
    entity_a = _entity(db, "Process", "Licensing Step")
    entity_b = _entity(db, "Role", "Timeout Buyer")
    _relation(
        db,
        source,
        _mention(db, source, "Process", "Licensing Step", entity_a),
        _mention(db, source, "Role", "Buyer", entity_b),
        "DEPENDS_ON",
        "timeout edge",
    )
    db.execute("SET LOCAL statement_timeout = '2min'")
    seen: list[str] = []

    class _Spy:
        def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            if "cmap.relation r" in str(query):
                seen.append(db.execute("SHOW statement_timeout").fetchone()[0])
            return db.execute(query, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(db, name)

    edges = project_mod._load_edges(_Spy())
    assert [e["descriptions"] for e in edges] == [["timeout edge"]]
    assert seen and set(seen) == {project_mod.EDGE_LOAD_TIMEOUT}
    # Restored afterwards: later statements keep the caller's own limit.
    assert db.execute("SHOW statement_timeout").fetchone()[0] == "2min"

    # #1243: the map page's scoped read never outlives the caller's limit.
    seen.clear()
    edges = project_mod._load_edges(_Spy(), [entity_a, entity_b])
    assert [e["descriptions"] for e in edges] == [["timeout edge"]]
    assert seen == ["2min"]


def test_entity_load_allows_index_only_and_restores(db: Any) -> None:
    """#1920: the entity read may use the narrow mention index; nothing leaks."""
    from brain.graph import project as project_mod

    seen: list[str] = []

    class _Spy:
        def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            if "cmap.entity e" in str(query):
                seen.append(
                    db.execute("SHOW enable_indexonlyscan").fetchone()[0]
                    + db.execute("SHOW enable_indexscan").fetchone()[0]
                )
            return db.execute(query, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(db, name)

    db.execute("SET LOCAL enable_indexscan = off")
    project_mod._load_entities(_Spy())
    assert seen == ["onon"]
    assert db.execute("SHOW enable_indexscan").fetchone()[0] == "off"


def test_cypher_control_chars_and_injection_sanitized(db: Any) -> None:
    """Context-layer Step 2.2: control bytes stripped; Cypher text stays data."""
    from brain.graph.project import _sanitize_cypher_str

    assert _sanitize_cypher_str("a\x00b\x07c\nd\te\x1f") == "abc\nd\te"
    source = _seed_text(db, "Sample Vendor ships the order.", "cy")
    hostile = "Sample\x01 Vendor'}) DETACH DELETE n //\x1b"
    vendor = _entity(db, "Vendor", hostile)
    order = _entity(db, "Artifact", "order\x0b sheet")
    _relation(
        db,
        source,
        _mention(db, source, "Vendor", "Sample Vendor", vendor),
        _mention(db, source, "Artifact", "order", order),
        "PRODUCES",
        "ships\x02 the order",
    )
    db.commit()
    result = run_project()
    assert result["nodes"] == 2 and result["edges"] == 1
    graph = project_mod.connect(get_settings())
    names = sorted(
        row[0] for row in graph.query("MATCH (n:Entity) RETURN n.name").result_set
    )
    assert names == ["Sample Vendor'}) DETACH DELETE n //", "order sheet"]
    descriptions = graph.query("MATCH ()-[r]->() RETURN r.descriptions").result_set
    flat_desc = [d for row in descriptions for d in (row[0] or [])]
    assert flat_desc and not any("\x02" in d for d in flat_desc)
