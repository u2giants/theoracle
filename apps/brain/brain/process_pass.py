"""Whole-document process pass (repair plan E2).

Job ``process_pass`` turns a procedure, process description or flowchart into
an ordered, branching step list — the document-level read the paragraph-level
graph cannot make (plan key finding 3). It runs per flow-bearing source (flat
classification labelled its passages ``process``, or the vision reader
recognised a diagram) and, at write time, per Process entity whose steps come
from several sources: a second source's steps merge into the process's one
flow, and structural disagreements become D3 contradictions.

Input to the model is never the raw full text: the source's outline plus its
already-extracted Step/Decision/Role/System entities with verbatim quotes and
the relations/mentions that may ground each step (plan E2). The grounding
contract is locked: every step must cite an existing relation or mention;
steps the model cannot ground are dropped and logged — counts per source under
``cmap.source.read_notes['process_pass']['drop_reasons']`` (the plan E1
read_notes drop-reason pattern, namespaced because E1 owns ``drop_reasons``).
Diagram sources get the same pass: the rendered flowchart edges are order
evidence and arrive in the outline.

The model is resolved through ``brain.seats`` on the ``process`` seat (the
heavy/frontier seat of plan §8); model ids never appear here. Cross-source
merge is deterministic: steps are matched by their Step entity, else by the
sentence they quote; ordering and performer/system disagreements are recorded in
``cmap.contradiction`` (D3 shape; see sql/033), and the merged order anchors new
steps between the shared steps they sit among.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from threading import Lock
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import PASSAGE_KIND_SQL, bulk_read, get_pool, insert_job
from brain.extract.normalize import normalize_name
from brain.flow_words import (
    MIN_QUOTE,
    follow_rebuilt_conversations,
    forget_flow_words,
    still_shared,
)
from brain.llm import is_billing_refusal, message_content, parse_json_reply
from brain.seats import stage_model
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "process_pass.md"

MAX_TOKENS = 8000
# One run's documents; the job's payload may set another ``limit``. The rest waits
# for the next run, so a backlog never becomes one very long or costly job.
MAX_SOURCES_PER_RUN = 100
# While documents are left, a run queues the next one, so many times a day. A
# job's payload may set another ``runs_per_day``; the next one takes it over.
MAX_RUNS_PER_DAY = 5
# A process is shown to everyone, so a file sent along with a message is read only
# once it passed the private-paper check, whatever the switch in ``checked_file_sql``.
PASSED_FILE_SQL = (
    "(s.provider_item_type IS DISTINCT FROM 'attachment' "
    "OR s.file_check IS NOT DISTINCT FROM 'passed')"
)
# So many failed calls in a row: the provider refuses, it is not the document.
MAX_FAILURES_IN_A_ROW = 3
# Drop reasons counted per source in ``read_notes['process_pass']`` (plan E2,
# following the plan E1 read_notes drop-reason pattern).
DROP_REASONS: tuple[str, ...] = (
    "ungrounded_step",
    "unknown_evidence",
    "unknown_entity",
)
# Entity types the pass reads as flow material (plan E2 input contract).
# Person is in the inventory so a messy thread's "Carlos sends the artwork"
# can name Carlos; the step is then lifted onto Carlos's Role (#768 Step 3.1).
INVENTORY_TYPES: tuple[str, ...] = (
    "Process",
    "Step",
    "Decision",
    "Role",
    "System",
    "Person",
)
PROCESS_TYPE = "Process"
FLOW_KIND_LABEL = "true_contradiction"
# Each side of a disagreement must cite a statement that says it: a document that only
# mentions two steps says nothing about their order.
RelationEvidence = dict[str, tuple[str, str, str]]
ORDER_RELATIONS = ("PRECEDES", "HANDS_OFF_TO")
PERFORMER_RELATIONS = ("PERFORMS",)
SYSTEM_RELATIONS = ("USES",)


class ProcessPassError(RuntimeError):
    """Raised when the process pass cannot finish a source."""


# ------------------------------------------------------------------ prompts


def load_process_pass_prompt() -> str:
    """Return the runtime prompt text (plan §8: prompts live in Markdown)."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def process_pass_prompt_hash() -> str:
    """Hash of the prompt file, recorded on every source marker."""
    prompt_sha = hashlib.sha256(load_process_pass_prompt().encode("utf-8")).hexdigest()
    return hashlib.sha256(f"process_pass:{prompt_sha}".encode()).hexdigest()


def build_prompt(
    source_title: str,
    outline: str,
    entities_json: str,
    evidence_json: str,
) -> str:
    """Fill ``prompts/process_pass.md`` for one source."""
    return (
        load_process_pass_prompt()
        .replace("{{source_title}}", source_title)
        .replace("{{outline}}", outline)
        .replace("{{entities_json}}", entities_json)
        .replace("{{evidence_json}}", evidence_json)
    )


