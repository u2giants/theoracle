"""ClickUp Docs v3 ACL-aware collector and nested page sync (#768 Step 3).

Enumerates current and archived ClickUp Docs via API v3, resolves workspace,
space, folder, and list ACLs against active ``public.employees``, traverses
arbitrarily nested page trees (including through blank container pages), isolates
HTTP 403 Docs/pages into quarantine without failing siblings, tracks page edits
via content hashes and ``provider_version``, retracts missing pages only after
a clean listing, and returns referenced Doc media for Step 4 file recovery.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from psycopg.types.json import Jsonb

from brain import storage as storage_mod
from brain.db import MAIN_LANE, insert_job
from brain.graph_ms import get_retry
from brain.intake.clickup_files import candidates_from_doc_media, reconcile_file_links
from brain.intake.clickup_inventory import (
    CLICKUP_V3,
    _attachment_record,
    _extension_from_name_or_url,
    _extract_urls_from_text,
    _page_text_content,
    list_workspace_docs,
)
from brain.intake.retract import (
    quarantine_or_revoke_source,
    retract_or_delete_source_data,
)
from brain.intake.sizing import CLICKUP
from brain.read.attachment_relevance import queue_unread
from brain.visibility import (
    narrow_source,
    normalize_visibility,
    restrict_parent_files,
    upsert_provider_source,
)

logger = logging.getLogger(__name__)


def _ms_to_date(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        ms = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


@dataclass(frozen=True)
class ContainerAcl:
    private: bool
    member_user_ids: tuple[str, ...] = ()
    allowed_employee_ids: tuple[str, ...] = ()
    unresolved_members: int = 0
    denied: bool = False
    reason: str | None = None

    def to_visibility(self) -> tuple[str, list[str], str | None]:
        if self.denied:
            return "quarantined", [], self.reason or "container_http_denied"
        if not self.private:
            return "workspace", [], None
        if self.allowed_employee_ids:
            return normalize_visibility("restricted", list(self.allowed_employee_ids))
        return (
            "quarantined",
            [],
            self.reason or "private_container_no_matching_employee",
        )


@dataclass
class WorkspaceAcl:
    workspace_id: str
    team_emails: dict[str, str] = field(default_factory=dict)
    employee_by_email: dict[str, str] = field(default_factory=dict)
    spaces: dict[str, ContainerAcl] = field(default_factory=dict)
    folders: dict[str, ContainerAcl] = field(default_factory=dict)
    lists: dict[str, ContainerAcl] = field(default_factory=dict)

    def resolve_doc_visibility(
        self, doc: dict[str, Any]
    ) -> tuple[str, list[str], str | None]:
        """Resolve Doc visibility; fails closed to quarantined on uncertain ACL."""
        if doc.get("protected") is True:
            return "quarantined", [], "doc_protected"
        parent = doc.get("parent") if isinstance(doc.get("parent"), dict) else {}
        ptype = parent.get("type")
        pid = str(parent.get("id") or "")
        # ClickUp v3 Doc parent types: 4=space, 5=folder, 6=list, 7/12=workspace/team.
        if pid in self.lists or ptype in (6, "list"):
            acl = self.lists.get(pid)
            if acl is None:
                return "quarantined", [], "unknown_list_acl"
            return acl.to_visibility()
        if pid in self.folders or ptype in (5, "folder"):
            acl = self.folders.get(pid)
            if acl is None:
                return "quarantined", [], "unknown_folder_acl"
            return acl.to_visibility()
        if pid in self.spaces or ptype in (4, "space"):
            acl = self.spaces.get(pid)
            if acl is None:
                return "quarantined", [], "unknown_space_acl"
            return acl.to_visibility()
        if ptype in (7, 12, "workspace", "team") or (pid and pid == self.workspace_id):
            return "workspace", [], None
        return "quarantined", [], "unknown_doc_parent_acl"

    def resolve_task_visibility(
        self, task: dict[str, Any]
    ) -> tuple[str, list[str], str | None]:
        """Who may use a task and its files, from its list/folder/space hierarchy.

        Tasks of a private space are usable company-wide (owner ruling
        2026-12-24, #2053); ``brain.mail_privacy`` keeps their raw text and
        files from everyone. Docs keep their own permission.
        """
        if self.in_private_space(task):
            return "workspace", [], None
        lid = str((task.get("list") or {}).get("id") or "")
        if lid and lid in self.lists:
            return self.lists[lid].to_visibility()
        if lid and self.spaces:
            # A list missing from the enumeration may be private: its folder or
            # space cannot vouch for it.
            return "quarantined", [], "unknown_list_acl"
        fid = str((task.get("folder") or {}).get("id") or "")
        if fid and fid in self.folders:
            return self.folders[fid].to_visibility()
        sid = str((task.get("space") or {}).get("id") or "")
        if sid and sid in self.spaces:
            return self.spaces[sid].to_visibility()
        if not self.spaces:
            return "quarantined", [], "workspace_acl_unloaded"
        return "quarantined", [], "unknown_task_container_acl"


    def in_private_space(self, task: dict[str, Any]) -> bool:
        """True when only the task's space, nothing narrower, is what limits it."""
        space = self.spaces.get(str((task.get("space") or {}).get("id") or ""))
        if space is None or not space.private or space.denied:
            return False
        lid = str((task.get("list") or {}).get("id") or "")
        return self.lists.get(lid) == space if lid else True


def remember_spaces(conn: Any, private: dict[str, bool]) -> None:
    """Store which spaces are private, so replies can withhold their raw tasks.

    A space ClickUp did not return this time keeps what was known about it.
    Writes nothing while nothing changed.
    """
    conn.execute(
        "UPDATE cmap.connector_state SET cursor = cursor || jsonb_build_object("
        "'clickup_spaces', COALESCE(cursor->'clickup_spaces', '{}') || %(new)s::jsonb) "
        "WHERE origin = 'clickup' "
        "AND NOT COALESCE(cursor->'clickup_spaces', '{}') @> %(new)s::jsonb",
        {"new": Jsonb(private)},
    )


def refresh_spaces(conn: Any, client: httpx.Client) -> None:
    """Read and store the privacy of every space; on failure the old answer stays."""
    private: dict[str, bool] = {}
    try:
        teams = get_retry(client, f"{CLICKUP}/team").json().get("teams") or []
        for team in teams:
            for archived in ("false", "true"):
                body = get_retry(
                    client,
                    f"{CLICKUP}/team/{team['id']}/space",
                    params={"archived": archived},
                ).json()
                for space in body.get("spaces") or []:
                    # Unsaid is not open: only an explicit "not private" is.
                    private[str(space["id"])] = space.get("private") is not False
    except httpx.HTTPError as exc:
        logger.warning("clickup spaces not read: %s", type(exc).__name__)
        return
    remember_spaces(conn, private)


def _extract_member_user_ids(obj: dict[str, Any]) -> tuple[str, ...]:
    ids: list[str] = []
    seen: set[str] = set()
    for m in obj.get("members") or []:
        if not isinstance(m, dict):
            continue
        user = m.get("user") if isinstance(m.get("user"), dict) else m
        uid = user.get("id")
        if uid is not None:
            sid = str(uid)
            if sid not in seen:
                seen.add(sid)
                ids.append(sid)
    return tuple(ids)


def _build_container_acl(
    obj: dict[str, Any],
    *,
    team_emails: dict[str, str],
    employee_by_email: dict[str, str],
    inherited: ContainerAcl | None = None,
) -> ContainerAcl:
    if inherited is not None and inherited.denied:
        return inherited
    if inherited is None and "private" not in obj:
        # ClickUp reports ``private`` on spaces only (live check 2026-12-24:
        # present on all 4 spaces, absent on every folder and list), so folders
        # and lists inherit while a space without it stays unverified.
        return ContainerAcl(
            private=True, denied=True, reason="space_privacy_unverified"
        )
    is_private = bool(obj.get("private"))
    if inherited is not None and inherited.private:
        is_private = True
    if not is_private:
        return ContainerAcl(private=False)

    member_ids = _extract_member_user_ids(obj)
    if not member_ids and inherited is not None and inherited.private:
        return inherited

    allowed: list[str] = []
    seen_eids: set[str] = set()
    unresolved = 0
    for uid in member_ids:
        email = team_emails.get(uid)
        if not email:
            unresolved += 1
            continue
        eid = employee_by_email.get(email)
        if eid and eid not in seen_eids:
            seen_eids.add(eid)
            allowed.append(eid)

    if inherited is not None and inherited.private:
        allowed_set = set(inherited.allowed_employee_ids)
        allowed = [eid for eid in allowed if eid in allowed_set]

    return ContainerAcl(
        private=True,
        member_user_ids=member_ids,
        allowed_employee_ids=tuple(allowed),
        unresolved_members=unresolved,
    )


def _active_employees_by_email(conn: Any) -> dict[str, str]:
    if conn is None:
        return {}
    rows = conn.execute(
        "SELECT lower(trim(email)), id::text FROM public.employees "
        "WHERE disabled_at IS NULL AND email IS NOT NULL AND trim(email) <> ''"
    ).fetchall()
    return {str(email): str(eid) for email, eid in rows if email and eid}


def resolve_workspace_acl(  # noqa: C901 - over the limit before the check existed
    client: httpx.Client,
    conn: Any,
    workspace_id: str,
) -> WorkspaceAcl:
    """Resolve ClickUp team -> space -> folder -> list ACLs against active employees."""
    team_emails: dict[str, str] = {}
    teams = get_retry(client, f"{CLICKUP}/team").json().get("teams") or []
    for team in teams:
        if not isinstance(team, dict):
            continue
        for member in team.get("members") or []:
            if not isinstance(member, dict):
                continue
            user = (
                member.get("user") if isinstance(member.get("user"), dict) else member
            )
            uid = user.get("id")
            email = user.get("email")
            if uid is not None and isinstance(email, str) and email.strip():
                team_emails[str(uid)] = email.strip().lower()

    employee_by_email = _active_employees_by_email(conn)
    acl = WorkspaceAcl(
        workspace_id=str(workspace_id),
        team_emails=team_emails,
        employee_by_email=employee_by_email,
    )

    spaces_seen: dict[str, dict[str, Any]] = {}
    for archived in ("false", "true"):
        try:
            resp = get_retry(
                client,
                f"{CLICKUP}/team/{workspace_id}/space",
                params={"archived": archived},
            ).json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (403, 404):
                continue
            raise
        for sp in resp.get("spaces") or []:
            if isinstance(sp, dict) and sp.get("id") is not None:
                spaces_seen[str(sp["id"])] = sp

    for sid, sp in spaces_seen.items():
        space_acl = _build_container_acl(
            sp,
            team_emails=team_emails,
            employee_by_email=employee_by_email,
        )
        acl.spaces[sid] = space_acl

        folders_seen: dict[str, dict[str, Any]] = {}
        for archived in ("false", "true"):
            try:
                fresp = get_retry(
                    client,
                    f"{CLICKUP}/space/{sid}/folder",
                    params={"archived": archived},
                ).json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (403, 404):
                    continue
                raise
            for fld in fresp.get("folders") or []:
                if isinstance(fld, dict) and fld.get("id") is not None:
                    folders_seen[str(fld["id"])] = fld

        for fid, fld in folders_seen.items():
            folder_acl = _build_container_acl(
                fld,
                team_emails=team_emails,
                employee_by_email=employee_by_email,
                inherited=space_acl,
            )
            acl.folders[fid] = folder_acl
            for lst in fld.get("lists") or []:
                if isinstance(lst, dict) and lst.get("id") is not None:
                    acl.lists[str(lst["id"])] = _build_container_acl(
                        lst,
                        team_emails=team_emails,
                        employee_by_email=employee_by_email,
                        inherited=folder_acl,
                    )

            # The folder response lists open lists only; archived ones need
            # their own request or their tasks would have no known permission.
            try:
                archived_lists = get_retry(
                    client,
                    f"{CLICKUP}/folder/{fid}/list",
                    params={"archived": "true"},
                ).json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (403, 404):
                    raise
                archived_lists = {}
            for lst in archived_lists.get("lists") or []:
                if isinstance(lst, dict) and lst.get("id") is not None:
                    acl.lists[str(lst["id"])] = _build_container_acl(
                        lst,
                        team_emails=team_emails,
                        employee_by_email=employee_by_email,
                        inherited=folder_acl,
                    )

        for archived in ("false", "true"):
            try:
                lresp = get_retry(
                    client,
                    f"{CLICKUP}/space/{sid}/list",
                    params={"archived": archived},
                ).json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (403, 404):
                    continue
                raise
            for lst in lresp.get("lists") or []:
                if isinstance(lst, dict) and lst.get("id") is not None:
                    acl.lists[str(lst["id"])] = _build_container_acl(
                        lst,
                        team_emails=team_emails,
                        employee_by_email=employee_by_email,
                        inherited=space_acl,
                    )

    return acl


@dataclass
class DocPageRecord:
    doc_id: str
    page_id: str
    parent_page_id: str | None
    breadcrumb: tuple[str, ...]
    depth: int
    name: str
    content: str
    date_updated: Any
    date_edited: Any
    archived: bool
    protected: bool
    has_nonblank_descendant: bool
    referenced_media: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class DocTreeResult:
    doc_id: str
    listing_ids: list[str]
    listing_error: int | None
    pages_error: int | None
    pages: list[DocPageRecord] = field(default_factory=list)
    denied_pages: list[dict[str, Any]] = field(default_factory=list)
    failed_pages: set[str] = field(default_factory=set)

    def outcomes(self) -> dict[str, str]:
        return {
            **dict.fromkeys(self.listing_ids, "failed"),
            **{page.page_id: "denied" if page.protected else "read" for page in self.pages},
            **{page["page_id"]: "denied" for page in self.denied_pages},
            **dict.fromkeys(self.failed_pages, "failed"),
        }


def _walk_pages(
    nodes: list[dict[str, Any]],
    *,
    doc_id: str,
    ancestors: tuple[str, ...] = (),
    parent_page_id: str | None = None,
    depth: int = 0,
    restricted: bool = False,
) -> list[DocPageRecord]:
    records: list[DocPageRecord] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        pid = str(node.get("id") or "")
        if not pid:
            continue
        title = str(node.get("name") or f"Page {pid}").strip() or f"Page {pid}"
        crumb = ancestors + (title,)
        children = node.get("pages") if isinstance(node.get("pages"), list) else []
        # A protected page restricts everything below it.
        protected = restricted or bool(node.get("protected"))
        child_records = _walk_pages(
            children,
            doc_id=doc_id,
            ancestors=crumb,
            parent_page_id=pid,
            depth=depth + 1,
            restricted=protected,
        )
        content = _page_text_content(node)
        has_nonblank_descendant = any(
            bool(c.content.strip()) or c.has_nonblank_descendant for c in child_records
        )
        media: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for url in _extract_urls_from_text(content):
            if url in seen_urls:
                continue
            parsed = urlparse(url)
            if (
                "clickup" in parsed.netloc.lower()
                or "amazonaws" in parsed.netloc.lower()
                or _extension_from_name_or_url(None, url) != "(none)"
            ):
                seen_urls.add(url)
                rec = _attachment_record(
                    surface="doc_page",
                    parent_type="doc_page",
                    parent_id=f"{doc_id}:{pid}",
                    task_id=None,
                    url=url,
                )
                rec["url"] = url
                media.append(rec)

        records.append(
            DocPageRecord(
                doc_id=doc_id,
                page_id=pid,
                parent_page_id=str(node.get("parent_page_id") or parent_page_id or "")
                or None,
                breadcrumb=crumb,
                depth=depth,
                name=title,
                content=content,
                date_updated=node.get("date_updated"),
                date_edited=node.get("date_edited"),
                archived=bool(node.get("archived")),
                protected=protected,
                has_nonblank_descendant=has_nonblank_descendant,
                referenced_media=media,
            )
        )
        records.extend(child_records)
    return records


def collect_doc_tree(
    client: httpx.Client,
    workspace_id: str,
    doc: dict[str, Any],
) -> DocTreeResult:
    """Fetch nested pages and per-page fallbacks for one ClickUp Doc."""
    doc_id = str(doc["id"])
    listing_ids: list[str] = []
    listing_titles: dict[str, tuple[str, ...]] = {}
    listing_parents: dict[str, str | None] = {}
    restricted_ids: set[str] = set()
    listing_error: int | None = None
    pages_error: int | None = None
    denied_pages: list[dict[str, Any]] = []
    failed_pages: set[str] = set()
    records: list[DocPageRecord] = []

    try:
        listing_resp = get_retry(
            client,
            f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}/page_listing",
        ).json()
        raw_listing = (
            listing_resp
            if isinstance(listing_resp, list)
            else (listing_resp.get("pages") or listing_resp.get("data") or [])
        )

        def _collect_ids(
            nodes: list[dict[str, Any]],
            ancestors: tuple[str, ...] = (),
            parent: str | None = None,
        ) -> None:
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                pid = str(node.get("id") or "")
                title = str(node.get("name") or pid).strip()
                crumb = ancestors + ((title,) if title else ())
                if pid:
                    listing_ids.append(pid)
                    listing_titles[pid] = crumb
                    listing_parents[pid] = parent
                    if node.get("protected"):
                        restricted_ids.add(pid)
                if isinstance(node.get("pages"), list):
                    _collect_ids(node["pages"], crumb, pid or parent)

        if isinstance(raw_listing, list):
            _collect_ids(raw_listing)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        listing_error = exc.response.status_code

    try:
        pages_resp = get_retry(
            client,
            f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}/pages",
            params={"max_page_depth": -1, "content_format": "text/md"},
        ).json()
        raw_pages = (
            pages_resp
            if isinstance(pages_resp, list)
            else (pages_resp.get("pages") or pages_resp.get("data") or [])
        )
        if isinstance(raw_pages, list):
            records = _walk_pages(raw_pages, doc_id=doc_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        pages_error = exc.response.status_code

    seen_ids = {p.page_id for p in records}
    for pid in listing_ids:
        if pid in seen_ids:
            continue
        try:
            page_obj = get_retry(
                client,
                f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}/pages/{pid}",
                params={"content_format": "text/md"},
            ).json()
            if isinstance(page_obj, dict) and str(page_obj.get("id")) == pid:
                ancestors = listing_titles.get(pid, ())[:-1]
                for page in _walk_pages([page_obj], doc_id=doc_id, ancestors=ancestors):
                    if page.page_id not in seen_ids:
                        records.append(page)
                        seen_ids.add(page.page_id)
            else:
                failed_pages.add(pid)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 429):
                raise
            if exc.response.status_code == 403:
                denied_pages.append({"page_id": pid, "status": 403})
            else:
                failed_pages.add(pid)
        except (ValueError, httpx.TransportError):
            failed_pages.add(pid)

    # A page read on its own never shows its ancestors, so apply their
    # restrictions here: protected, or refused to us outright.
    restricted_ids |= {p.page_id for p in records if p.protected}
    restricted_ids |= {d["page_id"] for d in denied_pages if d["status"] == 403}
    parents = {
        **{p.page_id: p.parent_page_id for p in records},
        **{pid: parent for pid, parent in listing_parents.items() if parent},
    }
    for page in records:
        page.protected = page.protected or page.page_id in restricted_ids
        walked: set[str] = set()
        above = parents.get(page.page_id)
        while above and above not in walked and not page.protected:
            page.protected = above in restricted_ids
            walked.add(above)
            above = parents.get(above)

    return DocTreeResult(
        doc_id=doc_id,
        listing_ids=listing_ids,
        listing_error=listing_error,
        pages_error=pages_error,
        pages=records,
        denied_pages=denied_pages,
        failed_pages=failed_pages,
    )


