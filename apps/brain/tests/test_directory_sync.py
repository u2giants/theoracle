"""DesignFlow directory sync rules (DECISIONS.md
D-dflow-directory-source-of-truth).

The shared ``api.oracle_user_directory()`` function does not exist in the test
database, so rows are injected into ``apply_directory`` directly and applied to
the stand-in ``public.employees`` / ``public.employee_directory_roles`` tables.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import pytest

from brain import directory_sync
from brain.config import Settings, get_settings
from brain.db import ENTITY_WRITE_LOCK
from brain.directory_sync import (
    apply_directory,
    maybe_queue_directory_sync,
    run_directory_sync,
)
from brain.function_assign import function_for_label
from brain.migrate import migrate


@pytest.fixture(autouse=True)
def _clean_directory_rows(db: Any) -> None:
    """Drop rows this module creates — the test database persists across runs."""
    pattern = "%@example.invalid"
    db.execute(
        "DELETE FROM public.employee_directory_roles WHERE employee_id IN "
        "(SELECT id FROM public.employees WHERE email LIKE %s)",
        (pattern,),
    )
    db.execute(
        "DELETE FROM cmap.employee_flags WHERE employee_id IN "
        "(SELECT id FROM public.employees WHERE email LIKE %s)",
        (pattern,),
    )
    db.execute("DELETE FROM public.employees WHERE email LIKE %s", (pattern,))
    db.commit()


def _row(email: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "user_id": 7,
        "email": email,
        "name": "Ada",
        "lastname": "Lovelace",
        "status": "active",
        "level": None,
        "office_location": None,
        "roles": [],
    }
    row.update(overrides)
    return row


def _employee(db: Any, email: str, **fields: Any) -> str:
    """Insert a stand-in employee row and return its id."""
    name = fields.pop("name", "Existing Person")
    role = fields.pop("role", "Boss")
    is_admin = fields.pop("is_admin", False)
    disabled_at = fields.pop("disabled_at", None)
    assert not fields, f"unexpected fields: {sorted(fields)}"
    row = db.execute(
        "INSERT INTO public.employees (id, email, name, role, is_admin, disabled_at) "
        "VALUES (gen_random_uuid(), %s, %s, %s, %s, %s) RETURNING id::text",
        (email, name, role, is_admin, disabled_at),
    ).fetchone()
    db.commit()
    return str(row[0])


def _roles(db: Any, employee_id: str) -> list[str]:
    return sorted(
        str(r[0])
        for r in db.execute(
            "SELECT role_name FROM public.employee_directory_roles WHERE employee_id = %s",
            (employee_id,),
        ).fetchall()
    )


def test_creates_employee_with_display_name_and_roles(db: Any) -> None:
    apply_directory(db, [_row("ada@example.invalid", roles=["Designer", "Admin"])])
    db.commit()
    row = db.execute(
        "SELECT name, role, disabled_at FROM public.employees WHERE email = %s",
        ("ada@example.invalid",),
    ).fetchone()
    assert row == ("Ada Lovelace", "", None)
    employee_id = str(
        db.execute(
            "SELECT id::text FROM public.employees WHERE email = %s",
            ("ada@example.invalid",),
        ).fetchone()[0]
    )
    assert _roles(db, employee_id) == ["Admin", "Designer"]


def test_skips_rows_with_empty_email(db: Any) -> None:
    counts = apply_directory(
        db, [_row("  "), _row("", name="No Email"), _row("ok@example.invalid")]
    )
    db.commit()
    assert counts == {"created": 1, "updated": 0, "skipped": 2}
    assert (
        db.execute(
            "SELECT name FROM public.employees WHERE email = %s",
            ("ok@example.invalid",),
        ).fetchone()[0]
        == "Ada Lovelace"
    )
    assert (
        db.execute(
            "SELECT count(*) FROM public.employees WHERE btrim(email) = ''"
        ).fetchone()[0]
        == 0
    )


def test_display_name_falls_back_to_existing_name(db: Any) -> None:
    employee_id = _employee(db, "keep@example.invalid", name="Keep Me")
    apply_directory(db, [_row("keep@example.invalid", name="", lastname="")])
    db.commit()
    name = db.execute(
        "SELECT name FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert name == "Keep Me"


def test_display_name_falls_back_to_email_local_part(db: Any) -> None:
    apply_directory(db, [_row("local@example.invalid", name="", lastname="")])
    db.commit()
    name = db.execute(
        "SELECT name FROM public.employees WHERE email = %s",
        ("local@example.invalid",),
    ).fetchone()[0]
    assert name == "local"
    employee_id = _employee(db, "blank@example.invalid", name="")
    apply_directory(db, [_row("blank@example.invalid", name="", lastname="")])
    db.commit()
    name = db.execute(
        "SELECT name FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert name == "blank"


def test_update_renames_when_directory_has_a_name(db: Any) -> None:
    employee_id = _employee(db, "rename@example.invalid", name="Old Name")
    apply_directory(
        db,
        [_row("  Rename@Example.Invalid  ", name="New", lastname="Name", roles=["PM"])],
    )
    db.commit()
    row = db.execute(
        "SELECT name FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()
    assert row == ("New Name",)
    assert _roles(db, employee_id) == ["PM"]


def test_active_status_clears_disabled_at(db: Any) -> None:
    employee_id = _employee(
        db, "active@example.invalid", disabled_at="2026-01-01T00:00:00"
    )
    apply_directory(db, [_row("active@example.invalid", status="  ACTIVE ")])
    db.commit()
    disabled = db.execute(
        "SELECT disabled_at FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert disabled is None


def test_inactive_status_sets_disabled_at_only_once(db: Any) -> None:
    employee_id = _employee(db, "gone@example.invalid")
    apply_directory(db, [_row("gone@example.invalid", status="Former")])
    db.commit()
    first = db.execute(
        "SELECT disabled_at FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert first is not None
    apply_directory(db, [_row("gone@example.invalid", status="Terminated")])
    db.commit()
    second = db.execute(
        "SELECT disabled_at FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert second == first


def test_new_employee_with_inactive_status_starts_disabled(db: Any) -> None:
    apply_directory(db, [_row("offboarded@example.invalid", status="inactive")])
    db.commit()
    disabled = db.execute(
        "SELECT disabled_at FROM public.employees WHERE email = %s",
        ("offboarded@example.invalid",),
    ).fetchone()[0]
    assert disabled is not None


def test_empty_status_leaves_disabled_at_alone(db: Any) -> None:
    employee_id = _employee(
        db, "quiet@example.invalid", disabled_at="2026-01-01T00:00:00"
    )
    apply_directory(db, [_row("quiet@example.invalid", status=None)])
    db.commit()
    disabled = db.execute(
        "SELECT disabled_at FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert disabled is not None
    apply_directory(db, [_row("quiet@example.invalid", status="")])
    db.commit()
    still = db.execute(
        "SELECT disabled_at FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()[0]
    assert still == disabled


def test_roles_are_replaced_not_appended(db: Any) -> None:
    employee_id = _employee(db, "roles@example.invalid")
    db.execute(
        "INSERT INTO public.employee_directory_roles (employee_id, role_name) "
        "VALUES (%s, 'Stale Role')",
        (employee_id,),
    )
    db.commit()
    apply_directory(
        db,
        [
            _row(
                "roles@example.invalid",
                roles=["Designer", "", "  ", "Designer", "Admin"],
            )
        ],
    )
    db.commit()
    assert _roles(db, employee_id) == ["Admin", "Designer"]
    apply_directory(db, [_row("roles@example.invalid", roles=None)])
    db.commit()
    assert _roles(db, employee_id) == []


def test_never_deletes_employees_missing_from_the_directory(db: Any) -> None:
    employee_id = _employee(db, "absent@example.invalid")
    apply_directory(db, [_row("someone.else@example.invalid")])
    db.commit()
    row = db.execute(
        "SELECT id::text FROM public.employees WHERE id = %s", (employee_id,)
    ).fetchone()
    assert row is not None


def test_never_touches_oracle_only_fields(db: Any) -> None:
    employee_id = _employee(db, "untouched@example.invalid", role="Boss", is_admin=True)
    db.execute(
        "INSERT INTO cmap.employee_flags (employee_id, department, job_title, "
        "profile_answer, profile_asked_at) VALUES (%s, 'Design', 'Designer', "
        "'Designer in Design', now())",
        (employee_id,),
    )
    db.commit()
    apply_directory(
        db,
        [
            _row(
                "untouched@example.invalid",
                status="Former",
                roles=["Designer", "Admin"],
            )
        ],
    )
    db.commit()
    row = db.execute(
        "SELECT name, role, is_admin, disabled_at FROM public.employees WHERE id = %s",
        (employee_id,),
    ).fetchone()
    assert row[1:3] == ("Boss", True)
    assert row[3] is not None
    flags = db.execute(
        "SELECT department, job_title, profile_answer FROM cmap.employee_flags "
        "WHERE employee_id = %s",
        (employee_id,),
    ).fetchone()
    assert flags == ("Design", "Designer", "Designer in Design")


def test_directory_department_title_written_and_map_to_function(db: Any) -> None:
    """Repair C2: department/title from the DesignFlow directory land in the
    profile fields when present, and map to a function through the C1
    aliases (the mapping the assignment prior uses; not the external
    directory)."""
    migrate()
    employee_id = _employee(db, "mapped@example.invalid")
    apply_directory(
        db,
        [
            _row(
                "mapped@example.invalid",
                department="Licensing",
                title="Licensing Manager",
            )
        ],
    )
    db.commit()
    flags = db.execute(
        "SELECT department, job_title, profile_answer FROM cmap.employee_flags "
        "WHERE employee_id = %s",
        (employee_id,),
    ).fetchone()
    assert flags == ("Licensing", "Licensing Manager", None)
    licensing = function_for_label(db, "Licensing")
    assert licensing is not None and licensing["key"] == "licensing"
    sales = function_for_label(db, "Sales Team")
    assert sales is not None and sales["key"] == "sales-customer-accounts"
    assert function_for_label(db, "Licensing Manager") is None
    assert function_for_label(db, "") is None


def test_sync_is_a_noop_without_the_flag_or_url() -> None:
    disabled = run_directory_sync(Settings(dflow_directory_sync_enabled=False))
    assert disabled["enabled"] is False
    no_url = run_directory_sync(
        Settings(dflow_directory_sync_enabled=True, dflow_directory_database_url=None)
    )
    assert no_url["enabled"] is False


def test_sync_takes_the_entity_lock_before_employee_rows(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1134: a wait for the lock never holds employee rows."""
    held: list[bool] = []

    def _apply(conn: Any, rows: Any) -> dict[str, int]:
        (free,) = db.execute(
            "SELECT pg_try_advisory_xact_lock(%s)", (ENTITY_WRITE_LOCK,)
        ).fetchone()
        db.rollback()
        held.append(not free)
        return apply_directory(conn, rows)

    monkeypatch.setattr(directory_sync.psycopg, "connect", lambda *_a, **_k: nullcontext())
    monkeypatch.setattr(
        directory_sync, "fetch_directory_rows", lambda _c: [_row("lock@example.invalid")]
    )
    monkeypatch.setattr(directory_sync, "apply_directory", _apply)
    cfg = get_settings().model_copy(
        update={
            "dflow_directory_sync_enabled": True,
            "dflow_directory_database_url": "postgresql://unused.invalid/db",
        }
    )
    assert run_directory_sync(cfg)["created"] == 1
    assert held == [True]


