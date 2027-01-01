"""Company Map read endpoints (plan step 10).

The Next.js ``/map`` pages read everything through the proxy route; these
endpoints serve the company report, the communities, one entity, one source's
chunks and a name search. Every logged-in employee may read; only the
"Rebuild map" action needs the admin flag. Postgres is the source of truth,
so none of these reads depend on FalkorDB being up.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query

from brain.api.deps import User, current_user, require_admin
from brain.api.functions import _resolve as _function_by_ref
from brain.api.functions import item_assignments
from brain.config import get_settings
from brain.contradictions import (
    entity_contradictions,
    list_rows,
    question_shown_sql,
)
from brain.db import PASSAGE_KIND_SQL, get_pool
from brain.flow_understanding import CURRENT_FLOW_SQL, load_main_flows
from brain.function_assign import entity_counts
from brain.gaps import load_coverage
from brain.graph.communities import _split_report_md
from brain.graph.project import _load_edges
from brain.graph.version import current_graph_version
from brain.mail_privacy import TITLE_SHOWN_SQL
from brain.read.writer import certain_locators, messages_of
from brain.relation_lookup import relation_ids_touching
from brain.translate import translations_for
from brain.visibility import (
    alias_visible_sql,
    shown_descriptions,
    source_visible_sql,
    visible_names,
)

router = APIRouter()

MAX_GRAPH_NODES = 2000
MAX_GRAPH_EDGES = 5000
# #1243: the links of a very large area can outlast any wait a person accepts.
GRAPH_LINKS_TIMEOUT = "60s"
LINKS_TIMED_OUT = "the links took too long to load, so only the entities are shown"
MAX_QUOTES_PER_NEIGHBOUR = 5
MAX_NEIGHBOURS_PER_REL_TYPE = 50
COMPANY_ISSUES = 10
# Repair C5: the map page is organised by function. The card "top issues"
# degrade to what exists today — open D3 conflicts and the gap rows D3 writes
# (department = function name).
CONFLICT_KINDS = ("true_contradiction", "policy_vs_practice", "precedes_cycle")
FUNCTION_CARD_ISSUES = 3
FUNCTION_PEOPLE_TYPES = ("Person", "Role")
FUNCTION_SECTION_CAP = 50
FUNCTION_SOURCES_PER_ENTITY = 3


def _uuid(value: str, label: str) -> str:
    """Reject anything that is not a UUID with a 404, never a 500."""
    try:
        return str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=404, detail=f"{label} not found") from exc


_current_version = current_graph_version


def _findings(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _source_titles(
    conn: Any, source_ids: set[str], employee_id: str | None = None
) -> dict[str, str]:
    if not source_ids:
        return {}
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        f"SELECT s.id, s.title FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND {vis_sql}",
        [sorted(source_ids), *vis_params],
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def _with_sources(
    conn: Any, findings: list[dict[str, Any]], employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Attach ``sources: [{id, title}]`` to every finding for the chips."""
    wanted: set[str] = set()
    for finding in findings:
        for source_id in finding.get("source_ids") or []:
            wanted.add(str(source_id))
    titles = _source_titles(conn, wanted, employee_id=employee_id)
    out: list[dict[str, Any]] = []
    for finding in findings:
        sources = [
            {"id": str(source_id), "title": titles[str(source_id)]}
            for source_id in finding.get("source_ids") or []
            if str(source_id) in titles
        ]
        out.append(
            {
                "text": str(finding.get("text") or ""),
                "kind": str(finding.get("kind") or ""),
                "stance": str(finding.get("stance") or "inference"),
                "source_ids": [item["id"] for item in sources],
                "sources": sources,
            }
        )
    return out


def graph_payload(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    max_nodes: int = MAX_GRAPH_NODES,
    max_edges: int = MAX_GRAPH_EDGES,
) -> dict[str, Any]:
    """Cap a community graph for the browser canvas.

    Keeps the ``max_nodes`` most-attested nodes (source count, then mention
    count) and the ``max_edges`` heaviest edges between kept nodes, and says
    so in ``notice`` when anything was cut.
    """
    ranked = sorted(
        nodes,
        key=lambda node: (node["source_count"], node["mention_count"], node["name"]),
        reverse=True,
    )
    kept_nodes = ranked[:max_nodes]
    kept_ids = {node["id"] for node in kept_nodes}
    inside = [
        edge
        for edge in edges
        if edge["source"] in kept_ids and edge["target"] in kept_ids
    ]
    inside.sort(key=lambda edge: edge["weight"], reverse=True)
    kept_edges = inside[:max_edges]
    truncated = len(kept_nodes) < len(nodes) or len(kept_edges) < len(edges)
    notice = None
    if truncated:
        notice = (
            f"showing top {len(kept_nodes)} of {len(nodes)} entities and "
            f"{len(kept_edges)} of {len(edges)} links"
        )
    return {
        "nodes": kept_nodes,
        "edges": kept_edges,
        "total_nodes": len(nodes),
        "total_edges": len(edges),
        "truncated": truncated,
        "notice": notice,
    }


