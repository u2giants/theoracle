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

import fnmatch
import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from psycopg.types.json import Json

from brain.db import lock_entity_writes
from brain.extract.normalize import normalize_name
from brain.read.chunk import SAME_ROW_NOTE
from brain.read.cleanup import drop_orphaned

logger = logging.getLogger(__name__)

MODEL = "deterministic/structured"
# Step 2.3: header chunks mapped before the event log existed are revisited
# once so their OCEL events are written (see _PENDING_HEADERS_SQL).
EVENTS_VERSION = "events:v1"
CLICKUP_HEADER_VERSION = "clickup_header:v1"
CLICKUP_SYSTEM_NAME = "ClickUp"
HEADER_LABELS = ("Task name", "List", "Status", "Assignee", "Due date", "Dependencies")
# The header is the first turn of a ClickUp thread, so its first line carries
# the "ClickUp: " speaker prefix added when turns are packed into passages.
_SPEAKER_PREFIX = re.compile(r"^(?:ClickUp:\s+)?")
_DEPENDENCY = re.compile(r"^\s*(\S+) depends on (\S+)\s*$")
_SAME_ROWS = re.compile(re.escape(SAME_ROW_NOTE) + r"(\d+) times in all")
_CUSTOM_FIELD_LINE = re.compile(r"^Field \[([^\]]+)\]\s+(.+?):\s*(.*)$")
_CUSTOMER_FIELD_WORDS = {
    "customer",
    "customers",
    "retailer",
    "retailers",
    "name",
    "and",
    "or",
}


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
    custom_fields: list[tuple[str, str, str, str]] = field(default_factory=list)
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
            end_idx = start + len(HEADER_LABELS)
            cf_rows: list[tuple[str, str, str, str]] = []
            while end_idx < len(lines):
                cf_match = _CUSTOM_FIELD_LINE.match(lines[end_idx])
                if not cf_match:
                    break
                cf_rows.append(
                    (
                        cf_match.group(1).strip(),
                        cf_match.group(2).strip(),
                        cf_match.group(3).strip(),
                        lines[end_idx],
                    )
                )
                end_idx += 1
            rest = lines[:start] + lines[end_idx:]
            parsed = ParsedHeader(
                fields=values,
                lines=verbatim,
                residual="\n".join(rest).strip(),
                custom_fields=cf_rows,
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

    cust_seen: set[str] = set()
    for _fid, cf_name, cf_val, quote_line in parsed.custom_fields:
        val_clean = cf_val.strip()
        if not val_clean or val_clean.startswith("unresolved_option("):
            continue
        name_words = set(re.findall(r"\w+", cf_name.casefold()))
        # Customer / Retailer extracts as Customer; Buyer stays a role attribute without
        # inventing an unverified Person entity.
        # The field must be the customer itself: "Customer approval required" names
        # a check about one, and its "true" is nobody's name.
        if (
            name_words & {"customer", "customers", "retailer", "retailers"}
            and name_words <= _CUSTOMER_FIELD_WORDS
            and val_clean.casefold() not in ("true", "false")
        ):
            cf_key = val_clean.casefold()
            if cf_key in cust_seen:
                continue
            cust_seen.add(cf_key)
            ckey = f"customer:{len(cust_seen)}"
            mentions.append(
                HeaderMention(
                    ckey,
                    "Customer",
                    val_clean,
                    "ClickUp Customer / Retailer custom field.",
                    quote_line,
                )
            )
            relations.append(
                HeaderRelation(
                    "task",
                    ckey,
                    "APPLIES_TO",
                    f"Task '{task}' applies to customer '{val_clean}'.",
                    quote_line,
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
        payload = existing[0] or {}
        ids = [str(x) for x in payload.get("mention_ids") or []]
        rel_ids = [str(x) for x in payload.get("relation_ids") or []]
        still = conn.execute(
            "SELECT (SELECT count(*) FROM cmap.mention WHERE id = ANY(%s::uuid[])), "
            "(SELECT count(*) FROM cmap.relation WHERE id = ANY(%s::uuid[]))",
            (ids, rel_ids),
        ).fetchone()
        if "mention_ids" in payload and tuple(still) == (len(ids), len(rel_ids)):
            extract_clickup_header_events(conn, source_id, chunk_id, chunk_text)
            conn.execute(
                "UPDATE cmap.extraction SET payload = (payload - 'failed') || %s::jsonb "
                "WHERE chunk_id = %s "
                "AND stage = 'flat' AND prompt_hash = %s",
                (Json({"events_version": EVENTS_VERSION}), chunk_id, prompt_hash),
            )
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
    counts["events"] = extract_clickup_header_events(conn, source_id, chunk_id, chunk_text)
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
                    "events_version": EVENTS_VERSION,
                    "mention_ids": list(mention_ids.values()),
                    "relation_ids": relation_ids,
                    "counts": counts,
                }
            ),
        ),
    )
    return counts


