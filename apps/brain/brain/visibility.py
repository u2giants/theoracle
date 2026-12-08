"""Visibility, provider identity, and parent-link enforcement (#768 Step 2).

Every employee-facing serving path uses ``source_visible_sql`` so restricted
and quarantined ClickUp sources never surface to unauthorized employees or
shared/public map layers.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from brain.intake.retract import retract_or_delete_source_data

VISIBILITY_SCOPES = frozenset({"workspace", "restricted", "quarantined"})


def _valid_uuid(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        return None


def source_visible_sql(
    alias: str = "s", employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """SQL predicate and params restricting ``cmap.source`` rows to ``employee_id``.

    Fail-closed:
    - ``quarantined`` sources are never visible on any serving route.
    - ``restricted`` sources are visible only when ``employee_id`` is a valid
      UUID present in ``allowed_employee_ids``.
    - ``workspace`` sources are visible to any active employee (or service path
      with ``employee_id=None``).
    """
    uid = _valid_uuid(employee_id)
    if uid is None:
        return (
            f"{alias}.retracted_at IS NULL AND {alias}.visibility_scope = 'workspace'",
            [],
        )
    return (
        f"{alias}.retracted_at IS NULL AND ("
        f"{alias}.visibility_scope = 'workspace' OR "
        f"({alias}.visibility_scope = 'restricted' AND %s::uuid = ANY({alias}.allowed_employee_ids))"
        f")",
        [uid],
    )


def enforce_map_eligibility(
    visibility_scope: str, requested_map_eligible: bool
) -> bool:
    """Only workspace-visible sources may enter the shared map, graph, or MCP."""
    return bool(requested_map_eligible) and visibility_scope == "workspace"


def normalize_visibility(
    visibility_scope: str,
    allowed_employee_ids: list[str] | tuple[str, ...] | None = None,
    quarantine_reason: str | None = None,
) -> tuple[str, list[str], str | None]:
    """Validate and fail-close visibility inputs."""
    scope = str(visibility_scope or "quarantined")
    if scope not in VISIBILITY_SCOPES:
        return "quarantined", [], quarantine_reason or f"invalid_scope:{scope}"
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in allowed_employee_ids or ():
        uid = _valid_uuid(raw)
        if uid and uid not in seen:
            seen.add(uid)
            clean_ids.append(uid)
    if scope == "restricted" and not clean_ids:
        return "quarantined", [], quarantine_reason or "restricted_empty_audience"
    if scope != "restricted":
        clean_ids = []
    return scope, clean_ids, quarantine_reason


def upsert_parent_link(
    conn: Any,
    *,
    source_id: str,
    origin: str,
    workspace_id: str,
    parent_type: str,
    parent_id: str,
    surface: str,
    locator: dict[str, Any] | None = None,
) -> None:
    """Record or refresh one parent-to-source link without duplicating rows."""
    conn.execute(
        "INSERT INTO cmap.source_parent_link "
        "(source_id, origin, workspace_id, parent_type, parent_id, surface, locator) "
        "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (source_id, origin, workspace_id, parent_type, parent_id, surface) "
        "DO UPDATE SET locator = EXCLUDED.locator, last_seen_at = now(), retracted_at = NULL",
        (
            source_id,
            origin,
            workspace_id,
            parent_type,
            parent_id,
            surface,
            Jsonb(locator or {}),
        ),
    )


def _narrow_visibility(
    existing_scope: str,
    existing_allowed: list[str],
    existing_reason: str | None,
    new_scope: str,
    new_allowed: list[str],
    new_reason: str | None,
) -> tuple[str, list[str], str | None]:
    """Never widen visibility when identical bytes appear across multiple parents."""
    if existing_scope == "quarantined" or new_scope == "quarantined":
        return "quarantined", [], existing_reason or new_reason or "quarantined"
    if existing_scope == "workspace" and new_scope == "workspace":
        return "workspace", [], None
    if existing_scope == "workspace" and new_scope == "restricted":
        return "restricted", list(new_allowed), new_reason
    if existing_scope == "restricted" and new_scope == "workspace":
        return "restricted", list(existing_allowed), existing_reason
    # Both restricted: keep the intersection so neither audience leaks to the other.
    overlap = [eid for eid in existing_allowed if eid in set(new_allowed)]
    if not overlap:
        return "quarantined", [], "conflicting_restricted_audiences"
    return "restricted", overlap, existing_reason or new_reason


def upsert_provider_source(
    conn: Any,
    *,
    origin: str,
    workspace_id: str,
    item_type: str,
    provider_id: str,
    provider_version: str | None,
    kind: str,
    title: str,
    original_filename: str | None,
    storage_path: str,
    sha256: str,
    size_bytes: int,
    effective_date: Any = None,
    date_origin: str | None = None,
    ingest_tier: str = "full",
    map_eligible: bool = True,
    source_role: str = "observed_practice",
    authority_tier: str = "standard",
    visibility_scope: str = "workspace",
    allowed_employee_ids: list[str] | None = None,
    quarantine_reason: str | None = None,
    parent_type: str | None = None,
    parent_id: str | None = None,
    surface: str | None = None,
    locator: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Converge concurrent/replayed workers to one active ``cmap.source`` per provider key.

    Returns ``(outcome, source_id)`` where outcome is one of
    ``'created'``, ``'unchanged'``, ``'versioned'``, or ``'linked_existing'``.
    Caller owns the transaction commit.
    """
    scope, allowed, reason = normalize_visibility(
        visibility_scope, allowed_employee_ids, quarantine_reason
    )
    effective_map = enforce_map_eligibility(scope, map_eligible)
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))",
        (f"provider_source:{origin}:{workspace_id}:{item_type}:{provider_id}",),
    )

    active = conn.execute(
        "SELECT id::text, sha256, provider_version FROM cmap.source "
        "WHERE origin = %s AND provider_workspace_id = %s "
        "AND provider_item_type = %s AND provider_item_id = %s "
        "AND retracted_at IS NULL FOR UPDATE",
        (origin, workspace_id, item_type, provider_id),
    ).fetchone()

    def _link(sid: str) -> None:
        if parent_type and parent_id and surface:
            upsert_parent_link(
                conn,
                source_id=sid,
                origin=origin,
                workspace_id=workspace_id,
                parent_type=parent_type,
                parent_id=parent_id,
                surface=surface,
                locator=locator,
            )

    if active is not None:
        active_id, active_sha, active_ver = active
        if active_sha == sha256 and active_ver == provider_version:
            conn.execute(
                "UPDATE cmap.source SET title = %s, visibility_scope = %s, "
                "allowed_employee_ids = %s::uuid[], quarantine_reason = %s, "
                "map_eligible = %s WHERE id = %s::uuid",
                (title, scope, allowed, reason, effective_map, active_id),
            )
            _link(active_id)
            return "unchanged", active_id
        if active_sha == sha256:
            # Same bytes, updated version key/metadata: update in place (sha256 is unique).
            conn.execute(
                "UPDATE cmap.source SET title = %s, provider_version = %s, "
                "visibility_scope = %s, allowed_employee_ids = %s::uuid[], "
                "quarantine_reason = %s, map_eligible = %s WHERE id = %s::uuid",
                (
                    title,
                    provider_version,
                    scope,
                    allowed,
                    reason,
                    effective_map,
                    active_id,
                ),
            )
            _link(active_id)
            return "versioned", active_id
        # Different content bytes: retract old active source before inserting new version.
        retract_or_delete_source_data(conn, [active_id])

    by_sha = conn.execute(
        "SELECT id::text, visibility_scope, allowed_employee_ids::text[], "
        "quarantine_reason, retracted_at, map_eligible "
        "FROM cmap.source WHERE sha256 = %s FOR UPDATE",
        (sha256,),
    ).fetchone()
    if by_sha is not None and by_sha[4] is None:
        existing_id, ex_scope, ex_allowed, ex_reason, _, ex_map = by_sha
        merged_scope, merged_allowed, merged_reason = _narrow_visibility(
            str(ex_scope),
            list(ex_allowed or []),
            ex_reason,
            scope,
            allowed,
            reason,
        )
        conn.execute(
            "UPDATE cmap.source SET visibility_scope = %s, "
            "allowed_employee_ids = %s::uuid[], quarantine_reason = %s, "
            "map_eligible = %s WHERE id = %s::uuid",
            (
                merged_scope,
                merged_allowed,
                merged_reason,
                enforce_map_eligibility(merged_scope, bool(ex_map) and effective_map),
                existing_id,
            ),
        )
        _link(existing_id)
        return "linked_existing", existing_id

    if by_sha is not None and by_sha[4] is not None:
        # Re-activating identical bytes that were previously retracted: restore row cleanly.
        restored_id = by_sha[0]
        conn.execute(
            "UPDATE cmap.source SET origin = %s, external_ref = %s, "
            "provider_workspace_id = %s, provider_item_type = %s, "
            "provider_item_id = %s, provider_version = %s, title = %s, "
            "visibility_scope = %s, allowed_employee_ids = %s::uuid[], "
            "quarantine_reason = %s, map_eligible = %s, retracted_at = NULL "
            "WHERE id = %s::uuid",
            (
                origin,
                provider_id,
                workspace_id,
                item_type,
                provider_id,
                provider_version,
                title,
                scope,
                allowed,
                reason,
                effective_map,
                restored_id,
            ),
        )
        if active is not None:
            conn.execute(
                "INSERT INTO cmap.source_version "
                "(source_id, supersedes_source_id, origin, decided_at) "
                "VALUES (%s::uuid, %s::uuid, 'intake_update', now()) "
                "ON CONFLICT DO NOTHING",
                (restored_id, active[0]),
            )
        _link(restored_id)
        return "versioned" if active is not None else "created", restored_id

    new_id = conn.execute(
        "INSERT INTO cmap.source "
        "(kind, title, original_filename, storage_path, sha256, bytes, "
        "effective_date, date_origin, read_state, origin, external_ref, "
        "ingest_tier, map_eligible, source_role, authority_tier, "
        "visibility_scope, allowed_employee_ids, quarantine_reason, "
        "provider_workspace_id, provider_item_type, provider_item_id, provider_version) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s, %s, %s, %s, %s, %s, "
        "%s, %s::uuid[], %s, %s, %s, %s, %s) RETURNING id::text",
        (
            kind,
            title,
            original_filename,
            storage_path,
            sha256,
            size_bytes,
            effective_date,
            date_origin,
            origin,
            provider_id,
            ingest_tier,
            effective_map,
            source_role,
            authority_tier,
            scope,
            allowed,
            reason,
            workspace_id,
            item_type,
            provider_id,
            provider_version,
        ),
    ).fetchone()[0]

    if active is not None:
        conn.execute(
            "INSERT INTO cmap.source_version "
            "(source_id, supersedes_source_id, origin, decided_at) "
            "VALUES (%s::uuid, %s::uuid, 'intake_update', now()) "
            "ON CONFLICT DO NOTHING",
            (new_id, active[0]),
        )
    _link(new_id)
    return ("versioned" if active is not None else "created"), new_id