def _post_chat(messages: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    """POST one frontier chat-completions request in JSON mode.

    The reply must be JSON: a first reply that is not parses triggers one
    bounded repair re-ask before the stage error is raised (issue #592).
    """
    model = stage_model(settings, "process")
    if model is None:
        raise ProcessPassError("no model on the process seat (BRAIN_FRONTIER_MODEL)")
    return stage_chat(
        "process",
        messages,
        settings,
        model=model,
        temperature=0,
        max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"},
        timeout=180.0,
        error_cls=ProcessPassError,
        label="frontier process pass",
        parse=parse_process_json,
    )


def parse_process_json(content: str) -> dict[str, Any]:
    """Parse one model reply into the flow payload object.

    Fences and framing prose around the JSON are tolerated
    (``brain.llm.parse_json_reply``); anything else is the stage error.
    """
    try:
        payload = parse_json_reply(content)
    except ValueError as exc:
        raise ProcessPassError("process pass response is not JSON") from exc
    if not isinstance(payload, dict):
        raise ProcessPassError("process pass response is not a JSON object")
    return payload


# ------------------------------------------------------------------ context


@dataclass
class EntityInfo:
    """One extracted entity of this source."""

    key: str
    entity_id: str
    entity_type: str
    name: str


@dataclass
class EvidenceItem:
    """One citeable grounding item (relation or mention) under a short key."""

    key: str
    ref_id: str
    kind: str  # 'relation' | 'mention'
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class SourceContext:
    """Everything one pass needs: outline, entities, evidence, candidates."""

    source_id: str
    title: str
    outline: str
    entities: list[EntityInfo]
    evidence: list[EvidenceItem]
    flow_bearing: bool
    diagram: bool

    @property
    def entity_by_key(self) -> dict[str, EntityInfo]:
        return {item.key: item for item in self.entities}

    @property
    def evidence_by_key(self) -> dict[str, EvidenceItem]:
        return {item.key: item for item in self.evidence}


@dataclass
class FlowStepDraft:
    """One validated step, grounded and ready to store."""

    ordinal: int
    model_ordinal: int
    step_entity_id: str | None
    performer_entity_id: str | None
    system_entity_id: str | None
    input: str
    output: str
    decision: str
    branch_of: int | None
    typical_duration: str
    evidence_ids: list[str]
    performer_role_entity_id: str | None = None
    observed_person_entity_ids: list[str] = field(default_factory=list)


# What one source says of a step. ``brain.flow_words`` clears the same ones.
STEP_WORDS = (
    "input",
    "output",
    "decision",
    "typical_duration",
    "performer_entity_id",
    "system_entity_id",
)
# From this likeness on, two steps that quote one sentence are one step (#520).
SAME_STEP = 0.5

# How ``read.vision.render_diagram`` starts a flowchart, after the page's own text.
# ``locator.visual`` only says that a page was read as a picture: product images,
# tables and forms have it too, and they are not processes.
FLOWCHART_HEAD = re.compile(r"^FLOWCHART\b", re.MULTILINE)
FLOWCHART_SQL = "(c.locator->>'visual' = 'true' AND c.text ~ '(?n)^FLOWCHART\\M')"


def _quote_position(text: str, quote: str) -> int:
    at = text.casefold().find((quote or "").casefold())
    return at if at >= 0 else len(text)


def _load_chunks(
    conn: Any, source_id: str
) -> list[tuple[str, int, str, str | None, dict[str, Any]]]:
    rows = conn.execute(
        f"SELECT id::text, ordinal, text, {PASSAGE_KIND_SQL}, locator "
        "FROM cmap.chunk c WHERE source_id = %s ORDER BY ordinal",
        (source_id,),
    ).fetchall()
    return [(str(r[0]), int(r[1]), str(r[2]), r[3], r[4] or {}) for r in rows]


def _build_outline(
    chunks: list[tuple[str, int, str, str | None, dict[str, Any]]],
) -> tuple[str, bool]:
    """One outline line per passage; a diagram chunk carries its edge list.

    The outline is structure, not raw prose: a heading line per passage. A
    rendered diagram (vision output) is included in full because its edges are
    the best evidence of step order (plan E2).
    """
    lines: list[str] = []
    diagram = False
    for _chunk_id, ordinal, text, passage_kind, _locator in chunks:
        if FLOWCHART_HEAD.search(text):
            diagram = True
            lines.append(f"[{ordinal}] (diagram)\n{text.strip()}")
            continue
        head = next((line for line in text.strip().splitlines() if line.strip()), "")
        lines.append(f"[{ordinal}] ({passage_kind or '-'}) {head[:160]}")
    return "\n".join(lines), diagram


def _load_context(conn: Any, source_id: str) -> SourceContext:
    """Build one source's outline, entity inventory and citeable evidence."""
    row = conn.execute(
        "SELECT title FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    if row is None:
        raise ProcessPassError(f"source {source_id} not found")
    title = str(row[0])
    chunks = _load_chunks(conn, source_id)
    outline, diagram = _build_outline(chunks)
    flow_bearing = diagram or any(kind == "process" for _c, _o, _t, kind, _l in chunks)
    text_by_chunk = {chunk_id: text for chunk_id, _o, text, _k, _l in chunks}
    ordinal_by_chunk = {chunk_id: ordinal for chunk_id, ordinal, _t, _k, _l in chunks}

    mentions = conn.execute(
        "SELECT m.id::text, m.entity_type, m.surface_name, m.quote, m.entity_id::text, "
        "m.chunk_id::text FROM cmap.mention m "
        "JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE c.source_id = %s AND m.entity_type = ANY(%s) AND m.entity_id IS NOT NULL",
        (source_id, list(INVENTORY_TYPES)),
    ).fetchall()
    groups: dict[str, dict[str, Any]] = {}
    for _mention_id, entity_type, surface, _quote, entity_id, _chunk_id in mentions:
        groups.setdefault(
            str(entity_id), {"entity_type": str(entity_type), "name": str(surface)}
        )
    # Deterministic key order: reading order of each entity's first quote.
    first_seen: dict[str, tuple[int, int, str, str]] = {}
    for _mention_id, entity_type, surface, quote, entity_id, chunk_id in mentions:
        position = _quote_position(text_by_chunk.get(str(chunk_id), ""), str(quote))
        key_at = (
            ordinal_by_chunk.get(str(chunk_id), 0),
            position,
            str(entity_type),
            str(surface),
        )
        current = first_seen.get(str(entity_id))
        if current is None or key_at < current:
            first_seen[str(entity_id)] = key_at
    entities: list[EntityInfo] = []
    for entity_id, _at in sorted(first_seen.items(), key=lambda item: item[1]):
        group = groups[entity_id]
        entities.append(
            EntityInfo(
                key=f"e{len(entities) + 1}",
                entity_id=entity_id,
                entity_type=str(group["entity_type"]),
                name=str(group["name"]),
            )
        )

    evidence: list[EvidenceItem] = []
    relation_rows = conn.execute(
        "SELECT r.id::text, r.rel_type, r.description, r.quote, "
        "fm.surface_name, tm.surface_name, r.chunk_id::text "
        "FROM cmap.relation r JOIN cmap.chunk c ON c.id = r.chunk_id "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "WHERE c.source_id = %s",
        (source_id,),
    ).fetchall()
    relation_items = []
    for (
        rel_id,
        rel_type,
        description,
        quote,
        from_name,
        to_name,
        chunk_id,
    ) in relation_rows:
        relation_items.append(
            (
                ordinal_by_chunk.get(str(chunk_id), 0),
                _quote_position(text_by_chunk.get(str(chunk_id), ""), str(quote)),
                EvidenceItem(
                    key="",
                    ref_id=str(rel_id),
                    kind="relation",
                    payload={
                        "kind": "relation",
                        "type": str(rel_type),
                        "from": str(from_name),
                        "to": str(to_name),
                        "description": str(description),
                        "quote": str(quote),
                    },
                ),
            )
        )
    for _at, _pos, item in sorted(relation_items, key=lambda entry: entry[:2]):
        item.key = f"r{len(evidence) + 1}"
        evidence.append(item)

    all_mentions = conn.execute(
        "SELECT m.id::text, m.entity_type, m.surface_name, m.quote, m.chunk_id::text "
        "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "WHERE c.source_id = %s",
        (source_id,),
    ).fetchall()
    mention_items = []
    for mention_id, entity_type, surface, quote, chunk_id in all_mentions:
        mention_items.append(
            (
                ordinal_by_chunk.get(str(chunk_id), 0),
                _quote_position(text_by_chunk.get(str(chunk_id), ""), str(quote)),
                EvidenceItem(
                    key="",
                    ref_id=str(mention_id),
                    kind="mention",
                    payload={
                        "kind": "mention",
                        "type": str(entity_type),
                        "name": str(surface),
                        "quote": str(quote),
                    },
                ),
            )
        )
    for _at, _pos, item in sorted(mention_items, key=lambda entry: entry[:2]):
        item.key = f"m{len(evidence) + 1}"
        evidence.append(item)

    return SourceContext(
        source_id=source_id,
        title=title,
        outline=outline,
        entities=entities,
        evidence=evidence,
        flow_bearing=flow_bearing,
        diagram=diagram,
    )


# --------------------------------------------------------------- validation


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _resolve_entity(
    raw: dict[str, Any],
    field_name: str,
    entity_by_key: dict[str, EntityInfo],
    drops: dict[str, int],
) -> str | None:
    """One entity field: an invented key is counted and never written."""
    key = _text(raw.get(field_name))
    if not key:
        return None
    info = entity_by_key.get(key)
    if info is None:
        drops["unknown_entity"] += 1
        return None
    return info.entity_id


def validate_steps(
    payload: dict[str, Any],
    entity_by_key: dict[str, EntityInfo],
    evidence_by_key: dict[str, EvidenceItem],
) -> tuple[list[FlowStepDraft], dict[str, int]]:
    """Keep only steps grounded in existing relations or mentions (plan E2).

    A step whose ``evidence`` holds no key that resolves is dropped and counted
    under ``ungrounded_step`` — never kept on trust and never silently lost.
    An entity key the model invented is counted under ``unknown_entity`` and
    the field is left empty (the invented id is never written). An unknown
    evidence key on an otherwise grounded step is counted under
    ``unknown_evidence`` and only that citation is dropped.
    """
    drops = dict.fromkeys(DROP_REASONS, 0)
    steps: list[FlowStepDraft] = []
    raw_steps = payload.get("steps") or []
    if not isinstance(raw_steps, list):
        raw_steps = []
    for position, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            drops["ungrounded_step"] += 1
            continue
        model_ordinal = raw.get("ordinal")
        try:
            model_ordinal = int(model_ordinal)
        except (TypeError, ValueError):
            model_ordinal = position + 1
        relation_ids: list[str] = []
        mention_ids: list[str] = []
        for key in raw.get("evidence") or []:
            item = evidence_by_key.get(str(key).strip())
            if item is None:
                drops["unknown_evidence"] += 1
                continue
            if item.kind == "relation":
                relation_ids.append(item.ref_id)
            else:
                mention_ids.append(item.ref_id)
        evidence_ids = [*relation_ids, *mention_ids]
        if not evidence_ids:
            drops["ungrounded_step"] += 1
            continue

        branch_of = raw.get("branch_of")
        try:
            branch_of = int(branch_of) if branch_of else None
        except (TypeError, ValueError):
            branch_of = None
        steps.append(
            FlowStepDraft(
                ordinal=0,
                model_ordinal=model_ordinal,
                step_entity_id=_resolve_entity(raw, "step_key", entity_by_key, drops),
                performer_entity_id=_resolve_entity(
                    raw, "performer_key", entity_by_key, drops
                ),
                system_entity_id=_resolve_entity(
                    raw, "system_key", entity_by_key, drops
                ),
                input=_text(raw.get("input")),
                output=_text(raw.get("output")),
                decision=_text(raw.get("decision")),
                branch_of=branch_of,
                typical_duration=_text(raw.get("typical_duration")),
                evidence_ids=list(dict.fromkeys(evidence_ids)),
            )
        )
    steps.sort(key=lambda step: step.model_ordinal)
    by_model = {step.model_ordinal: index + 1 for index, step in enumerate(steps)}
    for index, step in enumerate(steps):
        step.ordinal = index + 1
        if step.branch_of is not None and step.branch_of > 0:
            step.branch_of = by_model.get(step.branch_of)
        else:
            step.branch_of = None
    return steps, drops


# ----------------------------------------------------------- model + merge


def _call_model(context: SourceContext, settings: Settings) -> dict[str, Any]:
    entities_json = json.dumps(
        [
            {
                "key": item.key,
                "type": item.entity_type,
                # Its quotes stand in the evidence, once.
                "name": item.name,
            }
            for item in context.entities
        ],
        ensure_ascii=False,
    )
    evidence_json = json.dumps(
        [dict(item.payload, key=item.key) for item in context.evidence],
        ensure_ascii=False,
    )
    prompt = build_prompt(context.title, context.outline, entities_json, evidence_json)
    body = _post_chat([{"role": "user", "content": prompt}], settings)
    return parse_process_json(message_content(body))


def _attribute_process(
    payload: dict[str, Any], context: SourceContext, conn: Any
) -> str | None:
    """The Process entity this flow belongs to (never invented).

    1. a cited ``process_key`` that resolves to a Process entity;
    2. the Process entity with the name closest to the title: the same name, or
       one of the two holds all words of the other, in order and at least two.
       A single word such as "update" or "request" says too little.

    Not the source's only Process entity: a document can name one in passing (#520).
    """
    key = _text(payload.get("process_key"))
    info = context.entity_by_key.get(key)
    if info is not None and info.entity_type == PROCESS_TYPE:
        return info.entity_id
    title = normalize_name(_text(payload.get("title")) or context.title, PROCESS_TYPE)
    if not title:
        return None
    # Corrections can leave only the old name or type on an alias. Read current
    # processes and their names together, without per-process mention reads (#520).
    rows = conn.execute(
        "SELECT e.id::text, e.canonical_name, a.normalized_name "
        "FROM cmap.entity e LEFT JOIN cmap.entity_alias a ON a.entity_id = e.id "
        "WHERE e.entity_type = %s",
        (PROCESS_TYPE,),
    )
    best: tuple[int, str] | None = None
    for entity_id, canonical, alias in rows:
        for name in (normalize_name(canonical, PROCESS_TYPE), alias):
            if name and (
                name == title
                or (" " in name and f" {name} " in f" {title} ")
                or (" " in title and f" {title} " in f" {name} ")
            ):
                rank = (abs(len(name) - len(title)), entity_id)
                if best is None or rank < best:
                    best = rank
    return best[1] if best else None


@dataclass
class MergeConflict:
    """One cross-source disagreement destined for ``cmap.contradiction``."""

    relation_a: str
    relation_b: str
    summary: str


def _first_evidence(
    step: Any, relations: RelationEvidence, says: tuple[str, ...],
    source: str | None, target: str | None,
) -> str | None:
    """First citation supporting this exact directed claim, skipping mentions."""
    ids = getattr(step, "evidence_ids", None)
    if ids is None:
        ids = step.get("evidence_relation_ids") or []
    for value in ids:
        claim = relations.get(str(value))
        if claim and claim[0] in says and claim[1:] == (source, target):
            return str(value)
    return None


def _relation_evidence(
    conn: Any, existing: list[dict[str, Any]], new: list[FlowStepDraft]
) -> RelationEvidence:
    """Resolve cited relations to their type and directed entity pair."""
    ids = {
        str(value)
        for row in existing
        for value in row.get("evidence_relation_ids") or []
        if value
    }
    ids.update(value for step in new for value in step.evidence_ids if value)
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT r.id::text, r.rel_type, fm.entity_id::text, tm.entity_id::text "
        "FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "WHERE r.id = ANY(%s::uuid[])",
        (sorted(ids),),
    ).fetchall()
    return {
        relation_id: (rel_type, source, target)
        for relation_id, rel_type, source, target in rows
        if source and target
    }


def _plain_quotes(
    conn: Any, existing: list[dict[str, Any]], new: list[FlowStepDraft]
) -> dict[str, str]:
    """The words of each cited quote, without case and punctuation; short ones left out."""
    ids = {str(v) for row in existing for v in row.get("evidence_relation_ids") or []}
    ids |= {value for draft in new for value in draft.evidence_ids}
    rows = conn.execute(
        "SELECT id::text, quote FROM cmap.relation WHERE id = ANY(%(ids)s::uuid[]) "
        "UNION ALL SELECT id::text, quote FROM cmap.mention WHERE id = ANY(%(ids)s::uuid[])",
        {"ids": sorted(ids)},
    ).fetchall()
    plain = {str(key): re.sub(r"\W+", " ", str(quote).casefold()).strip() for key, quote in rows}
    return {key: quote for key, quote in plain.items() if len(quote) >= MIN_QUOTE}


def _likeness(row: dict[str, Any], draft: FlowStepDraft) -> float:
    """How much of what two steps take in, give out and decide is the same, 0 to 1."""
    # Shared wording can outweigh opposite outcomes, even with the same input.
    def outcomes(text: str) -> set[str]:
        return set(re.findall(r"\b(?:approved|rejected)\b", text.casefold()))

    for name in STEP_WORDS[:3]:
        old = outcomes(row.get(name) or "")
        new = outcomes(getattr(draft, name) or "")
        if old and new and old.isdisjoint(new):
            return 0.0
    one, two = (
        _word_parts(" ".join(str(v or "") for v in values).casefold())
        for values in (
            [row.get(name) for name in STEP_WORDS[:3]],
            [getattr(draft, name) for name in STEP_WORDS[:3]],
        )
    )
    return 2 * len(one & two) / ((len(one) + len(two)) or 1)


def _word_parts(text: str) -> set[str]:
    """The starts of the longer words, and Chinese, which has no spaces, by pairs."""
    chinese = re.findall(r"[\u3400-\u9fff]+", text)
    pairs = {run[i : i + 2] for run in chinese for i in range(max(1, len(run) - 1))}
    words = re.findall(r"\w+", re.sub(r"[\u3400-\u9fff]+", " ", text))
    longer = {word[:6].rstrip("s") for word in words if len(word) > 3}
    return pairs | longer or set(words)


def _add_repeats(
    existing: list[dict[str, Any]], new: list[FlowStepDraft], quotes: dict[str, str]
) -> list[FlowStepDraft]:
    """Give a step that is there already its new proof; return the steps left to place.

    A standing rule is printed under many emails. Its steps often have no Step entity
    to match by, and each email added them again (#520). A stored step that quotes
    the same sentence and says the same is the same step. The sentence alone does not
    prove it: about four in ten stored pairs that share one were different steps.
    Reserve exact Step matches for _merge_steps. Each remaining stored step can
    take at most one match from this source.
    """
    named = {draft.step_entity_id for draft in new if draft.step_entity_id}
    said = [
        {quotes[v] for v in map(str, row.get("evidence_relation_ids") or []) if v in quotes}
        for row in existing
    ]
    stored = {str(row["step_entity_id"]) for row in existing if row.get("step_entity_id")}
    taken = {n for n, row in enumerate(existing) if str(row.get("step_entity_id")) in named}
    rest: list[FlowStepDraft] = []
    for draft in new:
        mine = {quotes[v] for v in draft.evidence_ids if v in quotes}
        same = [
            (likeness, -n)
            for n, row in enumerate(existing)
            if n not in taken
            and not (draft.step_entity_id and row.get("step_entity_id"))
            and not mine.isdisjoint(said[n])
            and (
                (likeness := _likeness(row, draft)) >= SAME_STEP
                # Its words were taken out: only the sentence is left to go by.
                or not any(row.get(name) for name in STEP_WORDS)
            )
        ]
        best = max(same, default=None)
        if best is None or draft.step_entity_id in stored:
            rest.append(draft)
            continue
        row = existing[-best[1]]
        taken.add(-best[1])
        if draft.step_entity_id:
            row["step_entity_id"] = draft.step_entity_id
        held = [str(value) for value in row.get("evidence_relation_ids") or []]
        evidence = [*held, *draft.evidence_ids]
        if not any(row.get(name) for name in STEP_WORDS):
            # The first evidence is always from the source of the step's words.
            row.update({name: getattr(draft, name) for name in STEP_WORDS})
            evidence = [*draft.evidence_ids, *held]
        row["evidence_relation_ids"] = list(dict.fromkeys(evidence))
        row["observed_person_entity_ids"] = list(
            dict.fromkeys(
                [*(row.get("observed_person_entity_ids") or []), *draft.observed_person_entity_ids]
            )
        )
        if not row.get("performer_role_entity_id"):
            row["performer_role_entity_id"] = draft.performer_role_entity_id
    return rest


def _entity_names(
    conn: Any, existing: list[dict[str, Any]], new: list[FlowStepDraft]
) -> dict[str, str]:
    """Canonical names of every step entity the merge touches (summaries)."""
    ids = {item.step_entity_id for item in new if item.step_entity_id}
    ids.update(str(row.get("step_entity_id") or "") for row in existing)
    ids.discard("")
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id::text, canonical_name FROM cmap.entity WHERE id = ANY(%s::uuid[])",
        (sorted(ids),),
    ).fetchall()
    return {str(entity_id): str(name) for entity_id, name in rows}


