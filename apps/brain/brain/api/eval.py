"""Evaluation endpoints (plan step 11, repair step B1).

Questions are written by admins (Albert, Ilona) on the eval page; any
logged-in employee may read questions and runs. Admin actions per question
(B1): approve (sets ``approved_at``; only approved questions count toward the
eval bar), edit and retire (sets ``retired_at``). ``POST /eval/run`` (admin or
service) queues one ``evaluate`` job; ``GET /eval/runs`` returns runs newest
first, each with its per-question scores, the change against the run before
it and the quality gate's ``accepted`` mark (B3). The service (shared token
only) may queue and read runs, and ``POST /eval/runs/{id}/accept`` marks the
gate's baseline run, so ``brain-quality.yml`` can gate live quality.
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from brain.api.deps import (
    User,
    admin_or_service,
    current_user,
    employee_or_service,
    require_admin,
)
from brain.config import get_settings
from brain.db import get_pool
from brain.eval.draft import draft_queue_problem
from brain.eval.metrics import run_mean
from brain.mail_privacy import hidden_title_texts

router = APIRouter()

MIN_POINTS = 3
MAX_POINTS = 6

_QUESTION_COLUMNS = (
    "id::text, question, expected_points, expected_source_titles, author, "
    "approved_at, retired_at, abstention, recommendation, function, "
    "function_id::text, division, approved_by::text, draft_origin, "
    "draft_source_id::text"
)


class QuestionBody(BaseModel):
    """One eval question as typed on the eval page."""

    question: str
    expected_points: list[str]
    expected_source_titles: list[str] = []
    abstention: bool = False
    recommendation: str | None = None
    function: list[str] | None = None
    function_id: str | None = None
    division: str | None = None


class ApproverRow(BaseModel):
    """One approver of a department: per division, or the default."""

    division: str | None = None
    employee_id: str
    is_default: bool = False


class ApproversBody(BaseModel):
    """Every approver row of one department (replaces its current rows)."""

    function_id: str
    rows: list[ApproverRow]


def _clean(items: list[str]) -> list[str]:
    return [item.strip() for item in items if item and item.strip()]


def _screened(conn: Any, rows: list[tuple], employee_id: str) -> list[dict[str, Any]]:
    """Questions without the titles nobody may read (#2080); an edit keeps them."""
    hidden = hidden_title_texts(conn, {t for row in rows for t in row[3]}, employee_id)
    questions = [_question_dict(row) for row in rows]
    for item in questions:
        item["expected_source_titles"] = [
            t for t in item["expected_source_titles"] if t not in hidden
        ]
    return questions


_TITLE_LISTS = ("expected_sources", "cited_sources", "expected_sources_cited")


def _without_document_text(conn: Any, rows: list[tuple], employee_id: str) -> list[tuple]:
    """Runs without their answers; a hidden title keeps its place in the count."""
    runs = [row[4] if isinstance(row[4], list) else json.loads(row[4]) for row in rows]
    fields = []
    for run in runs:
        for item in run:
            item["answer_md"] = ""
            fields.extend((item, key) for key in _TITLE_LISTS if key in item)
            for hop in item.get("hops") or []:
                fields.extend((hop, key) for key in ("required", "retrieved", "kept") if key in hop)
    titles = {t for obj, key in fields for t in obj[key] or []}
    hidden = hidden_title_texts(conn, titles, employee_id)
    for obj, key in fields:
        obj[key] = ["Withheld" if t in hidden else t for t in obj[key] or []]
    return [(*row[:4], run, *row[5:]) for row, run in zip(rows, runs, strict=True)]


def _question_dict(row: tuple) -> dict[str, Any]:
    return {
        "id": row[0],
        "question": row[1],
        "expected_points": list(row[2]),
        "expected_source_titles": list(row[3]),
        "author": row[4],
        "approved_at": row[5].isoformat() if row[5] else None,
        "retired_at": row[6].isoformat() if row[6] else None,
        "abstention": bool(row[7]),
        "recommendation": row[8],
        "function": list(row[9]) if row[9] else [],
        "function_id": row[10],
        "division": row[11],
        "approved_by": row[12],
        "draft_origin": row[13],
        "draft_source_id": row[14],
    }


def _uuid_or_400(value: str | None, field: str) -> str | None:
    if value is None or value == "":
        return None
    try:
        return str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail=f"invalid {field}") from exc


