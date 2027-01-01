"""Employee records for the web server's verified Entra sign-in and sessions."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.sql import SQL
from pydantic import BaseModel, Field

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


class EmployeeProfile(LinkedEmployee):
    email: str
    name: str
    role: str
    department: str | None
    departments: list[str]
    isAdmin: bool
    locale: str
    disabledAt: datetime | None
    lastLoginAt: datetime | None
    createdAt: datetime


class SessionEmployee(EmployeeProfile):
    authUserId: UUID
    disabledAt: None = None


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

# Only a Microsoft identity with a recorded sign-in can be used for View as.
_ENTRA_LOGIN = """
    ei.auth_provider = 'microsoft'
    AND ei.auth_provider_subject IS NOT NULL
    AND ei.last_login_at IS NOT NULL
"""


class ImpersonationEmployee(EmployeeProfile):
    authUserId: UUID | None


@router.get("/employees")
def employee_directory(response: Response, active: bool = False) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    with page_connections(), get_pool().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        if active:
            people = cur.execute(
                SQL("""
                SELECT e.id, e.name, e.role, e.is_admin AS "isAdmin",
                       EXISTS (
                           SELECT 1 FROM public.employee_identities AS ei
                           WHERE ei.employee_id = e.id AND {login}
                       ) AS "hasLogin"
                FROM public.employees AS e
                WHERE e.disabled_at IS NULL
                ORDER BY e.name
                """).format(login=SQL(_ENTRA_LOGIN))
            ).fetchall()
            return {"employees": people}
        people = cur.execute("""
            SELECT e.id, e.name, e.email, e.role, e.locale, e.is_admin AS "isAdmin",
                   e.disabled_at AS "disabledAt", e.last_login_at AS "lastLoginAt",
                   e.departments AS "legacyDepartments",
                   (SELECT string_agg(DISTINCT ei.auth_provider::text, ', ')
                    FROM public.employee_identities AS ei WHERE ei.employee_id = e.id)
                       AS "identityProviders",
                   (SELECT string_agg(er.role_name, ', ' ORDER BY er.role_name)
                    FROM public.employee_directory_roles AS er WHERE er.employee_id = e.id)
                       AS "designFlowRoles",
                   membership.ids AS "departmentIds", membership.labels AS "departmentLabels"
            FROM public.employees AS e
            CROSS JOIN LATERAL (
                SELECT ARRAY(SELECT ed.department_id::text FROM public.employee_departments AS ed
                             WHERE ed.employee_id = e.id) AS ids,
                       (SELECT string_agg(DISTINCT d.display_label, ', ' ORDER BY d.display_label)
                        FROM public.employee_departments AS ed
                        JOIN public.departments AS d ON d.id = ed.department_id
                        WHERE ed.employee_id = e.id) AS labels
            ) AS membership
            ORDER BY e.created_at
            """).fetchall()
        options = cur.execute("""
            SELECT id, display_label AS "displayLabel"
            FROM public.departments ORDER BY display_label
            """).fetchall()
        return {"employees": people, "departmentOptions": options}


@router.get("/employee-by-id/{employee_id}")
def impersonation_employee(employee_id: UUID, response: Response) -> ImpersonationEmployee:
    with page_connections(), get_pool().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            SQL("""
            SELECT e.id, ei.auth_user_id AS "authUserId", e.email, e.name, e.role,
                   e.department, e.departments, e.is_admin AS "isAdmin", e.locale,
                   e.disabled_at AS "disabledAt", e.last_login_at AS "lastLoginAt",
                   e.created_at AS "createdAt"
            FROM public.employees AS e
            LEFT JOIN public.employee_identities AS ei ON ei.employee_id = e.id AND {login}
            WHERE e.id = %s
            """).format(login=SQL(_ENTRA_LOGIN)),
            (employee_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Employee not found.")
        if row["disabledAt"] is not None:
            raise HTTPException(status_code=403, detail="Employee is disabled.")
        response.headers["Cache-Control"] = "no-store"
        return ImpersonationEmployee.model_validate(row)


class ImpersonationAudit(BaseModel):
    adminEmployeeId: UUID
    targetEmployeeId: UUID
    action: Literal["start", "stop", "blocked_write"]
    path: str | None = None


@router.post("/impersonation-audit", status_code=204)
def audit_impersonation(audit: ImpersonationAudit) -> None:
    with page_connections(), get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO public.impersonation_audit (admin_employee_id, target_employee_id, action, path)
            VALUES (%s, %s, %s, %s)
            """,
            (audit.adminEmployeeId, audit.targetEmployeeId, audit.action, audit.path),
        )


