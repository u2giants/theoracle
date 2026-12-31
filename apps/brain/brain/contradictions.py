"""Contradictions across sources (repair plan D3).

Job ``contradictions`` (queued after ``resolve``, and immediately for an
interview answer's source) looks at pairs of quoted statements that come from
different sources and are conflict-prone — same (from, to, rel_type) pair of
kind OWNS / RESPONSIBLE_FOR / PRECEDES / APPROVES, statements about the same
Rule or Metric entity, and policy-vs-practice stance pairs — and classifies
each pair on the frontier seat (``prompts/contradiction_compare.md``, stage
``contradictions``):

* ``same`` / ``refinement`` — record-only rows in ``cmap.contradiction``
  (``status='explained'``); they are the incremental marker that stops the
  job re-classifying an unchanged pair;
* ``changed-over-time`` — the same claim at different source dates: NOT a
  conflict (``status='explained'``) and kept as the feed D2's supersession
  work can consume. When the pair is not a policy/practice stance pair and
  the two source dates differ, code classifies this without a model call
  ("dates differ -> not a conflict");
* ``policy-vs-practice gap`` / ``true contradiction`` — stored with
  ``status='open'``, shown on ``W/map/contradictions`` and both entities,
  labelled into reports and answers ("sources disagree: ..."), and each
  writes an interview gap for the report rebuild to vet before assigning it
  to an eligible evidence contributor in the relevant function.

Two sentences already found in other documents are no new finding: the row points to
the first one (``repeats``), nobody is asked, and its documents are shown there (#3256).

A PRECEDES cycle (entity-level, current relations only) is flagged as a
``precedes_cycle`` contradiction once a model has read its sentences
(``prompts/loop_check.md``) and finds that they exclude each other; a "no" is
stored as ``explained``. One of more than ``MAX_CYCLE_STEPS`` steps, or one read
out of a single sentence, is only counted in the job's stats. An interview answer that contradicts a document runs the
same classifier immediately (the
relations stage queues a scoped scan when the source is an interview answer).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.constitution import say_in_pop_words
from brain.contradiction_pairs import (
    CONFLICT_REL_TYPES,
    STATEMENT_ENTITY_TYPES,
    ScanFile,
    pair_key,
)
from brain.db import get_pool
from brain.function_assign import function_for_label
from brain.llm import message_content, parse_json_reply
from brain.mail_privacy import shown_titles
from brain.questions import pause_job_thread
from brain.relation_lookup import relation_ids_touching
from brain.resolve.waiting import SOURCE_SHARED, names_are_due
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql, written_from_visible_sql

logger = logging.getLogger(__name__)

GAP_WHY_PREFIX = "Sources disagree: "

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "contradiction_compare.md"
LOOP_PROMPT_PATH = PROMPT_PATH.with_name("loop_check.md")

CLASS_SAME = "same"
CLASS_REFINEMENT = "refinement"
CLASS_CHANGED = "changed-over-time"
CLASS_POLICY_PRACTICE = "policy-vs-practice gap"
CLASS_TRUE = "true contradiction"
CLASSIFICATIONS = (
    CLASS_SAME,
    CLASS_REFINEMENT,
    CLASS_CHANGED,
    CLASS_POLICY_PRACTICE,
    CLASS_TRUE,
)

KIND_TRUE = "true_contradiction"
KIND_POLICY_PRACTICE = "policy_vs_practice"
KIND_CYCLE = "precedes_cycle"
KIND_CHANGED = "changed_over_time"
KIND_SAME = "same"
KIND_REFINEMENT = "refinement"

_CLASS_TO_KIND = {
    CLASS_TRUE: KIND_TRUE,
    CLASS_POLICY_PRACTICE: KIND_POLICY_PRACTICE,
    CLASS_CHANGED: KIND_CHANGED,
    CLASS_SAME: KIND_SAME,
    CLASS_REFINEMENT: KIND_REFINEMENT,
}

# Kinds stored as open conflicts: shown, labelled in answers/reports, gap for F1.
# On 2026-12-26 the live map had 147 loops of up to 3 steps and about 1,550 longer
# ones. A longer loop is only counted, so it asks nobody a question.
MAX_CYCLE_STEPS = 3
CONFLICT_KINDS = (KIND_TRUE, KIND_POLICY_PRACTICE, KIND_CYCLE)

# An order between a step and one of these says who has the work next, not what
# happens first, and makes two moments of its work one point (#2857).
NOT_A_STEP = frozenset({"Role", "Department", "System", "Person", "Customer", "Licensor"})

MAX_TOKENS = 2000
MAX_DISAGREEMENTS = 10
# Passages whose relations one statement reads. The whole map in one statement
# no longer finishes within the 2-minute limit (#520).
CHUNKS_PER_READ = 500
# Model calls one run may make, newest statements first. The other pairs wait for the
# next run, which skips what is stored; an old rest that stays is only a number.
MAX_MODEL_PAIRS_PER_RUN = 300
MAX_MODEL_LOOPS_PER_RUN = 50


class ContradictionError(RuntimeError):
    """Raised when the contradiction stage cannot finish a comparison."""


# ------------------------------------------------------------------ prompt


def load_prompt() -> str:
    """Return the runtime prompt text (plan §8: prompts live in Markdown)."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_prompt(rel_a: dict[str, Any], rel_b: dict[str, Any]) -> str:
    """Fill ``prompts/contradiction_compare.md`` for one statement pair."""
    statements = [
        {
            "rel_type": rel["rel_type"],
            "stance": rel["stance"],
            "description": rel["description"],
            "quote": rel["quote"],
            "source_title": rel["source_title"],
            "effective_date": rel["effective_date"].isoformat()
            if rel["effective_date"] is not None
            else None,
        }
        for rel in (rel_a, rel_b)
    ]
    return load_prompt().replace(
        "{{statements_json}}", json.dumps(statements, ensure_ascii=False)
    )


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    """POST one contradiction-classifier chat request on the frontier seat.

    The reply must be JSON: a first reply that is not parses triggers one
    bounded repair re-ask before the stage error is raised (issue #592).
    """
    model = stage_model(settings, "contradictions")
    if model is None:
        raise ContradictionError(
            "no model on the contradictions seat (BRAIN_FRONTIER_MODEL)"
        )
    return stage_chat(
        "contradictions",
        messages,
        settings,
        model=model,
        temperature=0,
        max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=ContradictionError,
        label="contradiction compare",
        parse=parse_contradiction_json,
    )


def parse_contradiction_json(content: str) -> dict[str, Any]:
    """Parse one classifier reply into its classification payload.

    Fences and framing prose around the JSON are tolerated
    (``brain.llm.parse_json_reply``); anything else is the stage error.
    """
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise ContradictionError("contradiction response is not JSON") from exc
    if not isinstance(payload, dict):
        raise ContradictionError("contradiction response is not a JSON object")
    return payload


def _parse_response(body: dict[str, Any]) -> dict[str, Any]:
    return parse_contradiction_json(message_content(body))


# ------------------------------------------------------------- classification


def _stance_pair(rel_a: dict[str, Any], rel_b: dict[str, Any]) -> bool:
    return {rel_a["stance"], rel_b["stance"]} == {"policy", "practice"}


def _dates_differ(rel_a: dict[str, Any], rel_b: dict[str, Any]) -> bool:
    a = rel_a.get("effective_date")
    b = rel_b.get("effective_date")
    return a is not None and b is not None and a != b