def _merge_steps(  # noqa: C901 - over the limit before the check existed
    existing: list[dict[str, Any]],
    new: list[FlowStepDraft],
    names: dict[str, str] | None = None,
    relations: RelationEvidence | None = None,
) -> tuple[list[FlowStepDraft], list[MergeConflict]]:
    """Merge one source's steps into the flow already on disk.

    Steps are matched by their Step entity. A different relative order of two
    shared steps, or a different performer/system for one shared step, is a
    disagreement between sources when both cite a statement about it: it becomes
    a ``MergeConflict`` (recorded as a D3 contradiction). The stored side always
    keeps its values. Unmatched steps
    are placed after the nearest shared predecessor (before the nearest shared
    successor, else at the end), so the merged order honours both sources.
    """
    labels = names or {}
    claims = relations or {}

    def _label(entity_id: str | None) -> str:
        return labels.get(entity_id or "", entity_id or "")

    conflicts: list[MergeConflict] = []
    matched: dict[str, tuple[dict[str, Any], FlowStepDraft]] = {}
    for draft in new:
        if draft.step_entity_id is None:
            continue
        for row in existing:
            if str(row.get("step_entity_id") or "") == draft.step_entity_id:
                matched[draft.step_entity_id] = (row, draft)
                break
    # Order disagreements between shared steps.
    shared = [(row, draft) for row, draft in matched.values()]
    for i in range(len(shared)):
        for j in range(i + 1, len(shared)):
            row_a, draft_a = shared[i]
            row_b, draft_b = shared[j]
            existing_order = int(row_a["ordinal"]) < int(row_b["ordinal"])
            new_order = draft_a.model_ordinal < draft_b.model_ordinal
            if existing_order == new_order:
                continue
            first = (row_a, draft_a) if existing_order else (row_b, draft_b)
            second = (row_b, draft_b) if existing_order else (row_a, draft_a)
            before, after = first[1].step_entity_id, second[1].step_entity_id
            relation_a = _first_evidence(first[0], claims, ORDER_RELATIONS, before, after)
            relation_b = _first_evidence(second[1], claims, ORDER_RELATIONS, after, before)
            if relation_a and relation_b:
                conflicts.append(
                    MergeConflict(
                        relation_a=relation_a,
                        relation_b=relation_b,
                        summary=(
                            "Sources disagree on step order: "
                            f"'{_label(second[1].step_entity_id)}' follows "
                            f"'{_label(first[1].step_entity_id)}' in one account "
                            "and precedes it in another."
                        ),
                    )
                )
            else:
                logger.info(
                    "process_pass merge order conflict skipped (missing relation evidence): "
                    "step_a=%s step_b=%s",
                    first[1].step_entity_id,
                    second[1].step_entity_id,
                )
    # Performer / system disagreements on a shared step.
    for row, draft in matched.values():
        for field_name, label, says in (
            ("performer_entity_id", "performer", PERFORMER_RELATIONS),
            ("system_entity_id", "system", SYSTEM_RELATIONS),
        ):
            stored = str(row.get(field_name) or "")
            incoming = getattr(draft, field_name) or ""
            if field_name == "performer_entity_id":
                # Two people in the same lifted Role agree (#768 Step 3.1).
                stored_role = str(row.get("performer_role_entity_id") or "")
                incoming_role = draft.performer_role_entity_id or ""
                if stored_role and stored_role == incoming_role:
                    continue
            if stored and incoming and stored != incoming:
                step_id = draft.step_entity_id
                # PERFORMS goes from the original doer to the step, USES from the step.
                if field_name == "performer_entity_id":
                    relation_a = _first_evidence(row, claims, says, stored, step_id)
                    relation_b = _first_evidence(draft, claims, says, incoming, step_id)
                else:
                    relation_a = _first_evidence(row, claims, says, step_id, stored)
                    relation_b = _first_evidence(draft, claims, says, step_id, incoming)
                if relation_a and relation_b:
                    conflicts.append(
                        MergeConflict(
                            relation_a=relation_a,
                            relation_b=relation_b,
                            summary=(
                                f"Sources disagree on the {label} of step "
                                f"'{_label(draft.step_entity_id)}'."
                            ),
                        )
                    )
                else:
                    logger.info(
                        "process_pass merge %s conflict skipped (missing relation evidence): step=%s",
                        label,
                        draft.step_entity_id,
                    )
    # Placement: keep the stored order, anchor new steps between shared ones.
    merged: list[FlowStepDraft] = [
        FlowStepDraft(
            ordinal=index + 1,
            model_ordinal=int(row["ordinal"]),
            step_entity_id=str(row["step_entity_id"])
            if row.get("step_entity_id")
            else None,
            performer_entity_id=(
                str(row["performer_entity_id"])
                if row.get("performer_entity_id")
                else None
            ),
            system_entity_id=(
                str(row["system_entity_id"]) if row.get("system_entity_id") else None
            ),
            input=str(row.get("input") or ""),
            output=str(row.get("output") or ""),
            decision=str(row.get("decision") or ""),
            branch_of=int(row["branch_of"]) if row.get("branch_of") else None,
            typical_duration=str(row.get("typical_duration") or ""),
            evidence_ids=[
                str(value) for value in row.get("evidence_relation_ids") or []
            ],
            performer_role_entity_id=(
                str(row["performer_role_entity_id"])
                if row.get("performer_role_entity_id")
                else None
            ),
            observed_person_entity_ids=[
                str(value) for value in row.get("observed_person_entity_ids") or []
            ],
        )
        for index, row in enumerate(
            sorted(existing, key=lambda item: int(item["ordinal"]))
        )
    ]
    for _row, draft in matched.values():
        target = next(
            (item for item in merged if item.step_entity_id == draft.step_entity_id),
            None,
        )
        if target is not None:
            # The first evidence is always from the source of the step's words.
            evidence = [*target.evidence_ids, *draft.evidence_ids]
            if not any(getattr(target, name) for name in STEP_WORDS):
                for name in STEP_WORDS:
                    setattr(target, name, getattr(draft, name))
                evidence = [*draft.evidence_ids, *target.evidence_ids]
            target.evidence_ids = list(dict.fromkeys(evidence))
            target.observed_person_entity_ids = list(
                dict.fromkeys(
                    [
                        *target.observed_person_entity_ids,
                        *draft.observed_person_entity_ids,
                    ]
                )
            )
            if target.performer_role_entity_id is None:
                target.performer_role_entity_id = draft.performer_role_entity_id
    for draft in new:
        if draft.step_entity_id is not None and draft.step_entity_id in matched:
            continue
        insert_at = len(merged)
        # Anchor: nearest shared predecessor in the new source's order.
        anchor = None
        for other in new:
            if other is draft:
                break
            if other.step_entity_id is not None and other.step_entity_id in matched:
                anchor = other.step_entity_id
        if anchor is not None:
            for index, item in enumerate(merged):
                if item.step_entity_id == anchor:
                    insert_at = index + 1
                    break
        else:
            successor = None
            for other in new:
                if other is draft:
                    continue
                if other.model_ordinal > draft.model_ordinal and (
                    other.step_entity_id is not None and other.step_entity_id in matched
                ):
                    successor = other.step_entity_id
                    break
            if successor is not None:
                for index, item in enumerate(merged):
                    if item.step_entity_id == successor:
                        insert_at = index
                        break
        merged.insert(insert_at, draft)
    for index, item in enumerate(merged):
        item.ordinal = index + 1
    return merged, conflicts


