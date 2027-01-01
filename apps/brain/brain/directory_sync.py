"""DesignFlow people/roles directory sync (DECISIONS.md
D-dflow-directory-source-of-truth).

DesignFlow's ``dflow_prod`` user directory on the shared company Supabase is the
master list of company people and their DesignFlow roles. A recurring brain job
mirrors it read-only into Oracle: upsert ``public.employees`` matched by
``lower(btrim(email))`` and replace that person's ``employee_directory_roles``
rows. Since repair C2 the sync also writes each employee's department/title
from the directory into ``cmap.employee_flags.department``/``job_title`` when
the directory row carries them (the same profile fields the Teams bot asks
for), so the assignment prior can map them to a function through the C1
aliases (``brain.function_assign.function_for_label``). Other Oracle-only
fields (``is_admin``, ``locale``, identity rows, claim-review groups,
``profile_answer`` and the profile timestamps) are never written; employees
are never deleted.

Gated by ``DFLOW_DIRECTORY_SYNC_ENABLED`` and ``DFLOW_DIRECTORY_DATABASE_URL``;
a missing flag or URL is a logged no-op. Runnable one-shot as
``python -m brain.directory_sync``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from brain.config import Settings, get_settings
from brain.db import NETWORK_LIMITS, get_pool, lock_entity_writes
from brain.extract.normalize import normalize_name

logger = logging.getLogger(__name__)

DIRECTORY_SYNC_INTERVAL_SECONDS = 900
PRIMARY_EMAIL_DOMAIN = "popcre.com"
LEGACY_ALIAS_DOMAINS = frozenset({"edgeho.me"})

# The shared-db side exposes this as a set-returning function (columns: user_id
# integer, email text, name text, lastname text, status text, level text,
# office_location text, roles text[]).
DIRECTORY_QUERY = "SELECT * FROM api.oracle_user_directory()"


def _email_parts(email: str) -> tuple[str, str]:
    """Return lowercased ``(local_part, domain)`` or ``('', '')``."""
    cleaned = email.strip().casefold()
    if "@" not in cleaned:
        return "", ""
    local, domain = cleaned.rsplit("@", 1)
    return local, domain


def fetch_directory_rows(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Read every directory row from the shared company database."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(DIRECTORY_QUERY)
        return [dict(row) for row in cur.fetchall()]


def _active_primary_locals(
    conn: psycopg.Connection, rows: Sequence[Mapping[str, Any]]
) -> set[str]:
    """Local-parts with an active primary-domain address, in the batch or the DB."""
    batch_primary_locals = {
        local
        for r in rows
        for local, dom in [_email_parts(str(r.get("email") or ""))]
        if dom == PRIMARY_EMAIL_DOMAIN
        and str(r.get("status") or "").strip().lower() in ("", "active")
    }
    db_primary_locals = {
        str(row[0])
        for row in conn.execute(
            "SELECT lower(split_part(btrim(email), '@', 1)) "
            "FROM public.employees "
            "WHERE disabled_at IS NULL AND lower(btrim(email)) LIKE %s",
            (f"%@{PRIMARY_EMAIL_DOMAIN}",),
        ).fetchall()
        if row[0]
    }
    return batch_primary_locals | db_primary_locals


def apply_directory(
    conn: psycopg.Connection,
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """Upsert Oracle employees and their DesignFlow roles from directory rows.

    Match key is ``lower(btrim(email))``; rows with an empty email are skipped.
    Legacy alias domain rows (such as ``@edgeho.me``) are skipped and disabled
    when an active ``@popcre.com`` row exists for the same local-part (#588).
    Never deletes employees and never writes Oracle-only fields (see module
    docstring). Does not commit — the caller owns the transaction.
    """
    active_primary_locals = _active_primary_locals(conn, rows)
    created = 0
    updated = 0
    skipped = 0
    for row in rows:
        email = str(row.get("email") or "").strip()
        if not email:
            skipped += 1
            continue
        local, domain = _email_parts(email)
        if domain in LEGACY_ALIAS_DOMAINS and local in active_primary_locals:
            conn.execute(
                "UPDATE public.employees SET disabled_at = COALESCE(disabled_at, now()) "
                "WHERE lower(btrim(email)) = %s AND disabled_at IS NULL",
                (email.lower(),),
            )
            skipped += 1
            continue
        display = f"{row.get('name') or ''} {row.get('lastname') or ''}".strip()
        status = str(row.get("status") or "").strip().lower()
        roles = row.get("roles") or []
        department = str(row.get("department") or "").strip()
        title = str(row.get("title") or "").strip()
        existing = conn.execute(
            "SELECT id, name FROM public.employees WHERE lower(btrim(email)) = %s",
            (email.lower(),),
        ).fetchone()
        if existing is None:
            employee_id = uuid4()
            name = display or email.split("@", 1)[0]
            conn.execute(
                "INSERT INTO public.employees (id, email, name, role, disabled_at) "
                "VALUES (%s, %s, %s, '', CASE WHEN %s THEN now() ELSE NULL END)",
                (employee_id, email, name, bool(status and status != "active")),
            )
            created += 1
        else:
            employee_id = existing[0]
            sets: list[str] = []
            params: list[Any] = []
            if display:
                sets.append("name = %s")
                params.append(display)
            elif not (existing[1] or "").strip():
                sets.append("name = %s")
                params.append(email.split("@", 1)[0])
            if status == "active":
                sets.append("disabled_at = NULL")
            elif status:
                sets.append("disabled_at = COALESCE(disabled_at, now())")
            if sets:
                conn.execute(
                    f"UPDATE public.employees SET {', '.join(sets)} WHERE id = %s",
                    (*params, employee_id),
                )
            updated += 1
        if department or title:
            # C2: the directory is the source of truth for department/title
            # when it carries them; a field it does not carry keeps whatever
            # the profile capture already holds. Never touches profile_answer
            # or its timestamps.
            conn.execute(
                "INSERT INTO cmap.employee_flags (employee_id, department, job_title) "
                "VALUES (%s, NULLIF(%s, ''), NULLIF(%s, '')) "
                "ON CONFLICT (employee_id) DO UPDATE SET "
                "department = COALESCE(EXCLUDED.department, cmap.employee_flags.department), "
                "job_title = COALESCE(EXCLUDED.job_title, cmap.employee_flags.job_title)",
                (employee_id, department, title),
            )
        conn.execute(
            "DELETE FROM public.employee_directory_roles WHERE employee_id = %s",
            (employee_id,),
        )
        for role in roles:
            role_name = str(role or "").strip()
            if not role_name:
                continue
            conn.execute(
                "INSERT INTO public.employee_directory_roles (employee_id, role_name) "
                "VALUES (%s, %s) ON CONFLICT (employee_id, role_name) DO NOTHING",
                (employee_id, role_name),
            )
    return {"created": created, "updated": updated, "skipped": skipped}


def _is_seedable(row: Mapping[str, Any], active_primary_locals: set[str]) -> bool:
    email = str(row.get("email") or "").strip()
    if not email:
        return False
    local, domain = _email_parts(email)
    if domain in LEGACY_ALIAS_DOMAINS and local in active_primary_locals:
        return False
    return str(row.get("status") or "").strip().lower() in ("", "active")


def _upsert_directory_entity(
    conn: psycopg.Connection, entity_type: str, name: str, description: str
) -> tuple[str | None, bool]:
    """Find or create the canonical entity for a directory name; mark its alias.

    Returns ``(entity_id, created)``. An existing resolver alias is adopted and
    re-labelled ``source='directory'`` so the entity keeps its directory
    provenance (and is never dropped as an orphan).
    """
    normalized = normalize_name(name, entity_type)
    if not normalized:  # punctuation-only placeholder such as "-"
        return None, False
    row = conn.execute(
        "SELECT entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = %s AND normalized_name = %s",
        (entity_type, normalized),
    ).fetchone()
    if row is not None:
        conn.execute(
            "UPDATE cmap.entity_alias SET source = 'directory' "
            "WHERE entity_type = %s AND normalized_name = %s "
            "AND (source IS NULL OR source = 'resolve')",
            (entity_type, normalized),
        )
        return str(row[0]), False
    entity_id = str(
        conn.execute(
            # The staff directory, not a source, is what this text is from.
            "INSERT INTO cmap.entity (entity_type, canonical_name, description, "
            "description_sources) VALUES (%s, %s, %s, '{}') RETURNING id",
            (entity_type, name, description),
        ).fetchone()[0]
    )
    conn.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, %s, %s, 'en', 'directory') ON CONFLICT DO NOTHING",
        (entity_id, entity_type, normalized),
    )
    return entity_id, True


def _directory_entity_tables_exist(conn: psycopg.Connection) -> bool:
    return conn.execute(
        "SELECT to_regclass('cmap.entity') IS NOT NULL "
        "AND to_regclass('cmap.entity_alias') IS NOT NULL"
    ).fetchone() == (True,)


def seed_directory_entities(
    conn: psycopg.Connection,
    rows: Sequence[Mapping[str, Any]],
    active_primary_locals: set[str] | None = None,
) -> dict[str, int]:
    """Seed canonical Person, Role and Department entities from the directory.

    Plan_context_layer Step 2.1: the directory is structured truth, so each
    active person, each DesignFlow role / job title and each department gets a
    canonical ``cmap.entity`` with a ``source='directory'`` alias. A person's
    first name is also aliased when it is unique among active directory people,
    so a chat mention like "Carlos" resolves onto the exact directory Person.
    Zero model calls; idempotent; does not commit.
    """
    counts = {"entities_created": 0, "aliases_added": 0, "aliases_removed": 0}
    if not _directory_entity_tables_exist(conn):
        return counts

    primary = (
        active_primary_locals
        if active_primary_locals is not None
        else _active_primary_locals(conn, rows)
    )
    lock_entity_writes(conn)
    live = [r for r in rows if _is_seedable(r, primary)]
    first_counts: dict[str, int] = {}
    for r in live:
        first = normalize_name(str(r.get("name") or ""), "Person")
        if first:
            first_counts[first] = first_counts.get(first, 0) + 1
    # A first name that became ambiguous loses its directory alias.
    full_names = {
        normalize_name(
            f"{r.get('name') or ''} {r.get('lastname') or ''}".strip(), "Person"
        )
        for r in live
    }
    ambiguous = [f for f, n in first_counts.items() if n > 1 and f not in full_names]
    if ambiguous:
        counts["aliases_removed"] = conn.execute(
            "DELETE FROM cmap.entity_alias WHERE entity_type = 'Person' "
            "AND source = 'directory' AND normalized_name = ANY(%s)",
            (ambiguous,),
        ).rowcount
    for r in live:
        display = f"{r.get('name') or ''} {r.get('lastname') or ''}".strip()
        if display:
            person_id, made = _upsert_directory_entity(
                conn, "Person", display, "Person in the company directory."
            )
            counts["entities_created"] += made
            first_raw = str(r.get("name") or "").strip()
            first = normalize_name(first_raw, "Person")
            if (
                person_id is not None
                and first
                and first_counts.get(first) == 1
                and first != normalize_name(display, "Person")
            ):
                counts["aliases_added"] += conn.execute(
                    "INSERT INTO cmap.entity_alias "
                    "(entity_id, entity_type, normalized_name, lang, source) "
                    "VALUES (%s, 'Person', %s, 'en', 'directory') ON CONFLICT DO NOTHING",
                    (person_id, first),
                ).rowcount
        roles = [str(x or "").strip() for x in (r.get("roles") or [])]
        roles.append(str(r.get("title") or "").strip())
        for role in dict.fromkeys(x for x in roles if x):
            counts["entities_created"] += _upsert_directory_entity(
                conn, "Role", role, "Role in the company directory."
            )[1]
        department = str(r.get("department") or "").strip()
        if department:
            counts["entities_created"] += _upsert_directory_entity(
                conn, "Department", department, "Department in the company directory."
            )[1]
    return counts


def run_directory_sync(settings: Settings | None = None) -> dict[str, Any]:
    """Fetch the DesignFlow directory and mirror it into Oracle; return counts."""
    cfg = settings if settings is not None else get_settings()
    result: dict[str, Any] = {
        "enabled": False,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "entities_created": 0,
        "aliases_added": 0,
        "roles_lifted": 0,
    }
    if not cfg.dflow_directory_sync_enabled:
        logger.info("directory_sync skipped: DFLOW_DIRECTORY_SYNC_ENABLED is not on")
        return result
    if not cfg.dflow_directory_database_url:
        logger.info("directory_sync skipped: DFLOW_DIRECTORY_DATABASE_URL is not set")
        return result
    result["enabled"] = True
    with psycopg.connect(cfg.dflow_directory_database_url, connect_timeout=10, **NETWORK_LIMITS) as dflow:
        rows = fetch_directory_rows(dflow)
    pool = get_pool(cfg)
    with pool.connection() as conn:
        # Before any employee row is written: a long wait that already held
        # those rows blocked employees saving their own settings (#1134).
        lock_entity_writes(conn)
        counts = apply_directory(conn, rows)
        stamp = None
        if not cfg.brain_legacy_graphrag_frozen and _directory_entity_tables_exist(conn):
            from brain.resolve.roles import lift_done, lift_due, lift_person_roles

            counts.update(seed_directory_entities(conn, rows))
            # Re-lift after syncing the directory, role lifting's primary source (#768).
            stamp = lift_due(conn)
            if stamp is not None:
                lifted = lift_person_roles(conn)
                counts["roles_lifted"] = lifted["inserted"] + lifted["changed"]
        conn.commit()
        if stamp is not None:
            lift_done(stamp)
    result.update(counts)
    return result


def handle_directory_sync(job: dict[str, Any]) -> None:
    """Worker handler for ``directory_sync`` jobs."""
    result = run_directory_sync()
    logger.info("directory_sync %s: %s", job.get("id"), result)


def maybe_queue_directory_sync(settings: Settings | None = None) -> bool:
    """Queue one ``directory_sync`` when the last one finished over 15 minutes ago.

    Does nothing while the sync is disabled or the directory URL is unset, so
    the job table stays quiet until the sync is configured.
    """
    cfg = settings if settings is not None else get_settings()
    if not cfg.dflow_directory_sync_enabled or not cfg.dflow_directory_database_url:
        return False
    pool = get_pool(cfg)
    with pool.connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'directory_sync', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'directory_sync' "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (DIRECTORY_SYNC_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None


def main() -> None:
    """Run one sync pass and print the counts."""
    logging.basicConfig(level=logging.INFO)
    print(f"directory_sync: {run_directory_sync()}")


if __name__ == "__main__":
    main()
