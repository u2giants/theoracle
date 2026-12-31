"""Project the Postgres map into FalkorDB (plan step 7).

Full rebuild of the single graph named ``company`` on every run: Postgres is
the durable store and the graph is rebuildable from it at any time (plan §8).
Edge labels are relation types and node secondary labels are entity types;
both come from the locked ontologies and are validated before they are
interpolated into Cypher.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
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
from brain.db import EDGE_LOAD_TIMEOUT, bulk_read, get_pool  # noqa: F401 - imported from here elsewhere
from brain.questions import pause_job_thread
from brain.resolve.bitemporal import expire_exclusive_relations
from brain.scoring import (
    authority_multiplier,
    effective_authority_multiplier,
    effective_stance,
    source_weight,
)
from brain.versions import recompute_if_due, recompute_relation_status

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


# #1920: one statement over the whole corpus held the disk for over a minute
# while a question waited. The big tables are first copied into temporary tables
# a range at a time, pausing for questions between ranges; one snapshot covers
# the copies and the join, so the rows are those of a single statement.
# Ranges are table blocks: a range of ids reads a heap at random.
LOAD_BLOCKS = 2_048  # 16 MB of heap per statement, so a question waits for little (#1920)
LOAD_ID_RANGES = 16  # index ranges for the mention read of the node load
LOAD_MAX_PAUSE_S = 180.0  # per load: an open snapshot holds up vacuum
# The last join is split by a hash of the mention key, so it also leaves room
# for a question; partitions of temporary tables cost no random reads.
LOAD_PARTITIONS = 8
# About 1.5 GB is expected on the live corpus. Above this the load stops, so a
# runaway copy cannot fill the database disk.
LOAD_MAX_TEMP_BYTES = 4 * 1024**3


class _Copier:
    """Fill temporary tables range by range inside one snapshot."""

    def __init__(self, conn: psycopg.Connection, step: int) -> None:
        self.conn = conn
        self.step = step
        self.paused = 0.0
        self.tables: list[str] = []

    def create(self, name: str, select: str) -> None:
        self.conn.execute(
            f"CREATE TEMPORARY TABLE {name} ON COMMIT DROP AS {select} LIMIT 0"
        )
        self.tables.append(name)

    def create_split(self, name: str, columns: str, key: str) -> None:
        """A temporary table in LOAD_PARTITIONS hash partitions of ``key``."""
        self.conn.execute(
            f"CREATE TEMPORARY TABLE {name} ({columns}) "
            f"PARTITION BY HASH ({key}) ON COMMIT DROP"
        )
        for part in range(LOAD_PARTITIONS):
            self.conn.execute(
                f"CREATE TEMPORARY TABLE {name}_{part} PARTITION OF {name} "
                f"FOR VALUES WITH (MODULUS {LOAD_PARTITIONS}, REMAINDER {part}) "
                "ON COMMIT DROP"
            )
        self.tables.append(name)

    def pause(self) -> None:
        self.paused += pause_job_thread(LOAD_MAX_PAUSE_S - self.paused)

    def check_space(self) -> None:
        used = self.conn.execute(
            "SELECT coalesce(sum(pg_table_size(oid)), 0)::bigint FROM pg_class "
            "WHERE relnamespace = pg_my_temp_schema() AND relkind = 'r'"
        ).fetchone()[0]
        if used > LOAD_MAX_TEMP_BYTES:
            raise ProjectionError(
                f"the map load's temporary tables reached {used} bytes, "
                f"over the limit of {LOAD_MAX_TEMP_BYTES}"
            )

    def blocks(self, table: str, insert: str) -> None:
        """Run ``insert`` once per block range of ``table``. It ends in WHERE
        or AND, and names that table ``t``."""
        count = self.conn.execute(
            "SELECT pg_relation_size(%s::regclass) "
            "/ current_setting('block_size')::int",
            (table,),
        ).fetchone()[0]
        for first in range(0, int(count), self.step):
            self.pause()
            self.conn.execute(
                f"{insert} t.ctid >= %s::tid AND t.ctid < %s::tid",
                (f"({first},0)", f"({first + self.step},0)"),
            )
            self.check_space()

    def analyze(self, name: str) -> None:
        self.conn.execute(f"ANALYZE {name}")

    def live_sources(self) -> None:
        columns = (
            "SELECT s.id, s.source_role, s.authority_tier, s.effective_date, "
            "s.origin, s.kind FROM cmap.source s"
        )
        self.create("load_source", columns)
        self.conn.execute(
            f"INSERT INTO load_source {columns} WHERE s.map_eligible = true "
            "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace'"
        )
        self.analyze("load_source")


@contextmanager
def _one_snapshot(conn: psycopg.Connection) -> Iterator[_Copier]:
    """Copies and join see one moment, in a repeatable-read transaction.

    A caller that already holds a transaction cannot get one, so each table is
    then copied in one piece: under read committed a row an update moves between
    two block ranges would be missed.
    """
    own = conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    with conn.transaction():
        if own:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with bulk_read(conn):
            copier = _Copier(conn, LOAD_BLOCKS if own else 2**31)
            yield copier
            for name in copier.tables:
                conn.execute(f"DROP TABLE {name}")


def _load_entities(
    conn: psycopg.Connection, entity_ids: list[str] | None = None
) -> list[dict[str, Any]]:
    """Every entity as one node row, or with ``entity_ids`` those among them."""
    if entity_ids is not None:
        return _node_rows(_named_entity_rows(conn, entity_ids))
    with _one_snapshot(conn) as copier:
        # #1920: the mention table is 6.5 GB and its (chunk, entity) index 0.3 GB,
        # so index-only scans are allowed back for this read. token_count is in no
        # index: naming it keeps the 2.5 GB chunk table read block by block.
        for name in ("enable_indexscan", "enable_indexonlyscan"):
            conn.execute("SELECT set_config(%s, 'on', true)", (name,))
        copier.live_sources()
        copier.create("load_chunk", "SELECT ch.id FROM cmap.chunk ch")
        copier.blocks(
            "cmap.chunk",
            "INSERT INTO load_chunk SELECT t.id FROM cmap.chunk t "
            "JOIN load_source s ON s.id = t.source_id "
            "WHERE t.token_count IS DISTINCT FROM -1 AND NOT EXISTS ("
            "SELECT 1 FROM cmap.source_version sv "
            "WHERE sv.supersedes_source_id = t.source_id "
            "AND sv.decided_at IS NOT NULL) AND",
        )
        copier.analyze("load_chunk")
        copier.create("load_entity", "SELECT m.entity_id AS id FROM cmap.mention m")
        step = 2**128 // LOAD_ID_RANGES
        for part in range(LOAD_ID_RANGES):
            copier.pause()
            conn.execute(
                "INSERT INTO load_entity SELECT DISTINCT m.entity_id "
                "FROM cmap.mention m JOIN load_chunk lc ON lc.id = m.chunk_id "
                "WHERE m.entity_id IS NOT NULL AND m.chunk_id BETWEEN %s AND %s",
                (
                    uuid.UUID(int=part * step),
                    uuid.UUID(int=(part + 1) * step - 1),
                ),
            )
            copier.check_space()
        copier.analyze("load_entity")
        copier.pause()
        rows = conn.execute(
            "SELECT e.id, e.entity_type, e.canonical_name, e.description, "
            "e.mention_count, e.source_count FROM cmap.entity e "
            "WHERE e.id IN (SELECT id FROM load_entity) ORDER BY e.id"
        ).fetchall()
    return _node_rows(rows)


def _named_entity_rows(
    conn: psycopg.Connection, entity_ids: list[str]
) -> list[tuple[Any, ...]]:
    """The rows of these names that the map shows, read name by name (#3070)."""
    with bulk_read(conn):
        return conn.execute(
            "SELECT e.id, e.entity_type, e.canonical_name, e.description, "
            "e.mention_count, e.source_count FROM cmap.entity e "
            "WHERE e.id = ANY(%s::uuid[]) AND EXISTS ("
            "SELECT 1 FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            "WHERE m.entity_id = e.id AND s.map_eligible = true "
            "AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' "
            "AND ch.token_count IS DISTINCT FROM -1 AND NOT EXISTS ("
            "SELECT 1 FROM cmap.source_version sv "
            "WHERE sv.supersedes_source_id = ch.source_id "
            "AND sv.decided_at IS NOT NULL)) ORDER BY e.id",
            (entity_ids,),
        ).fetchall()


def _node_rows(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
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


def _all_relation_rows(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    """Every current relation of the live corpus, with what grouping needs."""
    with _one_snapshot(conn) as copier:
        copier.live_sources()
        copier.create("load_chunk", "SELECT ch.id, ch.source_id FROM cmap.chunk ch")
        copier.blocks(
            "cmap.chunk",
            "INSERT INTO load_chunk SELECT t.id, t.source_id FROM cmap.chunk t "
            "JOIN load_source s ON s.id = t.source_id WHERE",
        )
        copier.analyze("load_chunk")
        # #1920: mention is the largest table; read it once, not once for each
        # end of a relation.
        copier.create_split("load_mention", "id uuid, entity_id uuid", "id")
        copier.blocks(
            "cmap.mention",
            "INSERT INTO load_mention SELECT t.id, t.entity_id "
            "FROM cmap.mention t WHERE t.entity_id IS NOT NULL AND",
        )
        copier.analyze("load_mention")
        kept = (
            "rel_type text, source_id uuid, description text, stance text, "
            "confidence real, quote text, chunk_id uuid"
        )
        copier.create_split(
            "load_relation",
            f"from_mention_id uuid, to_mention_id uuid, {kept}",
            "from_mention_id",
        )
        copier.blocks(
            "cmap.relation",
            "INSERT INTO load_relation SELECT t.from_mention_id, t.to_mention_id, "
            "t.rel_type, c.source_id, t.description, t.stance, t.confidence, "
            "t.quote, t.chunk_id FROM cmap.relation t "
            "JOIN load_chunk c ON c.id = t.chunk_id "
            "WHERE t.status = 'current' AND t.valid_to IS NULL "
            "AND t.retracted_at IS NULL AND",
        )
        copier.analyze("load_relation")
        # The from end, partition by partition, into partitions of the to end.
        copier.create_split(
            "load_half", f"from_id uuid, to_mention_id uuid, {kept}", "to_mention_id"
        )
        for part in range(LOAD_PARTITIONS):
            copier.pause()
            conn.execute(
                "INSERT INTO load_half SELECT m.entity_id, r.to_mention_id, "
                "r.rel_type, r.source_id, r.description, r.stance, r.confidence, "
                f"r.quote, r.chunk_id FROM load_relation_{part} r "
                f"JOIN load_mention_{part} m ON m.id = r.from_mention_id"
            )
            conn.execute(f"TRUNCATE load_relation_{part}")
            copier.check_space()
        copier.analyze("load_half")
        rows: list[tuple[Any, ...]] = []
        for part in range(LOAD_PARTITIONS):
            copier.pause()
            rows += conn.execute(
                "SELECT h.from_id, m.entity_id AS to_id, h.rel_type, h.source_id, "
                "h.description, h.stance, h.confidence, h.quote, h.chunk_id, "
                "s.source_role, s.authority_tier, s.effective_date, s.origin, s.kind "
                f"FROM load_half_{part} h "
                f"JOIN load_mention_{part} m ON m.id = h.to_mention_id "
                "JOIN load_source s ON s.id = h.source_id"
            ).fetchall()
        return rows


# The relations with an end in a set of names, each found from its own end, so
# the index on a mention's name carries the read (#3070).
TOUCHING_SQL = (
    "SELECT x.id FROM cmap.relation x JOIN cmap.mention n ON n.id = x.from_mention_id "
    "WHERE n.entity_id = ANY(%s::uuid[]) "
    "UNION SELECT x.id FROM cmap.relation x "
    "JOIN cmap.mention n ON n.id = x.to_mention_id WHERE n.entity_id = ANY(%s::uuid[])"
)

_NAMED_RELATIONS = (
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
)


def _load_edges(
    conn: psycopg.Connection,
    entity_ids: list[str] | None = None,
    *,
    touching: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Group source-level relations into one projected edge per triple.

    With ``entity_ids`` only edges whose both ends are in that set are read
    (the step-10 community graph), with ``touching`` those with either end in
    it (a repair run); without them the whole corpus is read.
    """
    if entity_ids is not None:
        # A person is waiting on this read, so the caller's time limit stands (#1243).
        rows = conn.execute(
            _NAMED_RELATIONS
            + "AND fm.entity_id = ANY(%s::uuid[]) AND tm.entity_id = ANY(%s::uuid[])",
            (entity_ids, entity_ids),
        ).fetchall()
    elif touching is not None:
        with bulk_read(conn):
            rows = conn.execute(
                _NAMED_RELATIONS + f"AND r.id IN ({TOUCHING_SQL})", (touching, touching)
            ).fetchall()
    else:
        rows = _all_relation_rows(conn)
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
        # Whole-tuple order, so equal ranks do not follow row order.
        sorted_descs = [
            item[2]
            for item in sorted(group["desc_ranks"].values(), reverse=True)[
                :MAX_DESCRIPTIONS
            ]
        ]
        sorted_refs = [
            {"source_id": item[2][0], "chunk_id": item[2][1], "quote": item[2][2]}
            for item in sorted(group["ref_ranks"].values(), reverse=True)[
                :MAX_SOURCE_REFS
            ]
        ]
        edge = {
            "from": from_id,
            "to": to_id,
            "rel_type": rel_type,
            "weight": len(group["sources"]),
            "source_ids": sorted(group["sources"]),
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


def _maybe_recompute_relation_status(conn: Any) -> bool:
    """Run :func:`recompute_relation_status` unless it ran recently here."""

    def due(last: float | None) -> bool:
        if last is None or time.monotonic() - last >= STATUS_RECOMPUTE_INTERVAL_SECONDS:
            return True
        # Re-extraction defaults to current even on a replaced source. Only
        # the full recompute can tell whether a live source shares the fact.
        return conn.execute(
            "SELECT 1 FROM cmap.source_version v "
            "JOIN cmap.chunk c ON c.source_id = v.supersedes_source_id "
            "JOIN cmap.relation r ON r.chunk_id = c.id "
            "WHERE v.decided_at IS NOT NULL AND r.status = 'current' LIMIT 1"
        ).fetchone() is not None

    def run() -> None:
        with bulk_read(conn):
            recompute_relation_status(conn)
        conn.commit()

    return recompute_if_due(due, run)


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

    refresh_marked_counts(require_complete=True)  # retry before copying stale counts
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
    # Deleted with the graph, so a failed or partial rebuild stays unmarked.
    graph.query("CREATE (:ProjectionReady)")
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
    from brain.chain import build_due  # noqa: PLC0415 - chain imports the steps

    with get_pool().connection() as conn:
        # Read now, not from the claim: an admin may have asked since.
        asked = conn.execute(
            "SELECT 1 FROM cmap.job WHERE id = %s AND payload ? 'reports_now'",
            (job.get("id"),),
        ).fetchone()
        due = bool(asked) or build_due(conn)
    if due:  # one full build a day (#3070); the healer queues the night's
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
            "AND NOT COALESCE(payload ? 'repair', false) "
            "AND (state = 'queued' OR payload->>'continuation_of' = %s))",
            (json.dumps(payload or {}), (payload or {}).get("continuation_of")),
        )
        conn.commit()