def extract_clickup_header_events(conn: Any, source_id: str, chunk_id: str, text: str) -> int:
    """Record deterministic OCEL events from a header without writing mentions or relations."""
    from brain.extract.events import EventError, clickup_events  # noqa: PLC0415

    if parse_clickup_header(text) is None:
        return 0
    try:
        with conn.transaction():
            result = clickup_events(conn, source_id, chunk_id, text)
    except EventError as exc:
        logger.warning("ClickUp event skipped for chunk %s: %s", chunk_id, exc)
        return 0
    return int((result or {}).get("events", 0))


def deterministic_relation_ids_sql() -> str:
    """SQL predicate on ``cmap.relation``: true when this mapper did NOT write the row.

    Used as ``DELETE FROM cmap.relation WHERE ... AND <this>`` so relation
    re-runs keep deterministic rows. The mapper always records a relation on
    the same chunk as its extraction row, so the check is a per-chunk index
    lookup instead of unpacking every structured extraction in the table
    (that full unpack hit the statement timeout, 2026-12-04).
    """
    return (
        "NOT EXISTS (SELECT 1 FROM cmap.extraction de "
        "WHERE de.chunk_id = cmap.relation.chunk_id "
        "AND de.model = '" + MODEL + "' "
        "AND de.payload->'relation_ids' ? cmap.relation.id::text)"
    )


# ------------------------------------------------------------- backfill

BACKFILL_BATCH = 500
_PENDING_HEADERS_SQL = (
    "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
    "WHERE s.origin = 'clickup' AND c.ordinal = 0 AND s.read_state = 'read' "
    "AND s.map_eligible AND s.retracted_at IS NULL "
    "AND c.text LIKE '%%Task name:%%' "
    "AND NOT EXISTS (SELECT 1 FROM cmap.extraction e WHERE e.chunk_id = c.id "
    "AND e.stage = 'flat' AND e.prompt_hash = %(h)s AND (e.payload ? 'no_header' "
    "OR e.payload ? 'failed' OR e.payload->>'events_version' = %(ev)s))"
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
            {"h": prompt_hash, "ev": EVENTS_VERSION, "n": limit},
        ).fetchall()
        conn.commit()
        for source_id, chunk_id, text in rows:
            stats["chunks"] += 1
            try:
                counts = extract_clickup_header(conn, source_id, chunk_id, text)
            except Exception as exc:  # noqa: BLE001 - one bad chunk never blocks the rest
                conn.rollback()
                logger.warning("structured_backfill chunk %s failed: %s", chunk_id, exc)
                stats["failed"] = stats.get("failed", 0) + 1
                # Keep any existing mention and relation IDs for a later retry.
                conn.execute(
                    "INSERT INTO cmap.extraction AS e "
                    "(chunk_id, stage, prompt_hash, model, payload) "
                    "VALUES (%s, 'flat', %s, %s, %s) "
                    "ON CONFLICT (chunk_id, stage, prompt_hash) DO UPDATE "
                    "SET payload = e.payload || EXCLUDED.payload "
                    "WHERE e.payload->>'events_version' IS DISTINCT FROM %s",
                    (
                        chunk_id,
                        prompt_hash,
                        MODEL,
                        Json({"failed": type(exc).__name__}),
                        EVENTS_VERSION,
                    ),
                )
                conn.commit()
                continue
            if counts is None:
                # No parseable header: record that, so it is not retried forever.
                conn.execute(
                    "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
                    "VALUES (%s, 'flat', %s, %s, %s) ON CONFLICT DO NOTHING",
                    (chunk_id, prompt_hash, MODEL, Json({"no_header": True})),
                )
            elif counts.get("skipped"):
                stats["events_only"] = stats.get("events_only", 0) + 1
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
    """Queue one ``structured_backfill`` unless one is waiting, running or just failed.

    The job itself looks for unmapped ClickUp headers. Looking here first read
    every ClickUp header (11 s on a quiet database, #1920), timed out under
    load, and so the job was never queued.
    """
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool().connection() as conn:
        # A scheduling check, not work: give up fast on a slow database so the
        # main worker's scheduling pass is not held for minutes (2026-12-08).
        conn.execute("SET LOCAL statement_timeout = '15s'")
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'structured_backfill', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'structured_backfill' "
            "AND (state IN ('queued', 'running') OR (state = 'failed' "
            "AND COALESCE(finished_at, created_at) > now() - interval '30 minutes'))) "
            "RETURNING id"
        ).fetchone()
        conn.commit()
    return row is not None