def _render_doc_page_markdown(doc: dict[str, Any], page: DocPageRecord) -> bytes:
    doc_title = str(doc.get("name") or f"ClickUp Doc {page.doc_id}").strip()
    path_str = " / ".join(page.breadcrumb) if page.breadcrumb else page.name
    header = [f"# {doc_title}", f"Page path: {path_str}"]
    if page.parent_page_id:
        header.append(f"Parent page ID: {page.parent_page_id}")
    header.append("")
    header.append(page.content.strip())
    return ("\n".join(header).strip() + "\n").encode("utf-8")


def _upsert_content_item(
    conn: Any,
    *,
    workspace_id: str,
    item_type: str,
    provider_id: str,
    parent_type: str | None,
    parent_id: str | None,
    version_key: str | None,
    content_sha256: str | None,
    visibility_scope: str,
    allowed_employee_ids: list[str],
    quarantine_reason: str | None,
    status: str,
    status_reason: str | None = None,
    source_id: str | None = None,
    locator_meta: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO cmap.clickup_content_item "
        "(workspace_id, item_type, provider_id, parent_type, parent_id, "
        "version_key, content_sha256, visibility_scope, allowed_employee_ids, "
        "quarantine_reason, status, status_reason, source_id, locator_meta) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s, %s, %s, %s::uuid, %s) "
        "ON CONFLICT (workspace_id, item_type, provider_id) DO UPDATE SET "
        "parent_type = EXCLUDED.parent_type, parent_id = EXCLUDED.parent_id, "
        "version_key = EXCLUDED.version_key, content_sha256 = EXCLUDED.content_sha256, "
        "visibility_scope = EXCLUDED.visibility_scope, "
        "allowed_employee_ids = EXCLUDED.allowed_employee_ids, "
        "quarantine_reason = EXCLUDED.quarantine_reason, "
        "status = EXCLUDED.status, status_reason = EXCLUDED.status_reason, "
        "source_id = COALESCE(EXCLUDED.source_id, cmap.clickup_content_item.source_id), "
        "locator_meta = EXCLUDED.locator_meta, "
        "last_seen_at = now(), updated_at = now()",
        (
            workspace_id,
            item_type,
            provider_id,
            parent_type,
            parent_id,
            version_key,
            content_sha256,
            visibility_scope,
            allowed_employee_ids,
            quarantine_reason,
            status,
            status_reason,
            source_id,
            Jsonb(locator_meta or {}),
        ),
    )


