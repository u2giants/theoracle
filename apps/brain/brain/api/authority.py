"""Authority rules and flow lifecycle (#768 Step 3.2). Admin only.

``/authority-rules`` names, per function / entity type / concept, the source
origin, system or role the company treats as the system of record; matching
evidence is boosted by ``weight_multiplier`` in projection and answers.
``PATCH /flows/{id}/lifecycle`` marks a process flow deprecated or superseded
so current answers stop using it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg import Connection
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from brain.api.deps import User, require_admin
from brain.authority import RULE_COLUMNS, norm_key, rule_dict
from brain.db import get_pool

router = APIRouter()

ScopeKind = Literal["function", "entity_type", "concept"]
Lifecycle = Literal["active", "provisional", "deprecated", "superseded"]


class RuleBody(BaseModel):
    """One authority rule as typed on the functions page."""

    scope_kind: ScopeKind
    scope_key: str
    authoritative_origin: str | None = None
    authoritative_system: str | None = None
    authoritative_role: str | None = None
    weight_multiplier: float = Field(default=4.0, ge=1.0, le=20.0)
    rationale: str = ""
    active: bool = True


class LifecycleBody(BaseModel):
    lifecycle_state: Lifecycle


def _clean(body: RuleBody) -> tuple[Any, ...]:
    key = body.scope_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="scope_key is required")
    targets = [
        (value or "").strip() or None
        for value in (
            body.authoritative_origin,
            body.authoritative_system,
            body.authoritative_role,
        )
    ]
    if not any(targets):
        raise HTTPException(
            status_code=400,
            detail="name an authoritative origin, system or role",
        )
    return (
        body.scope_kind,
        key,
        *targets,
        body.weight_multiplier,
        body.rationale.strip(),
        body.active,
    )


def _uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc


@contextmanager
def _rule_write(
    scope_kind: str, scope_key: str, rule_id: str | None = None
) -> Iterator[Connection]:
    conflict = "a rule for that scope exists"
    try:
        with get_pool().connection() as conn:
            # Serialize the normalized clash check and write. Readers stay unblocked.
            conn.execute("LOCK TABLE cmap.authority_rule IN SHARE ROW EXCLUSIVE MODE")
            rows = conn.execute(
                "SELECT id::text, scope_key FROM cmap.authority_rule WHERE scope_kind = %s",
                (scope_kind,),
            ).fetchall()
            key = norm_key(scope_key)
            if any(
                row_id != rule_id and norm_key(existing) == key
                for row_id, existing in rows
            ):
                raise HTTPException(status_code=409, detail=conflict)
            yield conn
    except UniqueViolation as exc:
        raise HTTPException(status_code=409, detail=conflict) from exc


@router.get("/authority-rules")
def list_rules(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT {RULE_COLUMNS} FROM cmap.authority_rule "
            "ORDER BY active DESC, scope_kind, scope_key"
        ).fetchall()
    return {"rules": [rule_dict(row) for row in rows]}


@router.post("/authority-rules")
def add_rule(
    body: RuleBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    values = _clean(body)
    with _rule_write(*values[:2]) as conn:
        row = conn.execute(
            "INSERT INTO cmap.authority_rule (scope_kind, scope_key, "
            "authoritative_origin, authoritative_system, authoritative_role, "
            "weight_multiplier, rationale, active, updated_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            f"RETURNING {RULE_COLUMNS}",
            (*values, user.employee_id),
        ).fetchone()
    return rule_dict(row)


@router.put("/authority-rules/{rule_id}")
def edit_rule(
    rule_id: str, body: RuleBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    values = _clean(body)
    rule_id = _uuid(rule_id)
    with _rule_write(*values[:2], rule_id) as conn:
        row = conn.execute(
            "UPDATE cmap.authority_rule SET scope_kind = %s, scope_key = %s, "
            "authoritative_origin = %s, authoritative_system = %s, "
            "authoritative_role = %s, weight_multiplier = %s, rationale = %s, "
            "active = %s, updated_by = %s, updated_at = now() WHERE id = %s "
            f"RETURNING {RULE_COLUMNS}",
            (*values, user.employee_id, rule_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="not found")
    return rule_dict(row)


@router.delete("/authority-rules/{rule_id}")
def delete_rule(
    rule_id: str, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        deleted = conn.execute(
            "DELETE FROM cmap.authority_rule WHERE id = %s", (_uuid(rule_id),)
        ).rowcount
        if not deleted:
            raise HTTPException(status_code=404, detail="not found")
        conn.commit()
    return {"deleted": rule_id}


@router.patch("/flows/{flow_id}/lifecycle")
def set_flow_lifecycle(
    flow_id: str, body: LifecycleBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        row = conn.execute(
            "UPDATE cmap.process_flow SET lifecycle_state = %s WHERE id = %s "
            "RETURNING id::text, lifecycle_state",
            (body.lifecycle_state, _uuid(flow_id)),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="not found")
        conn.commit()
    return {"id": row[0], "lifecycle_state": row[1]}