# ------------------------------------------------------- CSV/XLSX (Step 2.2)

TABULAR_VERSION = "tabular:v1"
# Entity and relation vocabularies the rest of the map understands.
_TABLE_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_METRIC_HOOKS: list[Callable[..., None]] = []


class MappingError(ValueError):
    """A structured mapping definition is invalid."""


def tabular_prompt_hash(mapping: dict[str, Any]) -> str:
    """Per-mapping version hash: a changed definition re-maps its chunks."""
    spec = {
        k: mapping.get(k)
        for k in (
            "name",
            "match_filename_pattern",
            "entity_type_col",
            "primary_entity_type",
            "key_col",
            "column_map",
            "event_col_map",
            "function_id",
        )
    }
    raw = f"{MODEL}:{TABULAR_VERSION}:{json.dumps(spec, sort_keys=True)}"
    return hashlib.sha256(raw.encode()).hexdigest()


def validate_mapping(mapping: dict[str, Any]) -> None:
    """Reject a mapping whose types the map cannot hold."""
    from brain.extract.flat import ENTITY_TYPES  # noqa: PLC0415
    from brain.extract.relations import REL_TYPES  # noqa: PLC0415

    for key in ("name", "match_filename_pattern", "primary_entity_type", "key_col"):
        if not str(mapping.get(key) or "").strip():
            raise MappingError(f"{key} is required")
    if mapping["primary_entity_type"] not in ENTITY_TYPES:
        raise MappingError(f"unknown entity type {mapping['primary_entity_type']!r}")
    column_map = mapping.get("column_map") or {}
    if not isinstance(column_map, dict):
        raise MappingError("column_map must be an object")
    for col, rule in column_map.items():
        if not isinstance(rule, dict):
            raise MappingError(f"column_map[{col!r}] must be an object")
        if rule.get("entity_type") not in ENTITY_TYPES:
            raise MappingError(f"column_map[{col!r}].entity_type is unknown")
        if rule.get("rel_type") not in REL_TYPES:
            raise MappingError(f"column_map[{col!r}].rel_type is unknown")
        if rule.get("direction", "from_primary") not in ("from_primary", "to_primary"):
            raise MappingError(f"column_map[{col!r}].direction is invalid")
    from brain.extract.events import EventError, validate_event_col_map  # noqa: PLC0415

    try:
        validate_event_col_map(mapping.get("event_col_map") or {})
    except EventError as exc:
        raise MappingError(str(exc)) from exc


def mapping_matches(mapping: dict[str, Any], filename: str) -> bool:
    """Case-insensitive glob match of the source filename."""
    return fnmatch.fnmatch(
        filename.casefold(), str(mapping["match_filename_pattern"]).casefold()
    )


def _cells(line: str) -> list[str] | None:
    stripped = line.strip()
    if not (stripped.startswith("|") and stripped.endswith("|")) or len(stripped) < 2:
        return None
    return [
        c.strip().replace("\\|", "|") for c in _TABLE_CELL_SPLIT.split(stripped[1:-1])
    ]