def _shown_nodes(
    conn: Any, payload: dict[str, Any], employee_id: str | None
) -> dict[str, Any]:
    """The map without names this employee may not see; a page can close after it was built."""
    shown = visible_names(conn, [node["id"] for node in payload["nodes"]], employee_id)
    payload["nodes"] = [node for node in payload["nodes"] if node["id"] in shown]
    payload["edges"] = [
        edge for edge in payload["edges"] if edge["source"] in shown and edge["target"] in shown
    ]
    return payload


def _community_graph(
    conn: Any, entity_ids: list[str], employee_id: str | None = None
) -> dict[str, Any]:
    """Nodes and aggregated edges for one community's entities."""
    rows = conn.execute(
        "SELECT id, entity_type, canonical_name, mention_count, source_count "
        "FROM cmap.entity WHERE id = ANY(%s::uuid[])",
        (entity_ids,),
    ).fetchall()
    nodes = [
        {
            "id": str(row[0]),
            "type": str(row[1]),
            "name": str(row[2]),
            "mention_count": int(row[3]),
            "source_count": int(row[4]),
        }
        for row in rows
    ]
    try:
        # A savepoint, so a cancelled read leaves the rest of the page readable.
        with conn.transaction():
            conn.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (GRAPH_LINKS_TIMEOUT,),
            )
            loaded = _load_edges(conn, entity_ids)
    except psycopg.errors.QueryCanceled:
        payload = _shown_nodes(conn, graph_payload(nodes, []), employee_id)
        payload["truncated"] = True
        payload["notice"] = LINKS_TIMED_OUT
        return payload
    edges = [
        {
            "source": edge["from"],
            "target": edge["to"],
            "rel_type": edge["rel_type"],
            "weight": edge["weight"],
        }
        for edge in loaded
    ]
    return _shown_nodes(conn, graph_payload(nodes, edges), employee_id)


def _report_visible_sql(employee_id: str | None) -> tuple[str, list[Any]]:
    """Check every input before showing mixed report text, including its title.

    A cleared input was checked and its words are absent from this report.
    As on department cards, withdrawal still overrides that clearance.
    """
    visible, params = source_visible_sql("s", employee_id, unchecked_files=True)
    return (
        "r.source_ids IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM unnest(r.source_ids) used(id) WHERE NOT EXISTS ("
        "SELECT 1 FROM cmap.source s WHERE s.id = used.id AND ("
        f"({visible}) OR (s.retracted_at IS NULL AND s.id = ANY(r.cleared_ids)))))",
        params,
    )