def _changed_over_time(rel_a: dict[str, Any], rel_b: dict[str, Any]) -> bool:
    """The date rule: decided without a model call."""
    return not _stance_pair(rel_a, rel_b) and _dates_differ(rel_a, rel_b)


def classify_pair(
    rel_a: dict[str, Any], rel_b: dict[str, Any], settings: Settings
) -> tuple[str, str]:
    """Classify one pair; return ``(classification, summary)``.

    The date rule wins without a model call: outside policy/practice stance
    pairs, differing source dates mean the claim changed over time ("dates
    differ -> not a conflict, feed D2").
    """
    if _changed_over_time(rel_a, rel_b):
        summary = (
            f"Timeline change: “{rel_a['description']}” "
            f"({rel_a['source_title']}, {rel_a['effective_date']}) then "
            f"“{rel_b['description']}” ({rel_b['source_title']}, "
            f"{rel_b['effective_date']}) — the claim changed over time, "
            f"not a contradiction."
        )
        return CLASS_CHANGED, summary
    body = _post_chat(
        [{"role": "user", "content": build_prompt(rel_a, rel_b)}], settings
    )
    payload = _parse_response(body)
    classification = str(payload.get("classification") or "").strip()
    summary = str(payload.get("summary") or "").strip()
    if classification not in CLASSIFICATIONS:
        raise ContradictionError(
            f"contradiction classification {classification!r} is not one of {CLASSIFICATIONS}"
        )
    if not summary:
        raise ContradictionError("contradiction response has no summary")
    return classification, summary


# ---------------------------------------------------------------- candidates