def _quarantine_doc_sources(
    conn: Any, workspace_id: str, provider_ids: list[str], reason: str
) -> int:
    from ops import intake_bridge

    rows = conn.execute(
        "SELECT id::text FROM cmap.source "
        "WHERE origin = 'clickup' AND provider_workspace_id = %s "
        "AND provider_item_type IN ('doc', 'doc_page') "
        "AND provider_item_id = ANY(%s) AND retracted_at IS NULL",
        (workspace_id, provider_ids),
    ).fetchall()
    for (sid,) in rows:
        quarantine_or_revoke_source(conn, sid, reason)
    if rows and intake_bridge.available(conn):
        for (sid,) in rows:
            intake_bridge.withdraw_source(conn, sid)
    return len(rows)


def _quarantine_doc(
    conn: Any,
    workspace_id: str,
    doc_id: str,
    reason: str,
    *,
    parent_type: str | None = None,
    parent_id: str | None = None,
    version_key: str | None = None,
) -> None:
    """Withdraw one unreadable Doc: its row, every indexed page and their files."""
    _upsert_content_item(
        conn,
        workspace_id=workspace_id,
        item_type="doc",
        provider_id=doc_id,
        parent_type=parent_type,
        parent_id=parent_id,
        version_key=version_key,
        content_sha256=None,
        visibility_scope="quarantined",
        allowed_employee_ids=[],
        quarantine_reason=reason,
        status="quarantined",
        status_reason=reason,
    )
    pages = [
        r[0]
        for r in conn.execute(
            "SELECT provider_item_id FROM cmap.source "
            "WHERE origin = 'clickup' AND provider_workspace_id = %s "
            "AND provider_item_type = 'doc_page' "
            "AND starts_with(provider_item_id, %s) AND retracted_at IS NULL",
            (workspace_id, f"{doc_id}:"),
        ).fetchall()
    ]
    if pages:
        reconcile_file_links(
            conn,
            workspace_id,
            seen=set(),
            doc_id=doc_id,
            denied_reason=reason,
            preclear_only=True,
        )
    _quarantine_doc_sources(conn, workspace_id, [doc_id, *pages], reason)
    reconcile_file_links(
        conn, workspace_id, seen=set(), doc_id=doc_id, denied_reason=reason
    )