@router.get("/map/company")
def get_company(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """The level-2 company report with its top-10 issues list."""
    settings = get_settings()
    mode = {
        "answer_map_mode": settings.brain_answer_map_mode,
        "legacy_graphrag_frozen": settings.brain_legacy_graphrag_frozen,
    }
    if settings.brain_answer_map_mode == "off":
        return {"company": None, "graph_version": None, **mode}
    report_sql, report_params = _report_visible_sql(user.employee_id)
    with get_pool().connection() as conn:
        version = _current_version(conn)
        if version is None:
            return {"company": None, "graph_version": None, **mode}
        row = conn.execute(
            "SELECT id, title, report_md, findings, rewrite_sources IS NOT NULL "
            "FROM cmap.community r WHERE level = 2 AND graph_version = %s "
            f"AND {report_sql} ORDER BY created_at DESC LIMIT 1",
            (version, *report_params),
        ).fetchone()
        if row is None:
            return {"company": None, "graph_version": version, **mode}
        title, summary = _split_report_md(str(row[2] or ""))
        issues = _with_sources(conn, _findings(row[3]), user.employee_id)[:COMPANY_ISSUES]
    return {
        **mode,
        "company": {
            "id": str(row[0]),
            "title": str(row[1] or title),
            "summary": summary,
            "report_md": str(row[2] or ""),
            "rewriting": bool(row[4]),
            "issues": issues,
        },
        "graph_version": version,
    }


def _function_counts(
    conn: Any, issues: dict[str, list[dict[str, str]]]
) -> dict[str, dict[str, int]]:
    """Per function: assigned entities (split into processes and people),
    assigned sources, open conflicts (D3) and open gaps, both from ``issues``."""
    counts: dict[str, dict[str, int]] = {}
    for function_id, stored in conn.execute(
        "SELECT id::text, entity_counts FROM cmap.function WHERE active"
    ).fetchall():
        if stored is None:  # no roll-up has finished yet
            counts = entity_counts(conn)
            break
        counts[function_id] = stored
    for row in conn.execute(
        "SELECT function_id::text, count(*) FROM cmap.source_function GROUP BY 1"
    ).fetchall():
        counts.setdefault(str(row[0]), {})["sources"] = int(row[1])
    for function_id, lines in issues.items():
        card = counts.setdefault(function_id, {})
        card["contradictions"] = sum(line["kind"] == "contradiction" for line in lines)
        card["gaps"] = sum(line["kind"] == "gap" for line in lines)
    return counts


def _function_issues(
    conn: Any, function_id: str | None = None
) -> dict[str, list[dict[str, str]]]:
    """Per function, the card's top issue lines: open D3 conflict summaries
    first (each conflict belongs to its entities' heaviest function, the same
    rule D3's gap targeting uses), then open gap questions. A conflict shows only
    when both documents are open to every employee (#2081)."""
    vis_a_sql, vis_a_params = source_visible_sql("sa")
    vis_b_sql, vis_b_params = source_visible_sql("sb")
    shown_sql, shown_params = question_shown_sql("q")
    issues: dict[str, list[dict[str, str]]] = {}
    sql = (
        "SELECT pick.function_id::text, ct.summary FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        f"JOIN cmap.source sa ON sa.id = ca.source_id AND {vis_a_sql} "
        f"JOIN cmap.source sb ON sb.id = cb.source_id AND {vis_b_sql} "
        "JOIN LATERAL ("
        "  SELECT ef.function_id FROM cmap.relation r "
        "  JOIN cmap.mention m ON m.id IN (r.from_mention_id, r.to_mention_id) "
        "  JOIN cmap.entity_function ef ON ef.entity_id = m.entity_id "
        "  WHERE r.id IN (ct.relation_a, ct.relation_b) "
        "  GROUP BY ef.function_id ORDER BY sum(ef.weight) DESC LIMIT 1"
        ") pick ON TRUE "
        "WHERE ct.status = 'open' AND ct.kind = ANY(%s)"
    )
    params: list[Any] = [*vis_a_params, *vis_b_params, list(CONFLICT_KINDS)]
    if function_id is not None:
        sql += " AND pick.function_id = %s::uuid"
        params.append(function_id)
    for row in conn.execute(sql, params).fetchall():
        issues.setdefault(str(row[0]), []).append(
            {"text": str(row[1]), "kind": "contradiction"}
        )
    gap_sql = (
        "SELECT f.id::text, q.question FROM cmap.open_question q "
        "JOIN cmap.function f ON f.name = q.department "
        f"WHERE q.state IN ('open', 'asked') AND {shown_sql}"
    )
    gap_params: list[Any] = [*shown_params]
    if function_id is not None:
        gap_sql += " AND f.id = %s::uuid"
        gap_params.append(function_id)
    for row in conn.execute(gap_sql, gap_params).fetchall():
        issues.setdefault(str(row[0]), []).append({"text": str(row[1]), "kind": "gap"})
    return issues


@router.get("/map/functions")
def get_function_cards(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """One card per active function for the map page (repair C5).

    Left of the cards the page keeps the company report; each card carries
    counts, the top open issues and the F6 coverage score (null until counted).
    """
    del user
    report_sql, _ = _report_visible_sql(None)  # Cards are shared.
    with get_pool().connection() as conn:
        version = _current_version(conn)
        # The newest text each department has: a build that could not write one
        # must not empty its card. An older text is not shown once a source it
        # rests on is withdrawn or closed to the company.
        rows = conn.execute(
            "SELECT f.id::text, f.key, f.name, f.description, c.id::text, c.report_md "
            "FROM cmap.function f LEFT JOIN LATERAL ("
            " SELECT id, report_md FROM cmap.community r "
            " WHERE r.function_id = f.id AND r.level = 1 AND r.report_md IS NOT NULL "
            f" AND {report_sql} "
            " ORDER BY r.graph_version DESC LIMIT 1) c ON TRUE "
            "WHERE f.active ORDER BY f.sort, f.name"
        ).fetchall()
        issues = _function_issues(conn)
        counts = _function_counts(conn, issues)
        scores = {c["function_id"]: c["score"] for c in load_coverage(conn)}
    cards: list[dict[str, Any]] = []
    for function_id, key, name, description, report_id, report_md in rows:
        _, summary = _split_report_md(str(report_md or ""))
        card = counts.get(function_id, {})
        cards.append(
            {
                "id": function_id,
                "key": str(key),
                "name": str(name),
                "description": str(description or ""),
                "report_id": str(report_id) if report_id else None,
                "summary": summary,
                "entity_count": card.get("entities", 0),
                "source_count": card.get("sources", 0),
                "process_count": card.get("processes", 0),
                "person_count": card.get("people", 0),
                "open_contradictions": card.get("contradictions", 0),
                "open_gaps": card.get("gaps", 0),
                "coverage_score": scores.get(function_id),
                "top_issues": issues.get(function_id, [])[:FUNCTION_CARD_ISSUES],
            }
        )
    return {"functions": cards, "graph_version": version}


def _function_entities(
    conn: Any,
    function_id: str,
    types: tuple[str, ...],
    with_sources: bool,
    employee_id: str | None = None,
) -> list[dict[str, Any]]:
    """The function's entities of one kind (C5: processes and people), each
    with its top sources so the page can link straight to the evidence."""
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        "SELECT e.id::text, e.canonical_name, e.entity_type, e.source_count "
        "FROM cmap.entity e JOIN cmap.entity_function ef ON ef.entity_id = e.id "
        "WHERE ef.function_id = %s AND e.entity_type = ANY(%s) "
        "AND EXISTS ("
        "  SELECT 1 FROM cmap.mention m JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        f"  JOIN cmap.source s ON s.id = ch.source_id WHERE m.entity_id = e.id AND {vis_sql}"
        ") "
        "ORDER BY e.source_count DESC, e.canonical_name LIMIT %s",
        [function_id, list(types), *vis_params, FUNCTION_SECTION_CAP],
    ).fetchall()
    items = [
        {
            "id": str(row[0]),
            "name": str(row[1]),
            "type": str(row[2]),
            "source_count": int(row[3]),
            "sources": [],
        }
        for row in rows
    ]
    if with_sources and items:
        sources: dict[str, list[dict[str, str]]] = {item["id"]: [] for item in items}
        for row in conn.execute(
            "WITH grouped AS ("
            "  SELECT m.entity_id::text AS entity_id, s.id::text AS source_id, "
            "    s.title AS title, count(*) AS hits "
            "  FROM cmap.mention m JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            "  JOIN cmap.source s ON s.id = ch.source_id "
            f"  WHERE m.entity_id = ANY(%s::uuid[]) AND {vis_sql} "
            "  GROUP BY m.entity_id, s.id, s.title"
            "), ranked AS ("
            "  SELECT entity_id, source_id, title, "
            "    ROW_NUMBER() OVER ("
            "      PARTITION BY entity_id ORDER BY hits DESC, title, source_id"
            "    ) AS rn "
            "  FROM grouped"
            ") "
            "SELECT entity_id, source_id, title FROM ranked "
            "WHERE rn <= %s ORDER BY entity_id, rn",
            [[item["id"] for item in items], *vis_params, FUNCTION_SOURCES_PER_ENTITY],
        ).fetchall():
            sources[str(row[0])].append({"id": str(row[1]), "title": str(row[2])})
        for item in items:
            item["sources"] = sources[item["id"]]
    return items


@router.get("/map/functions/{ref}")
def get_function_detail(
    ref: str, user: Annotated[User, Depends(current_user)]
) -> dict[str, Any]:
    """The function page (repair C5): its report (the C3 level-1 community),
    its processes (linked to their sources until E5's flow pages land), its
    sub-topics, its people, its open gaps and the open conflicts touching it."""
    vis_a_sql, vis_a_params = source_visible_sql("sa", user.employee_id)
    vis_b_sql, vis_b_params = source_visible_sql("sb", user.employee_id)
    shown_sql, shown_params = question_shown_sql("q", user.employee_id)
    report_sql, report_params = _report_visible_sql(user.employee_id)
    with get_pool().connection() as conn:
        function = _function_by_ref(conn, ref.strip())
        row = conn.execute(
            "SELECT id, title, report_md, findings, graph_version, "
            "rewrite_sources IS NOT NULL FROM cmap.community r "
            f"WHERE function_id = %s AND level = 1 AND {report_sql} "
            "ORDER BY graph_version DESC LIMIT 1",
            (function["id"], *report_params),
        ).fetchone()
        report: dict[str, Any] | None = None
        sub_topics: list[dict[str, Any]] = []
        if row is not None:
            version = int(row[4])
            _, summary = _split_report_md(str(row[2] or ""))
            report = {
                "id": str(row[0]),
                "title": str(row[1] or function["name"]),
                "summary": summary,
                "report_md": str(row[2] or ""),
                "rewriting": bool(row[5]),
                "findings": _with_sources(conn, _findings(row[3]), user.employee_id),
            }
            for sub in conn.execute(
                "SELECT id, title, report_md, cardinality(entity_ids) FROM cmap.community r "
                "WHERE function_id = %s AND level = 0 AND graph_version = %s "
                f"AND report_md IS NOT NULL AND {report_sql}",
                (function["id"], version, *report_params),
            ).fetchall():
                _, sub_summary = _split_report_md(str(sub[2] or ""))
                sub_topics.append(
                    {
                        "id": str(sub[0]),
                        "title": str(sub[1] or "Untitled area"),
                        "summary": sub_summary,
                        "entity_count": int(sub[3] or 0),
                    }
                )
            sub_topics.sort(key=lambda item: (-item["entity_count"], item["title"]))
        processes = _function_entities(
            conn, function["id"], ("Process",), True, user.employee_id
        )
        flow_ids: dict[str, str] = {}
        if processes:
            candidate_flow_ids = [
                row[0]
                for row in conn.execute(
                    "SELECT f.id::text FROM cmap.process_flow f "
                    f"WHERE f.scope = 'process' AND {CURRENT_FLOW_SQL} "
                    "AND f.process_entity_id = ANY(%s::uuid[])",
                    ([process["id"] for process in processes],),
                ).fetchall()
            ]
            if candidate_flow_ids:
                flow_ids = {
                    f["process_entity_id"]: f["id"]
                    for f in load_main_flows(
                        conn, user.employee_id, flow_ids=candidate_flow_ids
                    )
                }
        for process in processes:
            process["flow_id"] = flow_ids.get(process["id"])
        people = _function_entities(
            conn, function["id"], FUNCTION_PEOPLE_TYPES, False, user.employee_id
        )
        gaps = conn.execute(
            "SELECT id::text, question, why, state, suggested_person "
            "FROM cmap.open_question q WHERE department = %s "
            f"AND state IN ('open', 'asked') AND {shown_sql} "
            "ORDER BY asked_at NULLS FIRST LIMIT %s",
            [function["name"], *shown_params, FUNCTION_SECTION_CAP],
        ).fetchall()
        contradictions = conn.execute(
            "SELECT ct.id::text, ct.kind, ct.status, ct.summary, sa.title, sb.title, "
            "sa.id::text, sb.id::text "
            "FROM cmap.contradiction ct "
            "JOIN cmap.relation ra ON ra.id = ct.relation_a "
            "JOIN cmap.relation rb ON rb.id = ct.relation_b "
            "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
            "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
            f"JOIN cmap.source sa ON sa.id = ca.source_id AND {vis_a_sql} "
            f"JOIN cmap.source sb ON sb.id = cb.source_id AND {vis_b_sql} "
            "WHERE ct.status = 'open' AND ct.kind = ANY(%s) AND EXISTS ("
            "  SELECT 1 FROM cmap.relation r "
            "  JOIN cmap.mention m ON m.id IN (r.from_mention_id, r.to_mention_id) "
            "  JOIN cmap.entity_function ef ON ef.entity_id = m.entity_id "
            "  WHERE r.id IN (ct.relation_a, ct.relation_b) AND ef.function_id = %s"
            ") LIMIT %s",
            [
                *vis_a_params,
                *vis_b_params,
                list(CONFLICT_KINDS),
                function["id"],
                FUNCTION_SECTION_CAP,
            ],
        ).fetchall()
    return {
        "function": function,
        "answer_map_mode": get_settings().brain_answer_map_mode,
        "report": report,
        "sub_topics": sub_topics,
        "processes": processes,
        "people": people,
        "gaps": [
            {
                "id": str(item[0]),
                "question": str(item[1]),
                "why": str(item[2]),
                "state": str(item[3]),
                "suggested_person": item[4],
            }
            for item in gaps
        ],
        "contradictions": [
            {
                "id": str(item[0]),
                "kind": str(item[1]),
                "status": str(item[2]),
                "summary": str(item[3]),
                "source_a_title": str(item[4]),
                "source_b_title": str(item[5]),
                "source_a_id": item[6],
                "source_b_id": item[7],
            }
            for item in contradictions
        ],
    }


@router.get("/communities")
def list_communities(
    user: Annotated[User, Depends(current_user)],
    level: int = Query(default=1, ge=0, le=2),
) -> dict[str, Any]:
    """Cards for one level of the current map: title, summary, finding count."""
    report_sql, report_params = _report_visible_sql(user.employee_id)
    with get_pool().connection() as conn:
        version = _current_version(conn)
        if version is None:
            return {"communities": [], "graph_version": None}
        rows = conn.execute(
            "SELECT id, level, parent_id, title, report_md, findings, "
            "cardinality(entity_ids) FROM cmap.community r "
            # A new topic not written yet is no card (#3070).
            "WHERE level = %s AND graph_version = %s "
            f"AND (level <> 0 OR report_md IS NOT NULL) AND {report_sql}",
            (level, version, *report_params),
        ).fetchall()
    cards: list[dict[str, Any]] = []
    for row in rows:
        _, summary = _split_report_md(str(row[4] or ""))
        cards.append(
            {
                "id": str(row[0]),
                "level": int(row[1]),
                "parent_id": str(row[2]) if row[2] else None,
                "title": str(row[3] or "Untitled area"),
                "summary": summary,
                "finding_count": len(_findings(row[5])),
                "entity_count": int(row[6] or 0),
                "translations": translations_for("community", str(row[0])),
            }
        )
    cards.sort(
        key=lambda card: (-card["finding_count"], -card["entity_count"], card["title"])
    )
    return {"communities": cards, "graph_version": version}


@router.get("/communities/{community_id}")
def get_community(
    community_id: str,
    user: Annotated[User, Depends(current_user)],
) -> dict[str, Any]:
    """One community: report, findings with source chips, and its graph."""
    key = _uuid(community_id, "community")
    report_sql, report_params = _report_visible_sql(user.employee_id)
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT id, level, parent_id, title, report_md, findings, entity_ids, "
            "graph_version, rewrite_sources IS NOT NULL "
            f"FROM cmap.community r WHERE id = %s AND {report_sql}",
            (key, *report_params),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="community not found")
        _, summary = _split_report_md(str(row[4] or ""))
        findings = _with_sources(conn, _findings(row[5]), user.employee_id)
        entity_ids = [str(item) for item in (row[6] or [])]
        graph = _community_graph(conn, entity_ids, user.employee_id)
        children = conn.execute(
            "SELECT id, title FROM cmap.community r WHERE parent_id = %s "
            f"AND report_md IS NOT NULL AND {report_sql} ORDER BY title",
            (key, *report_params),
        ).fetchall()
    return {
        "id": str(row[0]),
        "level": int(row[1]),
        "parent_id": str(row[2]) if row[2] else None,
        "title": str(row[3] or "Untitled area"),
        "summary": summary,
        "report_md": str(row[4] or ""),
        "rewriting": bool(row[8]),
        "findings": findings,
        "graph": graph,
        "graph_version": int(row[7]),
        "children": [
            {"id": str(item[0]), "title": str(item[1] or "")} for item in children
        ],
        "translations": translations_for("community", key),
    }