def test_lock_wait_restores_the_callers_timeout(db: Any) -> None:
    db.execute("SET LOCAL statement_timeout = '7s'")
    directory_sync._wait_for_entity_lock(db)
    assert db.execute("SHOW statement_timeout").fetchone() == ("7s",)
    db.rollback()


def test_maybe_queue_dedupes_on_the_last_finished_job(db: Any) -> None:
    cfg = Settings(
        dflow_directory_sync_enabled=True,
        dflow_directory_database_url="postgresql://unused.invalid/db",
    )
    assert maybe_queue_directory_sync(cfg) is True
    assert maybe_queue_directory_sync(cfg) is False
    db.execute(
        "UPDATE cmap.job SET state = 'done', finished_at = now() WHERE kind = 'directory_sync'"
    )
    db.commit()
    assert maybe_queue_directory_sync(cfg) is False
    db.execute(
        "UPDATE cmap.job SET finished_at = now() - interval '16 minutes' "
        "WHERE kind = 'directory_sync'"
    )
    db.commit()
    assert maybe_queue_directory_sync(cfg) is True


def test_maybe_queue_stays_quiet_when_unconfigured(db: Any) -> None:
    cfg = Settings()
    assert cfg.dflow_directory_sync_enabled is False
    assert maybe_queue_directory_sync(cfg) is False
    assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 0
    assert get_settings().dflow_directory_database_url is None


