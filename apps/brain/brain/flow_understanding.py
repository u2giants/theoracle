"""What each stored flow really is, and the steps the company repeats (#520 E5).

The process pass keeps one flow per Process entity and merges every source's
steps into it. That is good evidence and a poor description: one sample
request's thread becomes a 500-step "process", and a real process carries the
steps of single items. This pass reads one flow's collected steps and decides,
with a reason, whether it is a repeatable ``process`` or one ``case``. For a
process it also writes the ordered steps a new employee would follow.

``cmap.flow_step`` is never changed. Every main step is built from collected
steps and carries their evidence ids, so it can be traced to its sources and
disappears when its last source is withdrawn. A step the model cannot tie to
collected steps is dropped; a performer or system no collected step names is
left empty.

Everything that describes how the company works (the flow pages, the gap
finder, the bottleneck list, playbooks) reads ``load_main_flows``, not
``cmap.flow_step``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.llm import message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql, visible_names

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "flow_understanding.md"
MAX_TOKENS = 8000
MAX_MAIN_STEPS = 25
# The best-attested steps describe the process; a 500-step case is recognised
# from far fewer.
MAX_INPUT_STEPS = 160
# One run is bounded, and a flow that keeps gaining sources is not read again
# more than once a week, so a busy mailbox cannot turn this into bulk spend.
DEFAULT_LIMIT = 40
REFRESH_DAYS = 7
# Linking, reports and mail wait for the worker this runs on.
RUN_SECONDS = 480.0
# #520 D4: how people work changes; what nothing has shown for 18 months may be over.
STALE_DAYS = 548

CURRENT_FLOW_SQL = "f.lifecycle_state NOT IN ('deprecated', 'superseded')"


class FlowUnderstandingError(RuntimeError):
    """Raised when one flow cannot be read."""


@dataclass
class CollectedStep:
    key: str
    performer_id: str | None
    system_id: str | None
    evidence_ids: list[str]
    payload: dict[str, Any] = field(default_factory=dict)


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    return stage_chat(
        "process",
        messages,
        settings,
        model=stage_model(settings, "process"),
        temperature=0,
        max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=FlowUnderstandingError,
        label="flow understanding",
        parse=_parse,
    )


def _parse(content: str) -> dict[str, Any]:
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise FlowUnderstandingError("flow understanding reply is not JSON") from exc
    if not isinstance(payload, dict) or payload.get("scope") not in ("process", "case"):
        raise FlowUnderstandingError("flow understanding reply names no scope")
    return payload


def _collected(conn: Any, flow_id: str) -> list[CollectedStep]:
    """The flow's evidence steps under short keys, best-attested when too many."""
    rows = conn.execute(
        "SELECT st.canonical_name, "
        "COALESCE(s.performer_role_entity_id, s.performer_entity_id)::text, pe.canonical_name, "
        "s.system_entity_id::text, sy.canonical_name, "
        "s.input, s.output, s.decision, s.branch_of, s.ordinal, s.evidence_relation_ids::text[], "
        "(SELECT count(DISTINCT c.source_id) FROM cmap.chunk c WHERE c.id IN ("
        "   SELECT r.chunk_id FROM cmap.relation r WHERE r.id = ANY(s.evidence_relation_ids) "
        "   UNION SELECT m.chunk_id FROM cmap.mention m WHERE m.id = ANY(s.evidence_relation_ids))) "
        "FROM cmap.flow_step s "
        "LEFT JOIN cmap.entity st ON st.id = s.step_entity_id "
        "LEFT JOIN cmap.entity pe "
        "  ON pe.id = COALESCE(s.performer_role_entity_id, s.performer_entity_id) "
        "LEFT JOIN cmap.entity sy ON sy.id = s.system_entity_id "
        "WHERE s.flow_id = %s ORDER BY s.ordinal",
        (flow_id,),
    ).fetchall()
    if len(rows) > MAX_INPUT_STEPS:
        best = sorted(rows, key=lambda r: (-int(r[11] or 0), int(r[9])))[:MAX_INPUT_STEPS]
        rows = sorted(best, key=lambda r: int(r[9]))
    actors: dict[str, str] = {}
    systems: dict[str, str] = {}
    key_of = {int(r[9]): f"s{i}" for i, r in enumerate(rows, start=1)}
    steps: list[CollectedStep] = []
    for i, r in enumerate(rows, start=1):
        payload: dict[str, Any] = {"key": f"s{i}", "from": int(r[11] or 0)}
        if r[0]:
            payload["step"] = str(r[0])
        if r[1]:
            payload["by"] = f"{actors.setdefault(r[1], f'a{len(actors) + 1}')}: {r[2]}"
        if r[3]:
            payload["in"] = f"{systems.setdefault(r[3], f'y{len(systems) + 1}')}: {r[4]}"
        for name, value in (("receives", r[5]), ("produces", r[6]), ("decides", r[7])):
            if value:
                payload[name] = str(value)[:300]
        if r[8] and int(r[8]) in key_of:
            payload["branch_of"] = key_of[int(r[8])]
        steps.append(CollectedStep(f"s{i}", r[1], r[3], list(r[10] or []), payload))
    return steps


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _member_entity(
    raw_key: Any, members: list[CollectedStep], label: str, attr: str
) -> str | None:
    """The entity a cited collected step names under ``raw_key``, else None."""
    key = _text(raw_key).split(":")[0]
    for member in members:
        if key and _text(member.payload.get(label)).split(":")[0] == key:
            return getattr(member, attr)
    return None