@router.get("/contradictions")
def list_contradictions(
    user: Annotated[User, Depends(current_user)],
    timeline: bool | None = None,
) -> dict[str, Any]:
    """Contradictions between documents the reader may open, with both quotes."""
    with get_pool().connection() as conn:
        rows = list_rows(conn, employee_id=user.employee_id, timeline=timeline)
    return {"contradictions": rows}


def _entity_relations_query(entity_id: str, employee_id: str | None) -> tuple[str, list[Any]]:
    """Bounded, visibility-checked neighbours for one entity (#2289).

    Applies ``source_visible_sql`` before counting or ranking so hidden
    documents never affect totals, ordering or shown quotes. Uses a single
    grouped pass (no self-join) and keeps ``r.id`` last in tie breaks.
    """
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rel_sql, rel_params = relation_ids_touching(entity_id)
    sql = (
        f"WITH touched AS ({rel_sql}), "
        "visible_rels AS ("
        "  SELECT r.id, r.rel_type, "
        "    CASE WHEN fm.entity_id = %s::uuid THEN tm.entity_id ELSE fm.entity_id END AS other_id, "
        "    CASE WHEN fm.entity_id = %s::uuid THEN 'out' ELSE 'in' END AS direction, "
        "    ch.source_id, s.title AS source_title "
        "  FROM touched "
        "  JOIN cmap.relation r ON r.id = touched.id "
        "  JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "  JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "  JOIN cmap.chunk ch ON ch.id = r.chunk_id "
        "  JOIN cmap.source s ON s.id = ch.source_id "
        "  WHERE fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
        f"  AND r.retracted_at IS NULL AND {vis_sql}"
        "), "
        "per_neighbour AS ("
        "  SELECT rel_type, other_id, direction, "
        "    count(DISTINCT source_id) AS doc_count, "
        "    min(source_title) AS first_title, "
        "    min(id::text) AS first_id, "
        "    (array_agg(id ORDER BY source_title, id))[1:%s] AS kept_rel_ids "
        "  FROM visible_rels "
        "  GROUP BY rel_type, other_id, direction"
        "), "
        "ranked_neighbours AS ("
        "  SELECT rel_type, other_id, direction, kept_rel_ids, "
        "    count(*) OVER (PARTITION BY rel_type) AS total_neighbours, "
        "    row_number() OVER ("
        "      PARTITION BY rel_type "
        "      ORDER BY doc_count DESC, first_title, first_id, other_id, direction"
        "    ) AS neighbour_rank "
        "  FROM per_neighbour"
        "), "
        "kept_rels AS ("
        "  SELECT rel_type, other_id, direction, total_neighbours, neighbour_rank, "
        "    unnest(kept_rel_ids) AS rel_id "
        "  FROM ranked_neighbours "
        "  WHERE neighbour_rank <= %s"
        ") "
        "SELECT r.rel_type, kr.other_id, kr.direction, r.quote, r.chunk_id, "
        "  ch.source_id, s.title AS source_title, r.stance, r.description, kr.total_neighbours "
        "FROM kept_rels kr "
        "JOIN cmap.relation r ON r.id = kr.rel_id "
        "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
        "JOIN cmap.source s ON s.id = ch.source_id "
        "ORDER BY r.rel_type, kr.neighbour_rank, s.title, r.id"
    )
    params = [
        *rel_params,
        entity_id,
        entity_id,
        *vis_params,
        MAX_QUOTES_PER_NEIGHBOUR,
        MAX_NEIGHBOURS_PER_REL_TYPE,
    ]
    return sql, params


