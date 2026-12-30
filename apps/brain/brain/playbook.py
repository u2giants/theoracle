"""How a job works here (#520 I6): one page per role or person.

Built from the stored map and its graph when somebody opens it, so nothing has
to be kept in step. No model writes any of it: every line names
the sources it comes from, and a line whose sources the reader may not see is
left out.
"""

from __future__ import annotations

import logging
from typing import Any

from redis.exceptions import RedisError

from brain.flow_understanding import is_stale, load_main_flows
from brain.gaps import load_gaps
from brain.graph.project import ProjectionError
from brain.graph.query import linked_things
from brain.insights import _step_before, load_insights
from brain.visibility import shown_descriptions, source_visible_sql

logger = logging.getLogger(__name__)

JOB_TYPES = ("Role", "Person")
# What a linked thing means to somebody who does this job.
SECTIONS = {
    "System": "systems",
    "Document": "documents",
    "Rule": "rules",
    "Exception": "exceptions",
    "Issue": "problems",
}
LINKS = ("OWNS", "USES", "APPLIES_TO", "EXCEPT_WHEN", "BLOCKED_BY", "CAUSES", "DEPENDS_ON")
MAX_ITEMS = 25


def _visible_ids(conn: Any, ids: set[str], employee_id: str | None) -> set[str]:
    """As on the entity page, require at least one readable mention."""
    if not ids:
        return set()
    vis_sql, params = source_visible_sql("src", employee_id)
    return {
        row[0] for row in conn.execute(
            "SELECT e.id::text FROM cmap.entity e WHERE e.id = ANY(%s::uuid[]) AND EXISTS ("
            "SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
            f"JOIN cmap.source src ON src.id = c.source_id WHERE m.entity_id = e.id AND {vis_sql})",
            [sorted(ids), *params],
        ).fetchall()
    }


def _job(conn: Any, entity_id: str, employee_id: str | None) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id::text, canonical_name, entity_type, COALESCE(description, '') "
        "FROM cmap.entity WHERE id = %s AND entity_type = ANY(%s)",
        (entity_id, list(JOB_TYPES)),
    ).fetchone()
    if row is None:
        return None
    # A person does what their role does; a role is done by its people.
    other, mine = (
        ("role_entity_id", "person_entity_id")
        if row[2] == "Person"
        else ("person_entity_id", "role_entity_id")
    )
    linked = conn.execute(
        f"SELECT e.id::text, e.canonical_name FROM cmap.person_role_map m "
        f"JOIN cmap.entity e ON e.id = m.{other} WHERE m.{mine} = %s ORDER BY 2",
        (entity_id,),
    ).fetchall()
    visible = _visible_ids(conn, {row[0], *(r[0] for r in linked)}, employee_id)
    if row[0] not in visible:
        return None
    shown = shown_descriptions(conn, [row[0]], employee_id)
    return {
        "id": row[0], "name": row[1], "type": row[2],
        "description": row[3] if shown else "",
        "linked": [{"id": r[0], "name": r[1]} for r in linked if r[0] in visible],
    }


def _name(step: dict[str, Any] | None) -> str:
    """Who does a neighbouring step; '' when there is none."""
    if step is None:
        return ""
    return step["performer"]["name"] if step["performer"] else "somebody not known yet"


def _part_in(flow: dict[str, Any], me: set[str]) -> dict[str, Any] | None:
    """This job's steps in one process, with who comes before and after."""
    steps = flow["steps"]
    mine = [i for i, s in enumerate(steps) if s["performer"] and s["performer"]["id"] in me]
    if not mine:
        return None

    def is_me(step: dict[str, Any]) -> bool:
        return bool(step["performer"]) and step["performer"]["id"] in me

    # Derive both directions from the same edges, including alternative outcomes.
    by_number = {s["n"]: s for s in steps}
    previous = {}
    following: dict[int, list[dict[str, Any]]] = {}
    for i, step in enumerate(steps[1:], start=1):
        parent = _step_before(steps, i)
        if parent["ends_process"] or (not step["branch_of"] and parent["n"] + 1 != step["n"]):
            continue
        previous[step["n"]] = parent
        following.setdefault(parent["n"], []).append(step)

    parts = []
    for i in mine:
        step = steps[i]
        before = previous.get(step["n"])
        destinations = []
        for after in following.get(step["n"], []):
            if is_me(after):
                continue
            destination = _name(after)
            if after["branch_of"] == step["n"]:
                destination += f" (if {after['branch_label'] or 'this branch is taken'})"
            destinations.append(destination)
        name = step["name"]
        if step["branch_label"]:
            decision = by_number.get(step["branch_of"], {}).get("decision")
            question = f"{decision} " if decision else ""
            name = f"{question}If {step['branch_label']}: {name}"
        elif step["branch_of"]:
            name = f"After decision {step['branch_of']}: {name}"
        parts.append(
            {
                **{k: step[k] for k in ("n", "input", "output", "decision", "sources")},
                "name": name,
                "branch_of": step["branch_of"], "branch_label": step["branch_label"],
                "system": step["system"]["name"] if step["system"] else "",
                "from": "" if before is None or is_me(before) else _name(before),
                "to": "; ".join(destinations),
            }
        )
    newest = max((s["last_confirmed"] for s in steps), default="")
    return {
        "id": flow["id"], "title": flow["title"], "trigger": flow["trigger"],
        "outcome": flow["outcome"], "steps": parts,
        "may_be_out_of_date": is_stale(newest),
    }


