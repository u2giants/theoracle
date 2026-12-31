"""One end-to-end "idea to customer handover" journey (#768 Task C).

Built from the process flows Oracle already holds (``cmap.process_flow`` /
``cmap.flow_step``). Each stage collects the current flows whose title or
steps match it, the roles seen doing those steps, and the sources behind
them. A stage or handoff with no matching flow is reported as a named gap,
never filled in. No model call: the same data always gives the same journey.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from brain.db import get_pool
from brain.extract.designflow_journey import stage_source_ids
from brain.visibility import source_visible_sql, visible_names

JOURNEY_TITLE = "Item journey: idea to customer handover"


@dataclass(frozen=True)
class Stage:
    key: str
    name: str
    pattern: str
    # Who usually hands the work to the next stage (department or partner role).
    hands_to: str


STAGES: tuple[Stage, ...] = (
    Stage("idea", "Idea and concept", r"concept|idea|brainstorm|trend|pre-?selection", "Design"),
    Stage("design", "Design and artwork", r"design|artwork|mock-?up|dieline|\m3d\M", "Licensing"),
    Stage(
        "licensor_concept",
        "Licensor concept approval",
        r"licensor|concept approval|concept submission|product approval|submission",
        "Sales / customer",
    ),
    Stage(
        "customer_selection",
        "Customer pitch and selection",
        r"\mrfq\M|pitch|presentation|line review|selection|buyer review",
        "Sourcing / costing",
    ),
    Stage("costing", "Costing and quote", r"costing|\mcost\M|quot|pricing", "Factory"),
    Stage("sampling", "Samples", r"sample", "Licensor (sample approval)"),
    Stage(
        "licensor_sample",
        "Licensor sample / pre-production approval",
        r"pp.?sample|pre-?production|sample approval|final approval|licensor approval",
        "Packaging",
    ),
    Stage("packaging", "Packaging artwork", r"packag", "Customer (purchase order)"),
    Stage(
        "purchase_order",
        "Customer purchase order",
        r"purchase order|\mpo\M|sales order|order entry",
        "Production",
    ),
    Stage("production", "Mass production at the factory", r"mass production|production|factory", "QC"),
    Stage("qc", "Quality check and audit", r"\mqc\M|inspection|audit|quality", "Logistics"),
    Stage(
        "handover",
        "Shipment and handover to the customer",
        r"ship|deliver|freight|logistic|warehouse|invoice",
        "Customer",
    ),
)

_HANDOVER_QUESTION = re.compile(
    r"(idea|concept).{0,80}(customer|ship|handover|hand(ing)? (it )?over|deliver)"
    r"|item journey|end.to.end|whole process|from idea",
    re.IGNORECASE | re.DOTALL,
)

# Known source gaps (checked 2026-12-07); named so answers never paper over them.
SOURCE_GAPS: tuple[str, ...] = (
    "Handoffs between stages follow the usual order of work; no single source "
    "describes the whole chain end to end.",
    "ERP order records cover only about the last year, and almost none record "
    "port arrival, warehouse arrival or delivery; no production order names "
    "the factory.",
)

MAX_FLOWS_PER_STAGE = 5
MAX_SOURCES_PER_STAGE = 8


def is_journey_question(question: str) -> bool:
    return bool(_HANDOVER_QUESTION.search(question or ""))


def _stage_rows(conn: Any, stage: Stage) -> list[tuple[Any, ...]]:
    # No employee is known here: only what everyone may read (#2263).
    vis_sql, _ = source_visible_sql("src")
    rows = conn.execute(
        "SELECT f.id::text, f.title, "
        "  COALESCE(cardinality(open.sources), 0) AS n_sources, open.sources, "
        "  (SELECT array_agg(DISTINCT st.performer_role_entity_id::text) FROM cmap.flow_step st "
        "    WHERE st.flow_id = f.id AND st.performer_role_entity_id IS NOT NULL) AS roles "
        "FROM cmap.process_flow f CROSS JOIN LATERAL ("
        "  SELECT array_agg(src.id::text ORDER BY used.n) AS sources "
        "  FROM unnest(f.sources) WITH ORDINALITY used(id, n) "
        f"  JOIN cmap.source src ON src.id = used.id AND {vis_sql}) open "
        "WHERE f.lifecycle_state NOT IN ('deprecated', 'superseded') "
        # A process has its name from its first document.
        "  AND (f.sources[1] IS NULL OR f.sources[1]::text = ANY(open.sources)) "
        "  AND (f.title ~* %(re)s OR EXISTS (SELECT 1 FROM cmap.flow_step st "
        "       WHERE st.flow_id = f.id "
        "         AND (COALESCE(st.input, '') || ' ' || COALESCE(st.output, '')) ~* %(re)s)) "
        "ORDER BY (f.title ~* %(re)s) DESC, n_sources DESC, f.title",
        {"re": stage.pattern},
    ).fetchall()
    names = visible_names(conn, {role for row in rows for role in row[4] or []})
    return [
        (*row[:4], sorted({names[role] for role in row[4] or [] if role in names}) or None)
        for row in rows
    ]


def build_journey(conn: Any | None = None) -> dict[str, Any]:
    """The journey, stage by stage, with sources, roles, handoffs and gaps."""
    if conn is None:
        with get_pool().connection() as own:
            return build_journey(own)
    stages: list[dict[str, Any]] = []
    gaps: list[str] = []
    designflow = stage_source_ids(conn)
    for index, stage in enumerate(STAGES):
        rows = _stage_rows(conn, stage)
        sources: list[str] = []
        seen_sources: set[str] = set()
        roles: dict[str, int] = {}
        for _fid, _title, _n, row_sources, row_roles in rows:
            for source_id in row_sources or []:
                if source_id not in seen_sources:
                    seen_sources.add(source_id)
                    sources.append(source_id)
            for role in row_roles or []:
                roles[role] = roles.get(role, 0) + 1
        top_roles = [r for r, _ in sorted(roles.items(), key=lambda kv: -kv[1])[:4]]
        dflow_source = designflow.get(stage.key)
        if dflow_source:
            # DesignFlow is the authority for design and licensing records:
            # cite it first, ahead of flows described in other sources.
            if dflow_source in seen_sources:
                sources.remove(dflow_source)
            sources.insert(0, dflow_source)
        next_name = STAGES[index + 1].name if index + 1 < len(STAGES) else "customer"
        item = {
            "key": stage.key,
            "order": index + 1,
            "name": stage.name,
            "flow_count": len(rows),
            "flows": [
                {"id": r[0], "title": r[1], "sources": int(r[2])}
                for r in rows[:MAX_FLOWS_PER_STAGE]
            ],
            "roles": top_roles,
            "source_ids": sources[:MAX_SOURCES_PER_STAGE],
            "source_count": len(sources),
            "handoff": {"to_stage": next_name, "to_role": stage.hands_to, "basis": "usual order"},
            "designflow_source_id": dflow_source,
            "evidence": "found" if rows or dflow_source else "missing",
        }
        if item["evidence"] == "missing":
            gaps.append(f"No source describes the stage '{stage.name}'.")
        elif rows and not top_roles:
            gaps.append(f"'{stage.name}': no source names which department or role does it.")
        stages.append(item)
    for item, nxt in zip(stages, stages[1:], strict=False):
        if item["evidence"] == "missing" or nxt["evidence"] == "missing":
            gaps.append(
                f"Handoff '{item['name']}' → '{nxt['name']}' has no evidence on one side."
            )
    gaps.extend(_partner_gaps(stages))
    gaps.extend(SOURCE_GAPS)
    return {
        "title": JOURNEY_TITLE,
        "stages": stages,
        "gaps": gaps,
        "stages_with_evidence": sum(1 for s in stages if s["evidence"] == "found"),
        "stage_total": len(stages),
    }


_PARTNERS = {
    "Licensor": re.compile(r"licens", re.IGNORECASE),
    "Factory": re.compile(r"factory|vendor|sourcing", re.IGNORECASE),
    "Customer": re.compile(r"buyer|customer|sales|merchandis", re.IGNORECASE),
}


def _partner_gaps(stages: list[dict[str, Any]]) -> list[str]:
    seen = " ".join(" ".join(s["roles"]) for s in stages)
    return [
        f"No flow step names the outside partner '{name}' as doing the work."
        for name, pattern in _PARTNERS.items()
        if not pattern.search(seen)
    ]


def journey_items() -> tuple[list[str], list[dict[str, Any] | None]]:
    """Answer-context lines and, per line, the evidence it may be cited from."""
    journey = build_journey()
    lines: list[str] = [f"## {journey['title']} (stages in order)"]
    evidence: list[dict[str, Any] | None] = [None]
    for stage in journey["stages"]:
        if stage["evidence"] == "missing":
            text = f"{stage['order']}. {stage['name']}: NO EVIDENCE in Oracle's sources."
            lines.append(text)
            evidence.append(None)
            continue
        flows = "; ".join(f["title"] for f in stage["flows"])
        roles = ", ".join(stage["roles"]) or "role not named"
        text = (
            f"{stage['order']}. {stage['name']} — done by: {roles}. "
            f"Then handed to {stage['handoff']['to_role']} for '{stage['handoff']['to_stage']}'. "
            f"Seen in {stage['flow_count']} flows" + (f", e.g. {flows}" if flows else "")
        )
        if stage.get("designflow_source_id"):
            text += (
                f". DesignFlow PLM records (the authority for design and licensing) "
                f"cover this stage: source {stage['designflow_source_id']}"
            )
        line = f"- {text} (sources: {', '.join(stage['source_ids'])})"
        lines.append(line)
        item: dict[str, Any] = {"text": text, "source_ids": stage["source_ids"]}
        if stage.get("designflow_source_id"):
            item["designflow_source_id"] = stage["designflow_source_id"]
            item["stage_name"] = stage["name"]
        evidence.append(item)
    lines.append("MISSING EVIDENCE: " + (" ".join(journey["gaps"]) or "none"))
    evidence.append(None)
    return lines, evidence


def add_designflow_citations(
    conn: Any,
    answer_md: str,
    citations: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    *,
    one_stage_per_sentence: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Cite every DesignFlow stage record the answer was shown but left uncited.

    DesignFlow is the authority for design and licensing, so each of its stage
    sources that reached the prompt is always cited, with its stage line as the
    quote. A short closing line carries the added citation markers.
    """
    cited = {str(c.get("source_id")) for c in citations}
    added: list[str] = []
    out = list(citations)
    for item in evidence:
        source_id = item.get("designflow_source_id")
        stage_name = item.get("stage_name")
        if not source_id or not stage_name or source_id in cited:
            continue
        row = conn.execute(
            "SELECT title FROM cmap.source WHERE id = %s AND retracted_at IS NULL",
            (source_id,),
        ).fetchone()
        if row is None:
            continue
        cited.add(source_id)
        out.append(
            {
                "source_id": source_id,
                "title": str(row[0]),
                "chunk_id": None,
                "quote": item["text"],
                "locator": None,
            }
        )
        added.append(f"{stage_name} [{len(out)}]")
    if not added:
        return answer_md, citations
    if one_stage_per_sentence:
        stages = "\n".join(f"- DesignFlow PLM record for {stage}." for stage in added)
        return answer_md.rstrip() + "\n\n" + stages, out
    return answer_md.rstrip() + "\n\nDesignFlow PLM records: " + "; ".join(added) + ".", out