def _withdraw_missing_docs(
    conn: Any, client: httpx.Client, workspace_id: str, listed: set[str]
) -> int:
    """Withdraw stored Docs that left the workspace listing and cannot be read.

    Leaving a listing is not deletion (#1921: archived tasks were lost that
    way), so each one is asked for by id and kept while ClickUp still serves it.
    """
    stored = conn.execute(
        "SELECT provider_id FROM cmap.clickup_content_item "
        "WHERE workspace_id = %s AND item_type = 'doc' "
        "AND status NOT IN ('retracted', 'quarantined') ORDER BY provider_id",
        (workspace_id,),
    ).fetchall()
    withdrawn = 0
    for (doc_id,) in stored:
        if doc_id in listed:
            continue
        try:
            get_retry(client, f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            reason = f"http_{exc.response.status_code}_not_listed"
            _quarantine_doc(conn, workspace_id, str(doc_id), reason)
            conn.commit()
            withdrawn += 1
    return withdrawn


def _page_scopes(
    conn: Any, workspace_id: str, doc_id: str
) -> dict[str, tuple[str, str]]:
    """The live pages of one Doc: ``{page key: (source id, scope)}``."""
    return {
        str(key): (source_id, str(scope))
        for key, source_id, scope in conn.execute(
            "SELECT provider_item_id, id::text, visibility_scope FROM cmap.source "
            "WHERE origin = 'clickup' AND provider_workspace_id = %s "
            "AND provider_item_type = 'doc_page' "
            "AND starts_with(provider_item_id, %s) AND retracted_at IS NULL",
            (workspace_id, f"{doc_id}:"),
        ).fetchall()
    }


def _follow_scope_changes(
    conn: Any,
    workspace_id: str,
    doc_id: str,
    before: dict[str, tuple[str, str]],
    stats: dict[str, int],
    *,
    enqueue_reads: bool,
) -> None:
    """Count pages that opened or closed, and read the names in opened ones.

    A page that is not open to everyone gives no names or facts, and unchanged
    text is not read again, so an opened page would stay without them.
    """
    from ops import intake_bridge

    narrowed = []
    for key, (source_id, scope) in _page_scopes(conn, workspace_id, doc_id).items():
        old_id, old_scope = before.get(key, (source_id, scope))
        if (scope == "workspace") == (old_scope == "workspace"):
            continue
        if scope != "workspace":
            stats["pages_limited"] += 1
            narrowed.append(old_id)
            continue
        stats["pages_opened"] += 1
        if enqueue_reads and old_id == source_id and conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cmap.chunk WHERE source_id = %s::uuid)",
            (source_id,),
        ).fetchone()[0]:
            insert_job(
                conn, "classify_extract", {"source_id": source_id}, lane=MAIN_LANE
            )
            stats["jobs_queued"] += 1
    if narrowed and intake_bridge.available(conn):
        for source_id in narrowed:
            intake_bridge.withdraw_source(conn, source_id)


