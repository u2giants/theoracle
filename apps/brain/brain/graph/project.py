"""Project the Postgres map into FalkorDB (plan step 7).

Full rebuild of the single graph named ``company`` on every run: Postgres is
the durable store and the graph is rebuildable from it at any time (plan §8).
Edge labels are relation types and node secondary labels are entity types;
both come from the locked ontologies and are validated before they are
interpolated into Cypher.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import re
import time
from collections.abc import Iterator
from typing import Any

import psycopg
from falkordb import FalkorDB
from falkordb.graph import Graph

from brain.authority import entity_scopes, load_active_rules, rules_for
from brain.config import Settings, get_settings
from brain.corrections import (
    apply_edge_edit,
    apply_entity_edits,
    apply_renames,
    entity_key_sets,
    load_corrections,
)
from brain.db import get_pool
from brain.questions import pause_job_thread
from brain.resolve.bitemporal import expire_exclusive_relations
from brain.scoring import (
    authority_multiplier,
    effective_authority_multiplier,
    effective_stance,
    source_weight,
)
from brain.versions import recompute_relation_status

logger = logging.getLogger(__name__)

GRAPH_NAME = "company"
BATCH = 500
MAX_DESCRIPTIONS = 5
MAX_SOURCE_REFS = 20

ENTITY_TYPES = frozenset(
    {
        "Person",
        "Role",
        "Department",
        "Process",
        "Step",
        "System",
        "Artifact",
        "Rule",
        "Exception",
        "Issue",
        "Decision",
        "Metric",
        "Customer",
        "Vendor",
        "Licensor",
        "Product",
    }
)

EDGE_TYPES = frozenset(
    {
        "PERFORMS",
        "OWNS",
        "PART_OF",
        "PRECEDES",
        "HANDS_OFF_TO",
        "DEPENDS_ON",
        "USES",
        "PRODUCES",
        "APPLIES_TO",
        "EXCEPT_WHEN",
        "CAUSES",
        "BLOCKED_BY",
        "CONTRADICTS",
        "MENTIONS",
    }
)


class ProjectionError(RuntimeError):
    """Raised when the projection cannot complete."""


def connect(settings: Settings | None = None) -> Graph:
    """Return the ``company`` graph handle from ``FALKORDB_URL``."""
    return _client(settings).select_graph(GRAPH_NAME)


def _client(settings: Settings | None = None) -> FalkorDB:
    """Return the shared FalkorDB client for ``FALKORDB_URL``.

    One client per URL for the process: a client built per call can be
    garbage-collected while its graph handle still needs the connection
    (the label/property-key refresh during result parsing), which closes the
    connection mid-query.
    """
    cfg = settings if settings is not None else get_settings()
    return _client_for(cfg.falkordb_url)


@functools.lru_cache(maxsize=4)
def _client_for(url: str) -> FalkorDB:
    return FalkorDB.from_url(
        url,
        socket_timeout=120.0,
        socket_connect_timeout=10.0,
    )


def _drop(graph_client: FalkorDB) -> Graph:
    """Delete the ``company`` graph if it exists and return its handle."""
    if GRAPH_NAME in graph_client.list_graphs():
        graph_client.select_graph(GRAPH_NAME).delete()
    return graph_client.select_graph(GRAPH_NAME)


EDGE_LOAD_TIMEOUT = "20min"

# #1921: mention and chunk keys are random, so index probes across the whole map
# cost a disk seek each (hours). One pass over each table costs minutes.
_BULK_READ_SETTINGS = (
    ("statement_timeout", EDGE_LOAD_TIMEOUT),
    ("enable_nestloop", "off"),
    ("enable_indexscan", "off"),
    ("enable_indexonlyscan", "off"),
    ("enable_bitmapscan", "off"),
    ("work_mem", "128MB"),
    ("cursor_tuple_fraction", "1"),
)


@contextlib.contextmanager
def bulk_read(conn: psycopg.Connection) -> Iterator[None]:
    """Plan the whole-map reads inside this block as sequential passes.

    The caller's settings come back afterwards; after a failed statement the
    rollback restores them.
    """
    names = [name for name, _value in _BULK_READ_SETTINGS]
    previous = conn.execute(
        "SELECT " + ", ".join(["current_setting(%s)"] * len(names)), names
    ).fetchone()
    for setting in _BULK_READ_SETTINGS:
        conn.execute("SELECT set_config(%s, %s, true)", setting)
    yield
    for setting in zip(names, previous, strict=True):
        conn.execute("SELECT set_config(%s, %s, true)", setting)


def _load_entities(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Every entity as one node row."""
    with bulk_read(conn):
        # #1920: the mention table is 6.5 GB and its (entity, chunk) index 0.2 GB,
        # so index-only scans are allowed back for this read. token_count is in no
        # index: naming it keeps the 2.5 GB chunk table read in one pass.
        # Measured 85 s and 3.1 GB, against 112 s and 9.4 GB.
        for name in ("enable_indexscan", "enable_indexonlyscan"):
            conn.execute("SELECT set_config(%s, 'on', true)", (name,))
        rows = conn.execute(
            "WITH live_chunks AS MATERIALIZED ("
            "SELECT ch.id FROM cmap.chunk ch JOIN cmap.source s ON s.id = ch.source_id "
            "WHERE ch.token_count IS DISTINCT FROM -1 "
            "AND s.map_eligible = true AND s.retracted_at IS NULL "
            "AND s.visibility_scope = 'workspace' AND NOT EXISTS ("
            "SELECT 1 FROM cmap.source_version sv "
            "WHERE sv.supersedes_source_id = ch.source_id AND sv.decided_at IS NOT NULL)) "
            "SELECT e.id, e.entity_type, e.canonical_name, e.description, "
            "e.mention_count, e.source_count FROM cmap.entity e WHERE e.id IN ("
            "SELECT m.entity_id FROM live_chunks lc "
            "JOIN cmap.mention m ON m.chunk_id = lc.id "
            "WHERE m.entity_id IS NOT NULL) ORDER BY e.id"
        ).fetchall()
    nodes: list[dict[str, Any]] = []
    for entity_id, entity_type, name, description, mentions, sources in rows:
        if entity_type not in ENTITY_TYPES:
            raise ProjectionError(f"unknown entity type {entity_type!r}")
        nodes.append(
            {
                "id": str(entity_id),
                "type": entity_type,
                "name": str(name),
                "description": str(description) if description is not None else "",
                "mention_count": int(mentions),
                "source_count": int(sources),
            }
        )
    return nodes