@router.get("/entities/{entity_id}")
def get_entity(
    entity_id: str,
    user: Annotated[User, Depends(current_user)],
) -> dict[str, Any]:
    """One entity: name, type, aliases, sources and quoted neighbours."""
    key = _uuid(entity_id, "entity")
    vis_sql, vis_params = source_visible_sql("s", user.employee_id)
    alias_sql, alias_params = alias_visible_sql("a", user.employee_id)
    rel_sql, rel_params = _entity_relations_query(key, user.employee_id)
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT id, entity_type, canonical_name, description, mention_count, "
            "source_count FROM cmap.entity WHERE id = %s",
            (key,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="entity not found")
        has_visible_backing = conn.execute(
            "SELECT EXISTS ("
            "  SELECT 1 FROM cmap.mention m JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            f"  JOIN cmap.source s ON s.id = ch.source_id WHERE m.entity_id = %s AND {vis_sql}"
            ")",
            [key, *vis_params],
        ).fetchone()[0]
        if not has_visible_backing:
            raise HTTPException(status_code=404, detail="entity not found")
        described = bool(shown_descriptions(conn, [key], user.employee_id))
        aliases = [
            str(item[0])
            for item in conn.execute(
                "SELECT DISTINCT a.normalized_name FROM cmap.entity_alias a "
                "WHERE a.entity_id = %s AND a.source IS DISTINCT FROM 'directory_employee_identity' "
                f"AND {alias_sql} ORDER BY a.normalized_name",
                [key, *alias_params],
            ).fetchall()
        ]
        sources = conn.execute(
            "SELECT s.id, s.title, s.kind, count(*) FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            f"WHERE m.entity_id = %s AND {vis_sql} GROUP BY s.id, s.title, s.kind "
            "ORDER BY count(*) DESC, s.title",
            [key, *vis_params],
        ).fetchall()
        mentions = conn.execute(
            "SELECT m.id, m.quote, m.chunk_id, ch.source_id, s.title FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            f"WHERE m.entity_id = %s AND {vis_sql} ORDER BY s.title, ch.ordinal LIMIT 20",
            [key, *vis_params],
        ).fetchall()
        relations = conn.execute(rel_sql, rel_params).fetchall()
        other_ids = sorted({str(rel[1]) for rel in relations})
        others = (
            {
                str(item[0]): {"name": str(item[1]), "type": str(item[2])}
                for item in conn.execute(
                    "SELECT id, canonical_name, entity_type FROM cmap.entity "
                    "WHERE id = ANY(%s::uuid[])",
                    (other_ids,),
                ).fetchall()
            }
            if other_ids
            else {}
        )
        functions = item_assignments(conn, "entity_function", "entity_id", key)
        contradictions = entity_contradictions(
            conn, key, employee_id=user.employee_id
        )
    grouped: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    totals: dict[str, int] = {}
    for (
        rel_type,
        other_id,
        direction,
        quote,
        chunk_id,
        source_id,
        title,
        stance,
        desc,
        total_neighbours,
    ) in relations:
        rel_key = str(rel_type)
        other = str(other_id)
        dir_str = str(direction)
        info = others.get(other, {"name": other, "type": ""})
        totals[rel_key] = int(total_neighbours)
        bucket = grouped.setdefault(rel_key, {})
        neighbour = bucket.setdefault(
            (other, dir_str),
            {
                "entity_id": other,
                "name": info["name"],
                "type": info["type"],
                "direction": dir_str,
                "quotes": [],
            },
        )
        if len(neighbour["quotes"]) < MAX_QUOTES_PER_NEIGHBOUR:
            neighbour["quotes"].append(
                {
                    "quote": str(quote),
                    "chunk_id": str(chunk_id),
                    "source_id": str(source_id),
                    "source_title": str(title),
                    "stance": str(stance),
                    "description": str(desc),
                }
            )
    neighbours = {
        rel_type: list(bucket.values()) for rel_type, bucket in sorted(grouped.items())
    }
    neighbour_totals = {rel_type: totals[rel_type] for rel_type in neighbours}
    return {
        "id": str(row[0]),
        "type": str(row[1]),
        "canonical_name": str(row[2]),
        "description": str(row[3] or "") if described else "",
        "mention_count": int(row[4]),
        "source_count": int(row[5]),
        "aliases": aliases,
        "sources": [
            {
                "id": str(item[0]),
                "title": str(item[1]),
                "kind": str(item[2]),
                "mentions": int(item[3]),
            }
            for item in sources
        ],
        "mentions": [
            {
                "mention_id": str(item[0]),
                "quote": str(item[1]),
                "chunk_id": str(item[2]),
                "source_id": str(item[3]),
                "source_title": str(item[4]),
            }
            for item in mentions
        ],
        "neighbours": neighbours,
        "neighbour_totals": neighbour_totals,
        "functions": functions,
        "contradictions": contradictions,
        "translations": translations_for("entity", key) if described else {},
    }