def _sync_doc(  # noqa: C901 - moved unchanged out of sync_workspace_docs
    conn: Any,
    client: httpx.Client,
    workspace_id: str,
    doc: dict[str, Any],
    visibility: tuple[str, list[str], str | None],
    *,
    stats: dict[str, int],
    discovered_media: list[dict[str, Any]],
    enqueue_reads: bool,
) -> None:
    """Collect one Doc with its pages; commits when it is complete."""
    from ops import intake_bridge

    storage = storage_mod.get_storage()
    doc_id = str(doc["id"])
    doc_name = str(doc.get("name") or f"Doc {doc_id}")
    parent = doc.get("parent") if isinstance(doc.get("parent"), dict) else {}
    doc_parent_type = str(parent.get("type") or "workspace")
    doc_parent_id = str(parent.get("id") or workspace_id)
    vis, allowed, qreason = visibility
    before = _page_scopes(conn, workspace_id, doc_id)

    started = datetime.now(UTC)
    tree = collect_doc_tree(client, workspace_id, doc)
    if tree.listing_error == tree.pages_error == 404:
        # Still listed as a Doc. Keep its pages, narrow access and retry.
        raise RuntimeError("ClickUp returned 404 for both Doc page requests")
    ops_on = intake_bridge.available(conn)
    outcomes = tree.outcomes()
    if (tree.listing_error == 403 and tree.pages_error in (403, None)) or (
        tree.pages_error == 403 and not tree.pages
    ):
        stats["docs_quarantined"] += 1
        _quarantine_doc(
            conn,
            workspace_id,
            doc_id,
            "http_403_denied",
            parent_type=doc_parent_type,
            parent_id=doc_parent_id,
            version_key=str(doc.get("date_updated") or ""),
        )
        _follow_scope_changes(
            conn, workspace_id, doc_id, before, stats, enqueue_reads=enqueue_reads
        )
        if ops_on:
            intake_bridge.receipt(conn, "clickup_doc", f"{workspace_id}:{doc_id}", "denied")
            intake_bridge.coverage(conn, "clickup_doc", f"{workspace_id}:{doc_id}", started,
                                   intake_bridge.Coverage(None, 0, 0))
        conn.commit()
        return

    _upsert_content_item(
        conn,
        workspace_id=workspace_id,
        item_type="doc",
        provider_id=doc_id,
        parent_type=doc_parent_type,
        parent_id=doc_parent_id,
        version_key=str(doc.get("date_updated") or ""),
        content_sha256=None,
        visibility_scope=vis,
        allowed_employee_ids=allowed,
        quarantine_reason=qreason,
        status="quarantined" if vis == "quarantined" else "ready",
        status_reason=qreason,
    )

    # A page withdrawal can take the intake lock and prevent a large
    # attachment from clearing its descriptions on a separate connection.
    page_files = {
        (c.surface, c.parent_id, c.provider_id)
        for page in tree.pages
        for c in candidates_from_doc_media(workspace_id, page.referenced_media)
    }
    if tree.listing_error is None and tree.pages_error is None:
        reconcile_file_links(
            conn, workspace_id, seen=page_files, doc_id=doc_id, preclear_only=True
        )

    # Quarantine any denied individual child pages without touching siblings.
    denied_pids = {str(d["page_id"]) for d in tree.denied_pages}
    for denied in tree.denied_pages:
        pid = str(denied["page_id"])
        pkey = f"{doc_id}:{pid}"
        stats["pages_quarantined"] += 1
        reason = f"http_{denied['status']}_denied"
        _upsert_content_item(
            conn,
            workspace_id=workspace_id,
            item_type="doc_page",
            provider_id=pkey,
            parent_type="doc",
            parent_id=doc_id,
            version_key=None,
            content_sha256=None,
            visibility_scope="quarantined",
            allowed_employee_ids=[],
            quarantine_reason=reason,
            status="quarantined",
            status_reason=reason,
        )
        _quarantine_doc_sources(conn, workspace_id, [pkey], reason)
        restrict_parent_files(
            conn, workspace_id, "doc_page", pkey, ("quarantined", [], reason)
        )

    for page in tree.pages:
        pkey = f"{doc_id}:{page.page_id}"
        page_vis, page_allowed, page_reason = (
            ("quarantined", [], "page_protected")
            if page.protected
            else (vis, list(allowed), qreason)
        )
        if page_vis != "workspace":
            # Files are read in a later step that may be off or fail.
            restrict_parent_files(
                conn,
                workspace_id,
                "doc_page",
                pkey,
                (page_vis, page_allowed, page_reason),
            )
        for media in page.referenced_media:
            m_copy = dict(media)
            m_copy["visibility_scope"] = page_vis
            m_copy["allowed_employee_ids"] = list(page_allowed)
            m_copy["quarantine_reason"] = page_reason
            m_copy["doc_title"] = doc_name
            m_copy["page_title"] = page.name
            discovered_media.append(m_copy)

        if not page.content.strip():
            stats["pages_skipped_blank"] += 1
            reason = (
                "blank_container_page"
                if page.has_nonblank_descendant
                else "blank_page"
            )
            _upsert_content_item(
                conn,
                workspace_id=workspace_id,
                item_type="doc_page",
                provider_id=pkey,
                parent_type="doc_page" if page.parent_page_id else "doc",
                parent_id=(
                    f"{doc_id}:{page.parent_page_id}"
                    if page.parent_page_id
                    else doc_id
                ),
                version_key=str(page.date_edited or page.date_updated or ""),
                content_sha256=None,
                visibility_scope=page_vis,
                allowed_employee_ids=page_allowed,
                quarantine_reason=page_reason,
                status="skipped",
                status_reason=reason,
                locator_meta={
                    "breadcrumb": list(page.breadcrumb),
                    "has_nonblank_descendant": page.has_nonblank_descendant,
                },
            )
            # A page cleared in ClickUp no longer says what we indexed.
            cleared = [
                r[0]
                for r in conn.execute(
                    "SELECT id::text FROM cmap.source "
                    "WHERE origin = 'clickup' AND provider_workspace_id = %s "
                    "AND provider_item_type = 'doc_page' "
                    "AND provider_item_id = %s AND retracted_at IS NULL",
                    (workspace_id, pkey),
                ).fetchall()
            ]
            if cleared:
                retract_or_delete_source_data(conn, cleared)
                if ops_on:
                    for sid in cleared:
                        intake_bridge.withdraw_source(conn, sid)
                stats["pages_retracted"] += len(cleared)
            continue

        md_bytes = _render_doc_page_markdown(doc, page)
        sha = hashlib.sha256(md_bytes).hexdigest()
        version_key = str(page.date_edited or page.date_updated or sha[:12])
        storage_path = (
            f"clickup/docs/{workspace_id}/{doc_id}/{page.page_id}/{sha}.md"
        )
        existing_src = conn.execute(
            "SELECT 1 FROM cmap.source "
            "WHERE origin = 'clickup' AND provider_workspace_id = %s "
            "AND provider_item_type = 'doc_page' AND provider_item_id = %s "
            "AND sha256 = %s AND storage_path = %s AND retracted_at IS NULL "
            "LIMIT 1",
            (workspace_id, pkey, sha, storage_path),
        ).fetchone()
        if existing_src is None:
            storage.upload(storage_path, md_bytes, "text/markdown; charset=utf-8")

        eff_date = _ms_to_date(page.date_edited or page.date_updated)
        outcome, source_id = upsert_provider_source(
            conn,
            origin="clickup",
            workspace_id=workspace_id,
            item_type="doc_page",
            provider_id=pkey,
            provider_version=version_key,
            kind="text",
            title=f"{doc_name} / {' / '.join(page.breadcrumb)}"[:240],
            original_filename=f"{page.page_id}.md",
            storage_path=storage_path,
            sha256=sha,
            size_bytes=len(md_bytes),
            effective_date=eff_date,
            date_origin="file_metadata" if eff_date else None,
            source_role="reference",
            map_eligible=(page_vis == "workspace"),
            visibility_scope=page_vis,
            allowed_employee_ids=page_allowed,
            quarantine_reason=page_reason,
            parent_type="doc_page" if page.parent_page_id else "doc",
            parent_id=(
                f"{doc_id}:{page.parent_page_id}" if page.parent_page_id else doc_id
            ),
            surface="doc_page",
            locator={
                "doc_id": doc_id,
                "page_id": page.page_id,
                "parent_page_id": page.parent_page_id,
                "breadcrumb": list(page.breadcrumb),
                "depth": page.depth,
            },
        )
        _upsert_content_item(
            conn,
            workspace_id=workspace_id,
            item_type="doc_page",
            provider_id=pkey,
            parent_type="doc_page" if page.parent_page_id else "doc",
            parent_id=(
                f"{doc_id}:{page.parent_page_id}" if page.parent_page_id else doc_id
            ),
            version_key=version_key,
            content_sha256=sha,
            visibility_scope=page_vis,
            allowed_employee_ids=page_allowed,
            quarantine_reason=page_reason,
            status="quarantined" if page_vis == "quarantined" else "ready",
            status_reason=page_reason,
            source_id=source_id,
            locator_meta={
                "breadcrumb": list(page.breadcrumb),
                "depth": page.depth,
            },
        )
        if outcome == "created":
            stats["pages_created"] += 1
        elif outcome in ("versioned",):
            stats["pages_versioned"] += 1
        else:
            stats["pages_unchanged"] += 1

        if (
            enqueue_reads
            and outcome in ("created", "versioned")
            and page_vis != "quarantined"
        ):
            insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)
            stats["jobs_queued"] += 1
        elif enqueue_reads and queue_unread(conn, source_id):
            stats["jobs_queued"] += 1

    # Clean missing-page retraction ONLY when page_listing returned HTTP 200.
    if tree.listing_error is None:
        active_pids = (
            set(tree.listing_ids) | denied_pids | {p.page_id for p in tree.pages}
        )
        stored = conn.execute(
            "SELECT id::text, provider_item_id FROM cmap.source "
            "WHERE origin = 'clickup' AND provider_workspace_id = %s "
            "AND provider_item_type = 'doc_page' "
            "AND provider_item_id LIKE %s AND retracted_at IS NULL",
            (workspace_id, f"{doc_id}:%"),
        ).fetchall()
        for sid, prov_id in stored:
            pid = str(prov_id).split(":", 1)[1] if ":" in str(prov_id) else ""
            if pid and pid not in active_pids:
                retract_or_delete_source_data(conn, [sid])
                if ops_on:
                    intake_bridge.withdraw_source(conn, sid)
                conn.execute(
                    "UPDATE cmap.clickup_content_item "
                    "SET status = 'retracted', status_reason = 'missing_from_clean_listing', "
                    "updated_at = now() "
                    "WHERE workspace_id = %s AND item_type = 'doc_page' AND provider_id = %s",
                    (workspace_id, str(prov_id)),
                )
                stats["pages_retracted"] += 1
        if tree.pages_error is None:
            stats["files_unlinked"] += reconcile_file_links(
                conn, workspace_id, seen=page_files, doc_id=doc_id
            )
    _follow_scope_changes(
        conn, workspace_id, doc_id, before, stats, enqueue_reads=enqueue_reads
    )
    if ops_on:
        if vis == "quarantined":
            outcomes = {pid: "denied" if status == "read" else status for pid, status in outcomes.items()}
        searchable = conn.execute(
            "SELECT count(DISTINCT provider_item_id) FROM cmap.source "
            "WHERE provider_workspace_id = %s AND provider_item_type = 'doc_page' "
            "AND provider_item_id = ANY(%s) AND retracted_at IS NULL "
            "AND visibility_scope <> 'quarantined' AND read_state IN ('read', 'partial')",
            (workspace_id, [f"{doc_id}:{pid}" for pid, status in outcomes.items() if status == "read"]),
        ).fetchone()[0]
        for pid, status in outcomes.items():
            intake_bridge.receipt(conn, "clickup_doc_page", f"{workspace_id}:{doc_id}:{pid}", status)
        intake_bridge.coverage(
            conn, "clickup_doc", f"{workspace_id}:{doc_id}", started,
            intake_bridge.Coverage(
                len(outcomes) if tree.listing_error is None else None,
                sum(status == "read" for status in outcomes.values()), searchable,
            ),
        )
    # One Doc at a time: a later failure keeps the Docs already collected.
    conn.commit()


