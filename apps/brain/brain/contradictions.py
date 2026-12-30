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

A PRECEDES cycle (entity-level, current relations only) is flagged as a
``precedes_cycle`` contradiction without a model call; one of more than
``MAX_CYCLE_STEPS`` steps is only counted in the job's stats. An interview answer
that contradicts a document runs the same classifier immediately (the
relations stage queues a scoped scan when the source is an interview answer).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.function_assign import function_for_label
from brain.llm import message_content, parse_json_reply
from brain.mail_privacy import shown_titles
from brain.relation_lookup import relation_ids_touching
from brain.resolve.waiting import SOURCE_OPEN, names_are_due
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql, written_from_visible_sql

logger = logging.getLogger(__name__)

GAP_WHY_PREFIX = "Sources disagree: "

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "contradiction_compare.md"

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

CONFLICT_REL_TYPES = frozenset({"OWNS", "RESPONSIBLE_FOR", "PRECEDES", "APPROVES"})
STATEMENT_ENTITY_TYPES = frozenset({"Rule", "Metric"})

MAX_TOKENS = 2000
MAX_PAIRS_PER_GROUP = 12
MAX_DISAGREEMENTS = 10
# Passages whose relations one statement reads. The whole map in one statement
# no longer finishes within the 2-minute limit (#520).
CHUNKS_PER_READ = 500
# Model calls one run may make. The other pairs wait for the next run, which
# skips what is stored.
MAX_MODEL_PAIRS_PER_RUN = 300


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
    """Current, entity-resolved relations a pair or a loop can be made of, without
    their words: only pairs that are compared need those (``_with_words``).

    A source closed to everyone (a private paper) is never compared."""
    rows = conn.execute(
        "SELECT r.id::text, r.rel_type, r.stance, fm.entity_id::text, tm.entity_id::text, "
        "fm.entity_type, tm.entity_type, c.source_id::text, s.effective_date, "
        "s.visibility_scope, s.created_at "
        "FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "JOIN cmap.chunk c ON c.id = r.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        f"WHERE {where} AND r.status = 'current' AND r.valid_to IS NULL "
        f"AND r.retracted_at IS NULL AND {SOURCE_OPEN} "
        "AND fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
        # What candidate_pairs groups by; the rest of the map is in no pair.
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
        }
        for row in rows
    ]


def _load_relations(conn: Any, source_id: str | None = None) -> list[dict[str, Any]]:
    """The relations to compare, oldest source first, read in short statements.

    For one source: its own, those on the same names, and every step order.
    ``candidate_pairs`` finds the same pairs in them as in the whole map.
    """
    found: dict[str, dict[str, Any]] = {}

    def read(where: str, *params: Any) -> list[dict[str, Any]]:
        rows = _relations(conn, where, params)
        found.update((rel["id"], rel) for rel in rows)
        return rows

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
    else:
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
    return sorted(found.values(), key=lambda rel: (rel["source_created_at"], rel["id"]))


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
            f"AND r.retracted_at IS NULL AND {SOURCE_OPEN}",
            ([rel_a["id"], rel_b["id"]],),
        ).fetchall()
    }
    if len(words) < 2:
        return None
    return {**rel_a, **words[rel_a["id"]]}, {**rel_b, **words[rel_b["id"]]}


def _pair_key(rel_a: dict[str, Any], rel_b: dict[str, Any]) -> tuple[str, str]:
    return tuple(sorted((rel_a["id"], rel_b["id"])))  # type: ignore[return-value]


