"""Bottlenecks, single points of failure and company patterns (#520 I1, I2).

``refresh_insights`` counts six kinds from the processes the company repeats
(``load_main_flows``) and the evidence behind their steps. No model takes part,
so every line can be recounted by hand from the steps it names.

``refresh_patterns`` finds one problem that several departments describe under
different names. Counting cannot see that, so one bounded model call groups the
most-reported issues; code then drops every group that does not span three
departments with three differently named issues.

The score says how much of the company an insight touches first (10 a process,
or a department for a pattern) and how well it is attested second (1 a source,
50 at most). It orders the list and means nothing else.

Only sources every employee may read are used: the page is for everyone.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.flow_understanding import load_main_flows
from brain.graph.version import current_graph_version
from brain.llm import message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.visibility import (
    shown_descriptions,
    source_visible_sql,
    visible_names,
    written_from_visible_sql,
)

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "company_patterns.md"
MAX_ISSUES = 250
MAX_PATTERNS = 15
MIN_PATTERN_FUNCTIONS = 3
# One person seen once proves nothing about anyone else.
MIN_KEY_PERSON_STEPS = 3
MIN_STEP_SOURCES = 2
MIN_SYSTEM_FLOWS = 3
MIN_APPROVER_FLOWS = 2
MIN_HANDOFF_ISSUES = 2
MIN_TRIBAL_STEPS = 3
# ClickUp Docs, rule files and uploaded notes are stored as text; so are these data feeds.
DOCUMENT_KINDS = ("pdf", "docx", "pptx", "xlsx", "text")
FEED_ORIGINS = ("clickup_activity", "order_history", "designflow_licensing")

COUNTED_KINDS = (
    "key_person", "approval_chokepoint", "system_dependence",
    "handoff_hot_spot", "undocumented_practice", "policy_practice_gap",
)


class InsightError(RuntimeError):
    """Raised when the pattern reply cannot be used."""


@dataclass
class Insight:
    kind: str
    subject: str
    title: str
    detail: str
    breadth: int
    sources: set[str]
    flows: dict[str, dict[str, Any]] = field(default_factory=dict)
    entities: set[str] = field(default_factory=set)
    functions: set[str] = field(default_factory=set)
    members: list[dict[str, str]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.subject}"

    @property
    def score(self) -> float:
        return 10.0 * self.breadth + min(len(self.sources), 50)

    def add_step(self, flow: dict[str, Any], step: dict[str, Any]) -> None:
        entry = self.flows.setdefault(
            flow["id"], {"id": flow["id"], "title": flow["title"], "steps": []}
        )
        entry["steps"].append(step["n"])
        self.sources |= {s["id"] for s in step["sources"]}
        if flow["function"]:
            self.functions.add(flow["function"]["id"])


def _plural(n: int, word: str) -> str:
    many = word + ("es" if word.endswith("s") else "s")
    return f"{n} {word if n == 1 else many}"


# ------------------------------------------------------- facts behind steps


@dataclass
class StepFacts:
    """Who was seen doing a step, and the step entities it was built from."""

    people: dict[str, str] = field(default_factory=dict)
    step_entities: set[str] = field(default_factory=set)
    unnamed: set[str] = field(default_factory=set)  # seen doing it only where not all may read


def _step_facts(conn: Any, flows: list[dict[str, Any]]) -> dict[tuple[str, int], StepFacts]:
    evidence: dict[str, list[tuple[str, int]]] = defaultdict(list)
    out: dict[tuple[str, int], StepFacts] = {}
    for flow in flows:
        for step in flow["steps"]:
            at = (flow["id"], step["n"])
            out[at] = StepFacts()
            for evidence_id in step["evidence_ids"]:
                evidence[evidence_id].append(at)
    if not evidence:
        return out
    ids = sorted(evidence)
    vis_sql, vis_params = source_visible_sql("src", unchecked_files=True)
    rows = conn.execute(
        "SELECT r.id::text, r.rel_type, fe.id::text, fe.canonical_name, fe.entity_type, "
        "       te.id::text, te.entity_type "
        "FROM cmap.relation r "
        "JOIN cmap.chunk c ON c.id = r.chunk_id "
        f"JOIN cmap.source src ON src.id = c.source_id AND {vis_sql} "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.entity fe ON fe.id = fm.entity_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "JOIN cmap.entity te ON te.id = tm.entity_id "
        "WHERE r.id = ANY(%s::uuid[]) AND r.retracted_at IS NULL "
        "UNION ALL SELECT m.id::text, '', e.id::text, e.canonical_name, e.entity_type, "
        "       NULL, NULL "
        "FROM cmap.mention m JOIN cmap.entity e ON e.id = m.entity_id "
        "WHERE m.id = ANY(%s::uuid[]) AND e.entity_type = 'Step'",
        [*vis_params, ids, ids],
    ).fetchall()
    for evidence_id, rel, from_id, from_name, from_type, to_id, to_type in rows:
        for at in evidence[evidence_id]:
            facts = out[at]
            if rel == "PERFORMS" and from_type == "Person":
                facts.people[from_id] = str(from_name)
            if from_type == "Step":
                facts.step_entities.add(from_id)
            if to_type == "Step":
                facts.step_entities.add(to_id)
    for flow in flows:
        for step in flow["steps"]:
            who = step["performer"]
            if who and who["type"] == "Person":
                out[(flow["id"], step["n"])].people[who["id"]] = who["name"]
    # Somebody seen doing the step anywhere else counts too, even in a source not
    # everyone may read: their name is never shown, but the work has a second person.
    doing: dict[str, list[StepFacts]] = defaultdict(list)
    for facts in out.values():
        for entity_id in facts.step_entities:
            doing[entity_id].append(facts)
    for step_id, person_id, name, open_to_all in conn.execute(
        f"SELECT tm.entity_id::text, pe.id::text, pe.canonical_name, bool_or({vis_sql}) "
        "FROM cmap.mention tm "
        "JOIN cmap.relation r ON r.to_mention_id = tm.id AND r.rel_type = 'PERFORMS' "
        " AND r.retracted_at IS NULL "
        "JOIN cmap.mention pm ON pm.id = r.from_mention_id "
        "JOIN cmap.entity pe ON pe.id = pm.entity_id AND pe.entity_type = 'Person' "
        "JOIN cmap.chunk c ON c.id = r.chunk_id JOIN cmap.source src ON src.id = c.source_id "
        "WHERE tm.entity_id = ANY(%s::uuid[]) GROUP BY 1, 2, 3",
        [*vis_params, sorted(doing)],
    ).fetchall():
        for facts in doing[step_id]:
            if not open_to_all and person_id not in facts.people:
                facts.unnamed.add(person_id)
            facts.people[person_id] = str(name)
    return out


def _step_problems(conn: Any, step_entities: set[str]) -> dict[str, set[str]]:
    """Step entity → sources that say it was blocked or caused a problem."""
    out: dict[str, set[str]] = defaultdict(set)
    if not step_entities:
        return out
    vis_sql, vis_params = source_visible_sql("src", unchecked_files=True)
    ids = sorted(step_entities)
    for entity_id, source_id in conn.execute(
        "SELECT m.entity_id::text, c.source_id::text FROM cmap.mention m "
        "JOIN cmap.relation r ON r.from_mention_id = m.id "
        " AND r.rel_type IN ('BLOCKED_BY', 'CAUSES') "
        " AND r.retracted_at IS NULL AND r.superseded_by_relation_id IS NULL "
        "JOIN cmap.chunk c ON c.id = r.chunk_id "
        f"JOIN cmap.source src ON src.id = c.source_id AND {vis_sql} "
        "WHERE m.entity_id = ANY(%s::uuid[])",
        [*vis_params, ids],
    ).fetchall():
        out[entity_id].add(source_id)
    return out


# ------------------------------------------------------------ counted kinds


def _key_people(
    flows: list[dict[str, Any]], facts: dict[tuple[str, int], StepFacts]
) -> Iterable[Insight]:
    found: dict[str, Insight] = {}
    for flow in flows:
        for step in flow["steps"]:
            seen = facts[(flow["id"], step["n"])]
            people = seen.people
            if len(people) != 1 or seen.unnamed or len(step["sources"]) < MIN_STEP_SOURCES:
                continue
            ((person_id, name),) = people.items()
            insight = found.setdefault(
                person_id, Insight("key_person", person_id, name, "", 0, set(), entities={person_id})
            )
            insight.add_step(flow, step)
    for insight in found.values():
        steps = sum(len(f["steps"]) for f in insight.flows.values())
        if steps < MIN_KEY_PERSON_STEPS:
            continue
        insight.breadth = len(insight.flows)
        insight.detail = (
            f"{_plural(steps, 'step')} in {_plural(insight.breadth, 'process')} "
            f"were only ever seen done by {insight.title}. No source shows anybody else doing them."
        )
        insight.title = f"Work depends on one person: {insight.title}"
        yield insight


def _approvers(
    flows: list[dict[str, Any]],
    facts: dict[tuple[str, int], StepFacts],
    problems: dict[str, set[str]],
) -> Iterable[Insight]:
    found: dict[str, Insight] = {}
    blocked: dict[str, set[str]] = defaultdict(set)
    for flow in flows:
        for step in flow["steps"]:
            who = step["performer"]
            if not step["decision"] or not who:
                continue
            insight = found.setdefault(
                who["id"],
                Insight("approval_chokepoint", who["id"], who["name"], "", 0, set(),
                        entities={who["id"]}),
            )
            insight.add_step(flow, step)
            for entity_id in facts[(flow["id"], step["n"])].step_entities:
                blocked[who["id"]] |= problems.get(entity_id, set())
    for who_id, insight in found.items():
        if len(insight.flows) < MIN_APPROVER_FLOWS:
            continue
        insight.breadth = len(insight.flows)
        insight.sources |= blocked[who_id]
        insight.detail = (
            f"{_plural(insight.breadth, 'process')} wait for a decision by {insight.title}."
        )
        if blocked[who_id]:
            insight.detail += (
                f" {_plural(len(blocked[who_id]), 'source')} report these decisions being "
                "blocked or causing a problem."
            )
        insight.title = f"Many processes wait for one decider: {insight.title}"
        yield insight


def _systems(conn: Any, flows: list[dict[str, Any]]) -> Iterable[Insight]:
    found: dict[str, Insight] = {}
    for flow in flows:
        for step in flow["steps"]:
            system = step["system"]
            if system:
                insight = found.setdefault(
                    system["id"],
                    Insight("system_dependence", system["id"], system["name"], "", 0, set(),
                            entities={system["id"]}),
                )
                insight.add_step(flow, step)
    wide = {k: v for k, v in found.items() if len(v.flows) >= MIN_SYSTEM_FLOWS}
    owned = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT tm.entity_id::text FROM cmap.mention tm "
            "JOIN cmap.relation r ON r.to_mention_id = tm.id AND r.rel_type = 'OWNS' "
            " AND r.retracted_at IS NULL WHERE tm.entity_id = ANY(%s::uuid[])",
            (sorted(wide),),
        ).fetchall()
    }
    for system_id, insight in wide.items():
        if system_id in owned:
            continue
        insight.breadth = len(insight.flows)
        insight.detail = (
            f"{_plural(insight.breadth, 'process')} need {insight.title}, and no source says who "
            "is responsible for it."
        )
        insight.title = f"Widely used system with no known owner: {insight.title}"
        yield insight


def _step_before(steps: list[dict[str, Any]], at: int) -> dict[str, Any]:
    """The step that hands over to this one: on a branch, never one from another branch."""
    step = steps[at]
    if not step["branch_of"]:
        return steps[at - 1]
    branch = (step["branch_of"], step["branch_label"])
    for earlier in reversed(steps[:at]):
        if (earlier["branch_of"], earlier["branch_label"]) == branch:
            return earlier
    return next((s for s in steps if s["n"] == step["branch_of"]), steps[at - 1])


def _handoffs(
    flows: list[dict[str, Any]],
    facts: dict[tuple[str, int], StepFacts],
    problems: dict[str, set[str]],
) -> Iterable[Insight]:
    found: dict[tuple[str, str], Insight] = {}
    reports: dict[tuple[str, str], set[str]] = defaultdict(set)
    for flow in flows:
        for at, right in enumerate(flow["steps"][1:], start=1):
            left = _step_before(flow["steps"], at)
            giver, taker = left["performer"], right["performer"]
            if left["ends_process"] or not giver or not taker or giver["id"] == taker["id"]:
                continue
            pair = (giver["id"], taker["id"])
            insight = found.setdefault(
                pair,
                Insight(
                    "handoff_hot_spot", f"{pair[0]}>{pair[1]}",
                    f"Hand-off that often goes wrong: {giver['name']} to {taker['name']}",
                    "", 0, set(), entities=set(pair),
                ),
            )
            insight.add_step(flow, left)
            insight.add_step(flow, right)
            for step in (left, right):
                for entity_id in facts[(flow["id"], step["n"])].step_entities:
                    reports[pair] |= problems.get(entity_id, set())
    for pair, insight in found.items():
        if len(reports[pair]) < MIN_HANDOFF_ISSUES:
            continue
        for entry in insight.flows.values():
            entry["steps"] = sorted(set(entry["steps"]))
        insight.breadth = len(insight.flows)
        insight.sources |= reports[pair]
        insight.detail = (
            f"{_plural(len(reports[pair]), 'source')} report a problem at this hand-off, "
            f"which happens in {_plural(insight.breadth, 'process')}."
        )
        yield insight


def _undocumented(conn: Any, flows: list[dict[str, Any]]) -> Iterable[Insight]:
    ids = sorted({s["id"] for f in flows for step in f["steps"] for s in step["sources"]})
    documents = {
        r[0]
        for r in conn.execute(
            "SELECT id::text FROM cmap.source WHERE id = ANY(%s::uuid[]) "
            "AND kind = ANY(%s) AND NOT COALESCE(origin, '') = ANY(%s)",
            (ids, list(DOCUMENT_KINDS), list(FEED_ORIGINS)),
        ).fetchall()
    }
    for flow in flows:
        spoken = [
            s for s in flow["steps"] if not documents & {src["id"] for src in s["sources"]}
        ]
        if len(spoken) < MIN_TRIBAL_STEPS:
            continue
        insight = Insight(
            "undocumented_practice", flow["id"], f"Written down nowhere: {flow['title']}", "",
            1, set(), entities={flow["process_entity_id"]},
        )
        for step in spoken:
            insight.add_step(flow, step)
        if len(insight.sources) < MIN_STEP_SOURCES:
            continue
        insight.detail = (
            f"{len(spoken)} of {_plural(len(flow['steps']), 'step')} are known only from "
            "conversations. No document describes them, so they live in people's heads."
        )
        yield insight


def open_contradictions(conn: Any, kinds: tuple[str, ...]) -> list[tuple[Any, ...]]:
    """(id, kind, summary, source a, source b, function ids) both sides readable by all."""
    vis_a, params_a = source_visible_sql("sa", unchecked_files=True)
    vis_b, params_b = source_visible_sql("sb", unchecked_files=True)
    return conn.execute(
        "SELECT k.id::text, k.kind, k.summary, sa.id::text, sb.id::text, "
        "  ARRAY(SELECT DISTINCT ef.function_id::text FROM cmap.mention m "
        "        JOIN cmap.entity_function ef ON ef.entity_id = m.entity_id "
        "        WHERE m.id IN (a.from_mention_id, a.to_mention_id) AND ef.weight >= 0.5) "
        "FROM cmap.contradiction k "
        "JOIN cmap.relation a ON a.id = k.relation_a AND a.retracted_at IS NULL "
        "JOIN cmap.relation b ON b.id = k.relation_b AND b.retracted_at IS NULL "
        "JOIN cmap.chunk ca ON ca.id = a.chunk_id "
        f"JOIN cmap.source sa ON sa.id = ca.source_id AND {vis_a} "
        "JOIN cmap.chunk cb ON cb.id = b.chunk_id "
        f"JOIN cmap.source sb ON sb.id = cb.source_id AND {vis_b} "
        "WHERE k.kind = ANY(%s) AND k.status = 'open' ORDER BY k.id",
        [*params_a, *params_b, list(kinds)],
    ).fetchall()


def _policy_gaps(conn: Any) -> Iterable[Insight]:
    rows = open_contradictions(conn, ("policy_vs_practice",))
    for contradiction_id, _, summary, source_a, source_b, function_ids in rows:
        yield Insight(
            "policy_practice_gap", contradiction_id,
            "People do not follow the written rule", str(summary or ""),
            max(len(function_ids), 1), {source_a, source_b}, functions=set(function_ids),
        )


# ------------------------------------------------------------------ storing


def _store(conn: Any, insights: list[Insight], kinds: tuple[str, ...]) -> int:
    """Write this recount; what it no longer finds is marked resolved."""
    version = current_graph_version(conn)
    for i in insights:
        conn.execute(
            "INSERT INTO cmap.insight (key, kind, title, detail, score, evidence, source_ids, "
            "entity_ids, function_ids, graph_version) VALUES (%s, %s, %s, %s, %s, %s, "
            "%s::uuid[], %s::uuid[], %s::uuid[], %s) ON CONFLICT (key) DO UPDATE SET "
            "title = EXCLUDED.title, detail = EXCLUDED.detail, score = EXCLUDED.score, "
            "evidence = EXCLUDED.evidence, source_ids = EXCLUDED.source_ids, "
            "entity_ids = EXCLUDED.entity_ids, function_ids = EXCLUDED.function_ids, "
            "graph_version = EXCLUDED.graph_version, last_seen_at = now(), resolved_at = NULL",
            (
                i.key, i.kind, i.title, i.detail, i.score,
                Json({"flows": list(i.flows.values()), "members": i.members}),
                sorted(i.sources), sorted(i.entities), sorted(i.functions), version,
            ),
        )
    # Pending checks hold the union of sightings since implementation. The
    # completed check replaces this temporary list with the measured counts.
    conn.execute(
        "UPDATE cmap.recommendation_check c SET measured = to_jsonb(ARRAY("
        "SELECT jsonb_array_elements_text(c.measured) UNION SELECT unnest(i.source_ids)::text)) "
        "FROM cmap.recommendation r JOIN cmap.insight i ON i.id = r.insight_id "
        "WHERE c.recommendation_id = r.id AND c.checked_at IS NULL "
        "AND i.kind = ANY(%s) AND NOT c.measured @> to_jsonb(i.source_ids)",
        (list(kinds),),
    )
    return conn.execute(
        "UPDATE cmap.insight SET resolved_at = now() WHERE kind = ANY(%s) "
        "AND resolved_at IS NULL AND NOT (key = ANY(%s))",
        (list(kinds), [i.key for i in insights]),
    ).rowcount


def refresh_insights() -> dict[str, int]:
    """Recount every kind that needs no model."""
    with get_pool().connection() as conn:
        flows = load_main_flows(conn, unchecked_files=True)
        facts = _step_facts(conn, flows)
        problems = _step_problems(conn, {e for f in facts.values() for e in f.step_entities})
        insights = [
            *_key_people(flows, facts),
            *_approvers(flows, facts, problems),
            *_systems(conn, flows),
            *_handoffs(flows, facts, problems),
            *_undocumented(conn, flows),
            *_policy_gaps(conn),
        ]
        resolved = _store(conn, insights, COUNTED_KINDS)
        conn.commit()
    stats = {kind: 0 for kind in COUNTED_KINDS}
    for insight in insights:
        stats[insight.kind] += 1
    return {**stats, "resolved": resolved}


# ----------------------------------------------------------------- patterns


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    return stage_chat(
        "process",
        messages,
        settings,
        model=stage_model(settings, "process"),
        temperature=0,
        max_tokens=6000,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=InsightError,
        label="company patterns",
        parse=_parse,
    )


def _parse(content: str) -> list[dict[str, Any]]:
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise InsightError("company patterns reply is not JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("patterns"), list):
        raise InsightError("company patterns reply has no list of patterns")
    return [p for p in payload["patterns"] if isinstance(p, dict)]


def _top_issues(conn: Any) -> list[dict[str, Any]]:
    """The most-reported issues with a clear home department and visible sources."""
    vis_sql, vis_params = source_visible_sql("src", unchecked_files=True)
    rows = conn.execute(
        "WITH top AS (SELECT e.id, e.canonical_name, COALESCE(e.description, '') AS about, "
        "    e.source_count FROM cmap.entity e WHERE e.entity_type = 'Issue' "
        "    AND e.source_count > 0 ORDER BY e.source_count DESC, e.id LIMIT %s) "
        "SELECT t.id::text, t.canonical_name, t.about, home.function_id::text, home.name, "
        "  ARRAY(SELECT DISTINCT c.source_id::text FROM cmap.mention m "
        "        JOIN cmap.chunk c ON c.id = m.chunk_id "
        f"        JOIN cmap.source src ON src.id = c.source_id AND {vis_sql} "
        "        WHERE m.entity_id = t.id LIMIT 50) "
        "FROM top t JOIN LATERAL ("
        "  SELECT ef.function_id, f.name FROM cmap.entity_function ef "
        "  JOIN cmap.function f ON f.id = ef.function_id AND f.active "
        "  WHERE ef.entity_id = t.id ORDER BY ef.weight DESC, f.key LIMIT 1) home ON true "
        "ORDER BY t.source_count DESC, t.id",
        [MAX_ISSUES, *vis_params],
    ).fetchall()
    shown = shown_descriptions(conn, [r[0] for r in rows])
    return [
        {"id": r[0], "name": str(r[1]), "about": str(r[2]) if r[0] in shown else "", "function_id": r[3],
         "function": str(r[4]), "sources": set(r[5])}
        for r in rows
        if r[5]
    ]


def build_patterns(
    replies: list[dict[str, Any]],
    issues: dict[str, dict[str, Any]],
    known: dict[str, set[str]],
) -> list[Insight]:
    """Keep only groups that hold: three departments, three differently named issues.

    ``known`` is each stored pattern's member ids. A new group sharing half its
    members with one keeps that identity, whatever the model called it this time.
    """
    used: set[str] = set()
    out: list[Insight] = []
    free = dict(known)
    for reply in replies[:MAX_PATTERNS]:
        members: dict[str, dict[str, Any]] = {}
        for key in reply.get("members") or []:
            issue = issues.get(str(key))
            if issue and issue["id"] not in used:
                members[issue["id"]] = issue
        title = str(reply.get("title") or "").strip()
        functions = {m["function_id"] for m in members.values()}
        names = {m["name"].casefold() for m in members.values()}
        if not title or min(len(functions), len(names)) < MIN_PATTERN_FUNCTIONS:
            continue
        used |= set(members)
        subject = next(
            (s for s, old in free.items() if 2 * len(old & set(members)) >= len(members)),
            # Never the name of another stored pattern.
            min(set(members) - set(known), default=min(members)),
        )
        free.pop(subject, None)
        out.append(
            Insight(
                "company_pattern", subject, title[:300],
                str(reply.get("why_same") or "").strip()[:800],
                len(functions),
                set().union(*(m["sources"] for m in members.values())),
                entities=set(members), functions=functions,
                members=[
                    {"id": m["id"], "name": m["name"], "function": m["function"]}
                    for m in members.values()
                ],
            )
        )
    return out


def refresh_patterns(settings: Settings | None = None) -> dict[str, int]:
    """Group the most-reported issues once; a failed call changes nothing."""
    cfg = settings or get_settings()
    if stage_model(cfg, "process") is None:
        raise InsightError("no model on the process seat (BRAIN_FRONTIER_MODEL)")
    with get_pool().connection() as conn:
        listed = _top_issues(conn)
        known = {
            str(key).split(":", 1)[1]: {str(e) for e in ids}
            for key, ids in conn.execute(
                "SELECT key, entity_ids::text[] FROM cmap.insight WHERE kind = 'company_pattern' "
                "ORDER BY resolved_at NULLS FIRST, last_seen_at DESC"
            ).fetchall()
        }
    issues = {f"i{n}": issue for n, issue in enumerate(listed, start=1)}
    patterns: list[Insight] = []
    if len({i["function_id"] for i in listed}) >= MIN_PATTERN_FUNCTIONS:
        lines = [
            {"id": key, "name": i["name"][:200], "in": i["function"],
             "from": len(i["sources"]), "about": i["about"][:200]}
            for key, i in issues.items()
        ]
        prompt = (
            PROMPT_PATH.read_text(encoding="utf-8")
            .replace("{{max_patterns}}", str(MAX_PATTERNS))
            .replace("{{issues_json}}", json.dumps(lines, ensure_ascii=False))
        )
        # No connection is held across the model call (#768).
        reply = message_content(_post_chat([{"role": "user", "content": prompt}], cfg))
        patterns = build_patterns(_parse(reply), issues, known)
    with get_pool().connection() as conn:
        resolved = _store(conn, patterns, ("company_pattern",))
        conn.commit()
    return {"issues": len(listed), "patterns": len(patterns), "resolved": resolved}


# ------------------------------------------------------------------ reading


def load_insights(
    conn: Any, employee_id: str | None = None, function_ids: list[str] | None = None
) -> list[dict[str, Any]]:
    """Current insights, widest first, each with the sources this employee may see."""
    shown_sql, shown_params = written_from_visible_sql("i", employee_id)
    rows = conn.execute(
        "SELECT i.id::text, i.kind, i.title, i.detail, i.score, i.evidence, "
        "i.first_seen_at, i.function_ids::text[], found.sources, i.entity_ids::text[] "
        "FROM cmap.insight i JOIN LATERAL (SELECT jsonb_agg(jsonb_build_object("
        "  'id', src.id, 'title', src.title, 'kind', src.kind, 'origin', src.origin) "
        "  ORDER BY src.title, src.id) AS sources FROM cmap.source src "
        "  WHERE src.id = ANY(i.source_ids)) found ON found.sources IS NOT NULL "
        f"WHERE i.resolved_at IS NULL AND {shown_sql} "
        "AND (%s::uuid[] IS NULL OR i.function_ids && %s::uuid[]) "
        "ORDER BY i.score DESC, i.key",
        [*shown_params, function_ids, function_ids],
    ).fetchall()
    # The names in it can stand in other documents than its own (#2263).
    named = visible_names(
        conn, {e for r in rows for e in r[9] or []}, employee_id, unchecked_files=True
    )
    return [
        {
            "id": r[0], "kind": r[1], "title": r[2], "detail": r[3], "score": float(r[4]),
            "flows": r[5].get("flows") or [], "members": r[5].get("members") or [],
            "first_seen_at": r[6].isoformat(), "function_ids": list(r[7] or []),
            "sources": r[8],
        }
        for r in rows
        if named.keys() >= set(r[9] or [])
    ]