def _linked_things(
    conn: Any, links: list[dict[str, Any]], employee_id: str | None
) -> dict[str, list[dict[str, Any]]]:
    """Rules, systems, exceptions and problems tied to the job or its processes.

    The links come from the graph: joining them live took over a minute for a
    busy job. The sources are checked live, so a withdrawn one never shows.
    """
    vis_sql, vis_params = source_visible_sql("src", employee_id)
    sources = {
        r[0]: {"id": r[1], "title": r[2], "kind": r[3], "origin": r[4]}
        for r in conn.execute(
            "SELECT c.id::text, src.id::text, src.title, src.kind, src.origin FROM cmap.chunk c "
            f"JOIN cmap.source src ON src.id = c.source_id AND {vis_sql} "
            "WHERE c.id = ANY(%s::uuid[])",
            [*vis_params, sorted({chunk for link in links for chunk in link["chunk_ids"]})],
        ).fetchall()
    }
    things: dict[str, dict[str, Any]] = {}
    for link in links:
        thing = things.setdefault(link["id"], {**link, "sources": {}})
        thing["sources"].update(
            {sources[c]["id"]: sources[c] for c in link["chunk_ids"] if c in sources}
        )
    out: dict[str, list[dict[str, Any]]] = {section: [] for section in SECTIONS.values()}
    for thing in sorted(things.values(), key=lambda t: (-len(t["sources"]), t["name"])):
        section = out[SECTIONS[thing["type"]]]
        if thing["sources"] and len(section) < MAX_ITEMS:
            section.append(
                {
                    "id": thing["id"], "name": thing["name"],
                    "description": thing["description"],
                    "sources": list(thing["sources"].values()),
                }
            )
    return out


def build_playbook(
    conn: Any, entity_id: str, employee_id: str | None = None
) -> dict[str, Any] | None:
    """Everything known about one job; ``None`` when it is no role or person."""
    job = _job(conn, entity_id, employee_id)
    if job is None:
        return None
    # A person's page covers their role; a role's page is not about its people.
    me = {job["id"], *([r["id"] for r in job["linked"]] if job["type"] == "Person" else [])}
    flows = load_main_flows(conn, employee_id, performers=sorted(me))
    performers = {s["performer"]["id"] for f in flows for s in f["steps"] if s["performer"]}
    visible = _visible_ids(conn, performers - me, employee_id) | me
    for flow in flows:
        for step in flow["steps"]:
            if step["performer"] and step["performer"]["id"] not in visible:
                step["performer"] = None
    parts = {f["id"]: p for f in flows if (p := _part_in(f, me))}
    processes = [f["process_entity_id"] for f in flows if f["id"] in parts]
    try:
        links = linked_things([*me, *processes], list(LINKS), list(SECTIONS))
        links_missing = False
    except (ProjectionError, RedisError, OSError) as exc:
        # The steps are what people open the page for; the page says what is missing.
        logger.warning("job page without its links, graph unavailable: %s", exc)
        links, links_missing = [], True
    names = {job["name"], *(r["name"] for r in job["linked"] if job["type"] == "Person")}
    return {
        "job": job,
        "processes": list(parts.values()),
        "links_missing": links_missing,
        **_linked_things(conn, links, employee_id),
        "weak_points": [
            {k: i[k] for k in ("id", "title", "detail", "sources")}
            for i in load_insights(conn, employee_id)
            if any(f["id"] in parts for f in i["flows"])
        ],
        "unknowns": [
            {k: g[k] for k in ("id", "question", "why")}
            for g in load_gaps(conn, employee_id)
            if g["flow_id"] in parts or g["target_role"] in names
        ],
    }


def list_jobs(conn: Any, employee_id: str | None = None) -> list[dict[str, Any]]:
    """Every role and person who does a step of a repeated process."""
    jobs: dict[str, dict[str, Any]] = {}
    for flow in load_main_flows(conn, employee_id):
        for performer in {
            s["performer"]["id"]: s["performer"] for s in flow["steps"] if s["performer"]
        }.values():
            if performer["type"] in JOB_TYPES:
                jobs.setdefault(performer["id"], {**performer, "processes": 0})["processes"] += 1
    visible = _visible_ids(conn, set(jobs), employee_id)
    return sorted((jobs[key] for key in visible), key=lambda j: (-j["processes"], j["name"]))