def _division(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


def approver_for(conn: Any, function_id: str | None, division: str | None) -> str | None:
    """The employee who may approve a question of this department/division.

    The division's own row wins; a question with no division, or a division
    the department has no row for, goes to the department's default row.
    ``None`` when the question is unscoped or no approver is set.
    """
    if function_id is None:
        return None
    if division:
        row = conn.execute(
            "SELECT employee_id::text FROM cmap.eval_approver "
            "WHERE function_id = %s AND division = %s",
            (function_id, division),
        ).fetchone()
        if row is not None:
            return str(row[0])
    row = conn.execute(
        "SELECT employee_id::text FROM cmap.eval_approver "
        "WHERE function_id = %s AND division IS NULL AND is_default",
        (function_id,),
    ).fetchone()
    return None if row is None else str(row[0])


def _require_approver(conn: Any, key: str, user: User) -> None:
    """Refuse unless ``user`` is the question's designated approver (Step 5.5).

    Being an admin is not enough: approval belongs to the department's
    designated approver.
    """
    row = conn.execute(
        "SELECT function_id::text, division FROM cmap.eval_question WHERE id = %s",
        (key,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such question")
    if row[0] is None:
        raise HTTPException(
            status_code=409,
            detail="question has no department: split it into one question per "
            "department before approval",
        )
    approver = approver_for(conn, row[0], row[1])
    if approver is None:
        raise HTTPException(status_code=409, detail="no approver set for this department")
    if approver != user.employee_id:
        raise HTTPException(
            status_code=403, detail="only this department's approver may do this"
        )


def _may_change(conn: Any, key: str, user: User) -> tuple[Any, ...]:
    """Edit/delete: an approved question needs its approver; a draft needs an
    admin or its department's approver. Returns (approved_at, function_id,
    division)."""
    row = conn.execute(
        "SELECT approved_at, function_id::text, division FROM cmap.eval_question "
        "WHERE id = %s",
        (key,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such question")
    if row[0] is not None:
        _require_approver(conn, key, user)
    elif not user.is_admin and approver_for(conn, row[1], row[2]) != user.employee_id:
        raise HTTPException(
            status_code=403, detail="admin or department approver required"
        )
    return tuple(row)


def _question_key(question_id: str) -> str:
    try:
        return str(UUID(question_id))
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=404, detail="no such question") from exc


def _validate_body(body: QuestionBody) -> tuple[str, list[str], list[str]]:
    question = body.question.strip()
    points = _clean(body.expected_points)
    titles = _clean(body.expected_source_titles)
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    if not MIN_POINTS <= len(points) <= MAX_POINTS:
        raise HTTPException(
            status_code=400,
            detail=f"give {MIN_POINTS} to {MAX_POINTS} expected points",
        )
    return question, points, titles


@router.get("/eval/questions")
def list_questions(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """Every eval question, plus each department's name and whether it has
    an approver (the page says "no approver set" otherwise; Step 5.5)."""
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT {_QUESTION_COLUMNS} FROM cmap.eval_question ORDER BY question"
        ).fetchall()
        questions = _screened(conn, rows, user.employee_id)
        departments = conn.execute(
            "SELECT f.id::text, f.name, EXISTS (SELECT 1 FROM cmap.eval_approver a "
            "WHERE a.function_id = f.id AND a.is_default) "
            "FROM cmap.function f WHERE f.active ORDER BY f.sort, f.name"
        ).fetchall()
    return {
        "questions": questions,
        "departments": [
            {"function_id": d[0], "name": d[1], "has_approver": bool(d[2])}
            for d in departments
        ],
    }


@router.post("/eval/questions")
def add_question(
    body: QuestionBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    """Add one question with 3-6 expected points."""
    question, points, titles = _validate_body(body)
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.eval_question "
            "(question, expected_points, expected_source_titles, author, "
            "abstention, recommendation, function, function_id, division, "
            "draft_origin) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'manual') RETURNING id::text",
            (
                question,
                points,
                titles,
                user.employee_id,
                body.abstention,
                body.recommendation,
                _clean(body.function or []),
                _uuid_or_400(body.function_id, "function_id"),
                _division(body.division),
            ),
        ).fetchone()
        conn.commit()
    return {"id": row[0]}


@router.put("/eval/questions/{question_id}")
def edit_question(
    question_id: str,
    body: QuestionBody,
    user: Annotated[User, Depends(current_user)],
) -> dict[str, Any]:
    """Edit one question's wording, expected points and sources (plan B1).

    An approved question may be edited only by its department's approver
    and cannot move to another department or division (Step 5.5); a draft
    may be edited by an admin or that approver.
    """
    key = _question_key(question_id)
    question, points, titles = _validate_body(body)
    function_id = _uuid_or_400(body.function_id, "function_id")
    division = _division(body.division)
    with get_pool().connection() as conn:
        current = _may_change(conn, key, user)
        if current[0] is not None and (
            (body.function_id is not None and function_id != current[1])
            or (body.division is not None and division != current[2])
        ):
            raise HTTPException(
                status_code=409,
                detail="an approved question cannot change department or division",
            )
        stored = conn.execute(
            "SELECT expected_source_titles FROM cmap.eval_question WHERE id = %s",
            (key,),
        ).fetchone()
        # The page never showed these, so a save must not drop them.
        hidden = hidden_title_texts(conn, set(stored[0]) if stored else set(), user.employee_id)
        titles += sorted(hidden - set(titles))
        row = conn.execute(
            "UPDATE cmap.eval_question SET question = %s, expected_points = %s, "
            "expected_source_titles = %s, abstention = %s, recommendation = %s, "
            "function = COALESCE(%s, function), "
            "function_id = CASE WHEN %s THEN %s::uuid ELSE function_id END, "
            "division = CASE WHEN %s THEN %s ELSE division END "
            "WHERE id = %s RETURNING id",
            (
                question,
                points,
                titles,
                body.abstention,
                body.recommendation,
                _clean(body.function) if body.function is not None else None,
                body.function_id is not None,
                function_id,
                body.division is not None,
                division,
                key,
            ),
        ).fetchone()
        conn.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="no such question")
    return {"id": key, "edited": True}


@router.post("/eval/questions/{question_id}/approve")
def approve_question(
    question_id: str, user: Annotated[User, Depends(current_user)]
) -> dict[str, Any]:
    """Stamp ``approved_at`` and ``approved_by``; only the department's
    designated approver may approve (Step 5.5 owner ruling)."""
    key = _question_key(question_id)
    with get_pool().connection() as conn:
        _require_approver(conn, key, user)
        row = conn.execute(
            "UPDATE cmap.eval_question SET "
            "approved_by = CASE WHEN approved_at IS NULL THEN %s::uuid "
            "ELSE approved_by END, "
            "approved_at = COALESCE(approved_at, now()) "
            f"WHERE id = %s RETURNING {_QUESTION_COLUMNS}",
            (user.employee_id, key),
        ).fetchone()
        conn.commit()
        if row is None:
            raise HTTPException(status_code=404, detail="no such question")
        return _screened(conn, [row], user.employee_id)[0]


@router.post("/eval/questions/{question_id}/retire")
def retire_question(
    question_id: str, user: Annotated[User, Depends(current_user)]
) -> dict[str, Any]:
    """Stamp ``retired_at``; retired questions never count toward the bar.
    Only the department's designated approver may retire (Step 5.5)."""
    key = _question_key(question_id)
    with get_pool().connection() as conn:
        _require_approver(conn, key, user)
        row = conn.execute(
            f"UPDATE cmap.eval_question SET retired_at = COALESCE(retired_at, now()) "
            f"WHERE id = %s RETURNING {_QUESTION_COLUMNS}",
            (key,),
        ).fetchone()
        conn.commit()
        if row is None:
            raise HTTPException(status_code=404, detail="no such question")
        return _screened(conn, [row], user.employee_id)[0]


@router.delete("/eval/questions/{question_id}")
def delete_question(
    question_id: str, user: Annotated[User, Depends(current_user)]
) -> dict[str, Any]:
    """Remove one question (past runs keep their copy of it). An approved
    question may be removed only by its department's approver (Step 5.5)."""
    key = _question_key(question_id)
    with get_pool().connection() as conn:
        _may_change(conn, key, user)
        row = conn.execute(
            "DELETE FROM cmap.eval_question WHERE id = %s RETURNING id", (key,)
        ).fetchone()
        conn.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="no such question")
    return {"deleted": True}


@router.post("/eval/run")
def queue_eval(
    user: Annotated[User | None, Depends(admin_or_service)],
) -> dict[str, Any]:
    """Queue one ``evaluate`` job unless one is already queued or running.

    With no approved question nothing is queued: the job could only fail, after
    waiting its turn (#546).
    """
    del user
    with get_pool().connection() as conn:
        ready = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.eval_question "
            "WHERE approved_at IS NOT NULL AND retired_at IS NULL)"
        ).fetchone()[0]
        if not ready:
            return {
                "queued": False,
                "reason": "no_questions",
                "detail": "no eval questions are approved yet",
            }
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'evaluate', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'evaluate' "
            "AND state IN ('queued','running')) RETURNING id::text"
        ).fetchone()
        conn.commit()
    if row is None:
        return {"queued": False, "detail": "an eval run is already queued or running"}
    return {"queued": True, "job_id": row[0]}