def _record_conflicts(conn: Any, conflicts: list[MergeConflict]) -> int:
    """Write merge disagreements as D3 contradictions (idempotent).

    D3 seam: ``cmap.contradiction`` is D3's table (sql/032 shape, provisioned
    by sql/033 until D3 lands). ``kind`` uses D3's vocabulary: a cross-source
    flow disagreement is a true contradiction. An identical (or mirrored) pair
    is never recorded twice. Both endpoints must exist in ``cmap.relation``
    (``flow_step.evidence_relation_ids`` also holds ``cmap.mention`` ids).
    """
    if not conflicts:
        return 0
    written = 0
    for conflict in conflicts:
        if not conflict.relation_a or not conflict.relation_b:
            logger.warning(
                "process_pass skipping conflict with empty relation id: "
                "relation_a=%r relation_b=%r",
                conflict.relation_a,
                conflict.relation_b,
            )
            continue
        existing = conn.execute(
            "SELECT 1 FROM cmap.contradiction WHERE kind = %s AND "
            "((relation_a = %s AND relation_b = %s) OR (relation_a = %s AND relation_b = %s)) "
            "LIMIT 1",
            (
                FLOW_KIND_LABEL,
                conflict.relation_a,
                conflict.relation_b,
                conflict.relation_b,
                conflict.relation_a,
            ),
        ).fetchone()
        if existing is not None:
            continue
        cur = conn.execute(
            "INSERT INTO cmap.contradiction "
            "(relation_a, relation_b, kind, summary, status) "
            "SELECT %s::uuid, %s::uuid, %s::text, %s::text, 'open' "
            "WHERE EXISTS (SELECT 1 FROM cmap.relation WHERE id = %s::uuid) "
            "AND EXISTS (SELECT 1 FROM cmap.relation WHERE id = %s::uuid)",
            (
                conflict.relation_a,
                conflict.relation_b,
                FLOW_KIND_LABEL,
                conflict.summary,
                conflict.relation_a,
                conflict.relation_b,
            ),
        )
        if cur.rowcount == 0:
            logger.warning(
                "process_pass skipping conflict without cmap.relation grounding: "
                "relation_a=%s relation_b=%s",
                conflict.relation_a,
                conflict.relation_b,
            )
            continue
        written += cur.rowcount
    return written