class EmployeeDepartments(BaseModel):
    departmentIds: list[str]


class AddEmployee(EmployeeDepartments):
    name: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=1, max_length=320)
    role: str = Field(min_length=1, max_length=255)
    departmentIds: list[str] = Field(min_length=1)
    isAdmin: bool


class EmployeeAccess(BaseModel):
    action: Literal["disable", "enable"]


class EmployeeLocale(BaseModel):
    locale: Literal["en", "zh-CN"]


def _department_labels(conn: Connection[Any], ids: list[str]) -> list[str]:
    rows = conn.execute(
        "SELECT id::text, display_label FROM public.departments WHERE id::text = ANY(%s)", (ids,)
    ).fetchall()
    labels = dict(rows)
    if len(labels) != len(ids):
        raise HTTPException(status_code=422, detail="Invalid or duplicate department.")
    return [labels[id_] for id_ in ids]


def _add_memberships(conn: Connection[Any], employee_id: UUID, ids: list[str]) -> None:
    conn.execute(
        """
        INSERT INTO public.employee_departments (employee_id, department_id)
        SELECT %s, id FROM public.departments WHERE id::text = ANY(%s)
        """,
        (employee_id, ids),
    )


@router.post("/admin/employees", status_code=204)
def add_employee(employee: AddEmployee) -> None:
    with page_connections(), get_pool().connection() as conn:
        labels = _department_labels(conn, employee.departmentIds)
        created = conn.execute(
            """
            INSERT INTO public.employees (name, email, role, department, departments, is_admin)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (email) DO NOTHING RETURNING id
            """,
            (employee.name, employee.email, employee.role, labels[0], labels, employee.isAdmin),
        ).fetchone()
        if created:
            _add_memberships(conn, created[0], employee.departmentIds)


@router.patch("/admin/employees/{employee_id}/departments", status_code=204)
def update_departments(employee_id: UUID, membership: EmployeeDepartments) -> None:
    with page_connections(), get_pool().connection() as conn:
        labels = _department_labels(conn, membership.departmentIds)
        updated = conn.execute(
            "UPDATE public.employees SET department = %s, departments = %s WHERE id = %s",
            (labels[0] if labels else None, labels, employee_id),
        )
        if not updated.rowcount:
            raise HTTPException(status_code=404, detail="Employee not found.")
        conn.execute("DELETE FROM public.employee_departments WHERE employee_id = %s", (employee_id,))
        _add_memberships(conn, employee_id, membership.departmentIds)


@router.patch("/admin/employees/{employee_id}/access", status_code=204)
def update_access(employee_id: UUID, access: EmployeeAccess) -> None:
    with page_connections(), get_pool().connection() as conn:
        # Serialize access changes so simultaneous disables cannot remove every admin.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('oracle.employee-access')::bigint)")
        target = conn.execute(
            "SELECT is_admin, disabled_at FROM public.employees WHERE id = %s FOR UPDATE",
            (employee_id,),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="Employee not found.")
        if access.action == "disable" and target[0] and target[1] is None:
            other = conn.execute(
                "SELECT 1 FROM public.employees WHERE is_admin AND disabled_at IS NULL AND id <> %s LIMIT 1",
                (employee_id,),
            ).fetchone()
            if other is None:
                raise HTTPException(status_code=409, detail="At least one active admin must remain.")
        conn.execute(
            "UPDATE public.employees SET disabled_at = CASE WHEN %s THEN now() ELSE NULL END WHERE id = %s",
            (access.action == "disable", employee_id),
        )


@router.patch("/admin/employees/{employee_id}/locale", status_code=204)
def update_locale(employee_id: UUID, profile: EmployeeLocale) -> None:
    with page_connections(), get_pool().connection() as conn:
        updated = conn.execute(
            "UPDATE public.employees SET locale = %s WHERE id = %s", (profile.locale, employee_id)
        )
        if not updated.rowcount:
            raise HTTPException(status_code=404, detail="Employee not found.")