def test_legacy_edgehome_duplicate_is_disabled_when_popcre_active(db: Any) -> None:
    """#588: active @edgeho.me shadow rows are disabled and skipped when @popcre.com is active."""
    try:
        pop_id = _employee(db, "emma.dup@popcre.com", name="Emma Li")
        edge_id = _employee(db, "emma.dup@edgeho.me", name="Emma Li")
        counts = apply_directory(
            db,
            [
                _row("emma.dup@edgeho.me", name="Emma", lastname="Li", status="active"),
                _row("emma.dup@popcre.com", name="Emma", lastname="Li", status="active"),
            ],
        )
        db.commit()
        assert counts == {"created": 0, "updated": 1, "skipped": 1}
        pop_disabled = db.execute(
            "SELECT disabled_at FROM public.employees WHERE id = %s", (pop_id,)
        ).fetchone()[0]
        edge_disabled = db.execute(
            "SELECT disabled_at FROM public.employees WHERE id = %s", (edge_id,)
        ).fetchone()[0]
        assert pop_disabled is None
        assert edge_disabled is not None

        # A brand-new @edgeho.me duplicate in a later sync is skipped without inserting.
        counts2 = apply_directory(
            db,
            [_row("new.edge@edgeho.me"), _row("new.edge@popcre.com")],
        )
        db.commit()
        assert counts2 == {"created": 1, "updated": 0, "skipped": 1}
        assert (
            db.execute(
                "SELECT count(*) FROM public.employees WHERE email = 'new.edge@edgeho.me'"
            ).fetchone()[0]
            == 0
        )
    finally:
        db.execute(
            "DELETE FROM public.employee_directory_roles WHERE employee_id IN "
            "(SELECT id FROM public.employees WHERE email IN "
            "('emma.dup@popcre.com', 'emma.dup@edgeho.me', 'new.edge@popcre.com', 'new.edge@edgeho.me'))"
        )
        db.execute(
            "DELETE FROM public.employees WHERE email IN "
            "('emma.dup@popcre.com', 'emma.dup@edgeho.me', 'new.edge@popcre.com', 'new.edge@edgeho.me')"
        )
        db.commit()


def test_non_duplicate_edgehome_still_syncs(db: Any) -> None:
    """#588: an @edgeho.me row with no active @popcre.com match still syncs normally."""
    try:
        counts = apply_directory(db, [_row("solo.person@edgeho.me", name="Solo", lastname="Person")])
        db.commit()
        assert counts == {"created": 1, "updated": 0, "skipped": 0}
        row = db.execute(
            "SELECT name, disabled_at FROM public.employees WHERE email = 'solo.person@edgeho.me'"
        ).fetchone()
        assert row == ("Solo Person", None)
    finally:
        db.execute(
            "DELETE FROM public.employee_directory_roles WHERE employee_id IN "
            "(SELECT id FROM public.employees WHERE email = 'solo.person@edgeho.me')"
        )
        db.execute("DELETE FROM public.employees WHERE email = 'solo.person@edgeho.me'")
        db.commit()
