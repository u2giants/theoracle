"""Constitution and glossary endpoints (#768 Step 6.2).

Any logged-in employee may read. Only admins may save a new constitution
version or create, edit, promote or deprecate glossary terms.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from psycopg.errors import ForeignKeyViolation, InvalidTextRepresentation
from pydantic import BaseModel

from brain.answer.lenses import LENSES
from brain.api.deps import User, current_user, require_admin
from brain.constitution import (
    MAX_TOKENS,
    active_constitution,
    clear_cache,
    count_tokens,
    save_constitution,
)
from brain.db import get_pool
from brain.glossary import normalize_term
from brain.visibility import source_visible_sql

router = APIRouter()

STATUSES = ("proposed", "canonical", "deprecated")
_TERM_COLUMNS = (
    "t.id::text, t.term, t.normalized_term, t.definition, t.aliases, "
    "t.owning_function_id::text, f.name, t.linked_metric_key, t.status, t.version, "
    "t.evidence_source_ids::text[], t.updated_by::text, t.updated_at, t.avoid, t.from_page"
)


class ConstitutionBody(BaseModel):
    body_md: str


class TermBody(BaseModel):
    term: str | None = None
    definition: str | None = None
    aliases: list[str] | None = None
    owning_function_id: str | None = None
    linked_metric_key: str | None = None
    status: str | None = None


def _term(conn: Any, term_id: str, employee_id: str | None = None) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {_TERM_COLUMNS} FROM cmap.business_term t "
        "LEFT JOIN cmap.function f ON f.id = t.owning_function_id WHERE t.id = %s::uuid",
        (term_id,),
    ).fetchone()
    return _term_row(conn, row, employee_id) if row else None


def _term_row(
    conn: Any, row: Any, employee_id: str | None = None
) -> dict[str, Any]:
    ids = list(row[10] or [])
    sources = []
    if ids:
        vis_sql, vis_params = source_visible_sql("s", employee_id)
        sources = [
            {"id": r[0], "title": r[1]}
            for r in conn.execute(
                f"SELECT s.id::text, s.title FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) "
                f"AND {vis_sql} ORDER BY s.title",
                [ids, *vis_params],
            ).fetchall()
        ]
    return {
        "id": row[0],
        "term": row[1],
        "normalized_term": row[2],
        "definition": row[3],
        "aliases": list(row[4] or []),
        "owning_function_id": row[5],
        "owning_function_name": row[6],
        "linked_metric_key": row[7],
        "status": row[8],
        "version": int(row[9]),
        "sources": sources,
        "updated_by": row[11],
        "updated_at": row[12].isoformat() if row[12] else None,
        "avoid": row[13],
        "from_page": row[14],
    }


@router.get("/constitution")
def get_constitution(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        current = active_constitution(conn)
        conn.commit()
    return {
        "constitution": current,
        "max_tokens": MAX_TOKENS,
        "lenses": [{"key": k, "label": v["label"]} for k, v in LENSES.items()],
    }


@router.post("/constitution/count")
def count_constitution(
    body: ConstitutionBody, user: Annotated[User, Depends(current_user)]
) -> dict[str, int]:
    del user
    return {"token_count": count_tokens(body.body_md or ""), "max_tokens": MAX_TOKENS}


@router.put("/constitution")
def put_constitution(
    body: ConstitutionBody, admin: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        try:
            saved = save_constitution(conn, body.body_md, admin.employee_id)
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"constitution": saved}


@router.get("/glossary")
def get_glossary(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT {_TERM_COLUMNS} FROM cmap.business_term t "
            "LEFT JOIN cmap.function f ON f.id = t.owning_function_id "
            "ORDER BY CASE t.status WHEN 'proposed' THEN 0 WHEN 'canonical' THEN 1 "
            "ELSE 2 END, t.normalized_term"
        ).fetchall()
        terms = [_term_row(conn, row, user.employee_id) for row in rows]
    return {"terms": terms}


def _clean(body: TermBody) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if body.term is not None:
        term = body.term.strip()
        if not normalize_term(term):
            raise HTTPException(status_code=400, detail="term is required")
        values["term"] = term
        values["normalized_term"] = normalize_term(term)
    if body.definition is not None:
        if not body.definition.strip():
            raise HTTPException(status_code=400, detail="definition is required")
        values["definition"] = body.definition.strip()
    if body.aliases is not None:
        values["aliases"] = sorted({a.strip() for a in body.aliases if a.strip()})
    if body.owning_function_id is not None:
        values["owning_function_id"] = body.owning_function_id or None
    if body.linked_metric_key is not None:
        values["linked_metric_key"] = body.linked_metric_key.strip() or None
    if body.status is not None:
        if body.status not in STATUSES:
            raise HTTPException(status_code=400, detail="unknown status")
        values["status"] = body.status
    return values


@router.post("/glossary")
def post_glossary(
    body: TermBody, admin: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    values = _clean(body)
    if "term" not in values or "definition" not in values:
        raise HTTPException(status_code=400, detail="term and definition are required")
    values.setdefault("status", "canonical")
    cols = [*values, "updated_by"]
    params = [*values.values(), admin.employee_id]
    with get_pool().connection() as conn:
        try:
            row = conn.execute(
                f"INSERT INTO cmap.business_term ({', '.join(cols)}) "
                f"VALUES ({', '.join(['%s'] * len(cols))}) "
                "ON CONFLICT (normalized_term) DO NOTHING RETURNING id::text",
                params,
            ).fetchone()
        except (InvalidTextRepresentation, ForeignKeyViolation) as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail="invalid term change") from exc
        if row is None:
            raise HTTPException(status_code=409, detail="term already exists")
        conn.commit()
        term = _term(conn, row[0])
    clear_cache()
    return {"term": term}


@router.put("/glossary/{term_id}")
def put_glossary(
    term_id: str, body: TermBody, admin: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    values = _clean(body)
    if not values:
        raise HTTPException(status_code=400, detail="nothing to change")
    sets = ", ".join(f"{col} = %s" for col in values)
    with get_pool().connection() as conn:
        try:
            held = conn.execute(
                "SELECT from_page FROM cmap.business_term WHERE id = %s::uuid", (term_id,)
            ).fetchone()
        except InvalidTextRepresentation as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail="invalid term change") from exc
        if held is not None and held[0]:
            # The next library sync would undo the change (popcre/shared-db#8064).
            raise HTTPException(
                status_code=409, detail="this term is kept on POP's glossary page: change it there"
            )
        try:
            row = conn.execute(
                f"UPDATE cmap.business_term SET {sets}, updated_by = %s, "
                "version = version + 1, updated_at = now() "
                "WHERE id = %s::uuid RETURNING id::text",
                [*values.values(), admin.employee_id, term_id],
            ).fetchone()
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail="invalid term change") from exc
        if row is None:
            raise HTTPException(status_code=404, detail="term not found")
        conn.commit()
        term = _term(conn, row[0])
    clear_cache()
    return {"term": term}