def _rule_boost(
    rules: list[dict[str, Any]],
    scopes: dict[str, tuple[str, str, set[str]]],
    from_id: str,
    to_id: str,
    authority_tier: str | None,
    source_origin: str | None,
    source_role: str | None,
    source_kind: str | None,
) -> float:
    """Authority-rule boost for one relation, on top of 043 scoring."""
    types: set[str] = set()
    concepts: set[str] = set()
    functions: set[str] = set()
    for entity_id in (from_id, to_id):
        scope = scopes.get(entity_id)
        if scope is None:
            continue
        types.add(scope[0])
        concepts.add(scope[1])
        functions |= scope[2]
    matching = rules_for(
        rules, function_keys=functions, entity_types=types, concepts=concepts
    )
    if not matching:
        return 1.0
    return effective_authority_multiplier(
        authority_tier, source_origin, source_role, matching, source_kind=source_kind
    ) / authority_multiplier(authority_tier)


def _load_edges(
    conn: psycopg.Connection, entity_ids: list[str] | None = None
) -> list[dict[str, Any]]:
    """Group source-level relations into one projected edge per triple.

    With ``entity_ids`` only edges whose both ends are in that set are read
    (the step-10 community graph); without it the whole corpus is read.
    """
    if entity_ids is not None:
        # A person is waiting on this read, so the caller's time limit stands (#1243).
        rows = conn.execute(
            "SELECT fm.entity_id AS from_id, tm.entity_id AS to_id, r.rel_type, "
            "ch.source_id, r.description, r.stance, r.confidence, r.quote, r.chunk_id, "
            "s.source_role, s.authority_tier, s.effective_date, s.origin, s.kind "
            "FROM cmap.relation r "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            "WHERE fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
            "AND s.map_eligible = true AND s.retracted_at IS NULL "
            "AND s.visibility_scope = 'workspace' AND r.status = 'current' "
            "AND r.valid_to IS NULL AND r.retracted_at IS NULL "
            "AND fm.entity_id = ANY(%s::uuid[]) AND tm.entity_id = ANY(%s::uuid[])",
            (entity_ids, entity_ids),
        ).fetchall()
    else:
        with bulk_read(conn):
            rows = conn.execute(
                "WITH live_chunks AS MATERIALIZED ("
                "SELECT ch.id, ch.source_id, s.source_role, s.authority_tier, "
                "s.effective_date, s.origin, s.kind FROM cmap.chunk ch "
                "JOIN cmap.source s ON s.id = ch.source_id "
                "WHERE s.map_eligible = true AND s.retracted_at IS NULL "
                "AND s.visibility_scope = 'workspace'), "
                # #1920: mention is the largest table; read it once, not once
                # for each end of a relation.
                "resolved AS MATERIALIZED (SELECT id, entity_id FROM cmap.mention "
                "WHERE entity_id IS NOT NULL) "
                "SELECT fm.entity_id AS from_id, tm.entity_id AS to_id, r.rel_type, "
                "lc.source_id, r.description, r.stance, r.confidence, r.quote, r.chunk_id, "
                "lc.source_role, lc.authority_tier, lc.effective_date, lc.origin, lc.kind "
                "FROM live_chunks lc JOIN cmap.relation r ON r.chunk_id = lc.id "
                "JOIN resolved fm ON fm.id = r.from_mention_id "
                "JOIN resolved tm ON tm.id = r.to_mention_id "
                "WHERE r.status = 'current' AND r.valid_to IS NULL "
                "AND r.retracted_at IS NULL"
            ).fetchall()
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    # #768 Step 3.2: concept-level authority rules boost the designated
    # system of record for the edge's functions, entity types and concepts.
    rules = load_active_rules(conn)
    scopes = (
        entity_scopes(
            conn, sorted({str(r[0]) for r in rows} | {str(r[1]) for r in rows})
        )
        if rules
        else {}
    )
    for (
        from_id,
        to_id,
        rel_type,
        source_id,
        description,
        stance,
        confidence,
        quote,
        chunk_id,
        source_role,
        authority_tier,
        effective_date,
        source_origin,
        source_kind,
    ) in rows:
        if rel_type not in EDGE_TYPES:
            raise ProjectionError(f"unknown relation type {rel_type!r}")
        sid = str(source_id)
        is_auth = 1 if authority_tier == "authoritative" else 0
        date_key = effective_date.isoformat() if effective_date is not None else ""
        item_weight = source_weight(
            authority_tier, effective_date, confidence=confidence
        )
        if rules:
            item_weight *= _rule_boost(
                rules,
                scopes,
                str(from_id),
                str(to_id),
                authority_tier,
                source_origin,
                source_role,
                source_kind,
            )
        key = (str(from_id), str(to_id), str(rel_type))
        group = groups.setdefault(
            key,
            {
                "sources": set(),
                "authority_sources": set(),
                "source_weights": {},
                "source_roles": set(),
                "desc_ranks": {},
                "stances": {},
                "confidence_max": 0.0,
                "ref_ranks": {},
            },
        )
        group["sources"].add(sid)
        if is_auth:
            group["authority_sources"].add(sid)
        group["source_weights"][sid] = max(
            group["source_weights"].get(sid, 0.0), item_weight
        )
        if source_role:
            group["source_roles"].add(str(source_role))
        text = str(description) if description is not None else ""
        if text:
            rank = (is_auth, date_key, text)
            prev = group["desc_ranks"].get(text)
            if prev is None or rank[:2] > prev[:2]:
                group["desc_ranks"][text] = rank
        norm_stance = effective_stance(
            str(stance) if stance is not None else None,
            str(source_role) if source_role is not None else None,
        )
        group["stances"][norm_stance] = group["stances"].get(norm_stance, 0) + 1
        group["confidence_max"] = max(group["confidence_max"], float(confidence))
        ref_key = (sid, str(chunk_id), str(quote))
        ref_rank = (is_auth, date_key, ref_key)
        prev_ref = group["ref_ranks"].get(ref_key)
        if prev_ref is None or ref_rank[:2] > prev_ref[:2]:
            group["ref_ranks"][ref_key] = ref_rank
    edges: list[dict[str, Any]] = []
    corrections = load_corrections(conn)
    edge_entity_ids = {item for key in groups for item in key[:2]}
    key_sets = entity_key_sets(conn, sorted(edge_entity_ids))
    # Sorted: clustering depends on edge order, and sequential scans give none.
    for (from_id, to_id, rel_type), group in sorted(groups.items()):
        from_keys = key_sets.get(from_id, set())
        to_keys = key_sets.get(to_id, set())
        # G1: a rejected relation never reaches the graph; an edited one is
        # replaced by its correction payload (human wins over extraction).
        verdict = corrections.relation_verdict_for(from_keys, to_keys, rel_type)
        if verdict is not None and verdict.action == "reject":
            continue
        # Sort highest authority + newest date first cleanly.
        sorted_descs = [
            item[2]
            for item in sorted(
                group["desc_ranks"].values(),
                key=lambda item: (item[0], item[1]),
                reverse=True,
            )[:MAX_DESCRIPTIONS]
        ]
        sorted_refs = [
            {"source_id": item[2][0], "chunk_id": item[2][1], "quote": item[2][2]}
            for item in sorted(
                group["ref_ranks"].values(),
                key=lambda item: (item[0], item[1]),
                reverse=True,
            )[:MAX_SOURCE_REFS]
        ]
        edge = {
            "from": from_id,
            "to": to_id,
            "rel_type": rel_type,
            "weight": len(group["sources"]),
            "score": round(sum(group["source_weights"].values()), 4),
            "authority_sources": len(group["authority_sources"]),
            "source_roles": sorted(group["source_roles"]),
            "descriptions": sorted_descs,
            "stances": json.dumps(group["stances"], sort_keys=True),
            "confidence_max": group["confidence_max"],
            "source_refs": json.dumps(sorted_refs, ensure_ascii=False),
        }
        edit = corrections.relation_edit_for(from_keys, to_keys, rel_type)
        if edit is not None:
            apply_edge_edit(edge, edit.payload)
        edges.append(edge)
    return edges


