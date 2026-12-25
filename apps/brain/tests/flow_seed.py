"""Seed one stored flow with its evidence (#520 E5, F1, I1, I6 tests)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from brain.extract.normalize import normalize_name


def entity(db: Any, name: str, entity_type: str) -> str:
    row = db.execute(
        "SELECT id::text FROM cmap.entity WHERE canonical_name = %s AND entity_type = %s",
        (name, entity_type),
    ).fetchone()
    if row:
        return row[0]
    return db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name) VALUES (%s, %s) RETURNING id::text",
        (entity_type, name),
    ).fetchone()[0]


def source(db: Any, title: str, kind: str = "text", date: str | None = "2026-10-01") -> str:
    return db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, effective_date, "
        "read_state) VALUES (%s, %s, 'k', %s, 10, %s, 'read') RETURNING id::text",
        (kind, title, uuid.uuid4().hex, date),
    ).fetchone()[0]


def mention(db: Any, source_id: str, entity_id: str, name: str, entity_type: str, text: str) -> str:
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "SELECT %s, count(*), '{}'::jsonb, %s, 5 FROM cmap.chunk WHERE source_id = %s "
        "RETURNING id::text",
        (source_id, text, source_id),
    ).fetchone()[0]
    return db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote, "
        "entity_id) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id::text",
        (chunk, entity_type, name, normalize_name(name, entity_type), text, entity_id),
    ).fetchone()[0]


def relation(db: Any, from_mention: str, to_mention: str, rel_type: str) -> str:
    """Relate two mentions, quoted from the first one's passage."""
    return db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
        "description, stance, confidence, quote) "
        "SELECT chunk_id, id, %s, %s, '', 'practice', 0.9, quote FROM cmap.mention "
        "WHERE id = %s RETURNING id::text",
        (to_mention, rel_type, from_mention),
    ).fetchone()[0]


def make_flow(
    db: Any,
    title: str,
    steps: list[dict[str, Any]],
    *,
    function_id: str | None = None,
    trigger: str = "",
    outcome: str = "",
    understood: bool = True,
    source_id: str | None = None,
) -> dict[str, Any]:
    """Store one flow; each step dict may name performer, system, decision, ….

    ``understood=False`` leaves the flow as the process pass writes it.
    """
    src = source_id or source(db, f"{title} notes", kind="transcript")
    process = entity(db, title, "Process")
    flow_id = db.execute(
        "INSERT INTO cmap.process_flow (process_entity_id, function_id, title, trigger, outcome, "
        "sources) VALUES (%s, %s, %s, %s, %s, ARRAY[%s]::uuid[]) RETURNING id::text",
        (process, function_id, title, trigger, outcome, src),
    ).fetchone()[0]
    main: list[dict[str, Any]] = []
    for n, step in enumerate(steps, start=1):
        step_source = step.get("source_id") or src
        step_id = entity(db, step["name"], "Step")
        evidence = mention(db, step_source, step_id, step["name"], "Step", f"{step['name']}.")
        performer = (
            entity(db, step["performer"], step.get("performer_type", "Role"))
            if step.get("performer")
            else None
        )
        if performer:
            mention(db, step_source, performer, step["performer"], step.get("performer_type", "Role"),
                    f"{step['performer']} performs {step['name']}.")
        system = entity(db, step["system"], "System") if step.get("system") else None
        db.execute(
            "INSERT INTO cmap.flow_step (flow_id, ordinal, step_entity_id, performer_entity_id, "
            "system_entity_id, input, output, decision, branch_of, evidence_relation_ids) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, ARRAY[%s]::uuid[])",
            (flow_id, n, step_id, performer, system, step.get("input", ""),
             step.get("output", ""), step.get("decision", ""), step.get("branch_of"), evidence),
        )
        main.append(
            {
                "n": n,
                "name": step["name"],
                "performer_id": performer,
                "system_id": system,
                "input": step.get("input", ""),
                "output": step.get("output", ""),
                "decision": step.get("decision", ""),
                "branch_of": step.get("branch_of"),
                "branch_label": step.get("branch_label", ""),
                "ends_process": step.get("ends_process", False),
                "from_steps": [f"s{n}"],
                "evidence_ids": [evidence],
            }
        )
    if understood:
        db.execute(
            "UPDATE cmap.process_flow SET scope = 'process', scope_reason = 'repeated work', "
            "main_steps = %s::jsonb, main_trigger = %s, main_outcome = %s, "
            "understood_version = version, understood_at = now() WHERE id = %s",
            (json.dumps(main), trigger, outcome, flow_id),
        )
    db.commit()
    return {"id": flow_id, "process": process, "source": src, "steps": main}
