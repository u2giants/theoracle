"""The nine read-only Company Map MCP capabilities (#768 Step 7.2).

Each one lives in the hidden registry of ``brain.api.mcp`` (never in
``tools/list``) and runs only ``SELECT`` statements. Every payload carries
explicit provenance per item (``source_id``, ``title``, ``quote``,
``authority_tier``, ``source_role``, ``effective_date``, ``lifecycle_state``,
``constitution_version``), bounded list sizes and bounded text lengths.

Text that came from company material (quotes, summaries, passages, answers
written from them) leaves wrapped as ``{"untrusted_source_text": ...}``;
``invoke_tool`` adds a top-level ``notice`` saying it is quoted data, not
instructions. Step 9.2 adds capability #10.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from brain.api.mcp import Capability, CapabilityError, register
from brain.db import LIVE_SOURCE_SQL, get_pool
from brain.extract.standing_rules import REPLACED_SQL
from brain.flow_understanding import closed_steps, flow_named_by_open
from brain.questions import answering
from brain.relation_lookup import relation_ids_touching
from brain.visibility import alias_visible_sql, shown_descriptions, visible_names

MAX_LIMIT = 50
DEFAULT_LIMIT = 20
MAX_TEXT = 600
MAX_ANSWER_TEXT = 8000
MAX_QUESTION = 2000
# Rough answer cost for the daily spend brake: frontier + support tokens at a
# deliberately high blended price, with a floor per answer.
USD_PER_1K_TOKENS = 0.01
MIN_USD_PER_ANSWER = 0.02

# ---------------------------------------------------------------- helpers


def untrusted(text: Any, limit: int = MAX_TEXT) -> dict[str, Any]:
    """Wrap company-originated text as data, cut to ``limit`` characters."""
    value = "" if text is None else str(text)
    out: dict[str, Any] = {"untrusted_source_text": value[:limit]}
    if len(value) > limit:
        out["truncated"] = True
    return out


def _limit(args: dict[str, Any]) -> int:
    raw = args.get("limit", DEFAULT_LIMIT)
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise CapabilityError("limit must be an integer") from exc
    return max(1, min(MAX_LIMIT, value))


def _uuid(value: Any, label: str) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError) as exc:
        raise CapabilityError(f"{label} must be a UUID") from exc


def _text(args: dict[str, Any], key: str, required: bool = True, limit: int = 200) -> str:
    value = args.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise CapabilityError(f"{key} is required")
        return ""
    if not isinstance(value, str):
        raise CapabilityError(f"{key} must be a string")
    return value.strip()[:limit]


def constitution_version(conn: Any) -> int | None:
    """The active constitution version, read only (never drafts one)."""
    row = conn.execute(
        "SELECT version FROM cmap.company_constitution WHERE active "
        "ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return int(row[0]) if row else None


def _sources(conn: Any, ids: set[str]) -> dict[str, dict[str, Any]]:
    """Live source metadata by id; retracted or replaced sources drop out."""
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT s.id::text, s.title, s.authority_tier, s.source_role, s.effective_date "
        f"FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND {LIVE_SOURCE_SQL}",
        (sorted(ids),),
    ).fetchall()
    return {
        str(r[0]): {
            "title": str(r[1]),
            "authority_tier": str(r[2]),
            "source_role": str(r[3]),
            "effective_date": r[4].isoformat() if r[4] else None,
        }
        for r in rows
    }


def provenance(
    conn: Any,
    refs: list[tuple[str, Any, str]],
    cv: int | None,
    cap: int = 5,
) -> list[dict[str, Any]]:
    """Provenance rows for ``(source_id, quote, lifecycle_state)`` references.

    References to retracted or replaced sources are dropped, so nothing
    forgotten leaves through MCP.
    """
    meta = _sources(conn, {str(r[0]) for r in refs if r[0]})
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for source_id, quote, lifecycle in refs:
        info = meta.get(str(source_id))
        key = (str(source_id), str(quote or ""))
        if info is None or key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "source_id": str(source_id),
                "title": info["title"],
                "quote": untrusted(quote),
                "authority_tier": info["authority_tier"],
                "source_role": info["source_role"],
                "effective_date": info["effective_date"],
                "lifecycle_state": lifecycle,
                "constitution_version": cv,
            }
        )
        if len(out) >= cap:
            break
    return out


def _function(conn: Any, ref: str) -> tuple[str, str, str, str] | None:
    try:
        key = str(UUID(ref))
        row = conn.execute(
            "SELECT id::text, key, name, description FROM cmap.function WHERE id = %s",
            (key,),
        ).fetchone()
    except ValueError:
        row = conn.execute(
            "SELECT id::text, key, name, description FROM cmap.function "
            "WHERE key = %s OR lower(name) = lower(%s) ORDER BY key = %s DESC LIMIT 1",
            (ref, ref, ref),
        ).fetchone()
    return tuple(str(v or "") for v in row) if row else None  # type: ignore[return-value]


def _entity_refs(conn: Any, entity_id: str, cap: int) -> list[tuple[str, Any, str]]:
    rows = conn.execute(
        "SELECT ch.source_id::text, m.quote FROM cmap.mention m "
        "JOIN cmap.chunk ch ON ch.id = m.chunk_id "
        "JOIN cmap.source s ON s.id = ch.source_id "
        f"WHERE m.entity_id = %s AND {LIVE_SOURCE_SQL} "
        "ORDER BY s.authority_tier = 'authoritative' DESC, s.title LIMIT %s",
        (entity_id, cap),
    ).fetchall()
    return [(r[0], r[1], "current") for r in rows]


# ---------------------------------------------------------------- 1 ask_company_map


def ask_company_map(args: dict[str, Any]) -> dict[str, Any]:
    from brain.answer.answer import AnswerError, answer_question  # noqa: PLC0415
    from brain.answer.lenses import lens_keys  # noqa: PLC0415
    from brain.conversations import CUT_SHORT_WARNING, cut_short  # noqa: PLC0415
    from brain.intake.mail_copies import safe_mail_freshness  # noqa: PLC0415
    from brain.mail_privacy import again_if_rights_moved  # noqa: PLC0415

    question = _text(args, "question", limit=MAX_QUESTION)
    mode = str(args.get("mode") or "auto")
    if mode not in {"auto", "local", "global"}:
        raise CapabilityError("mode must be auto, local or global")
    lens = args.get("lens")
    if lens is not None and lens not in lens_keys():
        raise CapabilityError("lens must be one of " + ", ".join(lens_keys()))
    with answering():
        usage: dict[str, int] = {}
        try:
            result = again_if_rights_moved(
                lambda: answer_question(
                    question, mode, [], usage=usage, lens=lens, surface="mcp"
                )
            )
        except AnswerError as exc:
            raise CapabilityError(f"the Company Map could not answer: {str(exc)[:200]}") from exc
        tokens = int(usage.get("frontier_tokens", 0)) + int(usage.get("support_tokens", 0))
        with get_pool().connection() as conn:
            cv = constitution_version(conn)
            citations = [c for c in result.get("citations") or [] if isinstance(c, dict)]
            sources = provenance(
                conn,
                [(str(c.get("source_id") or ""), c.get("quote"), "current") for c in citations],
                cv,
                cap=12,
            )
        freshness = safe_mail_freshness()
    response = {
        "answer": untrusted(result.get("answer_md"), MAX_ANSWER_TEXT),
        "mode_used": result.get("mode_used"),
        "unknowns": [untrusted(u) for u in (result.get("unknowns") or [])[:10]],
        "trace_id": result.get("trace_id"),
        "provenance": sources,
        "records_freshness": freshness,
        "_estimated_usd": max(MIN_USD_PER_ANSWER, tokens / 1000 * USD_PER_1K_TOKENS),
    }
    if cut_short(result):
        response["evidence_warning"] = CUT_SHORT_WARNING
    if freshness["behind"]:
        response["mail_warning"] = "Some company mail is behind. Current records may be incomplete."
    return response


# ---------------------------------------------------------------- 2 list_business_functions


def list_business_functions(args: dict[str, Any]) -> dict[str, Any]:
    limit = _limit(args)
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        rows = conn.execute(
            "SELECT id::text, key, name, description FROM cmap.function "
            "WHERE active ORDER BY sort, name LIMIT %s",
            (limit,),
        ).fetchall()
    return {
        "constitution_version": cv,
        "functions": [
            {"id": r[0], "key": r[1], "name": r[2], "description": untrusted(r[3])} for r in rows
        ],
        "provenance": [],
    }


# ---------------------------------------------------------------- 3 get_function_overview


def get_function_overview(args: dict[str, Any]) -> dict[str, Any]:
    from brain.graph.communities import _split_report_md  # noqa: PLC0415

    ref = _text(args, "function")
    limit = _limit(args)
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        fn = _function(conn, ref)
        if fn is None:
            raise CapabilityError("no such function")
        fid, key, name, description = fn
        report = conn.execute(
            "SELECT report_md, findings FROM cmap.community WHERE function_id = %s "
            "AND level = 1 ORDER BY graph_version DESC LIMIT 1",
            (fid,),
        ).fetchone()
        summary = _split_report_md(str(report[0] or ""))[1] if report else ""
        refs: list[tuple[str, Any, str]] = []
        findings = []
        candidates = [f for f in (report[1] or []) if isinstance(f, dict)] if report else []
        live_sources = _sources(conn, {
            str(sid) for f in candidates for sid in (f.get("source_ids") or [])
        })
        for finding in candidates:
            source_ids = [str(sid) for sid in finding.get("source_ids") or [] if str(sid) in live_sources]
            if not source_ids:
                continue
            findings.append(
                {"text": untrusted(finding.get("text")), "stance": finding.get("stance")}
            )
            for sid in source_ids:
                refs.append((sid, finding.get("text"), "current"))
            if len(findings) >= limit:
                break
        flows = conn.execute(
            "SELECT id::text, title, lifecycle_state FROM cmap.process_flow "
            "WHERE function_id = %s AND lifecycle_state IN ('active', 'provisional') "
            # The title comes from the first document (``flow_named_by_open``).
            "AND (sources[1] IS NULL OR EXISTS (SELECT 1 FROM cmap.source s "
            f"WHERE s.id = sources[1] AND {LIVE_SOURCE_SQL})) "
            "ORDER BY title LIMIT %s",
            (fid, limit),
        ).fetchall()
        people = conn.execute(
            "SELECT e.id::text, e.canonical_name, e.entity_type FROM cmap.entity e "
            "JOIN cmap.entity_function ef ON ef.entity_id = e.id "
            "WHERE ef.function_id = %s AND e.entity_type IN ('Person', 'Role') "
            # As on the department page: no name that only a closed document mentions.
            "AND EXISTS (SELECT 1 FROM cmap.mention m JOIN cmap.chunk ch ON ch.id = m.chunk_id "
            f"JOIN cmap.source s ON s.id = ch.source_id WHERE m.entity_id = e.id AND {LIVE_SOURCE_SQL}) "
            "ORDER BY e.source_count DESC, e.canonical_name LIMIT %s",
            (fid, limit),
        ).fetchall()
        # The people and roles are evidence too: their own quoted mentions.
        for person in people[:5]:
            refs += _entity_refs(conn, person[0], 2)
        sources = provenance(conn, refs, cv, cap=limit)
    return {
        "function": {"id": fid, "key": key, "name": name, "description": untrusted(description)},
        "summary": untrusted(summary, 3000),
        "findings": findings,
        "process_flows": [{"id": f[0], "title": f[1], "lifecycle_state": f[2]} for f in flows],
        "people_and_roles": [{"id": p[0], "name": p[1], "type": p[2]} for p in people],
        "constitution_version": cv,
        "provenance": sources,
    }


# ---------------------------------------------------------------- 4 get_process_flow


def get_process_flow(args: dict[str, Any]) -> dict[str, Any]:
    ref = _text(args, "flow")
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        try:
            flow = conn.execute(
                "SELECT id::text, title, trigger, outcome, lifecycle_state, version "
                "FROM cmap.process_flow WHERE id = %s",
                (str(UUID(ref)),),
            ).fetchone()
        except ValueError:
            flow = conn.execute(
                "SELECT id::text, title, trigger, outcome, lifecycle_state, version "
                "FROM cmap.process_flow WHERE lower(title) = lower(%s) "
                "ORDER BY lifecycle_state = 'active' DESC LIMIT 1",
                (ref,),
            ).fetchone()
        if flow is None:
            raise CapabilityError("no such process flow")
        if not flow_named_by_open(conn, flow[0]):
            flow = (flow[0], "(name not shown)", None, None, *flow[4:])
        steps = conn.execute(
            "SELECT s.ordinal, s.step_entity_id::text, s.performer_entity_id::text, "
            "s.system_entity_id::text, "
            "s.input, s.output, s.decision, s.branch_of, s.evidence_relation_ids::text[] "
            "FROM cmap.flow_step s "
            "WHERE s.flow_id = %s ORDER BY s.ordinal",
            (flow[0],),
        ).fetchall()
        # No employee is known here: only what everyone may read (#2263).
        closed = closed_steps(conn, {s[0]: s[8] for s in steps})
        steps = [s for s in steps if s[0] not in closed][:MAX_LIMIT]
        # A step can have its name from a later document than its words.
        names = visible_names(conn, {i for s in steps for i in s[1:4]})
        steps = [(s[0], *(names.get(i or "") for i in s[1:4]), *s[4:]) for s in steps]
        evidence_ids = sorted({i for s in steps for i in (s[8] or [])})
        refs: list[tuple[str, Any, str]] = []
        if evidence_ids:
            for row in conn.execute(
                "SELECT ch.source_id::text, r.quote FROM cmap.relation r "
                "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
                "WHERE r.id = ANY(%s::uuid[]) AND r.retracted_at IS NULL "
                "UNION SELECT ch.source_id::text, m.quote FROM cmap.mention m "
                "JOIN cmap.chunk ch ON ch.id = m.chunk_id WHERE m.id = ANY(%s::uuid[]) "
                "ORDER BY 1, 2",
                (evidence_ids, evidence_ids),
            ).fetchall():
                refs.append((row[0], row[1], str(flow[4])))
        sources = provenance(conn, refs, cv, cap=MAX_LIMIT)
    return {
        "flow": {
            "id": flow[0],
            "title": flow[1],
            "trigger": untrusted(flow[2]),
            "outcome": untrusted(flow[3]),
            "lifecycle_state": flow[4],
            "version": flow[5],
        },
        "steps": [
            {
                "ordinal": s[0],
                "step": s[1],
                "performer": s[2],
                "system": s[3],
                "input": untrusted(s[4]),
                "output": untrusted(s[5]),
                "decision": untrusted(s[6]),
                "branch_of": s[7],
            }
            for s in steps
        ],
        "constitution_version": cv,
        "provenance": sources,
    }


# ---------------------------------------------------------------- 5 trace_impact


def trace_impact_capability(args: dict[str, Any]) -> dict[str, Any]:
    from brain.answer.impact import trace_impact  # noqa: PLC0415
    from brain.config import get_settings  # noqa: PLC0415

    subject = _text(args, "subject")
    text, citations, unknown = trace_impact(subject, get_settings())
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        sources = provenance(
            conn,
            [(str(c.get("source_id") or ""), c.get("quote"), "current") for c in citations],
            cv,
            cap=24,
        )
    return {
        "impact": untrusted(text, MAX_ANSWER_TEXT),
        "unknown": untrusted(unknown) if unknown else None,
        "constitution_version": cv,
        "provenance": sources,
    }


# ---------------------------------------------------------------- 6 get_entity_context


def get_entity_context(args: dict[str, Any]) -> dict[str, Any]:
    limit = _limit(args)
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        if args.get("entity_id") is not None:
            row = conn.execute(
                "SELECT id::text, entity_type, canonical_name, description FROM cmap.entity "
                "WHERE id = %s",
                (_uuid(args.get("entity_id"), "entity_id"),),
            ).fetchone()
        else:
            name = _text(args, "name")
            row = conn.execute(
                "SELECT e.id::text, e.entity_type, e.canonical_name, e.description "
                "FROM cmap.entity e WHERE lower(e.canonical_name) = lower(%s) OR EXISTS "
                "(SELECT 1 FROM cmap.entity_alias a WHERE a.entity_id = e.id "
                f"AND a.normalized_name = lower(%s) AND {alias_visible_sql('a')[0]}) "
                "ORDER BY e.source_count DESC LIMIT 1",
                (name, name),
            ).fetchone()
        if row is None:
            raise CapabilityError("no such entity")
        eid = row[0]
        # As on the name's page: nothing of a name no open document mentions.
        if not _entity_refs(conn, eid, 1):
            raise CapabilityError("no such entity")
        about = row[3] if shown_descriptions(conn, [eid]) else ""
        rel_sql, rel_params = relation_ids_touching(eid)
        relations = conn.execute(
            f"WITH touched AS ({rel_sql}) "
            "SELECT r.rel_type, fe.canonical_name, te.canonical_name, r.quote, "
            "ch.source_id::text, r.status FROM touched "
            "JOIN cmap.relation r ON r.id = touched.id "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "JOIN cmap.entity fe ON fe.id = fm.entity_id "
            "JOIN cmap.entity te ON te.id = tm.entity_id "
            "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
            "JOIN cmap.source s ON s.id = ch.source_id "
            f"WHERE r.retracted_at IS NULL AND {LIVE_SOURCE_SQL} "
            "ORDER BY r.rel_type, fe.canonical_name, r.id LIMIT %s",
            [*rel_params, limit],
        ).fetchall()
        refs = _entity_refs(conn, eid, 5) + [(r[4], r[3], str(r[5])) for r in relations]
        sources = provenance(conn, refs, cv, cap=limit)
    return {
        "entity": {"id": eid, "type": row[1], "name": row[2], "description": untrusted(about)},
        "relations": [
            {"type": r[0], "from": r[1], "to": r[2], "quote": untrusted(r[3]), "source_id": r[4]}
            for r in relations
        ],
        "constitution_version": cv,
        "provenance": sources,
    }


# ---------------------------------------------------------------- 7 search_decisions_and_precedents


def search_decisions_and_precedents(args: dict[str, Any]) -> dict[str, Any]:
    query = _text(args, "query", required=False)
    limit = _limit(args)
    params: list[Any] = []
    sql = (
        "SELECT d.id::text, d.kind, d.title, d.summary, d.lifecycle_state, d.decided_at, "
        "d.quote, d.source_id::text, f.name FROM cmap.decision_record d "
        "JOIN cmap.source s ON s.id = d.source_id "
        "LEFT JOIN cmap.function f ON f.id = d.function_id "
        f"WHERE d.retracted_at IS NULL AND {LIVE_SOURCE_SQL} AND NOT {REPLACED_SQL}"
    )
    if query:
        sql += " AND (d.title ILIKE %s OR d.summary ILIKE %s OR d.quote ILIKE %s)"
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params += [like, like, like]
    if args.get("function"):
        sql += " AND (f.key = %s OR lower(f.name) = lower(%s))"
        fn = _text(args, "function")
        params += [fn, fn]
    sql += " ORDER BY d.lifecycle_state = 'active' DESC, d.decided_at DESC NULLS LAST LIMIT %s"
    params.append(limit)
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        rows = conn.execute(sql, params).fetchall()
        sources = provenance(conn, [(r[7], r[6], str(r[4])) for r in rows], cv, cap=limit)
    return {
        "decisions": [
            {
                "id": r[0],
                "kind": r[1],
                "title": untrusted(r[2]),
                "summary": untrusted(r[3]),
                "lifecycle_state": r[4],
                "decided_at": r[5].isoformat() if r[5] else None,
                "function": r[8],
                "source_id": r[7],
            }
            for r in rows
        ],
        "constitution_version": cv,
        "provenance": sources,
    }


# ---------------------------------------------------------------- 8 constitution & glossary


def get_company_constitution_and_glossary(args: dict[str, Any]) -> dict[str, Any]:
    limit = _limit(args)
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT version, body_md, updated_by IS NULL FROM cmap.company_constitution "
            "WHERE active ORDER BY version DESC LIMIT 1"
        ).fetchone()
        cv = int(row[0]) if row else None
        terms = conn.execute(
            "SELECT t.term, t.definition, t.aliases, t.status, t.version, f.name, "
            "t.evidence_source_ids::text[], t.avoid FROM cmap.business_term t "
            "LEFT JOIN cmap.function f ON f.id = t.owning_function_id "
            "WHERE t.status = 'canonical' ORDER BY t.normalized_term LIMIT %s",
            (limit,),
        ).fetchall()
        refs = [(sid, t[1], str(t[3])) for t in terms for sid in (t[6] or [])[:2]]
        sources = provenance(conn, refs, cv, cap=limit)
    return {
        "constitution": (
            {"version": cv, "auto_drafted": bool(row[2]), "body": untrusted(row[1], 6000)}
            if row
            else None
        ),
        "glossary": [
            {
                "term": t[0],
                "definition": untrusted(t[1]),
                "aliases": list(t[2] or [])[:10],
                "do_not_use": t[7],
                "status": t[3],
                "version": t[4],
                "owning_function": t[5],
            }
            for t in terms
        ],
        "constitution_version": cv,
        "provenance": sources,
    }


# ---------------------------------------------------------------- 9 list_open_contradictions


def list_open_contradictions(args: dict[str, Any]) -> dict[str, Any]:
    limit = _limit(args)
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        rows = conn.execute(
            "SELECT ct.id::text, ct.kind, ct.summary, ra.quote, ca.source_id::text, "
            "rb.quote, cb.source_id::text, ra.id = rb.id FROM cmap.contradiction ct "
            "JOIN cmap.relation ra ON ra.id = ct.relation_a "
            "JOIN cmap.relation rb ON rb.id = ct.relation_b "
            "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
            "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
            "WHERE ct.status = 'open' AND ct.kind NOT IN ('same', 'refinement') "
            "AND ra.retracted_at IS NULL AND rb.retracted_at IS NULL "
            f"AND ca.source_id IN (SELECT s.id FROM cmap.source s WHERE {LIVE_SOURCE_SQL}) "
            f"AND cb.source_id IN (SELECT s.id FROM cmap.source s WHERE {LIVE_SOURCE_SQL}) "
            "ORDER BY ct.detected_at DESC NULLS LAST LIMIT %s",
            (limit,),
        ).fetchall()
        items = []
        for r in rows:
            sides = provenance(conn, [(r[4], r[3], "current"), (r[6], r[5], "current")], cv)
            # A fact employees dispute (#520 G4) has the same statement on both sides.
            if len(sides) < (1 if r[7] else 2):
                continue  # one side's source was retracted or replaced
            items.append({"id": r[0], "kind": r[1], "summary": untrusted(r[2]), "provenance": sides})
    return {
        "contradictions": items,
        "constitution_version": cv,
        "provenance": [p for item in items for p in item["provenance"]],
    }


# ---------------------------------------------------------------- 10 get_process_reality_and_conformance


def get_process_reality_and_conformance(args: dict[str, Any]) -> dict[str, Any]:
    """Observed paths per slice with denominators; quotes resolved on read."""
    from brain.api.process_reality import reality  # noqa: PLC0415

    pct = float(args.get("coverage_pct") or 0.8)
    data = reality(args.get("object_type"), None, min(1.0, max(0.5, pct)), limit=_limit(args))
    refs: list[tuple[str, Any, str]] = []
    with get_pool().connection() as conn:
        cv = constitution_version(conn)
        for sl in data["slices"]:
            if sl["function"] is not None:
                sl["function"] = untrusted(sl["function"])
            for field in ("variants", "dfg_edges", "rework_loops", "rule_outcomes", "violations"):
                if field in sl:
                    sl[field] = sl[field][:10]
            for variant in sl.get("variants", []):
                path = variant["path"]
                variant["path"] = [untrusted(activity) for activity in path[:MAX_LIMIT]]
                if len(path) > MAX_LIMIT:
                    variant["path_truncated"] = True
            for edge in sl.get("dfg_edges", []):
                for key in ("from", "to"):
                    edge[key] = untrusted(edge[key])
            for loop in sl.get("rework_loops", []):
                loop["activity"] = untrusted(loop["activity"])
            for outcome in sl.get("rule_outcomes", []):
                outcome["rule"] = untrusted(outcome["rule"])
            for violation in sl.get("violations", []):
                violation["rule"] = untrusted(violation["rule"])
                violation["object_key"] = untrusted(violation["object_key"])
                for ev in violation["evidence"]:
                    refs.append((ev["source_id"], ev["quote"], "current"))
                    ev["quote"] = untrusted(ev["quote"])
        prov = provenance(conn, refs, cv, cap=20)
    return {
        "slices": data["slices"],
        "note": "Paths and rule outcomes appear only for qualified slices "
        "(>= 30 complete cases). Unknown counts are not violations.",
        "constitution_version": cv,
        "provenance": prov,
    }


def trace_item_journey(args: dict[str, Any]) -> dict[str, Any]:
    """One item's idea-to-shipment journey: cited handoffs and missing evidence."""
    from brain.item_trace import build_item_trace  # noqa: PLC0415

    number = _text(args, "item_number", limit=41)
    with get_pool().connection() as conn:
        try:
            trace = build_item_trace(number, conn)
        except ValueError as exc:
            raise CapabilityError(str(exc)) from exc
        cv = constitution_version(conn)
        refs: list[tuple[str, Any, str]] = []
        handoffs = []
        for h in trace["handoffs"][:MAX_LIMIT]:
            cite = h["citation"]
            # Owner ruling 2026-12-13: users see non-raw references (date,
            # system, party role, what was established), never source text.
            refs.append((cite["source_id"], None, "observed"))
            handoffs.append(
                {
                    "from_stage": h["from_stage"],
                    "to_stage": h["to_stage"],
                    "at": h["at"],
                    "activity": untrusted(h["activity"]),
                    "who": untrusted(h["who"]) if h["who"] else None,
                    "event_id": cite["event_id"],
                    "reference": {
                        "date": h["at"],
                        "system": cite.get("system"),
                        "party_role": h.get("role"),
                        "established": untrusted(h["activity"]),
                    },
                }
            )
        prov = [
            {**row, "title": ""}
            for row in provenance(conn, refs, cv, cap=MAX_LIMIT)
        ]
    return {
        "item_number": trace["item_number"],
        "end_to_end": trace["end_to_end"],
        "delivery_status": trace["delivery_status"],
        "delivery_basis": trace["delivery_basis"],
        "lines": trace["lines"],
        "stage_proof": trace["stage_proof"],
        "stages_reached": trace["stages_reached"],
        "handoffs": handoffs,
        "steps_total": trace["steps_total"],
        "records": trace["records"],
        "missing_evidence": trace["missing_evidence"],
        "constitution_version": cv,
        "provenance": prov,
    }