def _evidence(members: list[CollectedStep]) -> list[str]:
    return list(dict.fromkeys(e for m in members for e in m.evidence_ids))


def build_main_steps(
    payload: dict[str, Any], collected: list[CollectedStep]
) -> tuple[list[dict[str, Any]], int]:
    """Validate the reply: keep grounded steps, drop the rest; (steps, dropped)."""
    by_key = {s.key: s for s in collected}
    raw_steps = payload.get("steps")
    kept: list[dict[str, Any]] = []
    new_position: dict[int, int] = {}
    dropped = 0
    for position, raw in enumerate(raw_steps if isinstance(raw_steps, list) else [], start=1):
        raw = raw if isinstance(raw, dict) else {}
        cited = raw.get("from_steps")
        members = [
            by_key[k] for k in map(_text, cited if isinstance(cited, list) else []) if k in by_key
        ]
        evidence = _evidence(members)
        name = _text(raw.get("name"))
        if not evidence or not name or len(kept) >= MAX_MAIN_STEPS:
            dropped += 1
            continue
        kept.append(
            {
                "n": len(kept) + 1,
                "name": name,
                "performer_id": _member_entity(raw.get("performer"), members, "by", "performer_id"),
                "system_id": _member_entity(raw.get("system"), members, "in", "system_id"),
                "input": _text(raw.get("input")),
                "output": _text(raw.get("output")),
                "decision": _text(raw.get("decision")),
                "branch_of": raw.get("branch_of"),
                "branch_label": _text(raw.get("branch_label")),
                "ends_process": raw.get("ends_process") is True,
                "from_steps": [m.key for m in members],
                "evidence_ids": evidence,
            }
        )
        new_position[position] = len(kept)
    for step in kept:
        try:
            target = new_position.get(int(step["branch_of"] or 0))
        except (TypeError, ValueError):
            target = None
        step["branch_of"] = target if target != step["n"] else None
    return kept, dropped


def _prompt(title: str, trigger: str, outcome: str, steps: list[CollectedStep]) -> str:
    return (
        PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{max_steps}}", str(MAX_MAIN_STEPS))
        .replace("{{title}}", title)
        .replace("{{trigger}}", trigger or "(not recorded)")
        .replace("{{outcome}}", outcome or "(not recorded)")
        .replace(
            "{{steps_json}}",
            "\n".join(json.dumps(s.payload, ensure_ascii=False) for s in steps),
        )
    )


