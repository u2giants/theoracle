"""What the Oracle does not know yet, and how well each function is covered.

#520 F1 (gap finder), D4 (is it still true?) and F6 (coverage scorecard).

A gap is a structural hole in what is known, found by counting and never by a
model. It is raised only when a person is the one who can close it: an entity
with many sources and no description, for example, is the Oracle's own
unfinished work and is not asked of anyone. Holes of one kind in one process
are one question, because one person can answer them together.

A gap closes when the hole is gone from the evidence, not when somebody
replied. A dismissed gap stays dismissed until what is missing changes.

Nothing here contacts anyone. Gaps live in ``cmap.gap``, not in the interview
queue.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from psycopg.types.json import Json

from brain.api.flows import company_chain
from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.feedback import disputed_questions
from brain.flow_understanding import is_stale, load_main_flows
from brain.insights import insight_shown_sql, open_contradictions

logger = logging.getLogger(__name__)

# Shown and kept per kind; the rest wait their turn. Closing looks at all.
MAX_PER_KIND = 40
SINGLE_SOURCE_MENTIONS = 10
# These repeat what a colleague asked.
ASKED_KINDS = ("unanswered_question", "disputed_answer")


@dataclass
class Gap:
    kind: str
    subject: str
    question: str
    why: str
    signature: str
    weight: float
    function_id: str | None = None
    target_role: str = ""
    flow_id: str | None = None
    entity_ids: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.subject}"


def _numbered(steps: list[dict[str, Any]]) -> str:
    return "; ".join(f"{s['n']}. {s['name']}" for s in steps)


def _names(steps: list[dict[str, Any]]) -> str:
    return "|".join(sorted(s["name"].casefold() for s in steps))


# ---------------------------------------------------------- holes in a flow


def _flow_gaps(flow: dict[str, Any], owned: set[str]) -> Iterable[Gap]:
    title, steps = flow["title"], flow["steps"]
    performers = [s["performer"]["name"] for s in steps if s["performer"]]
    sources = sorted({src["id"] for s in steps for src in s["sources"]})

    def gap(kind: str, question: str, why: str, signature: str, holes: int = 1) -> Gap:
        return Gap(
            kind, flow["id"], question, why, signature,
            weight=min(len(sources), 50) + 5 * holes,
            function_id=(flow["function"] or {}).get("id"),
            # Whoever does most of the process is the likeliest to know the rest.
            target_role=max(sorted(set(performers)), key=performers.count, default=""),
            flow_id=flow["id"], entity_ids=[flow["process_entity_id"]], source_ids=sources,
        )

    unknown = [s for s in steps if s["performer"] is None]
    if unknown:
        yield gap(
            "step_performer", f"In “{title}”, who does this: {_numbered(unknown)}?",
            f"{len(unknown)} of {len(steps)} steps name nobody.", _names(unknown), len(unknown),
        )
    branched = {s["branch_of"] for s in steps}
    one_way = [s for s in steps if s["decision"] and s["n"] not in branched]
    if one_way:
        asked = "; ".join(f"{s['n']}. {s['name']} ({s['decision']})" for s in one_way)
        yield gap(
            "decision_branch",
            f"In “{title}”, what happens when the answer is not the usual one: {asked}?",
            "Only one way on from this decision is known.", _names(one_way), len(one_way),
        )
    if not flow["trigger"]:
        yield gap("flow_start", f"What makes “{title}” start?", "No source says.", "start")
    if not flow["outcome"] and not any(s["ends_process"] for s in steps):
        yield gap(
            "flow_end", f"When is “{title}” finished, and who gets the result?",
            f"Nothing is known after: {steps[-1]['name']}.", steps[-1]["name"].casefold(),
        )
    if flow["process_entity_id"] not in owned:
        yield gap("flow_owner", f"Who is responsible for “{title}”?", "No source says.", "owner")
    old = [s for s in steps if is_stale(s["last_confirmed"])]
    if old:
        # One question for the whole process, or for the steps nothing recent shows.
        seen = max(s["last_confirmed"] for s in old)[:7]
        whole = len(old) == len(steps)
        yield gap(
            "still_true",
            f"Is “{title}” still done this way?" if whole
            else f"In “{title}”, are these steps still done this way: {_numbered(old)}?",
            f"The newest source is from {seen}." if whole
            else f"Nothing newer than {seen} shows them.",
            f"{seen}|{_names(old)}",
        )


def _owned(conn: Any, entity_ids: list[str]) -> set[str]:
    return {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT tm.entity_id::text FROM cmap.mention tm "
            "JOIN cmap.relation r ON r.to_mention_id = tm.id AND r.rel_type = 'OWNS' "
            " AND r.retracted_at IS NULL WHERE tm.entity_id = ANY(%s::uuid[])",
            (entity_ids,),
        ).fetchall()
    }


# ------------------------------------------------- holes between and around


def _chain_gaps(flows: list[dict[str, Any]]) -> Iterable[Gap]:
    chain = company_chain(flows)
    names = {s["key"]: s["name"] for s in chain["stages"]}
    empty = {s["key"] for s in chain["stages"] if not s["flows"]}
    for key in sorted(empty):
        yield Gap(
            "stage_unknown", key, f"How is this done, step by step: {names[key]}?",
            "Every order passes this stage, and no process describes it.", "none", 60,
        )
    for link in chain["links"]:
        left, right = link["from"], link["to"]
        # An unknown stage already asks about both its ends.
        if link["known"] or left in empty or right in empty:
            continue
        yield Gap(
            "handoff_unknown", f"{left}>{right}",
            f"How does work get from “{names[left]}” to “{names[right]}”, and who receives it?",
            "Both stages are described; what joins them is not.", "none", 50,
        )


def _function_gaps(conn: Any, flows: list[dict[str, Any]]) -> Iterable[Gap]:
    described = {f["function"]["id"] for f in flows if f["function"]}
    for function_id, name in conn.execute(
        "SELECT id::text, name FROM cmap.function WHERE active ORDER BY sort, key"
    ).fetchall():
        if function_id not in described:
            yield Gap(
                "function_unknown", function_id,
                f"What work does {name} do again and again, step by step?",
                "No repeated process of this function is known.", "none", 55, function_id,
            )


def _insight_gaps(conn: Any) -> Iterable[Gap]:
    """Unowned systems, and shared problems whose cause nobody has stated."""
    for key, kind, title, entity_ids, function_ids, score, source_ids in conn.execute(
        "SELECT i.key, i.kind, COALESCE((SELECT canonical_name FROM cmap.entity e "
        "  WHERE i.kind = 'system_dependence' AND e.id = i.entity_ids[1]), i.title), "
        "i.entity_ids::text[], i.function_ids::text[], i.score, i.source_ids::text[] "
        "FROM cmap.insight i "
        "WHERE i.resolved_at IS NULL AND (i.kind = 'system_dependence' "
        " OR (i.kind = 'company_pattern' AND NOT EXISTS ("
        "   SELECT 1 FROM cmap.mention m JOIN cmap.relation r ON r.to_mention_id = m.id "
        "   WHERE m.entity_id = ANY(i.entity_ids) AND r.rel_type = 'CAUSES' "
        "   AND r.retracted_at IS NULL))) ORDER BY i.key"
    ).fetchall():
        system = kind == "system_dependence"
        yield Gap(
            "system_owner" if system else "problem_cause", key.split(":", 1)[1],
            f"Who is responsible for the system {title}?" if system
            else f"What causes this: {title}",
            "Many processes need it." if system else "Several departments report it.",
            "none", min(float(score), 60),
            function_ids[0] if len(function_ids) == 1 else None, entity_ids=entity_ids,
            source_ids=source_ids,
        )


def _contradiction_gaps(conn: Any) -> Iterable[Gap]:
    for row in open_contradictions(conn, ("true_contradiction", "policy_vs_practice")):
        contradiction_id, kind, summary, source_a, source_b, function_ids = row
        if not summary:
            continue
        practice = kind == "policy_vs_practice"
        yield Gap(
            "contradiction", contradiction_id,
            f"Which is right today? {summary}",
            "The written rule and the practice differ." if practice else "Two sources disagree.",
            "none", 45, function_ids[0] if len(function_ids) == 1 else None,
            source_ids=[source_a, source_b],
        )


def _disputed_gaps(conn: Any) -> Iterable[Gap]:
    for note_id, question, people in disputed_questions(conn):
        yield Gap(
            "disputed_answer", note_id, f"What is right today: {question}",
            "Whoever does this work says Oracle's answer is wrong." if people == 1
            else f"{people} people say Oracle's answer is wrong.",
            "none", 60,
        )


def _exception_gaps(conn: Any) -> Iterable[Gap]:
    for entity_id, name, sources in conn.execute(
        "SELECT e.id::text, e.canonical_name, e.source_count FROM cmap.entity e "
        "WHERE e.entity_type = 'Exception' AND e.source_count >= 5 AND NOT EXISTS ("
        "  SELECT 1 FROM cmap.mention m JOIN cmap.relation r "
        "    ON m.id IN (r.from_mention_id, r.to_mention_id) AND r.retracted_at IS NULL "
        "  WHERE m.entity_id = e.id) ORDER BY e.source_count DESC, e.id"
    ).fetchall():
        yield Gap(
            "exception_handling", entity_id, f"What is done differently in this case: {name}?",
            f"{sources} sources mention it; none says what happens then.", "none",
            min(sources, 40), entity_ids=[entity_id],
        )


def _single_source_gaps(conn: Any) -> Iterable[Gap]:
    for entity_id, entity_type, name, source_ids in conn.execute(
        "SELECT e.id::text, e.entity_type, e.canonical_name, "
        "ARRAY(SELECT DISTINCT c.source_id::text FROM cmap.mention m "
        "      JOIN cmap.chunk c ON c.id = m.chunk_id WHERE m.entity_id = e.id) "
        "FROM cmap.entity e "
        "WHERE e.entity_type IN ('Process', 'System', 'Role') AND e.source_count = 1 "
        "AND e.mention_count >= %s ORDER BY e.id",
        (SINGLE_SOURCE_MENTIONS,),
    ).fetchall():
        yield Gap(
            "single_source", entity_id, f"Is what we know about the {entity_type.lower()} “{name}” right?",
            "Everything known about it comes from one source.", "none", 15,
            entity_ids=[entity_id], source_ids=source_ids,
        )


def _people_gaps(conn: Any) -> Iterable[Gap]:
    known = {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT a.normalized_name FROM cmap.entity_alias a "
            "JOIN cmap.entity e ON e.id = a.entity_id AND e.source_count > 0 "
            "WHERE a.entity_type = 'Person'"
        ).fetchall()
    }
    for employee_id, name, department in conn.execute(
        "SELECT id::text, name, department FROM public.employees "
        "WHERE disabled_at IS NULL AND COALESCE(btrim(name), '') <> '' "
        "AND COALESCE(btrim(department), '') <> '' ORDER BY id"
    ).fetchall():
        if normalize_name(name, "Person") not in known:
            yield Gap(
                "person_unknown", employee_id, f"What does {name} do?",
                f"In the staff directory under {department}, and in no source.", "none", 20,
            )


# ----------------------------------------------------------------- storing


def find_gaps(conn: Any) -> list[Gap]:
    flows = load_main_flows(conn)
    owned = _owned(conn, [f["process_entity_id"] for f in flows])
    return [
        *(g for flow in flows for g in _flow_gaps(flow, owned)),
        *_chain_gaps(flows),
        *_function_gaps(conn, flows),
        *_insight_gaps(conn),
        *_contradiction_gaps(conn),
        *_disputed_gaps(conn),
        *_exception_gaps(conn),
        *_single_source_gaps(conn),
        *_people_gaps(conn),
    ]


def _signature(gap: Gap) -> str:
    return hashlib.sha256(gap.signature.encode()).hexdigest()[:16]


def refresh_gaps() -> dict[str, int]:
    """Recount the gaps: add new ones, close the filled, keep the dismissed."""
    with get_pool().connection() as conn:
        gaps = find_gaps(conn)
        coverage = {
            r[0]: int(r[1])
            for r in conn.execute(
                "SELECT function_id::text, score FROM cmap.function_coverage"
            ).fetchall()
        }
        # A hole matters more where less is known.
        value = {
            g.key: g.weight * (2 - coverage.get(g.function_id or "", 100) / 100) for g in gaps
        }
        # A dismissed question takes nobody's place, and returns when its hole changes.
        dismissed = set(
            conn.execute("SELECT key, signature FROM cmap.gap WHERE state = 'dismissed'").fetchall()
        )
        by_kind: dict[str, list[Gap]] = defaultdict(list)
        for gap in sorted(gaps, key=lambda g: (-value[g.key], g.key)):
            if (gap.key, _signature(gap)) in dismissed:
                continue
            if len(by_kind[gap.kind]) < MAX_PER_KIND:
                by_kind[gap.kind].append(gap)
        kept = [g for group in by_kind.values() for g in group]
        for g in kept:
            conn.execute(
                "INSERT INTO cmap.gap AS old (key, kind, question, why, function_id, target_role, "
                "value_score, signature, flow_id, entity_ids, source_ids) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s::uuid[]) "
                "ON CONFLICT (key) DO UPDATE SET question = EXCLUDED.question, "
                "why = EXCLUDED.why, function_id = EXCLUDED.function_id, "
                "target_role = EXCLUDED.target_role, value_score = EXCLUDED.value_score, "
                "flow_id = EXCLUDED.flow_id, entity_ids = EXCLUDED.entity_ids, "
                "source_ids = EXCLUDED.source_ids, last_seen_at = now(), "
                "signature = EXCLUDED.signature, state = 'open', closed_at = NULL",
                (g.key, g.kind, g.question, g.why, g.function_id, g.target_role,
                 round(value[g.key], 1), _signature(g), g.flow_id, g.entity_ids,
                 g.source_ids),
            )
        filled = conn.execute(
            "UPDATE cmap.gap SET state = 'filled', closed_at = now() "
            "WHERE state = 'open' AND kind <> 'unanswered_question' AND NOT (key = ANY(%s))",
            ([g.key for g in gaps],),
        ).rowcount
        conn.commit()
    return {**{k: len(v) for k, v in sorted(by_kind.items())}, "filled": filled}


def load_gaps(
    conn: Any, employee_id: str | None = None, *, asked: bool = False
) -> list[dict[str, Any]]:
    """Every open gap this employee may see, the most valuable first.

    What colleagues asked is included only when ``asked``.
    """
    shown_sql, shown_params = insight_shown_sql("g", employee_id)
    return [
        {
            "id": r[0], "kind": r[1], "question": r[2], "why": r[3], "function_id": r[4],
            "target_role": r[5], "value_score": float(r[6]), "flow_id": r[7],
            "first_seen_at": r[8].isoformat(),
        }
        for r in conn.execute(
            "SELECT id::text, kind, question, why, function_id::text, target_role, value_score, "
            f"flow_id::text, first_seen_at FROM cmap.gap g WHERE state = 'open' AND {shown_sql} "
            "AND (%s OR NOT kind = ANY(%s)) ORDER BY value_score DESC, key",
            [*shown_params, asked, list(ASKED_KINDS)],
        ).fetchall()
    ]


# ---------------------------------------------------------------- coverage


def _part(key: str, value: float, reason: str) -> dict[str, Any]:
    return {"key": key, "value": round(min(max(value, 0.0), 1.0), 2), "reason": reason}


def coverage_parts(
    *, flows: list[dict[str, Any]], sources: int, people: int, holes: int,
    newest: date | None, today: date,
) -> list[dict[str, Any]]:
    """Six equal parts, each 0 to 1 with the fact behind it."""
    steps = [s for f in flows for s in f["steps"]]
    named = sum(1 for s in steps if s["performer"])
    whole = sum(
        1 for f in flows
        if f["trigger"] and (f["outcome"] or any(s["ends_process"] for s in f["steps"]))
    )
    age = (today - newest).days if newest else None
    return [
        _part("sources", math.log10(1 + sources) / 3, f"{sources} sources"),
        _part("people", people / 10, f"{people} people named"),
        _part("processes", len(flows) / 5, f"{len(flows)} repeated processes described"),
        _part(
            "performers", named / len(steps) if steps else 0,
            f"{named} of {len(steps)} steps say who does them" if steps else "no steps known",
        ),
        _part(
            "ends", whole / len(flows) if flows else 0,
            f"{whole} of {len(flows)} processes have a known start and end"
            if flows else "no start or end known",
        ),
        _part(
            "settled",
            (1 - holes / 20) * (0 if age is None else min(1.0, max(0.0, (730 - age) / 640))),
            f"{holes} open gaps and disagreements; "
            + ("no dated source" if age is None else f"newest source {newest:%Y-%m-%d}"),
        ),
    ]


def process_scores(
    flows: list[dict[str, Any]], gaps: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """How well each process is known, the least first: five equal parts."""
    holes: dict[str, int] = defaultdict(int)
    for gap in gaps:
        if gap["flow_id"]:
            holes[gap["flow_id"]] += 1
    out = []
    for flow in flows:
        steps, n = flow["steps"], len(flow["steps"])
        sources = len({src["id"] for s in steps for src in s["sources"]})
        named = sum(1 for s in steps if s["performer"])
        fresh = sum(1 for s in steps if not is_stale(s["last_confirmed"]))
        ends = bool(flow["trigger"]) + bool(
            flow["outcome"] or any(s["ends_process"] for s in steps)
        )
        known = [min(sources / 5, 1), named / n, fresh / n, ends / 2, max(0, 1 - holes[flow["id"]] / 5)]
        out.append(
            {
                "id": flow["id"],
                "title": flow["title"],
                "function_id": (flow["function"] or {}).get("id"),
                "score": round(100 * sum(known) / len(known)),
                "reasons": f"{sources} sources · {named} of {n} steps say who does them · "
                f"{fresh} of {n} seen lately · {holes[flow['id']]} open questions",
            }
        )
    return sorted(out, key=lambda p: (p["score"], p["title"]))


def refresh_coverage_scores(now: datetime | None = None) -> dict[str, int]:
    """Score every active function from what is stored now."""
    today = (now or datetime.now(UTC)).date()
    with get_pool().connection() as conn:
        by_function: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for flow in load_main_flows(conn):
            if flow["function"]:
                by_function[flow["function"]["id"]].append(flow)
        holes: dict[str, int] = defaultdict(int)
        # An open disagreement is already one of the gaps.
        for function_id, n in conn.execute(
            "SELECT function_id::text, count(*) FROM cmap.gap "
            "WHERE state = 'open' AND function_id IS NOT NULL GROUP BY 1"
        ).fetchall():
            holes[function_id] = int(n)
        rows = conn.execute(
            "SELECT f.id::text, "
            "(SELECT count(*) FROM cmap.source_function sf WHERE sf.function_id = f.id), "
            "(SELECT count(*) FROM cmap.entity_function ef JOIN cmap.entity e "
            "   ON e.id = ef.entity_id AND e.entity_type = 'Person' "
            "   AND e.source_count > 0 WHERE ef.function_id = f.id AND ef.weight >= 0.5), "
            "(SELECT max(s.effective_date) FROM cmap.source_function sf JOIN cmap.source s "
            "   ON s.id = sf.source_id AND s.retracted_at IS NULL "
            "   WHERE sf.function_id = f.id AND s.effective_date <= %s) "
            "FROM cmap.function f WHERE f.active",
            (today,),
        ).fetchall()
        for function_id, sources, people, newest in rows:
            parts = coverage_parts(
                flows=by_function[function_id], sources=int(sources), people=int(people),
                holes=holes[function_id], newest=newest, today=today,
            )
            score = round(100 * sum(p["value"] for p in parts) / len(parts))
            conn.execute(
                "INSERT INTO cmap.function_coverage (function_id, score, parts) "
                "VALUES (%s, %s, %s) ON CONFLICT (function_id) DO UPDATE SET "
                "score = EXCLUDED.score, parts = EXCLUDED.parts, computed_at = now()",
                (function_id, score, Json(parts)),
            )
        conn.commit()
    return {"functions": len(rows)}


def load_coverage(conn: Any) -> list[dict[str, Any]]:
    """Every scored function, the least known first."""
    return [
        {"function_id": r[0], "key": r[1], "name": r[2], "score": int(r[3]), "parts": r[4],
         "computed_at": r[5].isoformat(), "open_gaps": int(r[6])}
        for r in conn.execute(
            "SELECT f.id::text, f.key, f.name, c.score, c.parts, c.computed_at, "
            "(SELECT count(*) FROM cmap.gap g WHERE g.function_id = f.id AND g.state = 'open') "
            "FROM cmap.function_coverage c JOIN cmap.function f ON f.id = c.function_id "
            "WHERE f.active ORDER BY c.score, f.name"
        ).fetchall()
    ]
