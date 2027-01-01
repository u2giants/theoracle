"""Exercise the private Entra API against the disposable employee directory."""

from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

PREFIX = "/internal/auth/entra"


@pytest.fixture
def directory_employee(db: psycopg.Connection) -> Iterator[tuple[str, str, str]]:
    employee_id, oid, auth_user_id = (str(uuid4()) for _ in range(3))
    email = f"{employee_id}@staff.example.test"
    db.execute("ALTER TABLE public.employees ADD COLUMN IF NOT EXISTS last_login_at timestamp")
    db.execute("""
        ALTER TABLE public.employee_identities
          ADD COLUMN IF NOT EXISTS auth_provider text,
          ADD COLUMN IF NOT EXISTS auth_provider_subject varchar(255),
          ADD COLUMN IF NOT EXISTS last_login_at timestamp
        """)
    db.execute(
        """
        INSERT INTO public.employees (id, email, name, role, locale)
        VALUES (%s, %s, 'Test Employee', 'Design', 'en')
        """,
        (employee_id, email),
    )
    db.execute(
        """
        INSERT INTO public.employee_identities (
          id, employee_id, auth_user_id, auth_provider, auth_provider_subject, email
        ) VALUES (%s, %s, %s, 'microsoft', %s, %s)
        """,
        (uuid4(), employee_id, auth_user_id, oid, email),
    )
    db.commit()
    try:
        yield employee_id, oid, auth_user_id
    finally:
        db.rollback()
        db.execute("DELETE FROM public.employee_identities WHERE employee_id = %s", (employee_id,))
        db.execute("DELETE FROM public.employees WHERE id = %s", (employee_id,))
        db.commit()


@pytest.fixture
def service_headers(admin_headers: dict[str, str]) -> dict[str, str]:
    return {"x-brain-token": admin_headers["x-brain-token"]}


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_service_token_guard(
    client: TestClient, method: str, admin_headers: dict[str, str],
) -> None:
    target = f"{PREFIX}/link" if method == "POST" else f"{PREFIX}/employee/{uuid4()}"
    assert client.request(method, target).status_code == 401
    assert client.request(method, target, headers={"x-brain-token": "wrong"}).status_code == 401
    assert client.request(method, target, headers=admin_headers).status_code == 403


def test_links_active_employee(
    client: TestClient, directory_employee: tuple[str, str, str],
    service_headers: dict[str, str], db: psycopg.Connection,
) -> None:
    employee_id, oid, _ = directory_employee
    response = client.post(f"{PREFIX}/link", headers=service_headers, json={"oid": oid})
    assert response.status_code == 200
    assert response.json() == {"id": employee_id}
    row = db.execute(
        """
        SELECT e.last_login_at, ei.last_login_at
        FROM public.employees e JOIN public.employee_identities ei ON ei.employee_id = e.id
        WHERE e.id = %s
        """,
        (employee_id,),
    ).fetchone()
    assert row is not None and row[0] is not None and row[0] == row[1]


def test_disabled_employee_cannot_link_or_hydrate(
    client: TestClient, directory_employee: tuple[str, str, str],
    service_headers: dict[str, str], db: psycopg.Connection,
) -> None:
    employee_id, oid, _ = directory_employee
    db.execute("UPDATE public.employees SET disabled_at = now() WHERE id = %s", (employee_id,))
    db.commit()
    assert client.post(f"{PREFIX}/link", headers=service_headers, json={"oid": oid}).status_code == 403
    assert client.get(
        f"{PREFIX}/employee/{employee_id}", params={"oid": oid}, headers=service_headers,
    ).status_code == 403


def test_unlisted_employee_cannot_link(client: TestClient, service_headers: dict[str, str]) -> None:
    assert client.post(
        f"{PREFIX}/link", headers=service_headers, json={"oid": str(uuid4())},
    ).status_code == 403