@router.get("/sources/{source_id}/chunks")
def get_source_chunks(
    source_id: str,
    user: Annotated[User, Depends(current_user)],
) -> dict[str, Any]:
    """One source's metadata and its chunk text in reading order."""
    key = _uuid(source_id, "source")
    vis_sql, vis_params = source_visible_sql("s", user.employee_id)
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT s.id, s.kind, s.title, s.original_filename, s.bytes, s.department_hint, "
            "s.effective_date, s.date_origin, s.created_at, s.read_state, s.read_notes "
            f"FROM cmap.source s WHERE s.id = %s AND {vis_sql}",
            [key, *vis_params],
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="source not found")
        chunks = conn.execute(
            f"SELECT id, ordinal, locator, text, {PASSAGE_KIND_SQL} FROM cmap.chunk c "
            "WHERE source_id = %s ORDER BY ordinal",
            (key,),
        ).fetchall()
        functions = item_assignments(conn, "source_function", "source_id", key)
        messages = messages_of(conn, [key], user.employee_id).get(key)
    return {
        "source": {
            "id": str(row[0]),
            "kind": str(row[1]),
            "title": str(row[2]),
            "original_filename": row[3],
            "bytes": int(row[4]),
            "department_hint": row[5],
            "effective_date": row[6].isoformat() if row[6] else None,
            "date_origin": row[7],
            "created_at": row[8].isoformat() if row[8] else None,
            "read_state": str(row[9]),
            "read_notes": row[10] or {},
        },
        "chunks": [
            {
                "id": str(item[0]),
                "ordinal": int(item[1]),
                "locator": locator,
                "text": str(item[3]),
                "passage_kind": item[4],
            }
            for item, locator in zip(
                chunks,
                certain_locators([(c[2], str(c[3])) for c in chunks], messages),
                strict=True,
            )
        ],
        "functions": functions,
    }