def candidate_pairs(
    relations: list[dict[str, Any]],
    source_id: str | None = None,
    seen_pairs: set[tuple[str, str]] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any], str]]:
    """Cross-source conflict-prone pairs, deduped, with the group that found them.

    Groups: same (from, to, rel_type) of kind OWNS/RESPONSIBLE_FOR/PRECEDES/
    APPROVES; statements about the same Rule/Metric entity; policy-vs-practice
    stance pairs on the same (from, to). A scoped run keeps only pairs that
    touch ``source_id``. Already-classified pairs in ``seen_pairs`` are skipped
    before counting against ``MAX_PAIRS_PER_GROUP``.
    """
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    by_triple: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    by_entity: dict[str, list[dict[str, Any]]] = {}
    by_pair: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for rel in relations:
        if rel["rel_type"] in CONFLICT_REL_TYPES:
            key = (rel["from_entity"], rel["to_entity"], rel["rel_type"])
            by_triple.setdefault(key, []).append(rel)
        for entity_id, entity_type in (
            (rel["from_entity"], rel["from_type"]),
            (rel["to_entity"], rel["to_type"]),
        ):
            if entity_type in STATEMENT_ENTITY_TYPES:
                by_entity.setdefault(entity_id, []).append(rel)
        pair = (rel["from_entity"], rel["to_entity"])
        stances = by_pair.setdefault(pair, {"policy": [], "practice": []})
        if rel["stance"] in stances:
            stances[rel["stance"]].append(rel)
    for members in by_triple.values():
        groups.append(("pair", members))
    for members in by_entity.values():
        groups.append(("statement", members))
    for stances in by_pair.values():
        if stances["policy"] and stances["practice"]:
            groups.append(("stance", stances["policy"] + stances["practice"]))

    pairs: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any], str]] = {}
    for group_kind, members in groups:
        picked = 0
        for index, rel_a in enumerate(members):
            for rel_b in members[index + 1 :]:
                if rel_a["source_id"] == rel_b["source_id"]:
                    continue
                if source_id is not None and source_id not in (
                    rel_a["source_id"],
                    rel_b["source_id"],
                ):
                    continue
                key = _pair_key(rel_a, rel_b)
                if key in pairs or (seen_pairs is not None and key in seen_pairs):
                    continue
                pairs[key] = (rel_a, rel_b, group_kind)
                picked += 1
                if picked >= MAX_PAIRS_PER_GROUP:
                    break
            if picked >= MAX_PAIRS_PER_GROUP:
                break
    return sorted(pairs.values(), key=lambda item: _pair_key(item[0], item[1]))