def test_employee_lookup_checks_id_and_entra_binding(
    client: TestClient, directory_employee: tuple[str, str, str], service_headers: dict[str, str],
) -> None:
    employee_id, oid, auth_user_id = directory_employee
    response = client.get(f"{PREFIX}/employee/{employee_id}", params={"oid": oid}, headers=service_headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    employee = response.json()
    assert employee["id"] == employee_id
    assert employee["authUserId"] == auth_user_id
    assert employee["name"] == "Test Employee"
    assert employee["disabledAt"] is None
    assert client.get(
        f"{PREFIX}/employee/{uuid4()}", params={"oid": oid}, headers=service_headers,
    ).status_code == 403
    assert client.get(
        f"{PREFIX}/employee/{employee_id}", params={"oid": str(uuid4())}, headers=service_headers,
    ).status_code == 403

@pytest.mark.parametrize(("method", "suffix"), [
    ("GET", "/employees"),
    ("GET", f"/employee-by-id/{uuid4()}"),
    ("POST", "/impersonation-audit"),
    ("POST", "/admin/employees"),
    ("PATCH", f"/admin/employees/{uuid4()}/departments"),
    ("PATCH", f"/admin/employees/{uuid4()}/access"),
    ("PATCH", f"/admin/employees/{uuid4()}/locale"),
])
def test_directory_routes_are_private(
    client: TestClient, method: str, suffix: str, admin_headers: dict[str, str],
) -> None:
    assert client.request(method, PREFIX + suffix).status_code == 401
    assert client.request(method, PREFIX + suffix, headers={"x-brain-token": "wrong"}).status_code == 401
    assert client.request(method, PREFIX + suffix, headers=admin_headers).status_code == 403


@pytest.fixture
def admin_directory(
    directory_employee: tuple[str, str, str], db: psycopg.Connection,
) -> Iterator[tuple[str, str]]:
    employee_id, _, _ = directory_employee
    email = f"{uuid4()}@staff.example.test"
    db.execute("ALTER TABLE public.employees ALTER COLUMN id SET DEFAULT gen_random_uuid()")
    db.execute("""
        CREATE TABLE IF NOT EXISTS public.departments (
            id text PRIMARY KEY, display_label text NOT NULL
        );
        CREATE TABLE IF NOT EXISTS public.employee_departments (
            employee_id uuid NOT NULL REFERENCES public.employees(id),
            department_id text NOT NULL REFERENCES public.departments(id),
            PRIMARY KEY (employee_id, department_id)
        );
        CREATE TABLE IF NOT EXISTS public.impersonation_audit (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            admin_employee_id uuid NOT NULL REFERENCES public.employees(id),
            target_employee_id uuid NOT NULL REFERENCES public.employees(id),
            action text NOT NULL CHECK (action IN ('start', 'stop', 'blocked_write')),
            path text
        );
        INSERT INTO public.departments (id, display_label)
        VALUES ('design', 'Design'), ('production', 'Production') ON CONFLICT (id) DO NOTHING;
        """)
    db.commit()
    try:
        yield employee_id, email
    finally:
        db.rollback()
        db.execute("DELETE FROM public.impersonation_audit WHERE target_employee_id = %s", (employee_id,))
        db.execute("""
            DELETE FROM public.employee_departments WHERE employee_id IN (
                SELECT id FROM public.employees WHERE email = %s
            )
            """, (email,))
        db.execute("DELETE FROM public.employees WHERE email = %s", (email,))
        db.commit()


def test_employee_directory_and_impersonation_target(
    client: TestClient, admin_directory: tuple[str, str], directory_employee: tuple[str, str, str],
    service_headers: dict[str, str], db: psycopg.Connection,
) -> None:
    employee_id, oid, auth_user_id = directory_employee
    target_path = f"{PREFIX}/employee-by-id/{employee_id}"
    assert client.get(target_path, headers=service_headers).json()["authUserId"] is None
    assert client.post(f"{PREFIX}/link", headers=service_headers, json={"oid": oid}).status_code == 200
    response = client.get(target_path, headers=service_headers)
    assert response.status_code == 200
    assert response.json()["authUserId"] == auth_user_id
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get(f"{PREFIX}/employee-by-id/{uuid4()}", headers=service_headers).status_code == 404

    directory = f"{PREFIX}/employees"
    active = client.get(directory, headers=service_headers, params={"active": True})
    assert active.status_code == 200
    assert active.headers["Cache-Control"] == "no-store"
    assert next(e for e in active.json()["employees"] if e["id"] == employee_id)["hasLogin"]
    db.execute("UPDATE public.employees SET disabled_at = now() WHERE id = %s", (employee_id,))
    db.commit()
    assert client.get(target_path, headers=service_headers).status_code == 403
    active = client.get(directory, headers=service_headers, params={"active": True}).json()
    assert all(e["id"] != employee_id for e in active["employees"])
    all_employees = client.get(directory, headers=service_headers).json()
    record = next(e for e in all_employees["employees"] if e["id"] == employee_id)
    assert record["disabledAt"] is not None
    assert record["identityProviders"] == "microsoft"
    assert {"id": "design", "displayLabel": "Design"} in all_employees["departmentOptions"]


def test_impersonation_audit_insert(
    client: TestClient, admin_directory: tuple[str, str],
    service_headers: dict[str, str], db: psycopg.Connection,
) -> None:
    employee_id, _ = admin_directory
    admin_id = "00000000-0000-4000-8000-0000000000a1"
    response = client.post(f"{PREFIX}/impersonation-audit", headers=service_headers, json={
        "adminEmployeeId": admin_id, "targetEmployeeId": employee_id,
        "action": "blocked_write", "path": "admin action",
    })
    assert response.status_code == 204
    assert response.content == b""
    row = db.execute(
        "SELECT admin_employee_id::text, action, path FROM public.impersonation_audit "
        "WHERE target_employee_id = %s", (employee_id,),
    ).fetchone()
    assert row == (admin_id, "blocked_write", "admin action")


def test_admin_employee_mutations(
    client: TestClient, admin_directory: tuple[str, str],
    service_headers: dict[str, str], db: psycopg.Connection,
) -> None:
    _, email = admin_directory
    path = f"{PREFIX}/admin/employees"
    employee = {
        "name": "Test New Employee", "email": email, "role": "Employee",
        "departmentIds": ["production", "design"], "isAdmin": False,
    }
    assert client.post(path, headers=service_headers, json=employee).status_code == 204
    assert client.post(path, headers=service_headers, json=employee).status_code == 204
    row = db.execute(
        "SELECT id, department, departments FROM public.employees WHERE email = %s", (email,),
    ).fetchone()
    assert row is not None
    employee_id, primary, labels = row
    assert (primary, labels) == ("Production", ["Production", "Design"])
    assert db.execute(
        "SELECT department_id::text FROM public.employee_departments WHERE employee_id = %s ORDER BY 1",
        (employee_id,),
    ).fetchall() == [("design",), ("production",)]
    path += f"/{employee_id}"

    def patch(field: str, **payload: object) -> int:
        return client.patch(f"{path}/{field}", headers=service_headers, json=payload).status_code

    assert patch("departments", departmentIds=["missing"]) == 422
    assert patch("departments", departmentIds=["design"]) == 204
    assert db.execute(
        "SELECT department_id::text FROM public.employee_departments WHERE employee_id = %s",
        (employee_id,),
    ).fetchall() == [("design",)]
    assert patch("departments", departmentIds=[]) == 204
    assert patch("locale", locale="zh-CN") == 204
    assert patch("locale", locale="invalid") == 422
    assert patch("access", action="disable") == 204
    assert db.execute(
        "SELECT department, departments, locale, disabled_at IS NOT NULL FROM public.employees WHERE id = %s",
        (employee_id,),
    ).fetchone() == (None, [], "zh-CN", True)
    assert patch("access", action="enable") == 204
    assert db.execute(
        "SELECT disabled_at FROM public.employees WHERE id = %s", (employee_id,),
    ).fetchone() == (None,)
    assert db.execute(
        "SELECT department_id FROM public.employee_departments WHERE employee_id = %s", (employee_id,),
    ).fetchall() == []