_CYPHER_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f]")


def _sanitize_cypher_str(value: str) -> str:
    """Strip ASCII control characters (keeping newline and tab) before upsert.

    Context-layer Step 2.2: noisy PDF/CSV text can carry NULs and other
    control bytes that break FalkorDB parsing. Values always travel as query
    parameters, never spliced into Cypher text, so quotes and braces stay data.
    """
    return _CYPHER_CONTROL.sub("", value)


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return _sanitize_cypher_str(value)
    if isinstance(value, list):
        return [_sanitize_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    return value


def _sanitize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sanitize every string id and property of node/edge rows."""
    return [{k: _sanitize_value(v) for k, v in row.items()} for row in rows]


def _create_nodes(graph: Graph, nodes: list[dict[str, Any]]) -> None:
    """MERGE every node on ``id``, then add the per-type secondary label."""
    query = (
        "UNWIND $rows AS row "
        "MERGE (n:Entity {id: row.id}) "
        "SET n.type = row.type, n.name = row.name, "
        "n.description = row.description, "
        "n.mention_count = row.mention_count, n.source_count = row.source_count"
    )
    for start in range(0, len(nodes), BATCH):
        graph.query(query, {"rows": nodes[start : start + BATCH]})
    by_type: dict[str, list[str]] = {}
    for node in nodes:
        by_type.setdefault(node["type"], []).append(node["id"])
    for entity_type, ids in by_type.items():
        label = entity_type
        if label not in ENTITY_TYPES:
            raise ProjectionError(f"unknown entity type {label!r}")
        for start in range(0, len(ids), BATCH):
            graph.query(
                f"UNWIND $ids AS id MATCH (n:Entity {{id: id}}) SET n:{label}",
                {"ids": ids[start : start + BATCH]},
            )


def _create_edges(graph: Graph, edges: list[dict[str, Any]]) -> None:
    """CREATE one edge per projected triple; the rel_type is the edge label."""
    by_type: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        rows = by_type.setdefault(edge["rel_type"], [])
        rows.append(edge)
    for rel_type, rows in by_type.items():
        if rel_type not in EDGE_TYPES:
            raise ProjectionError(f"unknown relation type {rel_type!r}")
        query = (
            "UNWIND $rows AS row "
            "MATCH (a:Entity {id: row.from}), (b:Entity {id: row.to}) "
            f"CREATE (a)-[r:{rel_type}]->(b) "
            "SET r.weight = row.weight, r.score = row.score, "
            "r.authority_sources = row.authority_sources, "
            "r.source_roles = row.source_roles, r.descriptions = row.descriptions, "
            "r.stances = row.stances, r.confidence_max = row.confidence_max, "
            "r.source_refs = row.source_refs"
        )
        for start in range(0, len(rows), BATCH):
            graph.query(query, {"rows": rows[start : start + BATCH]})


def _load_object_links(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Accepted Step 2.3 object links, one edge per directed pair and qualifier.

    Include live assertions from live, map-eligible sources.
    Count independent corroborating rows and keep each quote separate.
    """
    rows = conn.execute(
        "SELECT l.from_scope || '|' || l.from_type || '|' || l.from_key, l.from_type, "
        "l.from_key, l.to_scope || '|' || l.to_type || '|' || l.to_key, l.to_type, "
        "l.to_key, l.qualifier, count(*), "
        "array_agg(DISTINCT l.source_id::text ORDER BY l.source_id::text) "
        "FROM cmap.process_object_link l JOIN cmap.source s ON s.id = l.source_id "
        "WHERE l.retracted_at IS NULL AND s.retracted_at IS NULL "
        "AND s.visibility_scope = 'workspace' AND s.map_eligible = true "
        "GROUP BY 1, 2, 3, 4, 5, 6, 7 ORDER BY 1, 4, 7"
    ).fetchall()
    return [
        {
            "from": r[0],
            "from_type": r[1],
            "from_key": r[2],
            "to": r[3],
            "to_type": r[4],
            "to_key": r[5],
            "qualifier": r[6],
            "assertions": int(r[7]),
            "source_refs": list(r[8]),
        }
        for r in rows
    ]


def _create_object_links(graph: Graph, links: list[dict[str, Any]]) -> None:
    """``ProcessObject`` nodes joined by qualified ``OBJECT_LINK`` edges."""
    node_query = (
        "UNWIND $rows AS row MERGE (a:ProcessObject {id: row.from}) "
        "SET a.type = row.from_type, a.key = row.from_key "
        "MERGE (b:ProcessObject {id: row.to}) SET b.type = row.to_type, b.key = row.to_key "
        "CREATE (a)-[r:OBJECT_LINK]->(b) SET r.qualifier = row.qualifier, "
        "r.assertions = row.assertions, r.source_refs = row.source_refs"
    )
    for start in range(0, len(links), BATCH):
        graph.query(node_query, {"rows": links[start : start + BATCH]})


def _create_indexes(graph: Graph) -> None:
    """Range indexes on the ``Entity`` label (plan step 7)."""
    for prop in ("id", "name", "type"):
        graph.query(f"CREATE INDEX FOR (n:Entity) ON (n.{prop})")


def _record_version(conn: psycopg.Connection, nodes: int, edges: int) -> int:
    """Insert the next ``cmap.graph_version`` row and return its version."""
    row = conn.execute(
        "INSERT INTO cmap.graph_version (version, node_count, edge_count, note) "
        "VALUES ((SELECT COALESCE(MAX(version), 0) + 1 FROM cmap.graph_version), "
        "%s, %s, %s) RETURNING version",
        (nodes, edges, "full rebuild"),
    ).fetchone()
    conn.commit()
    return int(row[0])


# The whole-table relation status recompute read ~71M blocks at a 48 s mean
# on every project run and starved answer queries during the backlog (#768).
# Supersession decisions still recompute at once (versions.decide_supersession);
# throttle routine refreshes only when no replaced source has current rows.
STATUS_RECOMPUTE_INTERVAL_SECONDS = 3 * 3600
_last_status_recompute: float | None = None


def _maybe_recompute_relation_status(conn: Any) -> bool:
    """Run :func:`recompute_relation_status` unless it ran recently here."""
    global _last_status_recompute
    now = time.monotonic()
    if (
        _last_status_recompute is not None
        and now - _last_status_recompute < STATUS_RECOMPUTE_INTERVAL_SECONDS
    ):
        # Re-extraction defaults to current even on a replaced source. Only
        # the full recompute can tell whether a live source shares the fact.
        if conn.execute(
            "SELECT 1 FROM cmap.source_version v "
            "JOIN cmap.chunk c ON c.source_id = v.supersedes_source_id "
            "JOIN cmap.relation r ON r.chunk_id = c.id "
            "WHERE v.decided_at IS NOT NULL AND r.status = 'current' LIMIT 1"
        ).fetchone() is None:
            return False
    with bulk_read(conn):
        recompute_relation_status(conn)
    _last_status_recompute = now
    return True


def run_project(settings: Settings | None = None) -> dict[str, int]:
    """Rebuild the ``company`` graph from Postgres; return node/edge counts.

    D2: ``cmap.relation.status`` is recomputed first — projection is the
    refresh point for the computed column (after resolve has assigned entity
    ids, and after every supersession decision). G2: renames and entity-level
    edits are applied first too, so a rebuild always shows the human's names,
    types and aliases even before the next resolve run.
    """
    cfg = settings if settings is not None else get_settings()
    # Local import: resolve imports the graph modules at load time.
    from brain.resolve.resolve import refresh_marked_counts  # noqa: PLC0415

    refresh_marked_counts()  # the graph copies the counts
    with get_pool().connection() as conn:
        _maybe_recompute_relation_status(conn)
        corrections = load_corrections(conn)
        apply_renames(conn, corrections)
        apply_entity_edits(conn, corrections)
        # #768 Step 3.3: expire replaced exclusive edges before projecting.
        expire_exclusive_relations(conn)
        conn.commit()
        # #1920: each load reads the whole corpus. Between them nothing is
        # held, so a question in flight goes first.
        nodes = _load_entities(conn)
        conn.commit()
        pause_job_thread()
        edges = _load_edges(conn)
        conn.commit()
        pause_job_thread()
        object_links = _load_object_links(conn)
    graph = _drop(_client(cfg))
    _create_indexes(graph)
    _create_nodes(graph, _sanitize_rows(nodes))
    _create_edges(graph, _sanitize_rows(edges))
    _create_object_links(graph, _sanitize_rows(object_links))
    with get_pool().connection() as conn:
        version = _record_version(conn, len(nodes), len(edges))
    return {
        "nodes": len(nodes),
        "edges": len(edges),
        "object_links": len(object_links),
        "version": version,
    }


def handle_project(job: dict[str, Any]) -> None:
    """Job ``project``: full graph rebuild, then queue ``communities``."""
    stats = run_project()
    job_id = job.get("id")
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) WHERE id = %s",
                (json.dumps(stats), job_id),
            )
            conn.commit()
    logger.info("project stats=%s", stats)
    _enqueue_communities()


def _enqueue_communities(payload: dict[str, Any] | None = None) -> None:
    """Queue one ``communities`` job (step 8) unless one is waiting."""
    with get_pool().connection() as conn:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('cmap.enqueue_communities'))"
        )
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'communities', %s::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'communities' "
            "AND (state = 'queued' OR payload->>'continuation_of' = %s))",
            (json.dumps(payload or {}), (payload or {}).get("continuation_of")),
        )
        conn.commit()
