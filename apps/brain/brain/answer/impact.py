"""Source-backed impact tracing for named people, systems, vendors and steps."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

from brain.config import Settings
from brain.db import get_pool
from brain.flow_understanding import closed_steps, flow_named_by_open
from brain.graph.query import impact_edges
from brain.text_util import fold_key
from brain.visibility import alias_visible_sql, source_visible_sql, visible_names

# Match a hypothetical consequence question or an explicit disruption.
SCENARIO = re.compile(
    r"\b(?:(?:what (?:breaks|stops|would break|would stop|"
    r"(?:is|would be) (?:affected|blocked))|"
    r"who (?:is affected|waits|would be affected|would wait)) if)\s+(?P<explicit>.+)"
    r"|\b(?:what (?:happens if|would happen if|if)|suppose)\s+(?P<generic>.+)",
    re.I,
)
DISRUPTION = re.compile(
    r"\b(?:out|absent|unavailable|sick|offline|down|fails?|late|delayed|"
    r"remove|skip|without|on (?:leave|vacation)|stops? working)\b",
    re.I,
)
TYPES = ("Person", "Role", "System", "Vendor", "Step", "Decision")
MAX_HOPS = 4
MAX_LINES = 24

IMPACT_LABELS = {
    "PRECEDES": "then",
    "HANDS_OFF_TO": "hands off to",
    "PERFORMS": "performs",
    "OWNS": "owns",
    "DEPENDS_ON": "is needed by",
    "USES": "is used by",
    "BLOCKED_BY": "can block",
}


def scenario_subject(question: str) -> str | None:
    match = SCENARIO.search(question)
    if match is None:
        return None
    explicit = match.group("explicit")
    if explicit:
        return explicit
    generic = match.group("generic")
    return generic if DISRUPTION.search(generic) else None


def _spellings(conn: Any, entity_id: str, employee_id: str | None) -> set[str]:
    """The other spellings of a name that this employee may see."""
    alias_sql, params = alias_visible_sql("a", employee_id)
    rows = conn.execute(
        f"SELECT a.normalized_name FROM cmap.entity_alias a WHERE a.entity_id = %s AND {alias_sql}",
        [entity_id, *params],
    ).fetchall()
    return {str(row[0]) for row in rows}


def _named_subject(
    conn: Any, subject: str, employee_id: str | None = None
) -> tuple[str, str] | None:
    folded = fold_key(subject)
    vis_sql, vis_params = source_visible_sql("rs", employee_id)
    rows = conn.execute(
        "SELECT e.id::text, e.canonical_name, a.normalized_name "
        "FROM cmap.entity e LEFT JOIN cmap.entity_alias a ON a.entity_id = e.id "
        "WHERE e.entity_type = ANY(%s) AND EXISTS ("
        "SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "JOIN cmap.source rs ON rs.id = c.source_id "
        f"WHERE m.entity_id = e.id AND {vis_sql} AND NOT EXISTS (SELECT 1 FROM cmap.source_version sv "
        "WHERE sv.supersedes_source_id = c.source_id AND sv.decided_at IS NOT NULL))",
        [list(TYPES), *vis_params],
    ).fetchall()
    candidates: dict[str, tuple[str, int]] = {}
    for entity_id, name, alias in rows:
        for term in {fold_key(name), alias or ""}:
            if len(term) < 3 or not re.search(
                r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", folded
            ):
                continue
            if term != fold_key(name) and term not in _spellings(conn, entity_id, employee_id):
                continue
            candidates[entity_id] = (
                name,
                max(len(term), candidates.get(entity_id, ("", 0))[1]),
            )
    ranked = sorted(candidates.items(), key=lambda pair: -pair[1][1])
    if not ranked or (len(ranked) > 1 and ranked[0][1][1] == ranked[1][1][1]):
        return None
    return ranked[0][0], ranked[0][1][0]


def _live_quotes(
    conn: Any, refs: list[tuple[str, str]], employee_id: str | None = None
) -> list[dict[str, Any]]:
    if not refs:
        return []
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        "SELECT c.id::text, c.source_id::text, s.title, c.locator, c.text "
        "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
        f"WHERE c.id = ANY(%s::uuid[]) AND {vis_sql} AND NOT EXISTS (SELECT 1 FROM cmap.source_version sv "
        "WHERE sv.supersedes_source_id = c.source_id AND sv.decided_at IS NOT NULL)",
        [list({chunk_id for chunk_id, _ in refs}), *vis_params],
    ).fetchall()
    by_id = {row[0]: row for row in rows}
    citations = []
    for chunk_id, quote in dict.fromkeys(refs):
        row = by_id.get(chunk_id)
        if row and quote and quote in row[4]:
            citations.append(
                dict(
                    chunk_id=chunk_id,
                    source_id=row[1],
                    title=row[2],
                    locator=row[3],
                    quote=quote,
                )
            )
    return citations


def _flow_rows(
    conn: Any, ids: list[str], employee_id: str | None = None
) -> list[tuple[Any, ...]]:
    """Steps touching ``ids``, with only the words and names this employee may read (#2263)."""
    rows = conn.execute(
        """
        SELECT f.title, s.ordinal, s.step_entity_id::text, s.input, s.output,
               s.branch_of, s.evidence_relation_ids::text[], s.performer_entity_id::text,
               s.step_entity_id::text,
               s.step_entity_id = ANY(%(ids)s::uuid[])
                 OR s.performer_entity_id = ANY(%(ids)s::uuid[])
                 OR s.system_entity_id = ANY(%(ids)s::uuid[]) AS direct,
               f.id
        FROM cmap.process_flow f JOIN cmap.flow_step s ON s.flow_id = f.id
        WHERE EXISTS (
            SELECT 1 FROM cmap.flow_step seed WHERE seed.flow_id = f.id
            AND (seed.step_entity_id = ANY(%(ids)s::uuid[])
              OR seed.performer_entity_id = ANY(%(ids)s::uuid[])
              OR seed.system_entity_id = ANY(%(ids)s::uuid[]))
        )
        ORDER BY direct DESC NULLS LAST, f.title, f.id, s.ordinal
        LIMIT 250
        """,
        {"ids": ids},
    ).fetchall()
    closed = closed_steps(conn, {(r[10], r[1]): r[6] for r in rows}, employee_id)
    rows = [r for r in rows if (r[10], r[1]) not in closed]
    names = visible_names(conn, {i for r in rows for i in (r[2], r[7])}, employee_id)
    named = {f for f in {r[10] for r in rows} if flow_named_by_open(conn, f, employee_id)}
    return [
        (
            r[0] if r[10] in named else "A process", r[1], names.get(r[2] or ""),
            *r[3:7], names.get(r[7] or ""), *r[8:],
        )
        for r in rows
    ]


def _flow_evidence(conn: Any, ids: list[Any]) -> list[tuple[str, str]]:
    return conn.execute(
        "SELECT chunk_id::text, quote FROM cmap.relation "
        "WHERE id = ANY(%s::uuid[]) AND status <> 'superseded' "
        "UNION SELECT chunk_id::text, quote FROM cmap.mention WHERE id = ANY(%s::uuid[]) "
        "ORDER BY 1, 2",
        (ids, ids),
    ).fetchall()


def trace_impact(
    subject: str, settings: Settings, *, employee_id: str | None = None
) -> tuple[str, list[dict[str, Any]], str | None]:
    citations: list[dict[str, Any]] = []
    lines: list[str] = []

    def add(line: str, evidence: list[dict[str, Any]]) -> None:
        markers = []
        for citation in evidence:
            if citation not in citations:
                citations.append(citation)
            markers.append(f"[{citations.index(citation) + 1}]")
        # Source-derived names must not introduce answer citation markers.
        line = " ".join(line.split()).replace("[", "［").replace("]", "］")
        lines.append(f"- {line} " + " ".join(dict.fromkeys(markers)))

    with get_pool().connection() as conn:
        matched = _named_subject(conn, subject, employee_id=employee_id)
        if matched is None:
            return (
                "",
                [],
                "Please name one person, system, vendor, or approval step to trace.",
            )
        seed_id, name = matched
        names = {seed_id: name}
        frontier = [seed_id]
        seen_edges = set()
        for _ in range(MAX_HOPS):
            next_frontier = []
            # E2 can know a performer or system even where extraction did not
            # project a PERFORMS/USES edge. Its grounded step can seed a handoff.
            for row in _flow_rows(conn, frontier, employee_id):
                _, _, step, _, _, _, evidence_ids, _, step_id, direct, _ = row
                if (
                    direct
                    and step_id
                    and step
                    and step_id not in names
                    and _live_quotes(conn, _flow_evidence(conn, evidence_ids), employee_id=employee_id)
                ):
                    names[step_id] = step
                    frontier.append(step_id)
            for source, target, target_name, kind, raw_refs in impact_edges(
                frontier, settings
            ):
                key = (source, target, kind)
                if key in seen_edges or len(lines) >= MAX_LINES // 2:
                    continue
                seen_edges.add(key)
                refs = [
                    (ref["chunk_id"], ref["quote"])
                    for ref in json.loads(raw_refs or "[]")
                    if ref.get("chunk_id") and ref.get("quote")
                ]
                evidence = _live_quotes(conn, refs, employee_id=employee_id)
                if not evidence:
                    continue
                if kind == "EXCEPT_WHEN":
                    add(
                        f"Documented exception or possible workaround for {names[source]}: {target_name}",
                        evidence[:1],
                    )
                    continue
                add(
                    f"{names[source]} {IMPACT_LABELS[kind]} {target_name}", evidence[:1]
                )
                if target not in names:
                    names[target] = target_name
                    next_frontier.append(target)
            frontier = next_frontier
            if not frontier:
                break

        flow_rows = _flow_rows(conn, list(names), employee_id)
        affected_steps: dict[Any, dict[int, dict[str, Any]]] = defaultdict(dict)
        # Direct hits need current evidence even when flow order is available.
        for (
            title,
            ordinal,
            step,
            input_,
            output,
            _branch,
            ids,
            performer,
            _step_id,
            direct,
            flow_id,
        ) in flow_rows:
            if not direct or len(lines) >= MAX_LINES * 3 // 4:
                continue
            evidence = _live_quotes(conn, _flow_evidence(conn, ids), employee_id=employee_id)
            if evidence:
                affected_steps[flow_id][ordinal] = evidence[0]
                label = step or output or input_ or f"step {ordinal}"
                owner = f", handled by {performer}" if performer else ""
                add(f"{title}: {label}{owner} (linked step to check)", evidence[:1])

        for (
            title,
            ordinal,
            step,
            input_,
            output,
            branch,
            ids,
            performer,
            _step_id,
            direct,
            flow_id,
        ) in flow_rows:
            earlier = affected_steps.get(flow_id)
            if direct or not earlier or len(lines) >= MAX_LINES:
                continue
            if (branch is not None and branch not in earlier) or ordinal <= min(
                earlier
            ):
                continue
            evidence = _live_quotes(conn, _flow_evidence(conn, ids), employee_id=employee_id)
            if evidence:
                label = step or output or input_ or f"step {ordinal}"
                owner = f", handled by {performer}" if performer else ""
                predecessor = branch if branch is not None else min(earlier)
                add(
                    f"{title}: {label}{owner} (later step to check)",
                    [earlier[predecessor], evidence[0]],
                )

    if not lines:
        return "", [], f"The Company Map has no current cited dependency for {name}."
    header = (
        f"Potential impact if **{name.replace('[', '［').replace(']', '］')}** is disrupted. "
        "Later steps may still proceed through another route."
    )
    return header + "\n\n" + "\n".join(lines), citations, None
