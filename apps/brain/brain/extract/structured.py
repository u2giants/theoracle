"""Deterministic structured-to-graph mapping (plan_context_layer_and_messy_stream_brain.md Step 2.1).

ClickUp task headers are built by ``brain.intake.clickup.header_text`` as six
labelled lines. Those fields are already structured, so they are mapped onto
mentions and relations here with **zero model calls**: every quote is the
exact header line it came from, ``stance='report'`` and ``confidence=1.0``.

Rows written by this module are recorded by id in one ``cmap.extraction``
row (``stage='flat'``, ``model='deterministic/structured'``) so a re-run
replaces exactly what an earlier run wrote and nothing else.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from psycopg.types.json import Json

from brain.db import lock_entity_writes
from brain.extract.normalize import normalize_name
from brain.read.cleanup import drop_orphaned

logger = logging.getLogger(__name__)

MODEL = "deterministic/structured"
CLICKUP_HEADER_VERSION = "clickup_header:v1"
CLICKUP_SYSTEM_NAME = "ClickUp"
HEADER_LABELS = ("Task name", "List", "Status", "Assignee", "Due date", "Dependencies")
# The header is the first turn of a ClickUp thread, so its first line carries
# the "ClickUp: " speaker prefix added when turns are packed into passages.
_SPEAKER_PREFIX = re.compile(r"^(?:ClickUp:\s+)?")
_DEPENDENCY = re.compile(r"^\s*(\S+) depends on (\S+)\s*$")
# Relation types this mapper writes; the gap-12 report counts these.
STRUCTURAL_REL_TYPES = ("PERFORMS", "HANDS_OFF_TO", "PRECEDES", "DEPENDS_ON", "PART_OF")


def clickup_header_prompt_hash() -> str:
    """Stable hash identifying this parser version in ``cmap.extraction``."""
    return hashlib.sha256(f"{MODEL}:{CLICKUP_HEADER_VERSION}".encode()).hexdigest()


@dataclass
class HeaderMention:
    key: str
    entity_type: str
    surface_name: str
    description: str
    quote: str


@dataclass
class HeaderRelation:
    from_key: str
    to_key: str
    rel_type: str
    description: str
    quote: str


@dataclass
class ParsedHeader:
    fields: dict[str, str]
    lines: dict[str, str]  # label -> exact verbatim line from the chunk
    residual: str  # chunk text with the header lines removed
    mentions: list[HeaderMention] = field(default_factory=list)
    relations: list[HeaderRelation] = field(default_factory=list)


def _field_value(line: str, label: str) -> str | None:
    body = _SPEAKER_PREFIX.sub("", line, count=1) if label == "Task name" else line
    prefix = f"{label}:"
    if not body.startswith(prefix):
        return None
    return body[len(prefix) :].strip()


def parse_clickup_header(
    chunk_text: str, task_id: str | None = None
) -> ParsedHeader | None:
    """Parse the six header lines; ``None`` when the chunk carries no header.

    ``task_id`` (the thread key) tells which side of a dependency pair is this
    task; without it every dependency endpoint is named by its task ID.
    """
    lines = chunk_text.split("\n")
    for start in range(len(lines) - len(HEADER_LABELS) + 1):
        values: dict[str, str] = {}
        verbatim: dict[str, str] = {}
        for offset, label in enumerate(HEADER_LABELS):
            value = _field_value(lines[start + offset], label)
            if value is None:
                break
            values[label] = value
            verbatim[label] = lines[start + offset]
        else:
            rest = lines[:start] + lines[start + len(HEADER_LABELS) :]
            parsed = ParsedHeader(
                fields=values, lines=verbatim, residual="\n".join(rest).strip()
            )
            _build(parsed, task_id)
            return parsed
    return None


def _build(parsed: ParsedHeader, task_id: str | None) -> None:
    f, q = parsed.fields, parsed.lines
    task = f["Task name"]
    if not task:
        return
    mentions = parsed.mentions
    relations = parsed.relations
    mentions.append(
        HeaderMention("task", "Artifact", task, "ClickUp task.", q["Task name"])
    )
    mentions.append(
        HeaderMention(
            "system",
            "System",
            CLICKUP_SYSTEM_NAME,
            "ClickUp, the task tracker.",
            q["Task name"],
        )
    )
    relations.append(
        HeaderRelation(
            "task",
            "system",
            "USES",
            f"Task '{task}' is tracked in ClickUp.",
            q["Task name"],
        )
    )
    if f["List"]:
        mentions.append(
            HeaderMention("list", "Process", f["List"], "ClickUp list.", q["List"])
        )
        relations.append(
            HeaderRelation(
                "task",
                "list",
                "PART_OF",
                f"Task '{task}' is in the ClickUp list '{f['List']}'.",
                q["List"],
            )
        )
    seen: set[str] = set()
    for name in (part.strip() for part in f["Assignee"].split(",")):
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        key = f"person:{len(seen)}"
        mentions.append(
            HeaderMention(key, "Person", name, "ClickUp task assignee.", q["Assignee"])
        )
        relations.append(
            HeaderRelation(
                key,
                "task",
                "PERFORMS",
                f"{name} is assigned task '{task}'.",
                q["Assignee"],
            )
        )
    keys: dict[str, str] = {}

    def endpoint(tid: str) -> str:
        if task_id is not None and tid == task_id:
            return "task"
        if tid not in keys:
            keys[tid] = f"dep:{len(keys) + 1}"
            mentions.append(
                HeaderMention(
                    keys[tid],
                    "Artifact",
                    tid,
                    "ClickUp task referenced by ID as a dependency.",
                    q["Dependencies"],
                )
            )
        return keys[tid]

    for pair in f["Dependencies"].split(";"):
        match = _DEPENDENCY.match(pair)
        if not match:
            continue
        waiting, blocking = match.group(1), match.group(2)
        relations.append(
            HeaderRelation(
                endpoint(waiting),
                endpoint(blocking),
                "DEPENDS_ON",
                f"ClickUp task {waiting} depends on task {blocking}.",
                q["Dependencies"],
            )
        )


def _thread_key(conn: Any, source_id: str) -> str | None:
    row = conn.execute(
        "SELECT thread_key FROM cmap.intake_thread WHERE source_id = %s "
        "AND origin = 'clickup' LIMIT 1",
        (source_id,),
    ).fetchone()
    return str(row[0]) if row else None


def _delete_previous(conn: Any, chunk_id: str, prompt_hash: str) -> None:
    """Delete exactly the rows an earlier run of this mapper wrote."""
    row = conn.execute(
        "SELECT payload FROM cmap.extraction WHERE chunk_id = %s AND stage = 'flat' "
        "AND prompt_hash = %s",
        (chunk_id, prompt_hash),
    ).fetchone()
    payload = row[0] if row and isinstance(row[0], dict) else {}
    mention_ids = [str(x) for x in payload.get("mention_ids") or []]
    relation_ids = [str(x) for x in payload.get("relation_ids") or []]
    if relation_ids:
        conn.execute(
            "DELETE FROM cmap.relation WHERE id = ANY(%s::uuid[])", (relation_ids,)
        )
    touched: set[str] = set()
    if mention_ids:
        if conn.execute(
            "SELECT 1 FROM cmap.mention WHERE id = ANY(%s::uuid[]) "
            "AND entity_id IS NOT NULL LIMIT 1",
            (mention_ids,),
        ).fetchone():
            lock_entity_writes(conn)
        touched = {
            str(r[0])
            for r in conn.execute(
                "DELETE FROM cmap.mention WHERE id = ANY(%s::uuid[]) RETURNING entity_id",
                (mention_ids,),
            ).fetchall()
            if r[0] is not None
        }
    conn.execute(
        "DELETE FROM cmap.extraction WHERE chunk_id = %s AND stage = 'flat' "
        "AND prompt_hash = %s",
        (chunk_id, prompt_hash),
    )
    drop_orphaned(conn, touched)


def extract_clickup_header(
    conn: Any, source_id: str, chunk_id: str, chunk_text: str, *, force: bool = False
) -> dict[str, Any] | None:
    """Map one ClickUp header chunk onto mentions and relations, zero LLM calls.

    Idempotent: when this parser version already mapped the chunk and its rows
    still exist, nothing is written; otherwise the earlier rows are replaced.
    Does not commit — the caller owns the transaction. Returns the counts, or
    ``None`` when the chunk carries no ClickUp header.
    """
    parsed = parse_clickup_header(chunk_text, _thread_key(conn, source_id))
    if parsed is None:
        return None
    prompt_hash = clickup_header_prompt_hash()
    existing = conn.execute(
        "SELECT payload FROM cmap.extraction WHERE chunk_id = %s AND stage = 'flat' "
        "AND prompt_hash = %s",
        (chunk_id, prompt_hash),
    ).fetchone()
    if existing is not None and not force:
        ids = [str(x) for x in (existing[0] or {}).get("mention_ids") or []]
        still = conn.execute(
            "SELECT count(*) FROM cmap.mention WHERE id = ANY(%s::uuid[])", (ids,)
        ).fetchone()[0]
        if still == len(ids):
            return {"skipped": True, **(existing[0] or {}).get("counts", {})}
    _delete_previous(conn, chunk_id, prompt_hash)
    mention_ids: dict[str, str] = {}
    for m in parsed.mentions:
        assert m.quote in chunk_text  # quote-provenance invariant
        row = conn.execute(
            "INSERT INTO cmap.mention "
            "(chunk_id, entity_type, surface_name, normalized_name, description, quote) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (
                chunk_id,
                m.entity_type,
                m.surface_name,
                normalize_name(m.surface_name, m.entity_type),
                m.description,
                m.quote,
            ),
        ).fetchone()
        mention_ids[m.key] = str(row[0])
    relation_ids: list[str] = []
    rel_counts: dict[str, int] = {}
    for r in parsed.relations:
        assert r.quote in chunk_text
        row = conn.execute(
            "INSERT INTO cmap.relation "
            "(chunk_id, from_mention_id, to_mention_id, rel_type, description, "
            "stance, confidence, quote) "
            "VALUES (%s, %s, %s, %s, %s, 'report', 1.0, %s) RETURNING id",
            (
                chunk_id,
                mention_ids[r.from_key],
                mention_ids[r.to_key],
                r.rel_type,
                r.description,
                r.quote,
            ),
        ).fetchone()
        relation_ids.append(str(row[0]))
        rel_counts[r.rel_type] = rel_counts.get(r.rel_type, 0) + 1
    counts = {"mentions": len(mention_ids), "relations": rel_counts}
    conn.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'flat', %s, %s, %s)",
        (
            chunk_id,
            prompt_hash,
            MODEL,
            Json(
                {
                    "parser": CLICKUP_HEADER_VERSION,
                    "mention_ids": list(mention_ids.values()),
                    "relation_ids": relation_ids,
                    "counts": counts,
                }
            ),
        ),
    )
    return counts


def deterministic_relation_ids_sql() -> str:
    """SQL fragment: relation ids written by this mapper (kept by relation re-runs)."""
    return (
        "SELECT jsonb_array_elements_text(payload->'relation_ids')::uuid "
        "FROM cmap.extraction WHERE model = '" + MODEL + "'"
    )


# ------------------------------------------------------------- backfill

BACKFILL_BATCH = 500
_PENDING_HEADERS_SQL = (
    "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
    "WHERE s.origin = 'clickup' AND c.ordinal = 0 AND s.read_state = 'read' "
    "AND c.text LIKE '%%Task name:%%' "
    "AND NOT EXISTS (SELECT 1 FROM cmap.extraction e WHERE e.chunk_id = c.id "
    "AND e.stage = 'flat' AND e.prompt_hash = %(h)s)"
)


def backfill_clickup_headers(limit: int = BACKFILL_BATCH) -> dict[str, Any]:
    """Map ClickUp header chunks read before Step 2.1 shipped (zero LLM).

    Each chunk commits on its own so one bad row never blocks the rest.
    Returns counts including the structural relations written.
    """
    from brain.db import get_pool  # noqa: PLC0415

    prompt_hash = clickup_header_prompt_hash()
    stats: dict[str, Any] = {"chunks": 0, "mapped": 0, "relations": {}}
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT c.source_id::text, c.id::text, c.text {_PENDING_HEADERS_SQL} "
            "ORDER BY c.id LIMIT %(n)s",
            {"h": prompt_hash, "n": limit},
        ).fetchall()
        conn.commit()
        for source_id, chunk_id, text in rows:
            stats["chunks"] += 1
            counts = extract_clickup_header(conn, source_id, chunk_id, text)
            if counts is None:
                # No parseable header: record that, so it is not retried forever.
                conn.execute(
                    "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
                    "VALUES (%s, 'flat', %s, %s, %s) ON CONFLICT DO NOTHING",
                    (chunk_id, prompt_hash, MODEL, Json({"no_header": True})),
                )
            else:
                stats["mapped"] += 1
                for rel_type, n in (counts.get("relations") or {}).items():
                    stats["relations"][rel_type] = (
                        stats["relations"].get(rel_type, 0) + n
                    )
            conn.commit()
    return stats


def handle_structured_backfill(job: dict[str, Any]) -> None:
    """Worker job ``structured_backfill``: map pending headers, then resolve."""
    from brain.db import enqueue_job  # noqa: PLC0415

    stats = backfill_clickup_headers()
    logger.info("structured_backfill %s: %s", job.get("id"), stats)
    if stats["mapped"]:
        enqueue_job("resolve", {})


def maybe_queue_structured_backfill() -> bool:
    """Queue one ``structured_backfill`` while unmapped ClickUp headers remain."""
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'structured_backfill', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'structured_backfill' "
            "AND state IN ('queued', 'running')) "
            f"AND EXISTS (SELECT 1 {_PENDING_HEADERS_SQL}) RETURNING id",
            {"h": clickup_header_prompt_hash()},
        ).fetchone()
        conn.commit()
    return row is not None