def _entity_search_sql(vis_sql: str, alias_sql: str) -> str:
    """Entities whose name or alias contains a text; best 20 the user may see.

    #1920: names are matched first, then visibility is checked entity by entity
    in rank order. Asked the other way round, Postgres read every mention and
    timed out. The two name branches repeat the predicates of the partial
    indexes (sql/097, sql/098) so a one or two letter search can use them. A
    name found by an alias alone counts only when the user may see that alias
    (``alias_visible_sql`` for ``a``), also checked in rank order.
    """
    return (
        "WITH hit AS MATERIALIZED ("
        "  SELECT id FROM cmap.entity WHERE canonical_name <> '' "
        "  AND octet_length(canonical_name) <= 2000 AND canonical_name ILIKE %s"
        "  UNION SELECT id FROM cmap.entity "
        "  WHERE octet_length(canonical_name) > 2000 AND canonical_name ILIKE %s"
        "  UNION SELECT entity_id FROM cmap.entity_alias WHERE normalized_name ILIKE %s"
        "), ranked AS ("
        "  SELECT e.id, e.entity_type, e.canonical_name, e.source_count"
        "  FROM hit JOIN cmap.entity e ON e.id = hit.id"
        "  ORDER BY e.source_count DESC, e.canonical_name OFFSET 0"
        ") "
        "SELECT r.id, r.entity_type, r.canonical_name, r.source_count FROM ranked r "
        # A scalar subquery is never turned into a join, so it stops at 20.
        "WHERE (SELECT true FROM cmap.mention m JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        f"  JOIN cmap.source s ON s.id = ch.source_id WHERE m.entity_id = r.id AND {vis_sql} "
        "  LIMIT 1) "
        "AND (r.canonical_name ILIKE %s OR (SELECT true FROM cmap.entity_alias a "
        f"  WHERE a.entity_id = r.id AND a.normalized_name ILIKE %s AND {alias_sql} LIMIT 1)) "
        "ORDER BY r.source_count DESC, r.canonical_name LIMIT 20"
    )