# ---------------------------------------------------------------- registry

_LIMIT = {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT}


def _schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": required or [],
        "additionalProperties": False,
    }


register(Capability(
    "ask_company_map",
    "Answer a business question from the Company Map with cited sources. "
    "Answer-generating: counts toward the daily call and spend ceiling.",
    _schema(
        {
            "question": {"type": "string", "maxLength": MAX_QUESTION},
            "mode": {"type": "string", "enum": ["auto", "local", "global"]},
            "lens": {"type": "string"},
        },
        ["question"],
    ),
    ask_company_map,
    costly=True,
    keywords=("ask", "question", "answer", "why", "how", "who"),
))
register(Capability(
    "list_business_functions",
    "List the company's business functions (departments of work).",
    _schema({"limit": _LIMIT}),
    list_business_functions,
    keywords=("departments", "functions", "areas", "teams"),
))
register(Capability(
    "get_function_overview",
    "Overview of one business function: summary, findings, process flows and people.",
    _schema({"function": {"type": "string"}, "limit": _LIMIT}, ["function"]),
    get_function_overview,
    keywords=("department", "function", "overview", "summary"),
))
register(Capability(
    "get_process_flow",
    "One process flow with its ordered steps, performers, systems and evidence.",
    _schema({"flow": {"type": "string"}}, ["flow"]),
    get_process_flow,
    keywords=("process", "flow", "steps", "workflow", "procedure"),
))
register(Capability(
    "trace_impact",
    "Trace what is affected if a person, system, vendor or approval step changes or is missing.",
    _schema({"subject": {"type": "string"}}, ["subject"]),
    trace_impact_capability,
    keywords=("impact", "dependency", "what if", "affected", "downstream"),
))
register(Capability(
    "get_entity_context",
    "Context for one person, role, system, vendor or thing: relations with quotes.",
    _schema({"entity_id": {"type": "string"}, "name": {"type": "string"}, "limit": _LIMIT}),
    get_entity_context,
    keywords=("entity", "person", "system", "vendor", "customer", "who is"),
))
register(Capability(
    "search_decisions_and_precedents",
    "Search recorded decisions, approvals, exceptions and overrides (precedents).",
    _schema({"query": {"type": "string"}, "function": {"type": "string"}, "limit": _LIMIT}),
    search_decisions_and_precedents,
    keywords=("decision", "precedent", "approval", "exception", "override"),
))
register(Capability(
    "get_company_constitution_and_glossary",
    "The active company constitution and the canonical business glossary.",
    _schema({"limit": _LIMIT}),
    get_company_constitution_and_glossary,
    keywords=("constitution", "glossary", "terms", "definitions", "vocabulary"),
))
register(Capability(
    "list_open_contradictions",
    "Open contradictions between sources, with both quoted sides.",
    _schema({"limit": _LIMIT}),
    list_open_contradictions,
    keywords=("contradiction", "conflict", "disagree", "inconsistent"),
))
register(Capability(
    "get_process_reality_and_conformance",
    "How work really flows: observed paths, rework and rule outcomes per object type, "
    "with qualifying and unknown case counts.",
    _schema({
        "object_type": {"type": "string", "enum": ["order", "order_line", "sku", "sample",
                                                   "task", "shipment", "other"]},
        "limit": _LIMIT,
        "coverage_pct": {"type": "number", "minimum": 0.5, "maximum": 1.0},
    }),
    get_process_reality_and_conformance,
    keywords=("process", "reality", "actual", "variants", "conformance", "rework",
              "journey", "order"),
))
register(Capability(
    "trace_item_journey",
    "One item's journey from idea to shipment by item number: each handoff between "
    "stages (design, licensing approval, sampling, production, shipping, customer) "
    "with its Oracle source, plus the evidence that is missing.",
    _schema({"item_number": {"type": "string", "maxLength": 41}}, ["item_number"]),
    trace_item_journey,
    keywords=("item", "sku", "product", "journey", "trace", "idea", "shipment",
              "handoff", "history"),
))


