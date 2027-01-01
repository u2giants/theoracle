"""Employee records for the web server's verified Entra sign-in and sessions."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from psycopg.rows import dict_row
from pydantic import BaseModel

from brain.api.deps import require_service
from brain.config import get_settings
from brain.db import get_pool, page_connections


def _require_entra_service(
    x_brain_token: str = Header(default=""),
    x_user_id: str = Header(default=""),
) -> None:
    if not get_settings().brain_shared_token:
        raise HTTPException(status_code=503, detail="BRAIN_SHARED_TOKEN is not set")
    require_service(x_brain_token=x_brain_token, x_user_id=x_user_id)


router = APIRouter(
    prefix="/internal/auth/entra",
    dependencies=[Depends(_require_entra_service)],
    include_in_schema=False,
)


class EntraIdentity(BaseModel):
    oid: UUID


class LinkedEmployee(BaseModel):
    id: UUID


class SessionEmployee(LinkedEmployee):
    authUserId: UUID
    email: str
    name: str
    role: str
    department: str | None
    departments: list[str]
    isAdmin: bool
    locale: str
    disabledAt: None = None
    lastLoginAt: datetime | None
    createdAt: datetime


@router.post("/link")
def link_employee(identity: EntraIdentity) -> LinkedEmployee:
    # Direct Entra requires a prebound immutable object ID. Lock both rows so
    # the two login timestamps are recorded together for an active employee.
    with page_connections(), get_pool().connection() as conn, conn.transaction():
        rows = conn.execute(
            """
            SELECT e.id, ei.id, e.disabled_at
            FROM public.employee_identities AS ei
            JOIN public.employees AS e ON e.id = ei.employee_id
            WHERE ei.auth_provider = 'microsoft' AND ei.auth_provider_subject = %s
            LIMIT 2 FOR UPDATE OF e, ei
            """,
            (str(identity.oid),),
        ).fetchall()
        if len(rows) != 1 or rows[0][2] is not None:
            raise HTTPException(status_code=403, detail="no active employee for Entra identity")
        employee_id, identity_id, _ = rows[0]
        conn.execute("UPDATE public.employees SET last_login_at = now() WHERE id = %s", (employee_id,))
        conn.execute(
            "UPDATE public.employee_identities SET last_login_at = now() WHERE id = %s", (identity_id,)
        )
        return LinkedEmployee(id=employee_id)


@router.get("/employee/{employee_id}")
def session_employee(employee_id: UUID, oid: UUID, response: Response) -> SessionEmployee:
    with page_connections(), get_pool().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """
            SELECT e.id, ei.auth_user_id AS "authUserId", e.email, e.name, e.role,
                   e.department, e.departments, e.is_admin AS "isAdmin", e.locale,
                   e.disabled_at AS "disabledAt", e.last_login_at AS "lastLoginAt",
                   e.created_at AS "createdAt"
            FROM public.employee_identities AS ei
            JOIN public.employees AS e ON e.id = ei.employee_id
            WHERE ei.auth_provider = 'microsoft' AND ei.auth_provider_subject = %s
            LIMIT 2
            """,
            (str(oid),),
        ).fetchall()
        # Check current access in the same snapshot as the binding and profile.
        if len(rows) != 1 or rows[0]["id"] != employee_id or rows[0]["disabledAt"] is not None:
            raise HTTPException(status_code=403, detail="no active employee for Entra session")
        response.headers["Cache-Control"] = "no-store"
        return SessionEmployee.model_validate(rows[0])