@router.get("/search")
def search(
    user: Annotated[User, Depends(current_user)],
    q: str = Query(default="", max_length=200),
    scope: Literal["all", "entities"] = Query(default="all"),
) -> dict[str, Any]:
    """Entities (name or alias), sources (title) and communities (title)."""
    text = q.strip()
    if not text:
        return {"entities": [], "sources": [], "communities": []}
    contains = f"%{text}%"
    alias_sql, alias_params = alias_visible_sql("a", user.employee_id)
    vis_sql, vis_params = source_visible_sql("s", user.employee_id)
    report_sql, report_params = _report_visible_sql(user.employee_id)
    with get_pool().connection() as conn:
        entities = conn.execute(
            _entity_search_sql(vis_sql, alias_sql),
            [*[contains] * 3, *vis_params, *[contains] * 2, *alias_params],
        ).fetchall()
        sources: list[tuple[Any, ...]] = []
        communities: list[tuple[Any, ...]] = []
        if scope == "all":
            sources = conn.execute(
                f"SELECT s.id, s.kind, s.title FROM cmap.source s "
                f"WHERE s.title ILIKE %s AND {vis_sql} AND {TITLE_SHOWN_SQL} "
                "ORDER BY s.title LIMIT 20",
                [contains, *vis_params],
            ).fetchall()
            version = _current_version(conn)
            communities = conn.execute(
                "SELECT id, level, title FROM cmap.community r "
                "WHERE title ILIKE %s AND graph_version = %s "
                f"AND {report_sql} ORDER BY level DESC, title LIMIT 20",
                (contains, version if version is not None else -1, *report_params),
            ).fetchall()
    return {
        "entities": [
            {
                "id": str(r[0]),
                "type": str(r[1]),
                "name": str(r[2]),
                "source_count": int(r[3]),
            }
            for r in entities
        ],
        "sources": [
            {"id": str(r[0]), "kind": str(r[1]), "title": str(r[2])} for r in sources
        ],
        "communities": [
            {"id": str(r[0]), "level": int(r[1]), "title": str(r[2] or "")}
            for r in communities
        ],
    }


@router.post("/map/rebuild")
def rebuild_map(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Queue ``resolve``; the worker chains ``project`` then ``communities``.

    A manual rebuild is immediate: it wakes any debounced hold (issue #415), and
    its reports are written at once, not at night (#3070).
    """
    del user
    if get_settings().brain_legacy_graphrag_frozen:
        return {"queued": False, "detail": "Company Map rebuilding is paused"}
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'resolve', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'resolve' "
            "AND state IN ('queued','running') "
            "AND payload->>'mode' IS DISTINCT FROM 'count_repairs') RETURNING id"
        ).fetchone()
        conn.execute(
            "UPDATE cmap.job SET run_after = now() "
            "WHERE kind = 'resolve' AND state = 'queued' "
            "AND payload->>'mode' IS DISTINCT FROM 'count_repairs'"
        )
        # Whichever run is waiting or going carries the request to the projection.
        conn.execute(
            "UPDATE cmap.job SET payload = payload || '{\"reports_now\": true}'::jsonb "
            "WHERE kind IN ('resolve', 'project') AND state IN ('queued', 'running') "
            "AND payload->>'mode' IS DISTINCT FROM 'count_repairs'"
        )
        conn.commit()
    if row is None:
        return {"queued": False, "detail": "a rebuild is already queued or running"}
    return {"queued": True, "job_id": str(row[0])}