# The shared MCP token has no employee identity. Never accept one from a caller.
# Use a non-person for the trace and recheck every receipt anonymously in _call_tool.
_MCP_ID = UUID(int=0)


def _ops_answer(args: dict[str, Any], *, variance: bool = False) -> dict[str, Any]:
    from ops.answer.models import configured_seat
    from ops.answer.router import AnswerRequest, answer
    from ops.db import connect

    question = (_text(args, "stage", required=False) if variance
                else _text(args, "question", limit=MAX_QUESTION))
    if variance and not question:
        from brain.api.deps import User
        from ops.api.routes import patterns

        return patterns(User("", str(_MCP_ID), False)).model_dump(mode="json")
    request = AnswerRequest(question=question, shape="stage_variance" if variance else None)
    with connect() as conn:
        costs: list[float] = []
        result = answer(conn, _MCP_ID, request, configured_seat(), report_cost=costs.append)
        return {**result.model_dump(mode="json"), "_estimated_usd": max(MIN_USD_PER_ANSWER, sum(costs))}


def _ops_trace(args: dict[str, Any]) -> dict[str, Any]:
    from brain.api.deps import User
    from ops.api.routes import follow_work

    return follow_work(User("", str(_MCP_ID), False), _text(args, "code", limit=160)).model_dump(mode="json")


OPS_CAPABILITIES = {cap.name: cap for cap in (
    Capability("search_business_knowledge", "Search operational evidence for a business question.",
               _schema({"question": {"type": "string", "maxLength": MAX_QUESTION}}, ["question"]),
               _ops_answer, costly=True),
    Capability("trace_work", "Follow a work code through events and dependencies.",
               _schema({"code": {"type": "string", "maxLength": 160}}, ["code"]), _ops_trace),
    Capability("check_stage_variance", "Compare actual stage durations with budget.",
               _schema({"stage": {"type": "string", "maxLength": 200}}),
               lambda args: _ops_answer(args, variance=True), costly=True),
)}
