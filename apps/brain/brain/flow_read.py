"""Read historical process flows while the legacy tables are available."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from brain.visibility import source_visible_sql, visible_names

STALE_DAYS = 548


CURRENT_FLOW_SQL = "f.lifecycle_state NOT IN ('deprecated', 'superseded')"


def evidence_sources(
    conn: Any,
    evidence_ids: set[str],
    employee_id: str | None = None,
    *,
    unchecked_files: bool = False,
) -> dict[str, dict[str, dict[str, str]]]:
    """Evidence id → {source id: {id, title, kind, date}}, live and visible only."""
    if not evidence_ids:
        return {}
    vis_sql, vis_params = source_visible_sql(
        "src", employee_id, unchecked_files=unchecked_files
    )
    ids = sorted(evidence_ids)
    rows = conn.execute(
        "SELECT x.id::text, src.id::text, src.title, src.kind, src.effective_date FROM ("
        "  SELECT r.id, r.chunk_id FROM cmap.relation r "
        "   WHERE r.id = ANY(%s::uuid[]) AND r.retracted_at IS NULL "
        "  UNION ALL SELECT m.id, m.chunk_id FROM cmap.mention m WHERE m.id = ANY(%s::uuid[])"
        ") x JOIN cmap.chunk c ON c.id = x.chunk_id "
        f"JOIN cmap.source src ON src.id = c.source_id AND {vis_sql}",
        [ids, ids, *vis_params],
    ).fetchall()
    out: dict[str, dict[str, dict[str, str]]] = {}
    for evidence_id, source_id, title, kind, dated in rows:
        out.setdefault(evidence_id, {})[source_id] = {
            "id": source_id,
            "title": str(title),
            "kind": str(kind),
            "date": dated.isoformat() if dated else "",
        }
    return out


def closed_steps(
    conn: Any, evidence: dict[Any, list[str] | None], employee_id: str | None = None
) -> set[Any]:
    """The steps, by key, whose words this employee may not read (#2263).

    A step's words come from its first evidence; the rest only confirms them.
    A step without evidence holds no document's words.
    """
    first = {key: ids[0] for key, ids in evidence.items() if ids}
    may_read = evidence_sources(conn, set(first.values()), employee_id)
    return {key for key, evidence_id in first.items() if evidence_id not in may_read}


def flow_named_by_open(conn: Any, flow_id: str, employee_id: str | None = None) -> bool:
    """Whether this employee may read a process's own title, trigger and outcome.

    They come from its first document. A process without documents is nobody's words.
    """
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    return bool(
        conn.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM cmap.process_flow f WHERE f.id = %s "
            "AND f.sources[1] IS NOT NULL AND NOT EXISTS (SELECT 1 FROM cmap.source s "
            f"WHERE s.id = f.sources[1] AND {vis_sql}))",
            [flow_id, *vis_params],
        ).fetchone()[0]
    )


def load_main_flows(
    conn: Any,
    employee_id: str | None = None,
    flow_id: str | None = None,
    performers: list[str] | None = None,
    *,
    unchecked_files: bool = False,
    flow_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Repeatable processes with their main steps, traceable to live sources.

    ``performers`` keeps only processes with a step done by one of them.
    ``flow_ids`` reads only those: every step's evidence is looked up, which for
    all processes is thousands of pages (#1920).
    ``unchecked_files`` is for code that stores what it finds (``source_visible_sql``).

    A step whose every source is withdrawn or hidden from this employee is left
    out, and so is a flow with no step left. ``n`` keeps the stored numbering.
    """
    rows = conn.execute(
        "SELECT f.id::text, f.title, f.main_trigger, f.main_outcome, f.main_steps, "
        "f.function_id::text, fn.name, fn.key, f.process_entity_id::text, f.version "
        "FROM cmap.process_flow f LEFT JOIN cmap.function fn ON fn.id = f.function_id "
        f"WHERE f.scope = 'process' AND {CURRENT_FLOW_SQL} "
        "AND (%s::uuid IS NULL OR f.id = %s::uuid) "
        "AND (%s::uuid[] IS NULL OR f.id = ANY(%s::uuid[])) "
        "AND (%s::text[] IS NULL OR EXISTS (SELECT 1 FROM jsonb_array_elements(f.main_steps) s "
        "  WHERE s->>'performer_id' = ANY(%s::text[]))) ORDER BY f.title, f.id",
        (flow_id, flow_id, flow_ids, flow_ids, performers, performers),
    ).fetchall()
    all_steps = [s for r in rows for s in (r[4] or [])]
    sources = evidence_sources(
        conn,
        {e for s in all_steps for e in s["evidence_ids"]},
        employee_id,
        unchecked_files=unchecked_files,
    )
    entity_ids = {s[k] for s in all_steps for k in ("performer_id", "system_id")} - {None}
    shown = visible_names(conn, entity_ids, employee_id, unchecked_files=unchecked_files)
    entities = {
        r[0]: {"id": r[0], "name": str(r[1]), "type": str(r[2])}
        for r in conn.execute(
            "SELECT id::text, canonical_name, entity_type FROM cmap.entity "
            "WHERE id = ANY(%s::uuid[])",
            (sorted(shown),),
        ).fetchall()
    }
    flows: list[dict[str, Any]] = []
    for r in rows:
        steps: list[dict[str, Any]] = []
        for raw in r[4] or []:
            found: dict[str, dict[str, str]] = {}
            for evidence_id in raw["evidence_ids"]:
                found.update(sources.get(evidence_id, {}))
            if not found:
                continue
            step = {
                k: raw[k]
                for k in (
                    "n", "name", "input", "output", "decision",
                    "branch_of", "branch_label", "ends_process", "evidence_ids",
                )
            }
            step["performer"] = entities.get(raw["performer_id"])
            step["system"] = entities.get(raw["system_id"])
            step["sources"] = sorted(found.values(), key=lambda s: (s["title"], s["id"]))
            # #520 D4: the newest source that shows the step.
            step["last_confirmed"] = max(s["date"] for s in found.values())
            steps.append(step)
        if not steps:
            continue
        alive = {s["n"] for s in steps}
        for step in steps:
            if step["branch_of"] not in alive:
                step["branch_of"] = None
        flows.append(
            {
                "id": r[0],
                "title": str(r[1]),
                "trigger": r[2] or "",
                "outcome": r[3] or "",
                "function": {"id": r[5], "name": r[6], "key": r[7]} if r[5] else None,
                "process_entity_id": r[8],
                "version": int(r[9]),
                "steps": steps,
            }
        )
    return flows


def is_stale(last_confirmed: str | None, today: date | None = None) -> bool:
    """True when the newest source is older than how long a way of working lasts."""
    if not last_confirmed:
        return False
    limit = (today or datetime.now(UTC).date()) - timedelta(days=STALE_DAYS)
    return date.fromisoformat(last_confirmed[:10]) < limit


def main_flow_lines(flow: dict[str, Any]) -> list[str]:
    """One process as answer context: its steps in order, unknowns said plainly."""
    lines = [
        f"PROCESS {flow['title']} (starts when: {flow['trigger'] or 'not known'} → "
        f"ends with: {flow['outcome'] or 'not known'})"
    ]
    seen = max((s["last_confirmed"] for s in flow["steps"]), default="")
    if is_stale(seen):
        lines[0] += f" [MAY BE OUT OF DATE: newest source is from {seen[:7]}]"
    whole = is_stale(seen)
    for s in flow["steps"]:
        who = s["performer"]["name"] if s["performer"] else "not known who"
        line = f"  {s['n']}. {s['name']} (done by: {who}"
        if s["system"]:
            line += f"; in: {s['system']['name']}"
        line += ")"
        if not whole and is_stale(s["last_confirmed"]):
            line += f" [MAY BE OUT OF DATE: last seen {s['last_confirmed'][:7]}]"
        if s["branch_of"]:
            line += f" [only after step {s['branch_of']}: {s['branch_label'] or 'a branch'}]"
        for label, value in (
            ("receives", s["input"]), ("produces", s["output"]), ("decides", s["decision"]),
        ):
            if value:
                line += f" {label}: {value}."
        lines.append(line)
    return lines