def _function_for(conn: Any, process_entity_id: str, source_id: str) -> str | None:
    """The strongest function of the process entity, else of the source."""
    for sql, params in (
        (
            "SELECT function_id::text FROM cmap.entity_function "
            "WHERE entity_id = %s ORDER BY weight DESC LIMIT 1",
            (process_entity_id,),
        ),
        (
            "SELECT function_id::text FROM cmap.source_function "
            "WHERE source_id = %s ORDER BY weight DESC LIMIT 1",
            (source_id,),
        ),
    ):
        row = conn.execute(sql, params).fetchone()
        if row is not None and row[0]:
            return str(row[0])
    return None


def _write_flow(
    conn: Any,
    process_entity_id: str,
    source_id: str,
    payload: dict[str, Any],
    steps: list[FlowStepDraft],
) -> tuple[int, int]:
    """Store one source's steps on the process's single flow; return counts.

    The first source creates the flow; later sources merge into it and any
    disagreement is returned as conflicts for the D3 contradiction store.
    Re-running a source replaces its own contribution first, so the write
    stays idempotent under a prompt change.
    """
    lift_step_performers(conn, steps)
    row = conn.execute(
        "SELECT id::text, title, trigger, outcome, version, sources "
        "FROM cmap.process_flow WHERE process_entity_id = %s",
        (process_entity_id,),
    ).fetchone()
    title = (
        _text(payload.get("title")) or _text(payload.get("title_en")) or "Process flow"
    )
    trigger = _text(payload.get("trigger"))
    outcome = _text(payload.get("outcome"))
    if row is None:
        flow_id = str(
            conn.execute(
                "INSERT INTO cmap.process_flow "
                "(process_entity_id, function_id, title, trigger, outcome, version, sources) "
                "VALUES (%s, %s, %s, %s, %s, 1, %s::uuid[]) RETURNING id",
                (
                    process_entity_id,
                    _function_for(conn, process_entity_id, source_id),
                    title,
                    trigger,
                    outcome,
                    [source_id],
                ),
            ).fetchone()[0]
        )
        for step in steps:
            _insert_step(conn, flow_id, step)
        return 1, 0

    flow_id = str(row[0])
    # Replace this source's own contribution before merging fresh steps.
    conn.execute(
        "DELETE FROM cmap.flow_step WHERE flow_id = %s AND "
        "evidence_relation_ids != '{}' AND evidence_relation_ids <@ ("
        "  SELECT COALESCE(array_agg(x.id), '{}') FROM ("
        "    SELECT r.id FROM cmap.relation r "
        "      JOIN cmap.chunk c ON c.id = r.chunk_id WHERE c.source_id = %s"
        "    UNION ALL"
        "    SELECT m.id FROM cmap.mention m "
        "      JOIN cmap.chunk c ON c.id = m.chunk_id WHERE c.source_id = %s"
        "  ) x)",
        (flow_id, source_id, source_id),
    )
    existing = [
        {
            "ordinal": int(item[0]),
            "step_entity_id": str(item[1]) if item[1] else None,
            "performer_entity_id": str(item[2]) if item[2] else None,
            "system_entity_id": str(item[3]) if item[3] else None,
            "input": str(item[4] or ""),
            "output": str(item[5] or ""),
            "decision": str(item[6] or ""),
            "branch_of": int(item[7]) if item[7] else None,
            "typical_duration": str(item[8] or ""),
            "evidence_relation_ids": [str(value) for value in item[9] or []],
            "performer_role_entity_id": str(item[10]) if item[10] else None,
            "observed_person_entity_ids": [str(value) for value in item[11] or []],
        }
        for item in conn.execute(
            "SELECT ordinal, step_entity_id, performer_entity_id, system_entity_id, "
            "input, output, decision, branch_of, typical_duration, evidence_relation_ids, "
            "performer_role_entity_id, observed_person_entity_ids "
            "FROM cmap.flow_step WHERE flow_id = %s ORDER BY ordinal",
            (flow_id,),
        ).fetchall()
    ]
    steps = _add_repeats(existing, steps, _plain_quotes(conn, existing, steps))
    merged, conflicts = _merge_steps(
        existing,
        steps,
        _entity_names(conn, existing, steps),
        relations=_relation_evidence(conn, existing, steps),
    )
    written_conflicts = _record_conflicts(conn, conflicts)
    conn.execute("DELETE FROM cmap.flow_step WHERE flow_id = %s", (flow_id,))
    for step in merged:
        _insert_step(conn, flow_id, step)
    sources = [str(value) for value in row[5] or []]
    if source_id not in sources:
        sources.append(source_id)
    if (trigger or outcome) and not (row[2] or row[3]):
        # Title, trigger and outcome are one source's words, and it stands first.
        sources = [source_id, *(value for value in sources if value != source_id)]
    else:
        title, trigger, outcome = row[1], row[2], row[3]
    conn.execute(
        "UPDATE cmap.process_flow SET title = %s, trigger = %s, outcome = %s, "
        "version = version + 1, sources = %s::uuid[] WHERE id = %s",
        (title, trigger, outcome, sources, flow_id),
    )
    return 1, written_conflicts


