"""Visibility, provider identity, and parent-link enforcement (#768 Step 2).

Every employee-facing serving path uses ``source_visible_sql`` so restricted
and quarantined ClickUp sources never surface to unauthorized employees or
shared/public map layers.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from brain.db import checked_file_sql
from brain.intake.retract import (
    AT_ONCE_MS,
    _clear_orphan_entities,
    _queue_project,
    forget_replacements,
    preclear_descriptions,
    respell_names,
    retract_or_delete_source_data,
    within_limit,
)

VISIBILITY_SCOPES = frozenset({"workspace", "restricted", "quarantined"})
PRIVATE_PAPER = "private_paper"


def _valid_uuid(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        return None


def source_visible_sql(
    alias: str = "s", employee_id: str | None = None, *, unchecked_files: bool = False
) -> tuple[str, list[Any]]:
    """SQL predicate and params restricting ``cmap.source`` rows to ``employee_id``.

    Fail-closed:
    - ``quarantined`` sources are never visible on any serving route.
    - ``restricted`` sources are visible only when ``employee_id`` is a valid
      UUID present in ``allowed_employee_ids``.
    - ``workspace`` sources are visible to any active employee (or service path
      with ``employee_id=None``).
    - While their switches are on, a file that has not passed the private-paper
      check, or that its email did not allow, is not visible
      (``checked_file_sql``). ``unchecked_files=True`` leaves that
      out. It is only for code that builds or keeps stored text, so that the
      switch never clears or rewrites any; never use it to show or answer.
    """
    checked = "" if unchecked_files else f" AND {checked_file_sql(alias)}"
    uid = _valid_uuid(employee_id)
    if uid is None:
        return (
            f"{alias}.retracted_at IS NULL AND {alias}.visibility_scope = 'workspace'{checked}",
            [],
        )
    return (
        f"{alias}.retracted_at IS NULL{checked} AND ("
        f"{alias}.visibility_scope = 'workspace' OR "
        f"({alias}.visibility_scope = 'restricted' AND %s::uuid = ANY({alias}.allowed_employee_ids))"
        f")",
        [uid],
    )


def written_from_visible_sql(
    alias: str, employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """True while this employee may still read every source a text was written from.

    Its words mix all of them, so one withdrawn source hides it. An empty
    ``source_ids`` passes: where that means "not known", check it as well.

    A source that only gave way to a newer copy still counts while this employee
    may open that copy (``replaced_visible_sql``). A file not checked yet still
    counts: the switch hides files, not stored reports.
    """
    vis_sql, vis_params = source_visible_sql("seen", employee_id, unchecked_files=True)
    newer_sql, newer_params = replaced_visible_sql("used.id", employee_id)
    return (
        f"NOT EXISTS (SELECT 1 FROM unnest({alias}.source_ids) used(id) WHERE NOT EXISTS ("
        f"SELECT 1 FROM cmap.source seen WHERE seen.id = used.id AND {vis_sql}) "
        f"AND NOT {newer_sql})",
        vis_params + newer_params,
    )


def shown_descriptions(
    conn: Any, entity_ids: Iterable[str], employee_id: str | None = None
) -> set[str]:
    """The names among these whose description this employee may read (#2263).

    A description mixes the documents it was written from, so all of them must be
    open. Every reader that shows or passes on ``cmap.entity.description`` asks this.

    One written before those were recorded is shown: reading all mentions of a name
    for each answer costs too much. Job ``finish_closing`` clears those of closed
    documents instead.
    """
    ids = sorted({str(i) for i in entity_ids})
    if not ids:
        return set()
    vis_sql, vis_params = source_visible_sql("seen", employee_id, unchecked_files=True)
    newer_sql, newer_params = replaced_visible_sql("used.id", employee_id)
    rows = conn.execute(
        "SELECT e.id::text FROM cmap.entity e WHERE e.id = ANY(%s::uuid[]) AND NOT EXISTS ("
        "SELECT 1 FROM unnest(COALESCE(e.description_sources, '{}') "
        "|| COALESCE(e.rewrite_sources, '{}')) used(id) WHERE NOT EXISTS ("
        f"SELECT 1 FROM cmap.source seen WHERE seen.id = used.id AND {vis_sql}) "
        f"AND NOT {newer_sql})",
        [ids, *vis_params, *newer_params],
    ).fetchall()
    return {str(row[0]) for row in rows}


def visible_names(
    conn: Any,
    entity_ids: Iterable[str | None],
    employee_id: str | None = None,
    *,
    unchecked_files: bool = False,
) -> dict[str, str]:
    """Id and name of those this employee may see: an open document or the staff list has it.

    A name that no document mentions holds no document's words, so it is shown too,
    unless a spelling read from a document is left over: that document is deleted.
    Every reader that shows a name by its id asks this (#2263), unless it comes
    straight from a document it has just checked. ``unchecked_files`` as in
    ``source_visible_sql``.
    """
    ids = sorted({str(i) for i in entity_ids if i})
    if not ids:
        return {}
    vis_sql, vis_params = source_visible_sql("src", employee_id, unchecked_files=unchecked_files)
    rows = conn.execute(
        "SELECT e.id::text, e.canonical_name FROM cmap.entity e WHERE e.id = ANY(%s::uuid[]) "
        "AND (EXISTS (SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        f"JOIN cmap.source src ON src.id = c.source_id WHERE m.entity_id = e.id AND {vis_sql}) "
        "OR EXISTS (SELECT 1 FROM cmap.entity_alias a WHERE a.entity_id = e.id "
        "AND a.source IN ('directory', 'directory_employee_identity')) "
        "OR NOT EXISTS (SELECT 1 FROM cmap.mention m WHERE m.entity_id = e.id) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.entity_alias a "
        "WHERE a.entity_id = e.id AND a.source = 'resolve'))",
        [ids, *vis_params],
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def alias_visible_sql(alias: str, employee_id: str | None = None) -> tuple[str, list[Any]]:
    """True for another spelling of a name that this employee may see (#2263).

    When documents use it, this employee must be able to open one of them. One that
    no document uses came from the staff list, an administrator or a merge, or
    (source ``resolve``) from a document since deleted: that one is not shown.
    """
    vis_sql, vis_params = source_visible_sql("said", employee_id)
    used = (
        "SELECT 1 FROM cmap.mention spelled JOIN cmap.chunk said_in ON said_in.id = spelled.chunk_id "
        "JOIN cmap.source said ON said.id = said_in.source_id "
        f"WHERE spelled.entity_type = {alias}.entity_type "
        f"AND spelled.normalized_name = {alias}.normalized_name "
        # Not "=": PostgreSQL would read every mention of the name for each spelling.
        f"AND spelled.entity_id IS NOT DISTINCT FROM {alias}.entity_id"
    )
    return (
        f"(EXISTS ({used} AND {vis_sql}) "
        f"OR {alias}.source IS DISTINCT FROM 'resolve' AND NOT EXISTS ({used}))",
        vis_params,
    )


def replaced_visible_sql(
    id_sql: str, employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """SQL predicate and params: the source ``id_sql`` only gave way to a newer
    copy that ``employee_id`` may open (#1921).

    For text that lists a withdrawn source: true while that source was open to
    everyone and was replaced. False for a live source, and after deletion,
    refusal, restriction or erasure of the source or of its newest copy.
    """
    newest_sql, params = source_visible_sql(
        "newest_copy", employee_id, unchecked_files=True
    )
    return (
        "EXISTS (SELECT 1 FROM cmap.source replaced_copy "
        "JOIN cmap.source newest_copy ON newest_copy.id = replaced_copy.replaced_by "
        f"WHERE replaced_copy.id = {id_sql} "
        "AND replaced_copy.retracted_at IS NOT NULL "
        f"AND replaced_copy.visibility_scope = 'workspace' AND {newest_sql})",
        params,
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
        # A person's "allowed by hand" and choice of sheets outlive every later look at the
        # same email (#2047, #2586).
        "DO UPDATE SET locator = EXCLUDED.locator || CASE "
        "WHEN source_parent_link.locator ? 'email_file_by_hand' THEN jsonb_build_object("
        "'email_file_by_hand', true, 'email_file_text', "
        "source_parent_link.locator->'email_file_text') ELSE '{}'::jsonb END || CASE "
        "WHEN source_parent_link.locator ? 'read_sheets' THEN jsonb_build_object("
        "'read_sheets', source_parent_link.locator->'read_sheets') ELSE '{}'::jsonb END, "
        "last_seen_at = now(), retracted_at = NULL",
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


def _acl_record(scope: str, allowed: list[str], reason: str | None) -> dict[str, Any]:
    return {"scope": scope, "allowed": allowed, "reason": reason}


def _linked_visibility(
    conn: Any,
    source_id: str,
    own: tuple[str, list[str], str | None] | None,
    *,
    parent: tuple[str | None, str | None, str | None] = (None, None, None),
    constrain: bool = False,
) -> tuple[str, list[str], str | None]:
    """The narrowest audience over every live parent of a shared ClickUp file.

    Each parent link carries its own permission (``locator.acl``), so replaying
    one parent can neither widen nor forget what another parent requires. A
    link stored before that record existed keeps the source's current audience
    as a constraint until its own parent is scanned again.
    """
    current = conn.execute(
        "SELECT visibility_scope, allowed_employee_ids::text[], quarantine_reason "
        "FROM cmap.source WHERE id = %s::uuid",
        (source_id,),
    ).fetchone()
    links = conn.execute(
        "SELECT locator->'acl' FROM cmap.source_parent_link "
        "WHERE source_id = %s::uuid AND retracted_at IS NULL "
        "AND (parent_type, parent_id, surface) "
        "IS DISTINCT FROM (%s::text, %s::text, %s::text)",
        (source_id, *parent),
    ).fetchall()
    limits = [
        (str(acl["scope"]), list(acl.get("allowed") or []), acl.get("reason"))
        for (acl,) in links
        if acl
    ]
    if constrain or len(limits) < len(links) or (own is None and not limits):
        limits.append((str(current[0]), list(current[1] or []), current[2]))
    merged = own if own is not None else limits.pop(0)
    for limit in limits:
        merged = _narrow_visibility(*merged, *limit)
    return merged


def is_private_paper(conn: Any, source_id: str) -> bool:
    """Whether the check, or a person, closed this file as somebody's private paper."""
    row = conn.execute(
        "SELECT COALESCE(file_check = 'private' OR quarantine_reason = %s, false) "
        "FROM cmap.source WHERE id = %s::uuid",
        (PRIVATE_PAPER, source_id),
    ).fetchone()
    return bool(row and row[0])


def close_private_paper(conn: Any, source_id: str) -> None:
    """Close a file to everyone, keeping its passages, so it can be opened again."""
    _set_visibility(conn, source_id, "restricted", [], PRIVATE_PAPER, False)


def _set_visibility(
    conn: Any,
    source_id: str,
    scope: str,
    allowed: list[str],
    reason: str | None,
    map_eligible: bool,
) -> None:
    """Store one source's audience and forget shared text it may no longer feed."""
    if is_private_paper(conn, source_id):
        # The same bytes in another message never open a private paper again.
        scope, allowed, reason = "restricted", [], PRIVATE_PAPER
    if scope != "workspace" and conn.execute(
        "SELECT 1 FROM cmap.source WHERE id = %s::uuid AND visibility_scope = 'workspace'",
        (source_id,),
    ).fetchone():
        preclear_descriptions(conn, [source_id])  # before the source row is locked
    was = conn.execute(
        "SELECT visibility_scope FROM cmap.source WHERE id = %s::uuid FOR UPDATE",
        (source_id,),
    ).fetchone()
    conn.execute(
        "UPDATE cmap.source SET visibility_scope = %s, "
        "allowed_employee_ids = %s::uuid[], quarantine_reason = %s, "
        "map_eligible = %s WHERE id = %s::uuid",
        (
            scope,
            allowed,
            reason,
            enforce_map_eligibility(scope, map_eligible),
            source_id,
        ),
    )
    if was and was[0] == "workspace" and scope != "workspace":
        forget_closed(conn, source_id)


def forget_closed(conn: Any, source_id: str, *, keep_known: bool = False) -> None:
    """Take what a source that is no longer open wrote out of all shared text.

    Reports and entity descriptions are shared by everyone and blend many
    sources, so narrowing one source clears them exactly as retraction does.
    ``keep_known`` leaves descriptions alone that record other sources only.
    """
    from brain.extract.standing_rules import settle as settle_rules
    from brain.flow_words import forget_flow_words, replaced_copies
    from brain.intake.mail_copies import drop_reports_for_sources

    # First, because a process can take the name of what it is about.
    named = respell_names(conn, [str(source_id)])
    if not within_limit(conn, AT_ONCE_MS, lambda: forget_read_roles(conn, source_id)):
        _finish_later(conn, "roles_of_source", source_id)
    if not named:
        _finish_later(conn, "names_of_source", source_id)
    # Every decisions job settles too; till then the rule is only not shown.
    within_limit(conn, AT_ONCE_MS, lambda: settle_rules(conn))
    forget_flow_words(conn, [source_id, *replaced_copies(conn, [source_id])])
    forget_replacements(conn, [str(source_id)])
    drop_reports_for_sources(conn, [source_id], reason="access_closed")
    _clear_orphan_entities(conn, [source_id], keep_known=keep_known)
    _forget_shared_text(conn, source_id)
    _queue_project(conn, {"retracted_source_ids": [source_id]})


def _finish_later(conn: Any, what: str, source_id: str) -> None:
    conn.execute(
        "INSERT INTO cmap.job (kind, payload) "
        "VALUES ('entity_orphans', jsonb_build_object(%s::text, %s::text))",
        (what, str(source_id)),
    )


def forget_read_roles(conn: Any, source_id: str) -> None:
    """Take the role this source may have given a person off them and their steps.

    The next lift gives the person a role again if open documents state one.
    """
    conn.execute(
        # Materialized: from the few people with a role, PostgreSQL would read
        # all their mentions, 28 seconds (2026-12-30).
        "WITH said AS MATERIALIZED (SELECT DISTINCT m.entity_id FROM cmap.chunk c "
        "JOIN cmap.relation r ON r.chunk_id = c.id JOIN cmap.mention m ON m.id = r.from_mention_id "
        "WHERE c.source_id = %s::uuid AND r.rel_type IN ('PERFORMS', 'OWNS')), "
        "gone AS (DELETE FROM cmap.person_role_map WHERE origin = 'extracted' "
        "AND person_entity_id IN (SELECT entity_id FROM said) "
        "RETURNING person_entity_id AS person, role_entity_id AS role), "
        "changed AS (UPDATE cmap.flow_step s SET performer_role_entity_id = NULL FROM gone "
        "WHERE s.performer_role_entity_id = gone.role AND (s.performer_entity_id = gone.person "
        # A step whose text names the role itself keeps it.
        "OR gone.person = ANY(s.observed_person_entity_ids) "
        "AND s.performer_entity_id IS DISTINCT FROM gone.role) RETURNING s.flow_id) "
        # The summary was written with the role in view.
        "UPDATE cmap.process_flow SET version = version + 1, scope = NULL, scope_reason = NULL, "
        "main_steps = NULL, main_trigger = NULL, main_outcome = NULL, understood_hash = NULL, "
        "understood_version = NULL, understood_at = NULL WHERE id IN (SELECT flow_id FROM changed)",
        (source_id,),
    )


def _forget_shared_text(conn: Any, source_id: str) -> None:
    """Drop stored text everyone may read that was written from this source (#2148)."""
    # Readers check a step cycle's first and last document; this covers the rest.
    conn.execute(
        "DELETE FROM cmap.contradiction ct WHERE ct.kind = 'precedes_cycle' AND EXISTS ("
        "SELECT 1 FROM regexp_matches(ct.summary, "
        "  '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', 'g') used(id) "
        "JOIN cmap.relation r ON r.id = used.id[1]::uuid "
        "JOIN cmap.chunk c ON c.id = r.chunk_id "
        "WHERE c.source_id = %s::uuid AND r.id NOT IN (ct.relation_a, ct.relation_b))",
        (source_id,),
    )
    conn.execute(
        "UPDATE cmap.proactive_run SET invalidated_at = now() "
        "WHERE invalidated_at IS NULL AND %s::uuid = ANY(source_ids)",
        (source_id,),
    )
    # Unreviewed drafts only: the next draft proposes the term again from open
    # documents. A term an administrator wrote or edited is theirs to change.
    conn.execute(
        "DELETE FROM cmap.business_term WHERE status = 'proposed' "
        "AND updated_by IS NULL AND %s::uuid = ANY(evidence_source_ids)",
        (source_id,),
    )


def refresh_linked_visibility(conn: Any, source_id: str) -> None:
    """Recompute a shared file's audience after one of its parents changed."""
    scope, allowed, reason = _linked_visibility(conn, source_id, None)
    _set_visibility(conn, source_id, scope, allowed, reason, scope == "workspace")


def narrow_source(
    conn: Any, source_id: str, visibility: tuple[str, list[str], str | None]
) -> tuple[str, list[str], str | None]:
    """Limit one source to what both its present and the given audience allow."""
    scope, allowed, reason, may_map = conn.execute(
        "SELECT visibility_scope, allowed_employee_ids::text[], quarantine_reason, "
        "map_eligible FROM cmap.source WHERE id = %s::uuid",
        (source_id,),
    ).fetchone()
    narrowed = _narrow_visibility(str(scope), list(allowed or []), reason, *visibility)
    _set_visibility(conn, source_id, *narrowed, bool(may_map))
    return narrowed


def restrict_skipped_provider(
    conn: Any,
    *,
    workspace_id: str,
    provider_id: str,
    parent: tuple[str, str, str],
    visibility: tuple[str, list[str], str | None],
) -> None:
    """Apply a parent's current permission to a file whose new bytes were skipped."""
    row = conn.execute(
        "UPDATE cmap.source_parent_link l SET last_seen_at = now(), "
        "locator = l.locator || jsonb_build_object('acl', %s::jsonb) "
        "FROM cmap.clickup_content_item i WHERE i.source_id = l.source_id "
        "AND i.workspace_id = %s AND i.item_type = 'attachment' AND i.provider_id = %s "
        "AND l.origin = 'clickup' AND l.retracted_at IS NULL "
        "AND (l.parent_type, l.parent_id, l.surface) = (%s, %s, %s) "
        "RETURNING l.source_id::text",
        (Jsonb(_acl_record(*visibility)), workspace_id, provider_id, *parent),
    ).fetchone()
    if row is not None:
        refresh_linked_visibility(conn, row[0])


def restrict_parent_files(
    conn: Any,
    workspace_id: str,
    parent_type: str,
    parent_id: str,
    visibility: tuple[str, list[str], str | None],
) -> None:
    """Apply a parent's narrowed permission to its stored files without reading them."""
    rows = conn.execute(
        "UPDATE cmap.source_parent_link l SET "
        "locator = l.locator || jsonb_build_object('acl', %s::jsonb) "
        "FROM cmap.source s WHERE s.id = l.source_id "
        "AND s.provider_item_type IS DISTINCT FROM 'doc_page' AND l.origin = 'clickup' "
        "AND l.workspace_id = %s AND l.parent_type = %s AND l.parent_id = %s "
        "AND l.retracted_at IS NULL RETURNING l.source_id::text",
        (Jsonb(_acl_record(*visibility)), workspace_id, parent_type, parent_id),
    ).fetchall()
    for source_id in {r[0] for r in rows}:
        refresh_linked_visibility(conn, source_id)


def shared_source(
    conn: Any, workspace_id: str, item_type: str, provider_id: str
) -> tuple[str, str] | None:
    """``(id, sha256)`` of the live source an item uses under another item's id."""
    return conn.execute(
        "SELECT s.id::text, s.sha256 FROM cmap.clickup_content_item i "
        "JOIN cmap.source s ON s.id = i.source_id AND s.retracted_at IS NULL "
        "WHERE i.workspace_id = %s AND i.item_type = %s AND i.provider_id = %s "
        "AND s.provider_item_id IS DISTINCT FROM i.provider_id",
        (workspace_id, item_type, provider_id),
    ).fetchone()


def leave_shared_source(
    conn: Any, source_id: str, *, workspace_id: str, item_type: str, provider_id: str
) -> bool:
    """Detach an item from bytes something else may still carry.

    Another attachment, a live message or an upload by hand keeps them. Returns
    False when nothing usable does.
    """
    from brain.intake.message_files import has_usable_carrier  # noqa: PLC0415

    if release_provider(
        conn,
        source_id,
        workspace_id=workspace_id,
        item_type=item_type,
        provider_id=provider_id,
    ):
        return True
    _drop_provider_links(conn, source_id, workspace_id, item_type, provider_id)
    if not has_usable_carrier(conn, source_id):
        return False
    # The bytes stay, but no longer as this item's current version.
    conn.execute(
        "UPDATE cmap.source SET provider_item_id = NULL "
        "WHERE id = %s::uuid AND origin = 'clickup' AND provider_item_id = %s",
        (source_id, provider_id),
    )
    refresh_linked_visibility(conn, source_id)
    return True


def _drop_provider_links(
    conn: Any, source_id: str, workspace_id: str, item_type: str, provider_id: str
) -> None:
    conn.execute(
        "UPDATE cmap.source_parent_link SET retracted_at = now() "
        "WHERE source_id = %s::uuid AND origin = 'clickup' AND retracted_at IS NULL "
        "AND COALESCE(locator->>'provider_id', locator->>'attachment_id') = %s",
        (source_id, provider_id),
    )
    conn.execute(
        "UPDATE cmap.clickup_content_item SET source_id = NULL, updated_at = now() "
        "WHERE workspace_id = %s AND item_type = %s AND provider_id = %s",
        (workspace_id, item_type, provider_id),
    )


def release_provider(
    conn: Any, source_id: str, *, workspace_id: str, item_type: str, provider_id: str
) -> bool:
    """Detach one provider item from bytes that another live item still carries.

    Returns False when nothing else carries the source, so the caller retracts
    or quarantines it as before.
    """
    heir = conn.execute(
        "SELECT provider_id FROM cmap.clickup_content_item "
        "WHERE source_id = %s::uuid AND workspace_id = %s AND item_type = %s "
        "AND provider_id <> %s AND status IN ('ready', 'indexed') "
        "ORDER BY provider_id LIMIT 1",
        (source_id, workspace_id, item_type, provider_id),
    ).fetchone()
    if heir is None:
        return False
    conn.execute(
        "UPDATE cmap.source SET provider_item_id = %s, external_ref = %s "
        "WHERE id = %s::uuid AND origin = 'clickup' AND provider_item_id = %s",
        (heir[0], heir[0], source_id, provider_id),
    )
    _drop_provider_links(conn, source_id, workspace_id, item_type, provider_id)
    refresh_linked_visibility(conn, source_id)
    return True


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
    # Only ClickUp parents carry their own permission; mail and Teams files
    # follow their message threads (brain.intake.message_files).
    per_parent = origin == "clickup"
    parent = (parent_type, parent_id, surface)
    if per_parent:
        locator = {
            **(locator or {}),
            "provider_id": provider_id,
            "acl": _acl_record(scope, allowed, reason),
        }
    released = False
    replaced: str | None = None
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
        if active_sha == sha256 and per_parent:
            scope, allowed, reason = _linked_visibility(
                conn, active_id, (scope, allowed, reason), parent=parent
            )
        if active_sha == sha256 and active_ver == provider_version:
            conn.execute(
                "UPDATE cmap.source SET title = %s WHERE id = %s::uuid",
                (title, active_id),
            )
            _set_visibility(conn, active_id, scope, allowed, reason, map_eligible)
            _link(active_id)
            return "unchanged", active_id
        if active_sha == sha256:
            # Same bytes, updated version key/metadata: update in place (sha256 is unique).
            conn.execute(
                "UPDATE cmap.source SET title = %s, provider_version = %s "
                "WHERE id = %s::uuid",
                (title, provider_version, active_id),
            )
            _set_visibility(conn, active_id, scope, allowed, reason, map_eligible)
            _link(active_id)
            return "versioned", active_id
        # Different content bytes: retract old active source before inserting new
        # version, unless something else still carries the old bytes.
        released = per_parent and leave_shared_source(
            conn,
            active_id,
            workspace_id=workspace_id,
            item_type=item_type,
            provider_id=provider_id,
        )
        if released:
            active = None
        else:
            replaced = active_id
    elif per_parent:
        # Its old bytes may be stored under another attachment's id.
        shared = shared_source(conn, workspace_id, item_type, provider_id)
        if (
            shared is not None
            and shared[1] != sha256
            and not leave_shared_source(
                conn,
                shared[0],
                workspace_id=workspace_id,
                item_type=item_type,
                provider_id=provider_id,
            )
        ):
            replaced = shared[0]
    if replaced:
        # Frees the provider key; the rest of the withdrawal runs once the new
        # copy's id and audience are known (#1921).
        conn.execute(
            "UPDATE cmap.source SET retracted_at = now() WHERE id = %s::uuid",
            (replaced,),
        )

    def _give_way(new_id: str) -> None:
        if replaced:
            retract_or_delete_source_data(conn, [replaced], replaced_by={replaced: new_id})

    by_sha = conn.execute(
        "SELECT id::text, visibility_scope, allowed_employee_ids::text[], "
        "quarantine_reason, retracted_at, map_eligible, origin "
        "FROM cmap.source WHERE sha256 = %s FOR UPDATE",
        (sha256,),
    ).fetchone()
    if by_sha is not None and by_sha[4] is None:
        existing_id, ex_scope, ex_allowed, ex_reason, _, ex_map, ex_origin = by_sha
        if per_parent and ex_origin == "clickup":
            has_parent = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM cmap.source_parent_link "
                "WHERE source_id = %s::uuid AND retracted_at IS NULL)",
                (existing_id,),
            ).fetchone()[0]
            merged_scope, merged_allowed, merged_reason = _linked_visibility(
                conn,
                existing_id,
                (scope, allowed, reason),
                parent=parent,
                constrain=not has_parent,
            )
            may_map = map_eligible
        else:
            merged_scope, merged_allowed, merged_reason = _narrow_visibility(
                str(ex_scope),
                list(ex_allowed or []),
                ex_reason,
                scope,
                allowed,
                reason,
            )
            may_map = bool(ex_map) and effective_map
        _set_visibility(
            conn, existing_id, merged_scope, merged_allowed, merged_reason, may_map
        )
        _give_way(existing_id)
        _link(existing_id)
        return "linked_existing", existing_id

    if by_sha is not None and by_sha[4] is not None:
        # Re-activating identical bytes that were previously retracted: restore row cleanly.
        restored_id = by_sha[0]
        if is_private_paper(conn, restored_id):
            scope, allowed, reason = "restricted", [], PRIVATE_PAPER
            effective_map = False
        conn.execute(
            "UPDATE cmap.source SET origin = %s, external_ref = %s, "
            "provider_workspace_id = %s, provider_item_type = %s, "
            "provider_item_id = %s, provider_version = %s, title = %s, "
            "visibility_scope = %s, allowed_employee_ids = %s::uuid[], "
            "quarantine_reason = %s, map_eligible = %s, retracted_at = NULL, "
            "kind = %s, original_filename = %s, storage_path = %s, bytes = %s, "
            "read_state = 'queued', read_error = NULL "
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
                kind,
                original_filename,
                storage_path,
                size_bytes,
                restored_id,
            ),
        )
        # A -> B -> A: these bytes are current again, so nothing supersedes them.
        conn.execute(
            "DELETE FROM cmap.source_version WHERE supersedes_source_id = %s::uuid",
            (restored_id,),
        )
        if active is not None:
            conn.execute(
                "INSERT INTO cmap.source_version "
                "(source_id, supersedes_source_id, origin, decided_at) "
                "VALUES (%s::uuid, %s::uuid, 'intake_update', now()) "
                "ON CONFLICT DO NOTHING",
                (restored_id, active[0]),
            )
        _give_way(restored_id)
        _link(restored_id)
        changed = active is not None or released
        return "versioned" if changed else "created", restored_id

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
    _give_way(new_id)
    _link(new_id)
    return ("versioned" if active is not None or released else "created"), new_id
