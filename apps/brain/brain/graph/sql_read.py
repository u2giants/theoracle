"""Read historical relationships directly from Postgres."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from brain.authority import entity_scopes, load_active_rules, rules_for
from brain.corrections import apply_edge_edit, entity_key_sets, load_corrections
from brain.db import bulk_read
from brain.questions import pause_job_thread
from brain.scoring import (
    authority_multiplier,
    effective_authority_multiplier,
    effective_stance,
    source_weight,
)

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


LOAD_BLOCKS = 2_048  # 16 MB of heap per statement, so a question waits for little (#1920)


LOAD_ID_RANGES = 16  # index ranges for the mention read of the node load


LOAD_MAX_PAUSE_S = 180.0  # per load: an open snapshot holds up vacuum


LOAD_PARTITIONS = 8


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
        usage = self.conn.execute(
            "SELECT coalesce(sum(pg_table_size(oid)), 0)::bigint FROM pg_class "
            "WHERE relnamespace = pg_my_temp_schema() AND relkind = 'r'"
        ).fetchone()
        assert usage is not None
        used = usage[0]
        if used > LOAD_MAX_TEMP_BYTES:
            raise ProjectionError(
                f"the map load's temporary tables reached {used} bytes, "
                f"over the limit of {LOAD_MAX_TEMP_BYTES}"
            )

    def blocks(self, table: str, insert: str) -> None:
        """Run ``insert`` once per block range of ``table``. It ends in WHERE
        or AND, and names that table ``t``."""
        size = self.conn.execute(
            "SELECT pg_relation_size(%s::regclass) "
            "/ current_setting('block_size')::int",
            (table,),
        ).fetchone()
        assert size is not None
        for first in range(0, int(size[0]), self.step):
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


def _load_entities(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Every entity as one node row."""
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