def _load_seen_pairs(conn: Any) -> set[tuple[str, str]]:
    """Canonical ``(min_id, max_id)`` keys already stored in ``cmap.contradiction``."""
    rows = conn.execute(
        "SELECT relation_a::text, relation_b::text FROM cmap.contradiction"
    ).fetchall()
    return {
        tuple(sorted((str(row[0]), str(row[1]))))  # type: ignore[misc]
        for row in rows
    }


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
        if rel["rel_type"] != "PRECEDES":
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
    summary = f"PRECEDES cycle: {label} (relation ids: {', '.join(sorted(edge_ids))})"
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
) -> tuple[bool, bool]:
    """Atomically store one pair verdict if not already seen.

    Serializes concurrent workers on a transaction-scoped advisory lock keyed
    by the canonical relation pair, then re-checks ``_already_seen`` before
    inserting. Returns ``(stored, wrote_gap)``.
    """
    first_id, second_id = _pair_key(rel_a, rel_b)
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
        (first_id, second_id),
    )
    if _already_seen(conn, first_id, second_id):
        return False, False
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
    with get_pool().connection() as conn:
        relations = _load_relations(conn, source_id)
        seen_pairs = _load_seen_pairs(conn)
        pending = candidate_pairs(
            relations, source_id=source_id, seen_pairs=seen_pairs
        )
        conn.commit()
    # Statements about one rule are many and seldom clash, so they come last.
    pending.sort(key=lambda item: item[2] == "statement")

    asked = 0
    stats = {
        "pairs_seen": len(pending),
        "left_for_next_run": 0,
        "compared": 0,
        "conflicts": 0,
        "changed_over_time": 0,
        "same_or_refinement": 0,
        "cycles": 0,
        "long_cycles": 0,
        "gaps": 0,
    }
    for rel_a, rel_b, group_kind in pending:
        if not _changed_over_time(rel_a, rel_b):
            if asked >= MAX_MODEL_PAIRS_PER_RUN:
                stats["left_for_next_run"] += 1
                continue
            asked += 1
        with get_pool().connection() as conn:
            worded = _with_words(conn, rel_a, rel_b)
        if worded is None:
            continue
        rel_a, rel_b = worded
        classification, summary = classify_pair(rel_a, rel_b, cfg)
        kind = _CLASS_TO_KIND[classification]
        with get_pool().connection() as conn:
            stored, wrote_gap = _store_verdict(conn, rel_a, rel_b, kind, summary)
            conn.commit()
        if not stored:
            continue
        if kind in (KIND_TRUE, KIND_POLICY_PRACTICE):
            if wrote_gap:
                stats["gaps"] += 1
            stats["conflicts"] += 1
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

    found = precedes_cycles(relations)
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
        rel_by_id = {rel["id"]: rel for rel in relations}
        for cycle in cycles:
            rel_a_id, rel_b_id, summary, names_label = _cycle_record(cycle, names)
            if rel_a_id not in rel_by_id or rel_b_id not in rel_by_id:
                continue
            # Readers check only the first and last document (#2148), so the ones
            # between must be open to everyone.
            if any(
                rel_by_id[edge]["visibility_scope"] != "workspace"
                for edge in cycle["edges"][1:-1]
            ):
                continue
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('precedes_cycle'), hashtext(%s))",
                (summary,),
            )
            exists = conn.execute(
                "SELECT 1 FROM cmap.contradiction WHERE kind = %s AND summary = %s LIMIT 1",
                (KIND_CYCLE, summary),
            ).fetchone()
            if exists is not None:
                conn.commit()
                continue
            conn.execute(
                "INSERT INTO cmap.contradiction "
                "(relation_a, relation_b, kind, summary, status) "
                "VALUES (%s::uuid, %s::uuid, %s, %s, 'open')",
                (rel_a_id, rel_b_id, KIND_CYCLE, summary),
            )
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
                f"In what order do these steps actually happen: {names_label}?",
                summary,
                entity_ids,
                source_ids,
            ):
                stats["gaps"] += 1
            conn.commit()
            stats["cycles"] += 1
    logger.info("contradictions %s", stats)
    return stats


def _goes_on(conn: Any, job_id: Any, source_id: Any, left: int) -> bool:
    """Whether the next run follows at once: always for one source, and for the
    whole map only while fewer pairs are left than after the scan before. Every
    scan finds new pairs, so it went round without end (#3004)."""
    if source_id or not left:
        return bool(left)
    before = conn.execute(
        "SELECT (payload->'stats'->>'left_for_next_run')::int FROM cmap.job "
        "WHERE kind = 'contradictions' AND state = 'done' AND id <> %s "
        "AND NOT payload ? 'source_id' AND payload->'stats' ? 'left_for_next_run' "
        "ORDER BY finished_at DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    return before is not None and left < before[0]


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
            if _goes_on(conn, job_id, source_id, stats["left_for_next_run"]):
                # Same scope, skipping verdicts already stored by this run. Else the
                # chain queues the next full scan, after newer linking.
                conn.execute(
                    "INSERT INTO cmap.job (kind, payload) "
                    "SELECT 'contradictions', %s::jsonb WHERE NOT EXISTS ("
                    "SELECT 1 FROM cmap.job WHERE kind = 'contradictions' AND state = 'queued' "
                    "AND id <> %s AND payload->>'source_id' IS NOT DISTINCT FROM %s::text)",
                    (Json({"source_id": source_id} if source_id else {}), job_id, source_id),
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
        f"WHERE ct.kind NOT IN ('same', 'refinement') {part}"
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
        "WHERE ct.status <> 'resolved' "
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