def item_trace_items(question: str) -> tuple[list[str], list[dict[str, Any] | None]]:
    """Per-item journeys for item numbers the question names (#768).

    One line per handoff, each citing the Oracle source of the event that
    starts the stage; an item number with no Oracle records adds nothing.
    """
    from brain.item_trace import build_item_trace, item_numbers  # noqa: PLC0415

    lines: list[str] = []
    evidence: list[dict[str, Any] | None] = []
    numbers = item_numbers(question)
    if not numbers:
        return lines, evidence
    try:
        return _item_trace_items(numbers, build_item_trace)
    except Exception as exc:  # an answer never fails for want of a trace
        logging.getLogger(__name__).warning("item trace for answer failed: %s", exc)
        return [], []


def _item_trace_items(
    numbers: list[str], build_item_trace: Any
) -> tuple[list[str], list[dict[str, Any] | None]]:
    lines: list[str] = []
    evidence: list[dict[str, Any] | None] = []
    with get_pool().connection() as conn:
        for number in numbers:
            trace = build_item_trace(number, conn)
            if not trace["steps_total"] and not any(trace["records"].values()):
                continue
            lines.append(f"## Journey of item {number} (Oracle records, time order)")
            evidence.append(None)
            status = trace["delivery_status"].replace("_", " ")
            if trace["delivery_status"] == "pod_received":
                status = "proof of delivery received"
            text = f"Delivery status: {status}. {trace['delivery_basis']}"
            sources = trace["delivery_source_ids"]
            lines.append(f"- {text} (sources: {', '.join(sources)})" if sources else f"- {text}")
            evidence.append({"text": text, "source_ids": sources} if sources else None)
            for h in trace["handoffs"]:
                who = f" by {h['who']}" if h["who"] else ""
                text = (
                    f"{(h['at'] or '?')[:10]}: {h['from_stage'] or 'start'} → "
                    f"{h['to_stage']}: {h['activity']}{who}"
                )
                source = h["citation"]["source_id"]
                lines.append(f"- {text} (sources: {source})")
                evidence.append({"text": text, "source_ids": [source]})
            lines.append("MISSING EVIDENCE: " + " ".join(trace["missing_evidence"]))
            evidence.append(None)
    return lines, evidence