def _narrow_unread_doc(
    conn: Any,
    workspace_id: str,
    doc_id: str,
    visibility: tuple[str, list[str], str | None],
) -> None:
    """Take wider access from the stored pages of a Doc that could not be read now.

    The permission comes from the Doc's place, which was read, so it does not
    wait for the text. It never widens anything.
    """
    for page_key, (source_id, _) in _page_scopes(conn, workspace_id, doc_id).items():
        narrowed = narrow_source(conn, source_id, visibility)
        restrict_parent_files(conn, workspace_id, "doc_page", page_key, narrowed)


def sync_workspace_docs(
    conn: Any,
    client: httpx.Client,
    workspace_id: str,
    *,
    enqueue_reads: bool = True,
    only: set[str] | None = None,
    unread: dict[str, Exception] | None = None,
) -> dict[str, Any]:
    """Collect and persist all accessible ClickUp Docs and nested pages.

    Returns counts and the list of referenced Doc media descriptors so Step 4
    attachment recovery can fetch and link them under identical ACLs.

    ``only`` limits the reading to these Docs and withdraws no missing one. A
    Doc that fails does not stop the others: it is put in ``unread``, or without
    that the run ends with its error.
    """
    acl = resolve_workspace_acl(client, conn, workspace_id)
    docs, list_meta = list_workspace_docs(client, workspace_id)

    stats: dict[str, int] = {
        "docs_listed": len(docs),
        "docs_quarantined": 0,
        "pages_created": 0,
        "pages_versioned": 0,
        "pages_unchanged": 0,
        "pages_skipped_blank": 0,
        "pages_quarantined": 0,
        "pages_retracted": 0,
        "pages_limited": 0,
        "pages_opened": 0,
        "files_unlinked": 0,
        "docs_withdrawn": 0,
        "jobs_queued": 0,
    }
    discovered_media: list[dict[str, Any]] = []

    failure: Exception | None = None
    for doc in docs:
        if only is not None and str(doc["id"]) not in only:
            continue
        visibility = acl.resolve_doc_visibility(doc)
        doc_media: list[dict[str, Any]] = []
        try:
            _sync_doc(
                conn,
                client,
                workspace_id,
                doc,
                visibility,
                stats=stats,
                discovered_media=doc_media,
                enqueue_reads=enqueue_reads,
            )
        except Exception as exc:  # noqa: BLE001 - raised again after the last Doc
            conn.rollback()
            logger.warning("clickup doc not read: %s", type(exc).__name__)
            if unread is None:
                failure = failure or exc
            else:
                unread[str(doc["id"])] = exc
            if visibility[0] != "workspace":
                _narrow_unread_doc(conn, workspace_id, str(doc["id"]), visibility)
                conn.commit()
        else:
            discovered_media.extend(doc_media)

    if only is None and not list_meta.get("error_details"):
        stats["docs_withdrawn"] = _withdraw_missing_docs(
            conn, client, workspace_id, {str(d["id"]) for d in docs}
        )

    if failure is not None:
        raise failure
    return {
        **stats,
        "media_links": discovered_media,
        "list_meta": list_meta,
    }