def _keep_reading(
    conn: Any, flow_id: str, version: int, stored: Any, collected: list[CollectedStep]
) -> None:
    """Same steps as before: only point the reading at their current evidence.

    Re-reading a source gives its relations and mentions new ids.
    """
    by_key = {s.key: s for s in collected}
    steps = [
        {**s, "evidence_ids": _evidence([by_key[k] for k in s["from_steps"] if k in by_key])}
        for s in stored or []
    ]
    conn.execute(
        "UPDATE cmap.process_flow SET main_steps = %s, understood_version = %s "
        "WHERE id = %s AND version = %s",
        (Json(steps), version, flow_id, version),
    )
    conn.commit()


def understand_flows(
    settings: Settings | None = None, limit: int = DEFAULT_LIMIT, seconds: float = RUN_SECONDS
) -> dict[str, int]:
    """Read new or changed flows, best-attested first, until ``limit`` or the time is up.

    Each flow is saved on its own; ``waiting`` is how many this run did not reach.
    """
    deadline = time.monotonic() + seconds
    cfg = settings or get_settings()
    stats = {"read": 0, "process": 0, "case": 0, "dropped_steps": 0, "failed": 0, "waiting": 0}
    if stage_model(cfg, "process") is None:
        raise FlowUnderstandingError("no model on the process seat (BRAIN_FRONTIER_MODEL)")
    with get_pool().connection() as conn:
        flows = conn.execute(
            "SELECT f.id::text, f.title, COALESCE(f.trigger, ''), COALESCE(f.outcome, ''), "
            "f.version, f.understood_hash, f.main_steps, "
            "f.understood_at > now() - make_interval(days => %s) "
            "FROM cmap.process_flow f "
            f"WHERE {CURRENT_FLOW_SQL} AND f.understood_version IS DISTINCT FROM f.version "
            "AND EXISTS (SELECT 1 FROM cmap.flow_step s WHERE s.flow_id = f.id) "
            "ORDER BY f.understood_at NULLS FIRST, cardinality(f.sources) DESC, f.id",
            (REFRESH_DAYS,),
        ).fetchall()
    last_error: Exception | None = None
    for at, flow in enumerate(flows):
        if stats["read"] + stats["failed"] >= limit or time.monotonic() >= deadline:
            stats["waiting"] = len(flows) - at
            break
        flow_id, title, trigger, outcome, version, old_hash, stored, recent = flow
        with get_pool().connection() as conn:
            collected = _collected(conn, flow_id)
            prompt = _prompt(title, trigger, outcome, collected)
            input_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            if input_hash == old_hash:
                _keep_reading(conn, flow_id, version, stored, collected)
                continue
        if recent:
            continue
        try:
            # No connection is held across the model call (#768).
            reply = _parse(
                message_content(_post_chat([{"role": "user", "content": prompt}], cfg))
            )
        except FlowUnderstandingError as exc:
            stats["failed"] += 1
            last_error = exc
            logger.warning("flow understanding failed flow=%s: %s", flow_id, exc)
            continue
        scope = str(reply["scope"])
        steps, dropped = build_main_steps(reply, collected) if scope == "process" else ([], 0)
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.process_flow SET scope = %s, scope_reason = %s, main_steps = %s, "
                "main_trigger = %s, main_outcome = %s, understood_hash = %s, "
                "understood_version = %s, understood_at = now() "
                # A flow that changed during the model call is read again.
                "WHERE id = %s AND version = %s",
                (
                    scope,
                    _text(reply.get("reason"))[:500],
                    Json(steps),
                    _text(reply.get("trigger")),
                    _text(reply.get("outcome")),
                    input_hash,
                    version,
                    flow_id,
                    version,
                ),
            )
            conn.commit()
        stats["read"] += 1
        stats[scope] += 1
        stats["dropped_steps"] += dropped
    if last_error is not None and not stats["read"]:
        # Nothing worked: a dead model must fail the job, not look like "no flows".
        raise FlowUnderstandingError(f"no flow could be read: {last_error}")
    logger.info("flow understanding stats=%s", stats)
    return stats


# ------------------------------------------------------------------ reading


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
