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