def parse_markdown_table(
    text: str,
) -> tuple[list[str], list[tuple[str, list[str] | None]]]:
    """A5 Markdown-table chunk → ``(header, [(exact row line, cells or None)])``."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    header: list[str] = []
    rows: list[tuple[str, list[str] | None]] = []
    for index, line in enumerate(lines):
        cells = _cells(line)
        if not header:
            if (
                cells
                and index + 1 < len(lines)
                and set("".join(_cells(lines[index + 1]) or ["x"])) <= {"-", ":"}
            ):
                header = cells
            continue
        if cells is None:
            # Equal rows are stored once with their count (#2586); other prose is no row.
            if rows and (same := _SAME_ROWS.match(line)):
                rows += [rows[-1]] * (int(same[1]) - 1)
            continue
        if cells and set("".join(cells)) <= {"-", ":"}:
            continue
        rows.append((line, cells))
    return header, rows


def register_metric_hook(hook: Callable[..., None]) -> None:
    """Register ``hook(conn, source, chunk, mapping, rows)`` for mapped tables.

    Hooks run only while ``cmap.metric_def`` exists (#520 Step J1); until then
    they are never called, so there is no compile or SQL dependency on J1.
    """
    _METRIC_HOOKS.append(hook)


def _run_metric_hooks(conn: Any, *args: Any) -> int:
    if not _METRIC_HOOKS:
        return 0
    if conn.execute("SELECT to_regclass('cmap.metric_def')").fetchone()[0] is None:
        return 0
    for hook in _METRIC_HOOKS:
        hook(conn, *args)
    return len(_METRIC_HOOKS)


def _record_row_errors(
    conn: Any, source_id: str, chunk_id: str, name: str, errors: list[dict]
) -> None:
    conn.execute(
        "UPDATE cmap.source SET read_notes = jsonb_set(read_notes, '{structured_mapping}', "
        "COALESCE(read_notes->'structured_mapping', '{}'::jsonb) || "
        "jsonb_build_object('errors', COALESCE("
        "(SELECT jsonb_agg(e) FROM jsonb_array_elements("
        "COALESCE(read_notes->'structured_mapping'->'errors', '[]'::jsonb)) e "
        "WHERE e->>'mapping' <> %s OR e->>'chunk_id' <> %s), '[]'::jsonb) || %s::jsonb), true) "
        "WHERE id = %s",
        (name, chunk_id, Json(errors), source_id),
    )


def delete_mapping_rows(conn: Any, name: str, chunk_id: str | None = None) -> int:
    """Remove every row any version of mapping ``name`` wrote (one chunk or all).

    Used when a mapping changes (its old-version rows must not survive beside
    the new ones) and when it is deleted. Does not commit; returns chunks cleared.
    """
    rows = conn.execute(
        "SELECT chunk_id::text, prompt_hash FROM cmap.extraction WHERE stage = 'flat' "
        "AND model = %s AND payload->>'mapping' = %s "
        "AND (%s::uuid IS NULL OR chunk_id = %s::uuid)",
        (MODEL, name, chunk_id, chunk_id),
    ).fetchall()
    from brain.extract.events import clear_mapping_rows  # noqa: PLC0415

    for cid, prompt_hash in rows:
        _delete_previous(conn, cid, prompt_hash)
        clear_mapping_rows(conn, cid, name)
    return len(rows)


def map_tabular_chunk(
    conn: Any, source: dict[str, Any], chunk: dict[str, Any], mapping: dict[str, Any]
) -> dict[str, Any] | None:
    """Map one A5 Markdown-table chunk with a structured mapping, zero LLM calls.

    ``source`` needs ``id`` and ``filename``; ``chunk`` needs ``id`` and
    ``text``. Every mention and relation quotes its exact row line. Malformed
    rows (wrong cell count, empty key, unknown row entity type) are skipped
    and listed under ``cmap.source.read_notes['structured_mapping']['errors']``;
    the source never fails. Idempotent per mapping version. Does not commit.
    Returns counts, or ``None`` when the filename or header does not match.
    """
    from brain.extract.flat import ENTITY_TYPES  # noqa: PLC0415

    if not mapping_matches(mapping, str(source.get("filename") or "")):
        return None
    text = str(chunk["text"])
    header, rows = parse_markdown_table(text)
    chunk_id, source_id = str(chunk["id"]), str(source["id"])
    if not header:
        return None
    if mapping["key_col"] not in header:
        _record_row_errors(
            conn,
            source_id,
            chunk_id,
            mapping["name"],
            [
                {
                    "mapping": mapping["name"],
                    "chunk_id": chunk_id,
                    "row": "",
                    "reason": f"header has no key column {mapping['key_col']!r}",
                }
            ],
        )
        return None
    prompt_hash = tabular_prompt_hash(mapping)
    if conn.execute(
        "SELECT 1 FROM cmap.extraction WHERE chunk_id = %s AND stage = 'flat' "
        "AND prompt_hash = %s",
        (chunk_id, prompt_hash),
    ).fetchone():
        return {"skipped": True}
    _delete_previous(conn, chunk_id, prompt_hash)
    previous_rows = delete_mapping_rows(conn, mapping["name"], chunk_id)
    from brain.extract.events import (  # noqa: PLC0415
        EventError,
        clear_mapping_rows,
        tabular_events,
    )

    deleted_events = clear_mapping_rows(conn, chunk_id, mapping["name"])
    col = {name: i for i, name in enumerate(header)}
    column_map: dict[str, dict] = mapping.get("column_map") or {}
    type_col = mapping.get("entity_type_col")
    mention_ids: list[str] = []
    relation_ids: list[str] = []
    rel_counts: dict[str, int] = {}
    errors: list[dict[str, Any]] = [
        {
            "mapping": mapping["name"],
            "chunk_id": chunk_id,
            "row": "",
            "reason": f"column_map column {name!r} is not in the header",
        }
        for name in column_map
        if name not in col
    ]
    good_rows: list[dict[str, str]] = []
    event_rows: list[tuple[str, dict[str, str]]] = []

    def mention(entity_type: str, name: str, quote: str, description: str) -> str:
        row = conn.execute(
            "INSERT INTO cmap.mention "
            "(chunk_id, entity_type, surface_name, normalized_name, description, quote) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (
                chunk_id,
                entity_type,
                name,
                normalize_name(name, entity_type),
                description,
                quote,
            ),
        ).fetchone()
        mention_ids.append(str(row[0]))
        return str(row[0])

    for line, cells in rows:
        reason = None
        if cells is None or len(cells) != len(header):
            reason = "cell count does not match the header"
        elif not cells[col[mapping["key_col"]]]:
            reason = f"empty key column {mapping['key_col']!r}"
        primary_type = mapping["primary_entity_type"]
        if reason is None and type_col and type_col in col and cells[col[type_col]]:
            primary_type = cells[col[type_col]]
            if primary_type not in ENTITY_TYPES:
                reason = f"unknown entity type {primary_type!r}"
        if reason is not None:
            errors.append(
                {
                    "mapping": mapping["name"],
                    "chunk_id": chunk_id,
                    "row": line[:500],
                    "reason": reason,
                }
            )
            continue
        assert cells is not None and line in text
        values = dict(zip(header, cells, strict=True))
        good_rows.append(values)
        event_rows.append((line, values))
        key = values[mapping["key_col"]]
        primary = mention(
            primary_type, key, line, f"Row of mapped table {mapping['name']}."
        )
        for column, rule in column_map.items():
            value = values.get(column, "")
            if not value:
                continue
            other = mention(rule["entity_type"], value, line, f"{column} of {key}.")
            forward = rule.get("direction", "from_primary") == "from_primary"
            frm, to = (primary, other) if forward else (other, primary)
            rel = conn.execute(
                "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
                "rel_type, description, stance, confidence, quote) "
                "VALUES (%s, %s, %s, %s, %s, 'report', 1.0, %s) RETURNING id",
                (
                    chunk_id,
                    frm,
                    to,
                    rule["rel_type"],
                    f"{key} — {column}: {value}",
                    line,
                ),
            ).fetchone()
            relation_ids.append(str(rel[0]))
            rel_counts[rule["rel_type"]] = rel_counts.get(rule["rel_type"], 0) + 1
    event_counts: dict[str, Any] = {"events": 0, "links": 0}
    if mapping.get("event_col_map"):
        try:
            with conn.transaction():
                event_counts = tabular_events(
                    conn, mapping, source_id, chunk_id, event_rows
                )
        except EventError as exc:
            errors.append(
                {
                    "mapping": mapping["name"],
                    "chunk_id": chunk_id,
                    "row": "",
                    "reason": f"event log: {exc}",
                }
            )
        errors.extend(event_counts.pop("errors", []))
    counts = {
        # The caller prunes coverage once per source, not per chunk: the
        # whole-ledger recompute was the top disk reader (~1.7 TB over 15.6k
        # calls) and starved answers during backfills (#768).
        "needs_prune": bool(previous_rows or deleted_events),
        "mentions": len(mention_ids),
        "relations": rel_counts,
        "errors": len(errors),
        "events": event_counts["events"],
        "object_links": event_counts["links"],
    }
    conn.execute(
        "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
        "VALUES (%s, 'flat', %s, %s, %s)",
        (
            chunk_id,
            prompt_hash,
            MODEL,
            Json(
                {
                    "parser": TABULAR_VERSION,
                    "mapping": mapping["name"],
                    "mention_ids": mention_ids,
                    "relation_ids": relation_ids,
                    "counts": counts,
                }
            ),
        ),
    )
    _record_row_errors(conn, source_id, chunk_id, mapping["name"], errors)
    counts["metric_hooks"] = _run_metric_hooks(conn, source, chunk, mapping, good_rows)
    return counts


def active_mappings(conn: Any) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT id::text, name, match_filename_pattern, entity_type_col, primary_entity_type, "
        "key_col, column_map, event_col_map, function_id::text "
        "FROM cmap.structured_mapping WHERE active "
        "ORDER BY name"
    )
    names = [d.name for d in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def map_tabular_source(conn: Any, source_id: str) -> dict[str, Any]:
    """Apply every active matching mapping to every chunk of one source.

    Each chunk commits on its own; returns summed counts.
    """
    row = conn.execute(
        "SELECT COALESCE(original_filename, title) FROM cmap.source WHERE id = %s",
        (source_id,),
    ).fetchone()
    totals: dict[str, Any] = {
        "chunks": 0,
        "relations": {},
        "errors": 0,
        "events": 0,
        "object_links": 0,
    }
    if row is None:
        return totals
    source = {"id": source_id, "filename": str(row[0] or "")}
    mappings = [
        m for m in active_mappings(conn) if mapping_matches(m, source["filename"])
    ]
    conn.commit()
    if not mappings:
        return totals
    chunks = conn.execute(
        "SELECT id::text, text FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
        (source_id,),
    ).fetchall()
    try:
        _map_chunks(conn, source, source_id, chunks, mappings, totals)
    finally:
        conn.rollback()
        # The request is saved with each chunk and cleared with the prune, so a
        # timeout or restart leaves it for the next run, which skips the saved
        # chunks (#1653).
        with conn.transaction():
            pending = conn.execute(
                "UPDATE cmap.extraction e SET payload = e.payload #- '{counts,needs_prune}' "
                "FROM cmap.chunk c WHERE c.id = e.chunk_id AND c.source_id = %s "
                "AND e.stage = 'flat' AND e.model = %s "
                "AND e.payload #>> '{counts,needs_prune}' = 'true'",
                (source_id, MODEL),
            )
            if pending.rowcount:
                from brain.extract.events import prune_coverage  # noqa: PLC0415

                prune_coverage(conn)
    return totals


def _map_chunks(
    conn: Any,
    source: dict[str, Any],
    source_id: str,
    chunks: list[Any],
    mappings: list[dict[str, Any]],
    totals: dict[str, Any],
) -> None:
    """Map every chunk with every mapping, committing each one."""
    for chunk_id, text in chunks:
        for mapping in mappings:
            try:
                counts = map_tabular_chunk(
                    conn, source, {"id": chunk_id, "text": text}, mapping
                )
                conn.commit()
            except Exception as exc:  # noqa: BLE001 - one chunk never fails the source
                conn.rollback()
                logger.warning(
                    "mapping %s failed on chunk %s: %s", mapping["name"], chunk_id, exc
                )
                _record_row_errors(
                    conn,
                    source_id,
                    chunk_id,
                    mapping["name"],
                    [
                        {
                            "mapping": mapping["name"],
                            "chunk_id": chunk_id,
                            "row": "",
                            "reason": f"mapping failed: {type(exc).__name__}",
                        }
                    ],
                )
                conn.commit()
                totals["errors"] += 1
                continue
            if not counts or counts.get("skipped"):
                continue
            totals["chunks"] += 1
            totals["errors"] += counts["errors"]
            totals["events"] += counts.get("events", 0)
            totals["object_links"] += counts.get("object_links", 0)
            for rt, n in counts["relations"].items():
                totals["relations"][rt] = totals["relations"].get(rt, 0) + n