def lift_step_performers(conn: Any, steps: list[FlowStepDraft]) -> None:
    """Resolve each step's performer onto its durable Role (#768 Step 3.1).

    A Person performer keeps ``performer_entity_id`` (backward compatible),
    is recorded in ``observed_person_entity_ids``, and the step's
    ``performer_role_entity_id`` is that person's lifted Role. A Role
    performer is its own role.
    """
    ids = sorted({s.performer_entity_id for s in steps if s.performer_entity_id})
    if not ids:
        return
    rows = conn.execute(
        "SELECT e.id::text, e.entity_type, prm.role_entity_id::text "
        "FROM cmap.entity e "
        "LEFT JOIN cmap.person_role_map prm ON prm.person_entity_id = e.id "
        "WHERE e.id = ANY(%s::uuid[])",
        (ids,),
    ).fetchall()
    info = {str(r[0]): (str(r[1]), str(r[2]) if r[2] else None) for r in rows}
    for step in steps:
        if not step.performer_entity_id:
            continue
        entity_type, role = info.get(step.performer_entity_id, ("", None))
        if entity_type == "Role":
            step.performer_role_entity_id = step.performer_entity_id
        elif entity_type == "Person":
            step.performer_role_entity_id = role
            if step.performer_entity_id not in step.observed_person_entity_ids:
                step.observed_person_entity_ids.append(step.performer_entity_id)