@router.post("/eval/drafts")
def queue_drafts(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Queue one ``eval_draft`` job (drafts from applied corrections, Step 5.5)."""
    del user
    problem = draft_queue_problem(get_settings())
    if problem:
        return {"queued": False, "detail": problem}
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'eval_draft', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'eval_draft' "
            "AND state IN ('queued','running')) RETURNING id::text"
        ).fetchone()
        conn.commit()
    if row is None:
        return {"queued": False, "detail": "a draft run is already queued or running"}
    return {"queued": True, "job_id": row[0]}


@router.post("/eval/runs/{run_id}/accept")
def accept_run(
    run_id: str,
    user: Annotated[User | None, Depends(admin_or_service)],
) -> dict[str, Any]:
    """Mark one run accepted (the quality gate's baseline; B3)."""
    del user
    try:
        key = str(UUID(run_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="no such run") from exc
    with get_pool().connection() as conn:
        row = conn.execute(
            "UPDATE cmap.eval_run SET accepted = true WHERE id = %s "
            "AND NOT COALESCE(models ? 'acceptance', false) "
            "RETURNING id::text, mean_score, accepted",
            (key,),
        ).fetchone()
        conn.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="no such run")
    return {"id": row[0], "mean_score": float(row[1]), "accepted": bool(row[2])}


def diff_runs(
    current: list[dict[str, Any]], previous: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Per-question score change against the previous run (matched by question text)."""
    before: dict[str, float] = {}
    for item in previous or []:
        before[str(item.get("question"))] = float(item.get("score") or 0.0)
    out: list[dict[str, Any]] = []
    for item in current:
        question = str(item.get("question"))
        score = float(item.get("score") or 0.0)
        old = before.get(question)
        out.append(
            {
                "question": question,
                "score": score,
                "previous": old,
                "delta": None if old is None else round(score - old, 4),
            }
        )
    return out


@router.get("/eval/runs")
def list_runs(
    user: Annotated[User | None, Depends(employee_or_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """Runs newest first, each with results and the diff against its predecessor.

    Employees get no stored answer and no title nobody may read: a run keeps no
    list of its documents, so nothing could withdraw its text later (#2263).
    """
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT id::text, created_at, graph_version, prompt_hashes, results, "
            "mean_score, models, mean_score_legacy, accepted "
            "FROM cmap.eval_run ORDER BY created_at DESC, id DESC LIMIT %s",
            (limit + 1,),
        ).fetchall()
        if user is not None:
            rows = _without_document_text(conn, rows, user.employee_id)
        job = conn.execute(
            "SELECT state, error, created_at FROM cmap.job WHERE kind = 'evaluate' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    runs: list[dict[str, Any]] = []
    for position, row in enumerate(rows[:limit]):
        results = row[4] if isinstance(row[4], list) else json.loads(row[4])
        previous = None
        previous_mean = None
        if position + 1 < len(rows):
            prior = rows[position + 1]
            previous = prior[4] if isinstance(prior[4], list) else json.loads(prior[4])
            previous_mean = float(prior[5])
        mean = float(row[5])
        models = row[6]
        if isinstance(models, str):
            models = json.loads(models)
        runs.append(
            {
                "id": row[0],
                "created_at": row[1].isoformat(),
                "graph_version": row[2],
                "prompt_hashes": row[3],
                "models": models,
                "mean_score": mean,
                "mean_score_legacy": None if row[7] is None else float(row[7]),
                "accepted": bool(row[8]),
                "retrieval_recall": run_mean(results, "retrieval_recall"),
                "budget_survival_recall": run_mean(results, "budget_survival_recall"),
                "department_scores": (models or {}).get("department_scores")
                if isinstance(models, dict)
                else None,
                "stopped_reason": (models or {}).get("stopped_reason")
                if isinstance(models, dict)
                else None,
                "previous_mean": previous_mean,
                "mean_delta": None
                if previous_mean is None
                else round(mean - previous_mean, 4),
                "results": results,
                "diff": diff_runs(results, previous),
            }
        )
    latest_job = None
    if job is not None:
        latest_job = {
            "state": job[0],
            "error": job[1],
            "created_at": job[2].isoformat(),
        }
    return {"runs": runs, "latest_job": latest_job}


@router.get("/eval/approvers")
def list_approvers(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Every department with its approver rows, plus employees to pick from."""
    del user
    with get_pool().connection() as conn:
        functions = conn.execute(
            "SELECT id::text, key, name FROM cmap.function WHERE active "
            "ORDER BY sort, name"
        ).fetchall()
        rows = conn.execute(
            "SELECT a.function_id::text, a.division, a.employee_id::text, "
            "a.is_default, COALESCE(e.name, e.email, '') "
            "FROM cmap.eval_approver a "
            "LEFT JOIN public.employees e ON e.id = a.employee_id "
            "ORDER BY a.is_default DESC, a.division NULLS FIRST"
        ).fetchall()
        employees = conn.execute(
            "SELECT id::text, COALESCE(name, email, '') FROM public.employees "
            "WHERE disabled_at IS NULL ORDER BY 2"
        ).fetchall()
    by_function: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_function.setdefault(row[0], []).append(
            {
                "division": row[1],
                "employee_id": row[2],
                "is_default": bool(row[3]),
                "name": row[4],
            }
        )
    return {
        "departments": [
            {
                "function_id": f[0],
                "key": f[1],
                "name": f[2],
                "approvers": by_function.get(f[0], []),
            }
            for f in functions
        ],
        "employees": [{"id": e[0], "name": e[1]} for e in employees],
    }


@router.put("/eval/approvers")
def put_approvers(
    body: ApproversBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    """Replace one department's approver rows (admin only, Step 5.5).

    At most one row per division (no division counts as one scope) and
    exactly one default row whenever the department has any row. An empty
    list clears the department.
    """
    del user
    function_id = _uuid_or_400(body.function_id, "function_id")
    seen: set[str] = set()
    rows: list[tuple[str | None, str, bool]] = []
    for item in body.rows:
        division = _division(item.division)
        if item.is_default and division is not None:
            raise HTTPException(status_code=400, detail="default approver must have no division")
        if (division or "") in seen:
            raise HTTPException(status_code=400, detail="one approver per division")
        seen.add(division or "")
        employee = _uuid_or_400(item.employee_id, "employee_id")
        if employee is None:
            raise HTTPException(status_code=400, detail="employee_id is required")
        rows.append((division, employee, bool(item.is_default)))
    if rows and sum(1 for row in rows if row[2]) != 1:
        raise HTTPException(
            status_code=400, detail="a department needs exactly one default approver"
        )
    with get_pool().connection() as conn:
        found = conn.execute(
            "SELECT 1 FROM cmap.function WHERE id = %s", (function_id,)
        ).fetchone()
        if found is None:
            raise HTTPException(status_code=404, detail="no such department")
        for _scope, employee, _default in rows:
            active = conn.execute(
                "SELECT 1 FROM public.employees WHERE id = %s AND disabled_at IS NULL",
                (employee,),
            ).fetchone()
            if active is None:
                raise HTTPException(status_code=400, detail="no such active employee")
        conn.execute(
            "DELETE FROM cmap.eval_approver WHERE function_id = %s", (function_id,)
        )
        for division, employee, is_default in rows:
            conn.execute(
                "INSERT INTO cmap.eval_approver "
                "(function_id, division, employee_id, is_default) "
                "VALUES (%s, %s, %s, %s)",
                (function_id, division, employee, is_default),
            )
        conn.commit()
    return {"function_id": function_id, "rows": len(rows)}


@router.get("/eval/me")
def my_approvals(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """Which questions the caller may approve (drives the approver view)."""
    with get_pool().connection() as conn:
        functions = conn.execute(
            "SELECT DISTINCT function_id::text FROM cmap.eval_approver "
            "WHERE employee_id = %s",
            (user.employee_id,),
        ).fetchall()
        mine = conn.execute(
            "SELECT q.id::text FROM cmap.eval_question q "
            "LEFT JOIN cmap.eval_approver a ON a.function_id = q.function_id "
            "AND a.division = NULLIF(q.division, '') "
            "LEFT JOIN cmap.eval_approver d ON d.function_id = q.function_id "
            "AND d.is_default AND d.division IS NULL "
            "WHERE q.retired_at IS NULL AND COALESCE(a.employee_id, d.employee_id) = %s",
            (user.employee_id,),
        ).fetchall()
    return {
        "employee_id": user.employee_id,
        "is_admin": user.is_admin,
        "function_ids": [row[0] for row in functions],
        "question_ids": [row[0] for row in mine],
    }