def _relations(conn: Any, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Current, entity-resolved relations a pair or a loop can be made of.

    A source closed to everyone (a private paper) is never compared."""
    rows = conn.execute(
        "SELECT r.id::text, r.rel_type, r.stance, fm.entity_id::text, tm.entity_id::text, "
        "fm.entity_type, tm.entity_type, c.source_id::text, s.effective_date, "
        "s.visibility_scope, s.created_at, r.quote, r.description, "
        "(s.authority_tier = 'authoritative')::int "
        "FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "JOIN cmap.chunk c ON c.id = r.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        f"WHERE {where} AND r.status = 'current' AND r.valid_to IS NULL "
        f"AND r.retracted_at IS NULL AND {SOURCE_SHARED} "
        "AND fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
        # What ScanFile groups by; the rest of the map is in no pair.
        "AND (r.rel_type = ANY(%s) OR r.stance IN ('policy', 'practice') "
        "  OR fm.entity_type = ANY(%s) OR tm.entity_type = ANY(%s))",
        (
            *params,
            list(CONFLICT_REL_TYPES),
            list(STATEMENT_ENTITY_TYPES),
            list(STATEMENT_ENTITY_TYPES),
        ),
    ).fetchall()
    # End the snapshot between reads, so a long scan holds back no clean-up.
    conn.commit()
    return [
        {
            "id": row[0],
            "rel_type": str(row[1]),
            "stance": str(row[2]),
            "from_entity": row[3],
            "to_entity": row[4],
            "from_type": str(row[5]),
            "to_type": str(row[6]),
            "source_id": row[7],
            "effective_date": row[8],
            "visibility_scope": str(row[9]),
            "source_created_at": row[10],
            "quote": str(row[11]),
            "description": str(row[12]),
            "authority": row[13],
        }
        for row in rows
    ]


def _load_relations(conn: Any, scan: ScanFile, source_id: str | None = None) -> None:
    """Put the relations to compare into ``scan``, read in short statements.

    For one source: its own, those on the same names, and every step order.
    ``scan`` finds the same pairs in them as in the whole map.
    """

    def read(where: str, *params: Any) -> list[dict[str, Any]]:
        rows = _relations(conn, where, params)
        scan.add(rows)
        # A question in flight comes before the next read; nothing is held
        # open here (#1920).
        pause_job_thread()
        return rows

    scan.add_people(
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT lower(substring(canonical_name FROM '\\w+')) "
            "FROM cmap.entity WHERE entity_type = 'Person'"
        ).fetchall()
        if row[0]
    )
    if source_id is None:
        last = "00000000-0000-0000-0000-000000000000"
        while chunks := [
            str(row[0])
            for row in conn.execute(
                "SELECT DISTINCT chunk_id FROM cmap.relation "
                "WHERE chunk_id > %s::uuid ORDER BY chunk_id LIMIT %s",
                (last, CHUNKS_PER_READ),
            ).fetchall()
        ]:
            read("r.chunk_id = ANY(%s::uuid[])", chunks)
            last = chunks[-1]
        return
    statements: set[str] = set()
    partners: dict[str, set[str]] = {}
    for rel in read(
        "r.chunk_id IN (SELECT id FROM cmap.chunk WHERE source_id = %s::uuid)", source_id
    ):
        for side in ("from", "to"):
            if rel[f"{side}_type"] in STATEMENT_ENTITY_TYPES:
                statements.add(rel[f"{side}_entity"])
        if rel["rel_type"] in CONFLICT_REL_TYPES or rel["stance"] in ("policy", "practice"):
            partners.setdefault(rel["from_entity"], set()).add(rel["to_entity"])
    for entity_id in sorted(statements):
        read("fm.entity_id = %s::uuid", entity_id)
        read("tm.entity_id = %s::uuid", entity_id)
    for entity_id, targets in sorted(partners.items()):
        read(
            "fm.entity_id = %s::uuid AND tm.entity_id = ANY(%s::uuid[])",
            entity_id,
            sorted(targets),
        )
    read("r.rel_type = 'PRECEDES'")


def _with_words(
    conn: Any, rel_a: dict[str, Any], rel_b: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Both statements with their words, or None when one is no longer current."""
    words = {
        row[0]: {"description": str(row[1]), "quote": str(row[2]), "source_title": str(row[3])}
        for row in conn.execute(
            "SELECT r.id::text, r.description, r.quote, s.title FROM cmap.relation r "
            "JOIN cmap.chunk c ON c.id = r.chunk_id JOIN cmap.source s ON s.id = c.source_id "
            "WHERE r.id = ANY(%s::uuid[]) AND r.status = 'current' AND r.valid_to IS NULL "
            f"AND r.retracted_at IS NULL AND {SOURCE_SHARED}",
            ([rel_a["id"], rel_b["id"]],),
        ).fetchall()
    }
    if len(words) < 2:
        return None
    return {**rel_a, **words[rel_a["id"]]}, {**rel_b, **words[rel_b["id"]]}


def _load_seen_pairs(conn: Any, scan: ScanFile) -> None:
    """Tell ``scan`` the pairs already stored in ``cmap.contradiction``, in parts."""
    with conn.cursor(name="seen_pairs") as rows:
        rows.itersize = 20_000
        rows.execute("SELECT relation_a::text, relation_b::text FROM cmap.contradiction")
        scan.add_seen(rows)
    conn.commit()


def _already_seen(conn: Any, rel_a_id: str, rel_b_id: str) -> bool:
    """Whether this pair already has a verdict row (the incremental marker)."""
    row = conn.execute(
        "SELECT 1 FROM cmap.contradiction WHERE "
        "(relation_a = %s::uuid AND relation_b = %s::uuid) "
        "OR (relation_a = %s::uuid AND relation_b = %s::uuid) LIMIT 1",
        (rel_a_id, rel_b_id, rel_b_id, rel_a_id),
    ).fetchone()
    return row is not None


# ------------------------------------------------------------- PRECEDES cycle


def precedes_cycles(relations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find one shortest loop per first and last step link, including self-loops.

    Starting at the lowest entity keeps rotations unique. Breadth-first search
    visits each reachable step once per first link, so tangled maps need no
    length cutoff. Only the first and last sources can be access-checked by
    readers (#2148), so intermediate links must be workspace-visible.
    """
    def evidence_rank(rel: dict[str, Any]) -> tuple[bool, str]:
        return rel.get("visibility_scope") != "workspace", rel["id"]

    edges: dict[str, dict[str, dict[str, Any]]] = {}
    for rel in relations:
        if rel["rel_type"] != "PRECEDES" or not NOT_A_STEP.isdisjoint(
            (rel.get("from_type"), rel.get("to_type"))
        ):
            continue
        outgoing = edges.setdefault(rel["from_entity"], {})
        target = rel["to_entity"]
        old = outgoing.get(target)
        # Prefer publicly supported evidence regardless of statement order.
        if old is None or evidence_rank(rel) < evidence_rank(old):
            outgoing[target] = rel

    cycles = []
    for start, outgoing in edges.items():
        for first, link in outgoing.items():
            if first < start:
                continue
            if first == start:
                cycles.append({"entities": [start], "edges": [link["id"]]})
                continue
            queue = deque([(first, [start, first], [link["id"]])])
            visited = {first}
            while queue:
                node, path, edge_ids = queue.popleft()
                for nxt, rel in edges.get(node, {}).items():
                    if nxt == start:
                        cycles.append({"entities": path, "edges": edge_ids + [rel["id"]]})
                    elif (
                        nxt > start
                        and nxt not in visited
                        and rel.get("visibility_scope", "workspace") == "workspace"
                    ):
                        visited.add(nxt)
                        queue.append((nxt, path + [nxt], edge_ids + [rel["id"]]))
    return cycles


def _one_sentence(quotes: list[str]) -> bool:
    """Whether every link of a loop rests on one sentence.

    A sentence does not disagree with itself: a link is misread (#2857)."""
    texts = [" ".join(re.findall(r"\w+", quote.lower())) for quote in quotes]
    return len(texts) > 1 and all(text in max(texts, key=len) for text in texts)


# Marks what the scan closed itself, so that it can open it again.
CLOSED_BY_RULES = "no loop under the current rules; closed by the contradictions scan"
READ_AS_NO_LOOP = "a model read the sentences: they do not exclude each other. "
_LOOP_QUESTION = "In what order do these steps actually happen: "
_LOOP_SUMMARY = "PRECEDES cycle: "


def _loop_is_real(links: list[dict[str, Any]], settings: Settings) -> tuple[bool, str] | None:
    """Whether the sentences of a loop exclude each other, and why (#2857).

    None when the model gave no usable answer; the next scan asks again."""
    text = json.dumps(links, ensure_ascii=False)
    prompt = LOOP_PROMPT_PATH.read_text(encoding="utf-8").replace("{{links_json}}", text)
    try:
        answer = _parse_response(_post_chat([{"role": "user", "content": prompt}], settings))
    except ContradictionError:
        return None
    real, reason = answer.get("real"), str(answer.get("reason") or "").strip()
    return (real, reason) if isinstance(real, bool) and reason else None


def _still_a_loop(links: list[dict[str, Any] | None], quotes: list[str]) -> bool:
    """Whether the stored links of a loop still make one under the current rules."""
    kept = [link for link in links if link is not None]
    return (
        len(kept) == len(links)
        and 0 < len(links) <= MAX_CYCLE_STEPS
        and all(NOT_A_STEP.isdisjoint((k.get("from_type"), k.get("to_type"))) for k in kept)
        and len({k["from_entity"] for k in kept}) == len(kept)
        and {k["from_entity"] for k in kept} == {k["to_entity"] for k in kept}
        and not _one_sentence(quotes)
    )


def _loop_stored(conn: Any, summary: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM cmap.contradiction WHERE kind = %s AND summary = %s LIMIT 1",
            (KIND_CYCLE, summary),
        ).fetchone()
        is not None
    )


def _loop_names(summary: str) -> str:
    """The names of a stored loop as its question lists them."""
    names = summary.removeprefix(_LOOP_SUMMARY).split(" (relation ids:")[0]
    return names.rsplit(" -> ", 1)[0].strip().lower()


def _rejudge_loops(conn: Any, steps: list[dict[str, Any]]) -> dict[str, int]:
    """Judge every stored loop again, so a changed rule or link reaches it (#2857).

    A loop that is none any more is marked explained, never deleted, and opens
    again if it becomes one. A question closes when no open loop has its names.
    What a person resolved, was asked, answered or dismissed stays as it is. A
    question that only has a person goes too: the machine picked that person.
    """
    by_id = {rel["id"]: rel for rel in steps}
    loops = [
        (loop_id, summary, status, re.findall(r"[0-9a-f]{8}-[0-9a-f-]{27}", summary))
        for loop_id, summary, status in conn.execute(
            "SELECT id::text, summary, status FROM cmap.contradiction "
            "WHERE kind = %s AND (status IN ('open', 'resolved') OR resolution = %s)",
            (KIND_CYCLE, CLOSED_BY_RULES),
        ).fetchall()
    ]
    quotes = dict(
        conn.execute(
            "SELECT id::text, quote FROM cmap.relation WHERE id = ANY(%s::uuid[])",
            (sorted({edge for *_, edges in loops for edge in edges}),),
        ).fetchall()
    )
    questions = conn.execute(
        "SELECT id::text, lower(btrim(substr(question, %s), ' ?')), state "
        "FROM cmap.open_question WHERE starts_with(question, %s)",
        (len(_LOOP_QUESTION) + 1, _LOOP_QUESTION),
    ).fetchall()
    by_a_person = {names for _, names, state in questions if state == "answered"} | {
        _loop_names(summary) for _, summary, status, _ in loops if status == "resolved"
    }
    close, reopen, standing = [], [], set()
    for loop_id, summary, status, edges in loops:
        names = _loop_names(summary)
        if status == "resolved" or names in by_a_person:
            continue
        if _still_a_loop([by_id.get(e) for e in edges], [str(quotes.get(e, "")) for e in edges]):
            standing.add(names)
            if status != "open":
                reopen.append(loop_id)
        elif status == "open":
            close.append(loop_id)
    conn.execute(
        "UPDATE cmap.contradiction SET status = 'explained', resolution = %s "
        "WHERE id = ANY(%s::uuid[]) AND status = 'open'",
        (CLOSED_BY_RULES, close),
    )
    conn.execute(
        "UPDATE cmap.contradiction SET status = 'open', resolution = NULL "
        "WHERE id = ANY(%s::uuid[]) AND resolution = %s",
        (reopen, CLOSED_BY_RULES),
    )
    mark = f" [{CLOSED_BY_RULES}]"
    without_loop = [q for q, names, _ in questions if names not in standing | by_a_person]
    closed = conn.execute(
        "UPDATE cmap.open_question SET state = 'dismissed', why = why || %s "
        "WHERE id = ANY(%s::uuid[]) AND state = 'open'",
        (mark, without_loop),
    ).rowcount
    conn.execute(
        "UPDATE cmap.open_question SET state = 'open', why = left(why, %s) "
        "WHERE id = ANY(%s::uuid[]) AND state = 'dismissed' AND right(why, %s) = %s",
        (-len(mark), [q for q, names, _ in questions if names in standing], len(mark), mark),
    )
    conn.commit()
    return {
        "loops_closed": len(close),
        "loops_reopened": len(reopen),
        "loop_questions_closed": int(closed),
    }


def _cycle_record(
    cycle: dict[str, Any], names: dict[str, str]
) -> tuple[str, str, str, str]:
    """(relation_a, relation_b, summary, question names) for one cycle."""
    edge_ids = cycle["edges"]
    rel_a, rel_b = edge_ids[0], edge_ids[-1]
    entities = cycle["entities"]
    label = " -> ".join(
        names.get(entity_id, entity_id[:8]) for entity_id in entities + [entities[0]]
    )
    summary = f"{_LOOP_SUMMARY}{label} (relation ids: {', '.join(sorted(edge_ids))})"
    names_label = " -> ".join(
        names.get(entity_id, entity_id[:8]) for entity_id in entities
    )
    return rel_a, rel_b, summary, names_label


# ------------------------------------------------------------------- storing


def _entity_ids_for(rel_a: dict[str, Any], rel_b: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for rel in (rel_a, rel_b):
        for key in ("from_entity", "to_entity"):
            if rel[key] and rel[key] not in seen:
                seen.append(rel[key])
    return seen


def gap_target(
    conn: Any, entity_ids: list[str], source_ids: list[str]
) -> tuple[str | None, str | None, str | None]:
    """Who should settle one conflict: ``(department, suggested_person, employee_id)``.

    The department is the highest-weight function over the entities. The
    person is the member of that function who contributed the most evidence
    about the topic (the interview tick's evidence-contributor ranking over
    their own sources), never the person mentioned most in the disputed
    sources (#474, #520 F3) and never a job title. When no member qualifies
    the person is left empty and only the department is set.
    """
    del source_ids  # mention counts in the disputed sources are not a signal
    if not entity_ids:
        return None, None, None
    row = conn.execute(
        "SELECT f.key, f.name, sum(ef.weight) AS w FROM cmap.entity_function ef "
        "JOIN cmap.function f ON f.id = ef.function_id "
        "WHERE ef.entity_id = ANY(%s::uuid[]) AND f.active "
        "GROUP BY f.key, f.name ORDER BY w DESC, f.name LIMIT 1",
        (entity_ids,),
    ).fetchone()
    if row is None:
        return None, None, None
    function_key, function_name = str(row[0]), str(row[1])
    members: dict[str, str] = {}
    for emp_id, name, department in conn.execute(
        "SELECT e.id::text, e.name, f.department "
        "FROM public.employees e "
        "JOIN cmap.employee_flags f ON f.employee_id = e.id "
        "WHERE e.disabled_at IS NULL "
        "AND NOT COALESCE(f.interviews_paused, false) "
        "ORDER BY e.name, e.id"
    ).fetchall():
        function = function_for_label(conn, str(department or ""))
        if function is not None and function["key"] == function_key and name:
            members[str(emp_id)] = str(name)
    if members:
        from brain.interview.tick import RoutingFacts, _own_evidence_rows

        for employee_id, _sources, _entities in _own_evidence_rows(
            RoutingFacts(conn), {"entity_ids": entity_ids, "question": ""}
        ):
            if employee_id in members:
                return function_name, members[employee_id], employee_id
    return function_name, None, None


def question_shown_sql(
    alias: str, employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """True while this employee may read every document a question came from (#2139).

    An empty list means they are not known, and hides the question from everyone
    (#2342); so does no list on a question from a disagreement. No list on any
    other question means it was not written from documents.
    """
    shown, params = written_from_visible_sql(alias, employee_id)
    return (
        f"(cardinality({alias}.source_ids) > 0 OR {alias}.source_ids IS NULL "
        f"AND NOT starts_with(COALESCE({alias}.why, ''), '{GAP_WHY_PREFIX}')) AND {shown}",
        params,
    )


def _write_gap(
    conn: Any,
    question: str,
    summary: str,
    entity_ids: list[str],
    source_ids: list[str],
) -> bool:
    """One gap-shaped ``cmap.open_question`` row for F1 (the gap finder).

    Store the function and suggested contributor, leaving priority and target
    unset until the report rebuild vets the question. Return True on insert.
    """
    summary = say_in_pop_words(summary)
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('open_question'), hashtext(%s))",
        (question.strip().lower(),),
    )
    existing = conn.execute(
        # A waiting question of unknown origin takes this conflict's reason with its
        # documents: the old reason may come from others.
        "UPDATE cmap.open_question SET "
        "why = CASE WHEN cardinality(source_ids) > 0 THEN why ELSE %s END, "
        "source_ids = COALESCE(NULLIF(source_ids, '{}'), %s::uuid[]) "
        "WHERE state IN ('open', 'asked') "
        "AND lower(btrim(question)) = lower(btrim(%s)) RETURNING 1",
        (f"{GAP_WHY_PREFIX}{summary}", source_ids, question),
    ).fetchone()
    if existing is not None:
        return False
    department, suggested_person, _ = gap_target(
        conn, entity_ids, source_ids
    )
    conn.execute(
        "INSERT INTO cmap.open_question "
        "(question, why, entity_ids, state, department, suggested_person, "
        "target_employee_id, source_ids) "
        "VALUES (%s, %s, %s, 'open', %s, %s, NULL, %s::uuid[])",
        (
            question,
            f"{GAP_WHY_PREFIX}{summary}",
            entity_ids,
            department,
            suggested_person,
            source_ids,
        ),
    )
    return True


REPEATED = "the same two sentences are already a disagreement"
_SHORT_QUOTE_WORDS = 5
# With one of these in the rest of the sentence, a part of it may say something
# else than the whole. "t" is what is left of "don't".
_TURNING_WORDS = frozenset(
    "not no never nor neither none t dont doesnt cant wont cannot without except unless if "
    "only until till but however instead rather stop avoid before after otherwise".split()
)


def _side(rel: dict[str, Any]) -> dict[str, Any]:
    return {
        "text": " ".join(re.findall(r"\w+", rel["quote"].lower())),
        "things": (rel["from_entity"], rel["to_entity"]),
    }


def _said_the_same(one: dict[str, Any], other: dict[str, Any]) -> bool:
    """Whether two quotes are one sentence, or a sentence and a part of it.

    A few words ("9/22/2026") say something only about the same two things, and
    "do not ship on Friday" is not "ship on Friday"."""
    short, long = sorted((one["text"], other["text"]), key=len)
    if len(short.split()) < _SHORT_QUOTE_WORDS:
        return bool(short) and short == long and one["things"] == other["things"]
    head, part, tail = f" {long} ".partition(f" {short} ")
    return bool(part) and _TURNING_WORDS.isdisjoint(f"{head} {tail}".split())


def _known_as(
    findings: list[dict[str, Any]], a: dict[str, Any], b: dict[str, Any]
) -> dict[str, Any] | None:
    """The first finding made of these two sentences, whatever their copies (#3256)."""
    for known in findings:
        if (_said_the_same(known["a"], a) and _said_the_same(known["b"], b)) or (
            _said_the_same(known["a"], b) and _said_the_same(known["b"], a)
        ):
            return known
    return None


def _findings(conn: Any) -> list[dict[str, Any]]:
    """The disagreements found by comparing two sentences, oldest first.

    Not those of the resolver and of the process pass, which are about a name or
    a step and not about what the sentences say, and not a fact staff dispute."""
    rows = conn.execute(
        "SELECT ct.id::text, ct.kind, ct.summary, ct.status, ct.repeats::text, "
        "ct.resolution IS NOT DISTINCT FROM %s, "
        "ra.quote, fa.entity_id::text, ta.entity_id::text, "
        "rb.quote, fb.entity_id::text, tb.entity_id::text, "
        "ra.description, rb.description, sa.id::text, sb.id::text, "
        f"({_LIVE_CONFLICT_EVIDENCE} AND ra.status = 'current' AND rb.status = 'current' "
        "AND sa.visibility_scope = 'workspace' AND sb.visibility_scope = 'workspace') "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.mention fa ON fa.id = ra.from_mention_id "
        "JOIN cmap.mention ta ON ta.id = ra.to_mention_id "
        "JOIN cmap.mention fb ON fb.id = rb.from_mention_id "
        "JOIN cmap.mention tb ON tb.id = rb.to_mention_id "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "WHERE ct.kind = ANY(%s) AND ct.relation_a <> ct.relation_b "
        "AND NOT starts_with(ct.summary, 'Sources disagree on ') "
        "AND NOT starts_with(ct.summary, 'Sources name different ') "
        "ORDER BY ct.detected_at NULLS FIRST, ct.id",
        (REPEATED, [KIND_TRUE, KIND_POLICY_PRACTICE]),
    ).fetchall()
    return [
        {
            "id": row[0],
            "kind": str(row[1]),
            "summary": str(row[2]),
            "status": str(row[3]),
            "repeats": row[4],
            "marked": bool(row[5]),
            "a": _side({"quote": str(row[6]), "from_entity": row[7], "to_entity": row[8]}),
            "b": _side({"quote": str(row[9]), "from_entity": row[10], "to_entity": row[11]}),
            "descriptions": (str(row[12]), str(row[13])),
            "sources": [row[14], row[15]],
            "live": bool(row[16]),
        }
        for row in rows
    ]


def _heads(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Findings another one can repeat: open and still said, or settled by someone."""
    return [f for f in findings if f["status"] == "resolved" or f["status"] == "open" and f["live"]]


_REPEAT_NOTE = f" [{REPEATED}]"


def _why(finding: dict[str, Any]) -> str:
    return GAP_WHY_PREFIX + say_in_pop_words(finding["summary"])


def _close_question(conn: Any, finding: dict[str, Any], known: dict[str, Any]) -> int:
    """Close the waiting question of a repeat, if the first finding has its own.

    A question is a finding's by its reason and its two documents: two findings
    can have the same summary."""
    return int(
        conn.execute(
            "UPDATE cmap.open_question q SET state = 'dismissed', why = q.why || %s "
            "WHERE q.why = %s AND q.source_ids @> %s::uuid[] AND q.state = 'open' "
            "AND (%s OR EXISTS (SELECT 1 FROM cmap.open_question k WHERE k.id <> q.id "
            "AND k.why = %s AND k.source_ids @> %s::uuid[] "
            "AND k.state IN ('open', 'asked', 'answered')))",
            (
                _REPEAT_NOTE,
                _why(finding),
                finding["sources"],
                known["status"] == "resolved",
                _why(known),
                known["sources"],
            ),
        ).rowcount
    )


def _ask_again(conn: Any, finding: dict[str, Any]) -> None:
    """Give a repeat that stands alone again its question: its old one, or a new one."""
    why = _why(finding)
    back = conn.execute(
        "UPDATE cmap.open_question SET state = 'open', why = %s "
        "WHERE state = 'dismissed' AND why = %s AND source_ids @> %s::uuid[]",
        (why, why + _REPEAT_NOTE, finding["sources"]),
    ).rowcount
    if back:
        return
    settled = conn.execute(
        "SELECT 1 FROM cmap.open_question WHERE why = %s AND source_ids @> %s::uuid[] LIMIT 1",
        (why, finding["sources"]),
    ).fetchone()
    if settled is None:
        rel_a, rel_b = ({"description": text} for text in finding["descriptions"])
        things = {thing for side in "ab" for thing in finding[side]["things"] if thing}
        _write_gap(
            conn,
            _gap_question(finding["kind"], rel_a, rel_b),
            finding["summary"],
            sorted(things),
            finding["sources"],
        )


def _settle_repeats(conn: Any) -> dict[str, int]:
    """Point each stored disagreement to the first one with the same sentences.

    A repeat is marked, never deleted, and opens again when the first one goes.
    Its waiting question closes only if the first one has its own."""
    heads: list[dict[str, Any]] = []
    mark: list[tuple[dict[str, Any], dict[str, Any]]] = []
    reopen: list[dict[str, Any]] = []
    for finding in _findings(conn):
        if finding["status"] == "resolved":
            heads.append(finding)
            continue
        if finding["status"] != "open" and not finding["marked"]:
            continue
        known = _known_as(heads, finding["a"], finding["b"])
        if known is None:
            if finding["marked"]:
                reopen.append(finding)
            if finding["live"]:
                heads.append(finding)
        elif finding["status"] == "open" or finding["repeats"] != known["id"]:
            mark.append((finding, known))
    for finding, known in mark:
        conn.execute(
            "UPDATE cmap.contradiction SET status = 'explained', resolution = %s, "
            "repeats = %s::uuid WHERE id = %s::uuid AND (status = 'open' OR resolution = %s)",
            (REPEATED, known["id"], finding["id"], REPEATED),
        )
    conn.execute(
        "UPDATE cmap.contradiction SET status = 'open', resolution = NULL, repeats = NULL "
        "WHERE id = ANY(%s::uuid[]) AND resolution = %s",
        ([finding["id"] for finding in reopen], REPEATED),
    )
    closed = sum(_close_question(conn, finding, known) for finding, known in mark)
    for finding in reopen:
        if finding["live"]:
            _ask_again(conn, finding)
    conn.commit()
    return {
        "repeats_marked": len(mark),
        "repeats_reopened": len(reopen),
        "repeat_questions_closed": closed,
    }


def _gap_question(kind: str, rel_a: dict[str, Any], rel_b: dict[str, Any]) -> str:
    if kind == KIND_POLICY_PRACTICE:
        return (
            f"Why does practice differ from the written policy here: "
            f"“{rel_a['description']}” vs “{rel_b['description']}”?"
        )
    return (
        f"Which statement is correct: “{rel_a['description']}” "
        f"or “{rel_b['description']}”?"
    )


def _store_verdict(
    conn: Any,
    rel_a: dict[str, Any],
    rel_b: dict[str, Any],
    kind: str,
    summary: str,
    repeats: str | None = None,
) -> tuple[bool, bool]:
    """Atomically store one pair verdict if not already seen.

    Serializes concurrent workers on a transaction-scoped advisory lock keyed
    by the canonical relation pair, then re-checks ``_already_seen`` before
    inserting. Returns ``(stored, wrote_gap)``.
    """
    first_id, second_id = pair_key(rel_a["id"], rel_b["id"])
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
        (first_id, second_id),
    )
    if _already_seen(conn, first_id, second_id):
        return False, False
    if repeats is not None:
        conn.execute(
            "INSERT INTO cmap.contradiction "
            "(relation_a, relation_b, kind, summary, status, resolution, repeats) "
            "VALUES (%s::uuid, %s::uuid, %s, %s, 'explained', %s, "
            "(SELECT id FROM cmap.contradiction WHERE id = %s::uuid))",
            (rel_a["id"], rel_b["id"], kind, summary, REPEATED, repeats),
        )
        return True, False
    if kind in (KIND_TRUE, KIND_POLICY_PRACTICE):
        conn.execute(
            "INSERT INTO cmap.contradiction "
            "(relation_a, relation_b, kind, summary, status) "
            "VALUES (%s::uuid, %s::uuid, %s, %s, 'open')",
            (rel_a["id"], rel_b["id"], kind, summary),
        )
        wrote_gap = _write_gap(
            conn,
            _gap_question(kind, rel_a, rel_b),
            summary,
            _entity_ids_for(rel_a, rel_b),
            [rel_a["source_id"], rel_b["source_id"]],
        )
        return True, wrote_gap
    resolution = (
        "dates differ — timeline change, not a conflict; "
        "supersedes-over-time signal for D2"
        if kind == KIND_CHANGED
        else "record only — not a conflict"
    )
    conn.execute(
        "INSERT INTO cmap.contradiction "
        "(relation_a, relation_b, kind, summary, status, resolution) "
        "VALUES (%s::uuid, %s::uuid, %s, %s, 'explained', %s)",
        (rel_a["id"], rel_b["id"], kind, summary, resolution),
    )
    return True, False


def _store_repeat(
    heads: list[dict[str, Any]], rel_a: dict[str, Any], rel_b: dict[str, Any]
) -> bool | None:
    """Store a pair whose two sentences are a finding already; None when they are not."""
    known = _known_as(heads, _side(rel_a), _side(rel_b))
    if known is None:
        return None
    with get_pool().connection() as conn:
        return _store_verdict(
            conn, rel_a, rel_b, known["kind"], known["summary"], known["id"]
        )[0]


# --------------------------------------------------------------------- job


def run_contradictions(
    settings: Settings | None = None, source_id: str | None = None
) -> dict[str, int]:
    """Classify pending pairs, flag PRECEDES cycles, write gaps."""
    cfg = settings if settings is not None else get_settings()
    if source_id is not None:
        with get_pool().connection() as conn:
            unresolved = names_are_due(conn, source_id)
        if unresolved:
            # The immediate interview path must not wait for the debounced resolve.
            from brain.resolve.resolve import run_resolve

            run_resolve(cfg)
    # A full scan leaves linking to the linking worker: some name is always due,
    # so it ran a second linking pass beside that one (2026-12-26). A relation
    # with an unlinked name is not read; a later scan compares it.
    asked = 0
    stats = {
        "pairs_seen": 0,
        "left_for_next_run": 0,
        "compared": 0,
        "conflicts": 0,
        "repeats": 0,
        "changed_over_time": 0,
        "same_or_refinement": 0,
        "cycles": 0,
        "long_cycles": 0,
        "misread_cycles": 0,
        "loops_read_as_none": 0,
        "loops_unread": 0,
        "gaps": 0,
    }
    with ScanFile() as scan:
        with get_pool().connection() as conn:
            _load_relations(conn, scan, source_id)
            _load_seen_pairs(conn, scan)
            heads = _heads(_findings(conn))
            conn.commit()
        stats["pairs_seen"] = scan.find_pairs(source_id)
        steps = scan.step_orders()
        for rel_a, rel_b, group_kind in scan.pairs():
            by_model = not _changed_over_time(rel_a, rel_b)
            if by_model:
                if asked >= MAX_MODEL_PAIRS_PER_RUN:
                    stats["left_for_next_run"] += 1
                    continue
                asked += 1
            with get_pool().connection() as conn:
                worded = _with_words(conn, rel_a, rel_b)
            if worded is None:
                continue
            rel_a, rel_b = worded
            if by_model and (repeats := _store_repeat(heads, rel_a, rel_b)) is not None:
                asked -= 1
                stats["repeats"] += repeats
                continue
            classification, summary = classify_pair(rel_a, rel_b, cfg)
            kind = _CLASS_TO_KIND[classification]
            with get_pool().connection() as conn:
                stored, wrote_gap = _store_verdict(conn, rel_a, rel_b, kind, summary)
                conn.commit()
            if not stored:
                continue
            if kind in (KIND_TRUE, KIND_POLICY_PRACTICE):
                stats["gaps"] += wrote_gap
                stats["conflicts"] += 1
                with get_pool().connection() as conn:
                    heads = _heads(_findings(conn))
            elif kind == KIND_CHANGED:
                stats["changed_over_time"] += 1
            else:
                stats["same_or_refinement"] += 1
            stats["compared"] += 1
            logger.info(
                "contradiction pair %s/%s (%s): %s",
                rel_a["id"],
                rel_b["id"],
                group_kind,
                classification,
            )

    found = precedes_cycles(steps)
    cycles = [cycle for cycle in found if len(cycle["entities"]) <= MAX_CYCLE_STEPS]
    stats["long_cycles"] = len(found) - len(cycles)
    with get_pool().connection() as conn:
        names = {
            str(row[0]): str(row[1])
            for row in conn.execute(
                "SELECT id::text, canonical_name FROM cmap.entity "
                "WHERE id = ANY(%s::uuid[])",
                (
                    sorted({entity_id for cycle in cycles for entity_id in cycle["entities"]}),
                ),
            ).fetchall()
        }
        quotes = {
            row[0]: str(row[1])
            for row in conn.execute(
                "SELECT id::text, quote FROM cmap.relation WHERE id = ANY(%s::uuid[])",
                (sorted({edge for cycle in cycles for edge in cycle["edges"]}),),
            ).fetchall()
        }
        rel_by_id = {rel["id"]: rel for rel in steps}
        new_loops = []
        for cycle in cycles:
            rel_a_id, rel_b_id, summary, names_label = _cycle_record(cycle, names)
            if rel_a_id not in rel_by_id or rel_b_id not in rel_by_id:
                continue
            if _one_sentence([quotes.get(edge, "") for edge in cycle["edges"]]):
                stats["misread_cycles"] += 1
                continue
            # Readers check only the first and last document (#2148), so the ones
            # between must be open to everyone.
            if any(
                rel_by_id[edge]["visibility_scope"] != "workspace"
                for edge in cycle["edges"][1:-1]
            ):
                continue
            if not _loop_stored(conn, summary):
                new_loops.append((cycle, rel_a_id, rel_b_id, summary, names_label))
    # No connection is held while the model reads.
    stats["loops_unread"] = max(0, len(new_loops) - MAX_MODEL_LOOPS_PER_RUN)
    for cycle, rel_a_id, rel_b_id, summary, names_label in new_loops[:MAX_MODEL_LOOPS_PER_RUN]:
        verdict = _loop_is_real(
            [
                {
                    "before": names.get(rel_by_id[edge]["from_entity"], ""),
                    "after": names.get(rel_by_id[edge]["to_entity"], ""),
                    "quote": quotes.get(edge, ""),
                }
                for edge in cycle["edges"]
            ],
            cfg,
        )
        if verdict is None:
            stats["loops_unread"] += 1
            continue
        real, reason = verdict
        with get_pool().connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('precedes_cycle'), hashtext(%s))",
                (summary,),
            )
            if _loop_stored(conn, summary):
                continue
            conn.execute(
                "INSERT INTO cmap.contradiction "
                "(relation_a, relation_b, kind, summary, status, resolution) "
                "VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s)",
                (
                    rel_a_id,
                    rel_b_id,
                    KIND_CYCLE,
                    summary,
                    "open" if real else "explained",
                    None if real else READ_AS_NO_LOOP + reason,
                ),
            )
            if not real:
                stats["loops_read_as_none"] += 1
                continue
            entity_ids: list[str] = []
            for entity_id in cycle["entities"]:
                if entity_id not in entity_ids:
                    entity_ids.append(entity_id)
            source_ids = sorted(
                {
                    rel_by_id[edge]["source_id"]
                    for edge in cycle["edges"]
                    if edge in rel_by_id
                }
            )
            if len(entity_ids) >= 2 and _write_gap(
                conn,
                f"{_LOOP_QUESTION}{names_label}?",
                summary,
                entity_ids,
                source_ids,
            ):
                stats["gaps"] += 1
            stats["cycles"] += 1
    if source_id is None:
        with get_pool().connection() as conn:
            stats |= _rejudge_loops(conn, steps)
            stats |= _settle_repeats(conn)
    logger.info("contradictions %s", stats)
    return stats


def handle_contradictions(job: dict[str, Any]) -> None:
    """Job ``contradictions``: classify pairs and flag cycles."""
    payload = job.get("payload") or {}
    source_id = payload.get("source_id")
    stats = run_contradictions(source_id=str(source_id) if source_id else None)
    job_id = job.get("id")
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{stats}', %s::jsonb) WHERE id = %s",
                (Json(stats), job_id),
            )
            if source_id and stats["left_for_next_run"]:
                # Same source, skipping verdicts already stored by this run. A full
                # scan never goes on by itself: every one finds new pairs, so it went
                # round without end (#3004). The chain queues the next after linking.
                conn.execute(
                    "INSERT INTO cmap.job (kind, payload) "
                    "SELECT 'contradictions', %s::jsonb WHERE NOT EXISTS ("
                    "SELECT 1 FROM cmap.job WHERE kind = 'contradictions' AND state = 'queued' "
                    "AND id <> %s AND payload->>'source_id' IS NOT DISTINCT FROM %s::text)",
                    (Json({"source_id": source_id}), job_id, source_id),
                )
            conn.commit()
    logger.info("contradictions job=%s stats=%s", job_id, stats)


def queue_interview_scan(source_id: str) -> bool:
    """Queue an immediate scoped scan when this source is an interview answer.

    Interview answers enter the pipeline as speaker-attributed transcripts;
    when their relations are extracted this queues the same classifier right
    away (no debounce, no chain wait) so a contradiction with a document is
    caught immediately.
    """
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) "
            "SELECT 'contradictions', jsonb_build_object('source_id', %s::text) "
            "WHERE (EXISTS (SELECT 1 FROM cmap.open_question "
            "        WHERE answer_source_id = %s::uuid) "
            "    OR EXISTS (SELECT 1 FROM cmap.teams_intake "
            "        WHERE source_id = %s::uuid)) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'contradictions' "
            "  AND payload->>'source_id' = %s::text AND state IN ('queued', 'running')) "
            "RETURNING id",
            (source_id, source_id, source_id, source_id),
        ).fetchone()
        conn.commit()
    return row is not None


def after_source_relations(source_id: str) -> None:
    """Relations hook: an interview answer triggers the same path immediately."""
    try:
        queued = queue_interview_scan(source_id)
    except Exception as exc:  # noqa: BLE001 - never break the relations stage
        logger.warning(
            "interview contradiction scan not queued for %s: %s", source_id, exc
        )
        return
    if queued:
        logger.info(
            "queued immediate contradiction scan for interview source %s", source_id
        )


# ------------------------------------------------------------------ surfacing


def _valid_uuids(values: Any) -> list[str]:
    """Return deduplicated canonical UUID strings, skipping malformed values."""
    if isinstance(values, (str, bytes)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        try:
            normalized = str(uuid.UUID(str(item).strip()))
        except (ValueError, AttributeError, TypeError):
            continue
        if normalized not in seen:
            seen.add(normalized)
            out.append(normalized)
    return out


_LIVE_CONFLICT_EVIDENCE = (
    "ra.valid_to IS NULL AND rb.valid_to IS NULL "
    "AND ra.retracted_at IS NULL AND rb.retracted_at IS NULL "
    "AND sa.retracted_at IS NULL AND sb.retracted_at IS NULL"
)


def _both_sides_visible(employee_id: str | None) -> tuple[str, list[Any]]:
    """Predicate for ``sa`` and ``sb``: a conflict is shown only to someone who may
    read both documents, because its summary blends them (#2081). Without an
    employee it means workspace documents only."""
    vis_a, params_a = source_visible_sql("sa", employee_id)
    vis_b, params_b = source_visible_sql("sb", employee_id)
    return f"({vis_a}) AND ({vis_b})", [*params_a, *params_b]


def _disagreement_rows(
    conn: Any, entity_ids: Any | None = None, *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Open conflict rows with both quoted statements and their source titles."""
    visible, visible_params = _both_sides_visible(employee_id)
    scoped_ids = _valid_uuids(entity_ids) if entity_ids is not None else None
    rows = conn.execute(
        "SELECT ct.id::text, ct.kind, ct.summary, "
        "ra.quote, ra.description, ra.rel_type, ra.stance, sa.title, sa.effective_date, "
        "rb.quote, rb.description, rb.rel_type, rb.stance, sb.title, sb.effective_date, "
        "sa.id::text, sb.id::text, ra.id = rb.id "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "WHERE ct.status = 'open' AND ct.kind = ANY(%s) "
        f"AND ({_LIVE_CONFLICT_EVIDENCE}) AND {visible} "
        "AND (%s::uuid[] IS NULL OR EXISTS ("
        "  SELECT 1 FROM cmap.relation r "
        "  JOIN cmap.mention m ON m.id IN (r.from_mention_id, r.to_mention_id) "
        "  WHERE r.id IN (ct.relation_a, ct.relation_b) "
        "  AND m.entity_id = ANY(%s::uuid[]))) "
        "ORDER BY ct.kind, sa.title",
        [list(CONFLICT_KINDS), *visible_params, scoped_ids, scoped_ids],
    ).fetchall()
    return [
        {
            "id": row[0],
            "kind": str(row[1]),
            "source_ids": [row[15], row[16]],
            # The same fact on both sides: employees dispute it (#520 G4).
            "disputed": bool(row[17]),
            "summary": str(row[2]),
            "relation_a": {
                "quote": str(row[3]),
                "description": str(row[4]),
                "rel_type": str(row[5]),
                "stance": str(row[6]),
                "source_title": str(row[7]),
                "effective_date": row[8].isoformat() if row[8] is not None else None,
            },
            "relation_b": {
                "quote": str(row[9]),
                "description": str(row[10]),
                "rel_type": str(row[11]),
                "stance": str(row[12]),
                "source_title": str(row[13]),
                "effective_date": row[14].isoformat() if row[14] is not None else None,
            },
        }
        for row in rows
    ]


def disagreement_evidence(
    conn: Any, entity_ids: Any | None = None, *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Open conflict summaries paired with both contributing sources.

    Reports and answers repeat these lines, so a withheld source is named by its
    system only (#2080)."""
    rows = _disagreement_rows(conn, entity_ids, employee_id=employee_id)[
        :MAX_DISAGREEMENTS
    ]
    titles = shown_titles(
        conn,
        {
            source_id: item[side]["source_title"]
            for item in rows
            for source_id, side in zip(
                item["source_ids"], ("relation_a", "relation_b"), strict=True
            )
        },
    )
    return [
        {
            "text": (
                f"{item['summary']} ({titles[item['source_ids'][0]]})"
                if item["disputed"]
                else f"sources disagree: {item['summary']} "
                f"({' vs '.join(titles[sid] for sid in item['source_ids'])})"
            ),
            "source_ids": item["source_ids"],
        }
        for item in rows
    ]


def disagreement_lines(
    conn: Any, entity_ids: Any | None = None, *, employee_id: str | None = None
) -> list[str]:
    """``sources disagree: ...`` lines for the open conflicts in scope."""
    return [
        item["text"]
        for item in disagreement_evidence(conn, entity_ids, employee_id=employee_id)
    ]


def list_rows(
    conn: Any, *, employee_id: str | None = None, timeline: bool | None = None
) -> list[dict[str, Any]]:
    """Contradiction rows ``employee_id`` may read, with both quoted statements.

    ``timeline`` picks only the recorded changes over time (True) or only the
    rest (False). They are most of the rows, and reading them all from a cold
    disk kept the few real conflicts waiting for half a minute (#1920).
    """
    part = ""
    if timeline is not None:
        part = f"AND ct.kind {'=' if timeline else '<>'} 'changed_over_time' "
    visible, visible_params = _both_sides_visible(employee_id)
    rows = conn.execute(
        "SELECT ct.id::text, ct.kind, ct.status, ct.summary, ct.resolution, "
        "ct.resolved_by::text, "
        "ra.id::text, ra.quote, ra.description, ra.rel_type, ra.stance, "
        "sa.id::text, sa.title, sa.effective_date, "
        "rb.id::text, rb.quote, rb.description, rb.rel_type, rb.stance, "
        "sb.id::text, sb.title, sb.effective_date "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        f"WHERE ct.kind NOT IN ('same', 'refinement') AND ct.repeats IS NULL {part}"
        f"AND (ct.status <> 'open' OR ({_LIVE_CONFLICT_EVIDENCE})) AND {visible} "
        "ORDER BY ct.status, ct.kind, sa.title",
        visible_params,
    ).fetchall()
    # One read for every row's names: two reads per row was 6,000 of them, and
    # the page did not open (#1920).
    members: dict[str, list[dict[str, str]]] = {}
    for rel_id, entity_id, name, entity_type in conn.execute(
        "SELECT DISTINCT r.id::text, m.entity_id::text, e.canonical_name, e.entity_type "
        "FROM cmap.relation r "
        "JOIN cmap.mention m ON m.id = ANY(ARRAY[r.from_mention_id, r.to_mention_id]) "
        "JOIN cmap.entity e ON e.id = m.entity_id "
        "WHERE r.id = ANY(%s::uuid[]) ORDER BY 1, 2",
        (list({rel_id for row in rows for rel_id in (row[6], row[14])}),),
    ).fetchall():
        members.setdefault(rel_id, []).append(
            {"id": entity_id, "name": str(name), "type": str(entity_type)}
        )
    # The other documents that say it too (#3256).
    also: dict[str, list[dict[str, str]]] = {}
    for known_id, source_id, title in conn.execute(
        "SELECT DISTINCT ct.repeats::text, s.id::text, s.title "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "JOIN cmap.source s ON s.id IN (sa.id, sb.id) "
        f"WHERE ct.repeats = ANY(%s::uuid[]) AND {_LIVE_CONFLICT_EVIDENCE} AND {visible} "
        "ORDER BY 1, 3, 2",
        [[row[0] for row in rows if row[1] != KIND_CHANGED], *visible_params],
    ).fetchall():
        also.setdefault(known_id, []).append({"id": source_id, "title": str(title)})
    items: list[dict[str, Any]] = []
    for row in rows:
        entities = list(
            {
                member["id"]: member
                for rel_id in (row[6], row[14])
                for member in members.get(rel_id, [])
            }.values()
        )
        items.append(
            {
                "id": row[0],
                "kind": str(row[1]),
                "status": str(row[2]),
                "summary": str(row[3]),
                "resolution": str(row[4]) if row[4] is not None else None,
                "resolved_by": row[5],
                "relation_a": {
                    "id": row[6],
                    "quote": str(row[7]),
                    "description": str(row[8]),
                    "rel_type": str(row[9]),
                    "stance": str(row[10]),
                    "source_id": row[11],
                    "source_title": str(row[12]),
                    "effective_date": row[13].isoformat()
                    if row[13] is not None
                    else None,
                },
                "relation_b": {
                    "id": row[14],
                    "quote": str(row[15]),
                    "description": str(row[16]),
                    "rel_type": str(row[17]),
                    "stance": str(row[18]),
                    "source_id": row[19],
                    "source_title": str(row[20]),
                    "effective_date": row[21].isoformat()
                    if row[21] is not None
                    else None,
                },
                "entity_ids": [entity["id"] for entity in entities],
                "entities": entities,
                "also_said_in": [
                    source for source in also.get(row[0], []) if source["id"] not in (row[11], row[19])
                ],
            }
        )
    return items


def _entity_contradictions_query(
    entity_id: str, employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """Index-friendly contradiction lookup for one entity (#2289)."""
    rel_sql, rel_params = relation_ids_touching(entity_id)
    visible, visible_params = _both_sides_visible(employee_id)
    sql = (
        f"WITH touched AS MATERIALIZED ({rel_sql}), "
        "ct_ids AS ("
        "  SELECT ct.id FROM cmap.contradiction ct JOIN touched t ON t.id = ct.relation_a "
        "  UNION "
        "  SELECT ct.id FROM cmap.contradiction ct JOIN touched t ON t.id = ct.relation_b"
        ") "
        "SELECT DISTINCT ct.id::text, ct.kind, ct.status, ct.summary, ct.resolution, "
        "sa.title, sb.title, sa.id::text, sb.id::text "
        "FROM ct_ids "
        "JOIN cmap.contradiction ct ON ct.id = ct_ids.id "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "WHERE ct.status <> 'resolved' AND ct.repeats IS NULL "
        "AND ct.kind NOT IN ('same', 'refinement') "
        f"AND (ct.status <> 'open' OR ({_LIVE_CONFLICT_EVIDENCE})) AND {visible} "
        "ORDER BY ct.kind, sa.title"
    )
    return sql, [*rel_params, *visible_params]


def entity_contradictions(
    conn: Any, entity_id: str, *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Contradiction rows touching one entity that ``employee_id`` may read."""
    sql, params = _entity_contradictions_query(entity_id, employee_id)
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "id": row[0],
            "kind": str(row[1]),
            "status": str(row[2]),
            "summary": str(row[3]),
            "resolution": str(row[4]) if row[4] is not None else None,
            "source_a_title": str(row[5]),
            "source_b_title": str(row[6]),
            "source_a_id": row[7],
            "source_b_id": row[8],
        }
        for row in rows
    ]