def _insert_step(conn: Any, flow_id: str, step: FlowStepDraft) -> None:
    conn.execute(
        "INSERT INTO cmap.flow_step "
        "(flow_id, ordinal, step_entity_id, performer_entity_id, system_entity_id, "
        "input, output, decision, branch_of, typical_duration, evidence_relation_ids, "
        "performer_role_entity_id, observed_person_entity_ids) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s, %s::uuid[])",
        (
            flow_id,
            step.ordinal,
            step.step_entity_id,
            step.performer_entity_id,
            step.system_entity_id,
            step.input,
            step.output,
            step.decision,
            step.branch_of,
            step.typical_duration,
            step.evidence_ids,
            step.performer_role_entity_id,
            step.observed_person_entity_ids,
        ),
    )


# -------------------------------------------------------------------- notes


def _record_process_notes(conn: Any, source_id: str, marker: dict[str, Any]) -> None:
    """Store the pass marker and its drop counts under ``read_notes``.

    The plan E1 read_notes drop-reason pattern, namespaced under
    ``process_pass``: E1 owns the top-level ``drop_reasons`` key and rewrites
    its own counters, so this pass keeps its own.
    """
    row = conn.execute(
        "SELECT read_notes FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    notes = dict(row[0] or {}) if row else {}
    notes["process_pass"] = marker
    conn.execute(
        "UPDATE cmap.source SET read_notes = %s WHERE id = %s",
        (Json(notes), source_id),
    )


def _leave_former_flow(conn: Any, source_id: str, process_entity_id: str | None) -> None:
    """Take a source read before out of the flow it no longer belongs to."""
    forget_flow_words(conn, [source_id], keep_process_id=process_entity_id)


# --------------------------------------------------------------------- runs


def _pending_source_ids(
    conn: Any, prompt_hash: str, source_id: str | None
) -> list[str]:
    """Flow-bearing sources everyone may read, not yet read with this prompt.

    One source needs a passage labelled ``process`` or a flowchart. The sweep asks
    more of a text: it names a process and two steps. Most emails with such a
    passage name neither, and a flow without its own process is attached to one
    with a similar title.
    """
    vis_sql, _ = source_visible_sql("s")
    pending = (
        "(s.read_notes->'process_pass'->>'prompt_hash' IS DISTINCT FROM %s) "
        f"AND {vis_sql} AND {PASSED_FILE_SQL}"
    )
    if source_id:
        rows = conn.execute(
            f"SELECT s.id::text FROM cmap.source s WHERE {pending} AND s.id = %s "
            "AND EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id "
            f"AND ({PASSAGE_KIND_SQL} = 'process' OR {FLOWCHART_SQL}))",
            (prompt_hash, source_id),
        ).fetchall()
        return [str(row[0]) for row in rows]
    with bulk_read(conn):
        rows = conn.execute(
            "WITH passage AS MATERIALIZED ("
            "  SELECT c.id, c.source_id, "
            "    COALESCE(k.passage_kind, c.passage_kind) = 'process' AS process, "
            f"   {FLOWCHART_SQL} AS flowchart "
            "  FROM cmap.chunk c LEFT JOIN cmap.chunk_kind k ON k.chunk_id = c.id"
            "), named AS ("
            "  SELECT p.source_id FROM cmap.mention m JOIN passage p ON p.id = m.chunk_id "
            "  WHERE m.entity_type IN ('Process', 'Step') AND m.entity_id IS NOT NULL "
            "  GROUP BY p.source_id "
            "  HAVING bool_or(m.entity_type = 'Process') "
            "  AND count(DISTINCT m.entity_id) FILTER (WHERE m.entity_type = 'Step') >= 2"
            "), bearing AS ("
            "  SELECT source_id, bool_or(flowchart) AS flowchart FROM passage "
            "  GROUP BY source_id HAVING bool_or(process) OR bool_or(flowchart)"
            ") SELECT s.id::text FROM cmap.source s JOIN bearing b ON b.source_id = s.id "
            "LEFT JOIN named n ON n.source_id = s.id "
            f"WHERE {pending} AND (b.flowchart OR n.source_id IS NOT NULL) "
            # Newest first: the first source of a flow gives it its title. One that
            # failed last time goes last, so it never blocks the others.
            "ORDER BY s.read_notes->'process_pass'->>'status' IS NOT DISTINCT FROM 'failed', "
            "COALESCE(s.effective_date::timestamptz, s.created_at) DESC, s.id",
            (prompt_hash,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def _read_documents(
    targets: list[str], prompt_hash: str, cfg: Settings
) -> list[tuple[str, SourceContext, dict[str, Any] | ProcessPassError]]:
    """The model's answers for a few documents, which wait for it together.

    Nearly all of a run is that wait, and other rebuild jobs wait for the run. The
    database is read and written one document at a time. Answers keep the order
    given, but a refusal over billing comes last: it ends the run, and the answers
    already paid for are written first.
    """
    contexts: list[tuple[str, SourceContext]] = []
    for target in targets:
        # Load, then release the connection before the model call: holding it
        # idle in transaction across the call starved the shared pool (#768).
        with get_pool().connection() as conn:
            # The list can be many minutes old: ask again before the words go out.
            if _pending_source_ids(conn, prompt_hash, target):
                context = _load_context(conn, target)
                if context.flow_bearing:
                    contexts.append((target, context))
            conn.commit()
    if not contexts:
        return []

    access_lock = Lock()

    def _ask(target: str, context: SourceContext) -> dict[str, Any] | ProcessPassError | None:
        # Earlier documents may have closed while the rest were loading.
        with access_lock, get_pool().connection() as conn:
            if not _pending_source_ids(conn, prompt_hash, target):
                return None
            conn.commit()
        try:
            return _call_model(context, cfg)
        except ProcessPassError as exc:
            return exc

    with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=len(contexts)) as pool:
        # Helper threads keep the job's pricing tier (#891).
        waiting = [
            pool.submit(copy_context().run, _ask, target, context)
            for target, context in contexts
        ]
        answers = [
            (target, context, answer)
            for (target, context), future in zip(contexts, waiting, strict=True)
            if (answer := future.result()) is not None
        ]
    return sorted(answers, key=lambda answer: _refused_over_billing(answer[2]))


def _refused_over_billing(answer: dict[str, Any] | ProcessPassError) -> bool:
    return isinstance(answer, ProcessPassError) and is_billing_refusal(answer)


def run_process_pass(
    settings: Settings | None = None,
    source_id: str | None = None,
    limit: int = MAX_SOURCES_PER_RUN,
) -> dict[str, int]:
    """Run the whole-document pass over at most ``limit`` pending flow-bearing sources."""
    cfg = settings if settings is not None else get_settings()
    if stage_model(cfg, "process") is None:
        raise ProcessPassError("no model on the process seat (BRAIN_FRONTIER_MODEL)")
    prompt_hash = process_pass_prompt_hash()
    stats = {
        "sources": 0,
        "flows": 0,
        "steps": 0,
        "dropped": 0,
        "conflicts": 0,
        "skipped": 0,
        "failed": 0,
        "left": 0,
    }
    with get_pool().connection() as conn:
        targets = _pending_source_ids(conn, prompt_hash, source_id)
        conn.commit()
    stats["left"] = max(len(targets) - limit, 0)
    in_a_row = 0
    error: ProcessPassError | None = None
    targets, together = targets[:limit], cfg.brain_process_pass_parallel

    def answers() -> Iterator[tuple[str, SourceContext, dict[str, Any] | ProcessPassError]]:
        remaining = iter(targets)
        # Even if every outstanding call fails, never send past the cutoff.
        while batch := list(islice(remaining, min(together, MAX_FAILURES_IN_A_ROW - in_a_row))):
            yield from _read_documents(batch, prompt_hash, cfg)

    for target, context, payload in answers():
        if isinstance(payload, ProcessPassError):
            in_a_row, error = in_a_row + 1, payload
            if _refused_over_billing(payload):
                # Not the document's fault: the worker puts the job back with its tries.
                raise payload
            if source_id or in_a_row == MAX_FAILURES_IN_A_ROW:
                raise payload
            logger.warning("process_pass source=%s failed: %s", target, payload)
            stats["failed"] += 1
            with get_pool().connection() as conn:
                _record_process_notes(conn, target, {"status": "failed"})
                conn.commit()
            continue
        in_a_row = 0
        steps, drops = validate_steps(
            payload, context.entity_by_key, context.evidence_by_key
        )
        with get_pool().connection() as conn:
            if not still_shared(conn, target):
                stats["skipped"] += 1  # withdrawn or closed during the model call
                continue
            about_work = payload.get("about") != "other"
            process_entity_id = (
                _attribute_process(payload, context, conn) if about_work else None
            )
            # Work whose name was not found keeps the place it had.
            if process_entity_id or not about_work:
                _leave_former_flow(conn, target, process_entity_id)
            if process_entity_id is None:
                _record_process_notes(
                    conn,
                    target,
                    {
                        "prompt_hash": prompt_hash,
                        # "unnamed": it shows how work is done, but no known process
                        # fits. Kept out of answers and found again by this status;
                        # its words stay out, as nothing clears them here (#520).
                        "status": "unnamed" if about_work else "skipped",
                        "reason": "no_process_entity" if about_work else "not_a_way_of_working",
                        "steps": len(steps) if about_work else 0,
                        "drop_reasons": drops,
                    },
                )
                conn.commit()
                stats["skipped"] += 1
                stats["dropped"] += sum(drops.values())
                logger.info(
                    "process_pass source=%s skipped: about_work=%s drops=%s",
                    target,
                    about_work,
                    drops,
                )
                continue
            flows, conflicts = _write_flow(
                conn, process_entity_id, target, payload, steps
            )
            _record_process_notes(
                conn,
                target,
                {
                    "prompt_hash": prompt_hash,
                    "status": "done",
                    "process_entity_id": process_entity_id,
                    "steps": len(steps),
                    "drop_reasons": drops,
                },
            )
            conn.commit()
            stats["sources"] += 1
            stats["flows"] += flows
            stats["steps"] += len(steps)
            stats["conflicts"] += conflicts
            stats["dropped"] += sum(drops.values())
            logger.info(
                "process_pass source=%s process=%s steps=%d dropped=%d conflicts=%d drops=%s",
                target,
                process_entity_id,
                len(steps),
                sum(drops.values()),
                conflicts,
                drops,
            )
    if error is not None and not stats["sources"] + stats["skipped"]:
        raise error  # nothing worked: a failed job, not a success
    return stats


def queue_next_sweep(conn: Any, payload: dict[str, Any], stats: dict[str, int]) -> bool:
    """Continue a clean sweep immediately or when the daily budget opens again."""
    if payload.get("source_id") or payload.get("limit"):
        return False
    if not stats.get("left") or stats.get("failed"):
        return False
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('cmap.process_pass.next'))")
    runs, waiting = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE state = 'queued') FROM cmap.job "
        "WHERE kind = 'process_pass' AND NOT payload ? 'source_id' "
        "AND created_at > now() - interval '1 day'"
    ).fetchone()
    per_day = payload.get("runs_per_day")
    if runs < int(per_day or MAX_RUNS_PER_DAY) and not waiting:
        insert_job(conn, "process_pass", {"runs_per_day": per_day} if per_day else {})
        return True
    return False


def handle_process_pass(job: dict[str, Any]) -> None:
    """Job ``process_pass``: one source (``source_id``) or the whole sweep.

    A sweep that leaves documents queues the next one; not after a failed call,
    not when its payload sets a ``limit``, and at most ``runs_per_day`` in 24 hours.
    """
    payload = job.get("payload") or {}
    source_id = str(payload.get("source_id") or "") or None
    repointed = 0 if source_id else follow_rebuilt_conversations()
    limit = int(payload.get("limit") or MAX_SOURCES_PER_RUN)
    stats = {
        **run_process_pass(source_id=source_id, limit=limit),
        "steps_repointed": repointed,
    }
    job_id = job.get("id")
    if job_id is not None:
        with get_pool().connection() as conn:
            conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, '{stats}', %s::jsonb) WHERE id = %s",
                (Json(stats), job_id),
            )
            queue_next_sweep(conn, payload, stats)
            conn.commit()
    logger.info("process_pass job=%s stats=%s", job_id, stats)
