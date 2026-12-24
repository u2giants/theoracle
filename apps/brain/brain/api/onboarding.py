"""Zero-wiki employee onboarding slice (#768 Step 8.3).

``GET /onboarding/slice/me`` (any signed-in employee) and the admin-only
``GET /onboarding/slice/{employee_id}`` build one employee's starting point
from what the Company Map already holds: their role, their recent message
threads, the accounts those threads mention, their function's flows,
report summary, recent decisions and open questions. No hand-written
onboarding document is read or required. Three starter prompts are built
from that data by fixed rules (no model call).

Read-only. Every source-backed item skips retracted sources.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, current_user, require_admin
from brain.contradictions import CONFLICT_KINDS, question_shown_sql
from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.function_assign import function_for_label
from brain.graph.communities import _split_report_md
from brain.graph.version import current_graph_version
from brain.visibility import source_visible_sql

router = APIRouter()

MAX_THREADS = 5
MAX_ACCOUNTS = 5
MAX_FLOWS = 5
MAX_DECISIONS = 3
MAX_QUESTIONS = 3
ACCOUNT_TYPES = ("Customer", "Licensor", "Vendor")
# Optional #520 I6 role playbooks; used only when the table exists and has rows.
PLAYBOOK_TABLE = "cmap.role_playbook"


def _exists(conn: Any, regclass: str) -> bool:
    return bool(conn.execute("SELECT to_regclass(%s) IS NOT NULL", (regclass,)).fetchone()[0])


def _employee(conn: Any, employee_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT e.id::text, COALESCE(e.name, ''), COALESCE(e.email, ''), "
        "COALESCE(NULLIF(btrim(e.role), ''), NULLIF(btrim(f.job_title), '')), "
        "COALESCE(NULLIF(btrim(e.department), ''), NULLIF(btrim(f.department), '')) "
        "FROM public.employees e "
        "LEFT JOIN cmap.employee_flags f ON f.employee_id = e.id "
        "WHERE e.id = %s AND e.disabled_at IS NULL",
        (employee_id,),
    ).fetchone()
    if row is None:
        return None
    return {"id": row[0], "name": row[1], "email": row[2], "role": row[3], "department": row[4]}


def _person_and_role(conn: Any, name: str) -> tuple[str | None, dict[str, Any] | None]:
    key = normalize_name(name, "Person")
    if not key:
        return None, None
    rows = conn.execute(
        "SELECT entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = 'Person' AND normalized_name = %s",
        (key,),
    ).fetchall()
    if len(rows) != 1:
        return None, None  # zero or several people with this name: never guess
    person = rows[0][0]
    role = conn.execute(
        "SELECT r.id::text, r.canonical_name FROM cmap.person_role_map m "
        "JOIN cmap.entity r ON r.id = m.role_entity_id WHERE m.person_entity_id = %s",
        (person,),
    ).fetchone()
    return person, ({"id": role[0], "name": role[1]} if role else None)


def _threads(conn: Any, email: str, employee_id: str | None = None) -> list[dict[str, Any]]:
    if "@" not in email:
        return []
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        "SELECT t.source_id::text, COALESCE(t.title, s.title), t.origin, "
        "COALESCE(t.ended_at, t.updated_at) AS last_at "
        "FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id "
        f"WHERE {vis_sql} AND t.verdict = 'kept' AND EXISTS ("
        "  SELECT 1 FROM cmap.intake_item i WHERE i.origin = t.origin "
        "  AND i.thread_key = t.thread_key AND lower(i.author_ref) = lower(%s) "
        "  AND i.retracted_at IS NULL) "
        "ORDER BY last_at DESC NULLS LAST LIMIT %s",
        [*vis_params, email, MAX_THREADS],
    ).fetchall()
    return [
        {
            "source_id": r[0],
            "title": r[1],
            "origin": r[2],
            "last_at": r[3].isoformat() if r[3] else None,
        }
        for r in rows
    ]


def _accounts(
    conn: Any, source_ids: list[str], employee_id: str | None = None
) -> list[dict[str, Any]]:
    if not source_ids:
        return []
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        "SELECT e.id::text, e.canonical_name, e.entity_type, count(*) AS n "
        "FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        f"JOIN cmap.source s ON s.id = c.source_id AND {vis_sql} "
        "JOIN cmap.entity e ON e.id = m.entity_id "
        "WHERE c.source_id = ANY(%s::uuid[]) AND e.entity_type = ANY(%s) "
        "GROUP BY e.id, e.canonical_name, e.entity_type "
        "ORDER BY n DESC, e.canonical_name LIMIT %s",
        [*vis_params, source_ids, list(ACCOUNT_TYPES), MAX_ACCOUNTS],
    ).fetchall()
    return [{"id": r[0], "name": r[1], "type": r[2], "mentions": int(r[3])} for r in rows]


def _flows(
    conn: Any, function_id: str | None, role_id: str | None, reader_id: str
) -> list[dict[str, Any]]:
    """Processes the reader can trace to at least one document they may open."""
    if function_id is None and role_id is None:
        return []
    vis_sql, vis_params = source_visible_sql("s", reader_id)
    rows = conn.execute(
        "SELECT f.id::text, f.title FROM cmap.process_flow f "
        "WHERE f.lifecycle_state NOT IN ('deprecated', 'superseded') "
        "AND (f.function_id = %s::uuid OR EXISTS (SELECT 1 FROM cmap.flow_step st "
        "  WHERE st.flow_id = f.id AND st.performer_role_entity_id = %s::uuid)) "
        f"AND EXISTS (SELECT 1 FROM cmap.source s WHERE s.id = ANY(f.sources) AND {vis_sql}) "
        "ORDER BY cardinality(f.sources) DESC, f.title LIMIT %s",
        [function_id, role_id, *vis_params, MAX_FLOWS],
    ).fetchall()
    return [{"id": r[0], "title": r[1]} for r in rows]


def _function_summary(conn: Any, function_id: str | None) -> str | None:
    if function_id is None:
        return None
    version = current_graph_version(conn)
    if version is None:
        return None
    row = conn.execute(
        "SELECT report_md FROM cmap.community WHERE level = 1 AND function_id = %s "
        "AND graph_version = %s LIMIT 1",
        (function_id, version),
    ).fetchone()
    if row is None:
        return None
    _, summary = _split_report_md(str(row[0] or ""))
    return summary[:800] or None


def _decisions(
    conn: Any, function_id: str | None, employee_id: str | None = None
) -> list[dict[str, Any]]:
    if function_id is None or not _exists(conn, "cmap.decision_record"):
        return []
    vis_sql, vis_params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        "SELECT d.id::text, d.title, d.kind FROM cmap.decision_record d "
        "JOIN cmap.source s ON s.id = d.source_id "
        "WHERE d.function_id = %s AND d.lifecycle_state = 'active' "
        f"AND d.retracted_at IS NULL AND {vis_sql} "
        "ORDER BY d.created_at DESC LIMIT %s",
        [function_id, *vis_params, MAX_DECISIONS],
    ).fetchall()
    return [{"id": r[0], "title": r[1], "kind": r[2]} for r in rows]


def _questions(
    conn: Any, employee_id: str, entity_ids: list[str], reader_id: str | None = None
) -> list[dict[str, Any]]:
    shown_sql, shown_params = question_shown_sql("q", reader_id or employee_id)
    rows = conn.execute(
        "SELECT id::text, question FROM cmap.open_question q "
        "WHERE state IN ('open', 'asked') AND (target_employee_id = %s "
        f"OR entity_ids && %s::uuid[]) AND {shown_sql} "
        "ORDER BY asked_at DESC NULLS LAST LIMIT %s",
        [employee_id, entity_ids, *shown_params, MAX_QUESTIONS],
    ).fetchall()
    return [{"id": r[0], "question": r[1]} for r in rows]


def _open_conflicts(conn: Any, employee_id: str, entity_ids: list[str]) -> int:
    if not entity_ids:
        return 0
    vis_a, params_a = source_visible_sql("sa", employee_id)
    vis_b, params_b = source_visible_sql("sb", employee_id)
    return int(
        conn.execute(
            "SELECT count(*) FROM cmap.contradiction c "
            "JOIN cmap.relation ra ON ra.id = c.relation_a "
            "JOIN cmap.relation rb ON rb.id = c.relation_b "
            "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
            "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
            f"JOIN cmap.source sa ON sa.id = ca.source_id AND {vis_a} "
            f"JOIN cmap.source sb ON sb.id = cb.source_id AND {vis_b} "
            "WHERE c.status = 'open' AND c.kind = ANY(%s) "
            "AND ra.status = 'current' AND ra.valid_to IS NULL AND ra.retracted_at IS NULL "
            "AND rb.status = 'current' AND rb.valid_to IS NULL AND rb.retracted_at IS NULL "
            "AND EXISTS (SELECT 1 FROM cmap.mention m "
            "  WHERE m.id IN (ra.from_mention_id, ra.to_mention_id, "
            "                 rb.from_mention_id, rb.to_mention_id) "
            "  AND m.entity_id = ANY(%s::uuid[]))",
            [*params_a, *params_b, list(CONFLICT_KINDS), entity_ids],
        ).fetchone()[0]
    )


def _playbook_available(conn: Any) -> bool:
    if not _exists(conn, PLAYBOOK_TABLE):
        return False
    return conn.execute(f"SELECT EXISTS (SELECT 1 FROM {PLAYBOOK_TABLE})").fetchone()[0]


def starter_prompts(slice_: dict[str, Any]) -> list[dict[str, str]]:
    """Exactly three prompts, by fixed rules: synthesis, gap, correction."""
    role = (slice_.get("role") or {}).get("name") or slice_["employee"].get("role")
    function = (slice_.get("function") or {}).get("name")
    area = function or role or "my work"
    accounts = slice_.get("accounts") or []
    flows = slice_.get("flows") or []
    if accounts:
        synthesis = f"What is happening right now with {accounts[0]['name']}, and who is involved?"
    elif flows:
        synthesis = f"Walk me through {flows[0]['title']}: who does each step and where does it stall?"
    else:
        synthesis = f"What are the main things happening in {area} right now?"
    questions = slice_.get("open_questions") or []
    if questions:
        gap = f"What does the Company Map still not know about this: {questions[0]['question']}"
    else:
        gap = f"What are the biggest open questions or gaps in {area}?"
    decisions = slice_.get("decisions") or []
    if decisions:
        check = (
            f"What does the Company Map say about \"{decisions[0]['title']}\"? "
            "Tell me what is right and what is out of date."
        )
    elif role:
        check = f"What does the Company Map say the {role} role does? I will correct anything wrong."
    else:
        check = f"What does the Company Map say about {area}? I will correct anything wrong."
    return [
        {"kind": "synthesis", "prompt": synthesis},
        {"kind": "gap", "prompt": gap},
        {"kind": "correction", "prompt": check},
    ]


def build_slice(
    conn: Any, employee_id: str, reader_id: str | None = None
) -> dict[str, Any] | None:
    """The employee's slice, holding only what ``reader_id`` (default: they) may read."""
    reader_id = reader_id or employee_id
    employee = _employee(conn, employee_id)
    if employee is None:
        return None
    person_id, role = _person_and_role(conn, employee["name"])
    function = function_for_label(conn, employee["department"] or "") if employee[
        "department"
    ] else None
    function_id = function["id"] if function else None
    threads = _threads(conn, employee["email"], reader_id)
    entity_ids = [x for x in (person_id, role and role["id"]) if x]
    slice_: dict[str, Any] = {
        "employee": {
            "id": employee["id"],
            "name": employee["name"],
            "role": employee["role"],
            "department": employee["department"],
        },
        "role": role,
        "function": {"id": function["id"], "key": function["key"], "name": function["name"]}
        if function
        else None,
        "threads": threads,
        "accounts": _accounts(conn, [t["source_id"] for t in threads], reader_id),
        "flows": _flows(conn, function_id, role["id"] if role else None, reader_id),
        "function_summary": _function_summary(conn, function_id),
        "decisions": _decisions(conn, function_id, reader_id),
        "open_questions": _questions(conn, employee["id"], entity_ids, reader_id),
        "open_conflicts": _open_conflicts(conn, reader_id, entity_ids),
        "playbook_available": _playbook_available(conn),
    }
    slice_["starter_prompts"] = starter_prompts(slice_)
    return slice_


@router.get("/onboarding/slice/me")
def my_slice(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        body = build_slice(conn, user.employee_id)
    if body is None:
        raise HTTPException(status_code=404, detail="employee not found")
    return body


@router.get("/onboarding/slice/{employee_id}")
def employee_slice(
    employee_id: UUID, admin: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        body = build_slice(conn, str(employee_id), admin.employee_id)
    if body is None:
        raise HTTPException(status_code=404, detail="employee not found")
    return body
