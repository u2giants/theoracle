"""Source intake endpoints (plan step 2).

Upload, transcript paste, bulk bucket import and folder import all land in
``cmap.source`` with a queued ``read_source`` job. Nothing here gates reading
or indexing on approval; the only permission check is the plan §8 admin flag
on upload, delete and run.

D2: ``ingest_bytes`` runs supersession title detection on every new source and
``POST /sources/{id}/supersession/confirm`` is the one-click confirm of a
proposed "newer version of X". Detection never blocks ingestion: a failure is
logged and the upload still lands (supersession marks, it never blocks).
"""

from __future__ import annotations

import hashlib
import io
import logging
import mimetypes
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import Connection
from psycopg.types.json import Json
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from brain import ai_cost, daily_spending
from brain import storage as storage_mod
from brain import versions as versions_mod
from brain.api.deps import User, admin_or_service, current_user, require_admin
from brain.chain import steps_without_success
from brain.config import ENTITY_VECTOR_DIR, get_settings
from brain.db import MAIN_LANE, enqueue_job, get_pool, insert_job, lock_entity_writes
from brain.intake import clickup_docs_daily
from brain.intake.retract import retract_or_delete_source_data
from brain.llm import kinds_waiting_for_money
from brain.meetings.sweep import stage_recall_transcript
from brain.read.cleanup import drop_orphaned, touched_entities
from brain.read.dates import (
    DATE_ORIGINS,
    ORIGIN_ADMIN,
    ORIGIN_FILE_META,
    ORIGIN_UPLOAD,
    upload_floor,
)
from brain.read.detect import (
    KIND_DOCX,
    KIND_PPTX,
    KIND_XLSX,
    DetectError,
    detect_kind,
    verify_office_zip,
)
from brain.read.kept_marks import count_kept
from brain.scoring import (
    DEFAULT_AUTHORITY_TIER,
    DEFAULT_SOURCE_ROLE,
    validate_authority_tier,
    validate_source_role,
)
from brain.visibility import source_visible_sql

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_TRANSCRIPT_LINES = 200_000

EASTERN = ZoneInfo("America/New_York")

_ZIP_KINDS = frozenset({KIND_DOCX, KIND_XLSX, KIND_PPTX})

_SOURCE_COLUMNS = (
    "id, kind, title, original_filename, storage_path, sha256, bytes, "
    "department_hint, effective_date, date_origin, uploaded_by, created_at, "
    "read_state, read_error, source_role, authority_tier"
)


class TranscriptBody(BaseModel):
    """A pasted transcript (VTT, Teams JSON, Recall JSON or speaker lines)."""

    text: str
    title: str | None = None
    department_hint: str | None = None
    effective_date: str | None = None
    source_role: str | None = None
    authority_tier: str | None = None


class SourceAuthorityBody(BaseModel):
    """Update a source's ideal-vs-practice role and/or authority tier."""

    source_role: str | None = None
    authority_tier: str | None = None


class ImportFolderBody(BaseModel):
    """A mounted-folder import request."""

    path: str


class SupersessionConfirmBody(BaseModel):
    """One-click confirm: ``source_id`` is a newer version of ``supersedes_source_id``."""

    supersedes_source_id: UUID


class RetryPartialExtractionsBody(BaseModel):
    """Scoped retry for partial/failed sources with failed chunk extractions."""

    origins: list[str] | None = None
    limit: int | None = Field(default=None, ge=1)
    dry_run: bool = False
    # Uploads read in full by an earlier relations method, not failed ones.
    outdated_uploads: bool = False


def _safe_name(filename: str) -> str:
    """Return a single safe path segment for a storage key."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    name = name.strip("._")
    if not name:
        name = "upload"
    return name[:120]


def _upload_size(request: Request, file: UploadFile) -> int:
    """Return the upload size, preferring the declared content length."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            return int(declared)
        except ValueError:
            pass
    size = getattr(file, "size", None)
    if size is not None:
        return int(size)
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    return int(size)


def _declared_size(request: Request) -> int | None:
    """Return the request's declared body size, when it has one."""
    declared = request.headers.get("content-length")
    if declared is None:
        return None
    try:
        return int(declared)
    except ValueError:
        return None


def _read_upload(file: UploadFile) -> bytes:
    """Read the whole upload into memory (size already capped)."""
    file.file.seek(0)
    data = file.file.read()
    file.file.seek(0)
    return data


def _parse_effective_date(raw: str | None) -> date | None:
    """Parse an optional YYYY-MM-DD date; unknown stays NULL."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="effective_date must be YYYY-MM-DD",
        ) from exc


def _insert_source(
    conn: Connection,
    *,
    source_id: str,
    kind: str,
    title: str,
    original_filename: str | None,
    storage_path: str,
    sha: str,
    data_len: int,
    department_hint: str | None,
    effective_date: date | None,
    date_origin: str,
    uploaded_by: str | None,
    source_role: str = DEFAULT_SOURCE_ROLE,
    authority_tier: str = DEFAULT_AUTHORITY_TIER,
) -> dict[str, Any]:
    """Insert one ``cmap.source`` row and queue its ``read_source`` job."""
    row = conn.execute(
        f"INSERT INTO cmap.source ({_SOURCE_COLUMNS}) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), 'queued', NULL, %s, %s) "
        "RETURNING " + _SOURCE_COLUMNS,
        (
            source_id,
            kind,
            title,
            original_filename,
            storage_path,
            sha,
            data_len,
            department_hint,
            effective_date,
            date_origin,
            uploaded_by,
            source_role,
            authority_tier,
        ),
    ).fetchone()
    insert_job(conn, "read_source", {"source_id": source_id})
    return _row_to_dict(row)


def _row_to_dict(row: tuple) -> dict[str, Any]:
    """Shape one ``cmap.source`` row as the API returns it."""
    (
        source_id,
        kind,
        title,
        original_filename,
        storage_path,
        sha,
        data_len,
        department_hint,
        effective_date,
        date_origin,
        uploaded_by,
        created_at,
        read_state,
        read_error,
        source_role,
        authority_tier,
    ) = row
    return {
        "id": str(source_id),
        "kind": kind,
        "title": title,
        "original_filename": original_filename,
        "storage_path": storage_path,
        "sha256": sha,
        "bytes": data_len,
        "department_hint": department_hint,
        "effective_date": effective_date.isoformat() if effective_date else None,
        "date_origin": date_origin,
        "uploaded_by": str(uploaded_by) if uploaded_by else None,
        "created_at": created_at.isoformat() if created_at else None,
        "read_state": read_state,
        "read_error": read_error,
        "source_role": source_role,
        "authority_tier": authority_tier,
    }


def ingest_bytes(
    *,
    kind: str,
    title: str,
    original_filename: str,
    data: bytes,
    department_hint: str | None,
    effective_date: date | None,
    date_origin: str,
    uploaded_by: str | None,
    source_role: str = DEFAULT_SOURCE_ROLE,
    authority_tier: str = DEFAULT_AUTHORITY_TIER,
) -> dict[str, Any]:
    """Store data and run title-based supersession detection for new sources."""
    with get_pool().connection() as conn:
        with ingest_source_transaction(
            conn,
            kind=kind,
            title=title,
            original_filename=original_filename,
            data=data,
            department_hint=department_hint,
            effective_date=effective_date,
            date_origin=date_origin,
            uploaded_by=uploaded_by,
            source_role=source_role,
            authority_tier=authority_tier,
        ) as row:
            pass
    if not row["duplicate"]:
        applied_date = effective_date or date.fromisoformat(row["effective_date"])
        row["versions"] = _detect_versions(row["id"], title, applied_date)
    return row


@contextmanager
def ingest_source_transaction(
    conn: Connection,
    *,
    kind: str,
    title: str,
    original_filename: str,
    data: bytes,
    department_hint: str | None,
    effective_date: date | None,
    date_origin: str,
    uploaded_by: str | None,
    source_role: str = DEFAULT_SOURCE_ROLE,
    authority_tier: str = DEFAULT_AUTHORITY_TIER,
) -> Iterator[dict[str, Any]]:
    """Commit ingestion and the caller's related writes together.

    Yield the source before committing so callers can attach related records.
    If a related write fails, the connection owner rolls back and the uploaded
    object is removed.
    """
    validated_role = validate_source_role(source_role)
    validated_tier = validate_authority_tier(authority_tier)
    if date_origin not in DATE_ORIGINS:
        raise ValueError(f"unknown date_origin {date_origin!r}")
    if effective_date is None:
        if date_origin != ORIGIN_UPLOAD:
            raise ValueError(f"date_origin {date_origin!r} needs an effective_date")
        effective_date = upload_floor()
    sha = hashlib.sha256(data).hexdigest()
    existing = conn.execute(
        "SELECT id::text FROM cmap.source WHERE sha256 = %s FOR KEY SHARE", (sha,)
    ).fetchone()
    if existing is not None:
        yield {"id": existing[0], "duplicate": True}
        conn.commit()
        return
    source_id = str(uuid4())
    key = f"cmap/{source_id}/{_safe_name(original_filename)}"
    content_type = (
        mimetypes.guess_type(original_filename)[0] or "application/octet-stream"
    )
    store = storage_mod.get_storage()
    store.upload(key, data, content_type)
    try:
        row = _insert_source(
            conn,
            source_id=source_id,
            kind=kind,
            title=title,
            original_filename=original_filename,
            storage_path=key,
            sha=sha,
            data_len=len(data),
            department_hint=department_hint,
            effective_date=effective_date,
            date_origin=date_origin,
            uploaded_by=uploaded_by,
            source_role=validated_role,
            authority_tier=validated_tier,
        )
        row["duplicate"] = False
        yield row
        conn.commit()
    except Exception:
        store.delete(key)
        raise


def _detect_versions(
    source_id: str, title: str, effective_date: date | None
) -> list[dict[str, Any]]:
    """Run D2 title detection for one new source; never blocks ingestion.

    A detection failure is logged loudly and swallowed: the source is already
    stored and queued for reading, and supersession only ever marks history.
    """
    try:
        with get_pool().connection() as conn:
            found = versions_mod.detect_title(conn, source_id, title, effective_date)
            conn.commit()
        return found
    except Exception:
        logger.exception("supersession detection failed for source %s", source_id)
        return []


@router.get("/sources")
def list_sources(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """List every source with its read state, newest first.

    D2: each row carries its supersession links — ``superseded_by`` (this
    source was replaced; a ``decided: false`` entry is the pending proposal
    the sources page confirms) and ``supersedes`` (this source is the newer
    version).
    """
    vis_sql, vis_params = source_visible_sql("s", user.employee_id)
    vis_new_sql, vis_new_params = source_visible_sql("newer", user.employee_id)
    vis_old_sql, vis_old_params = source_visible_sql("older", user.employee_id)
    pool = get_pool()
    with pool.connection() as conn:
        rows = conn.execute(
            f"SELECT {_SOURCE_COLUMNS} FROM cmap.source s "
            f"WHERE s.origin IS DISTINCT FROM 'clickup_activity' AND {vis_sql} "
            "ORDER BY s.created_at DESC LIMIT 500",
            vis_params,
        ).fetchall()
        version_rows = conn.execute(
            "SELECT sv.source_id::text, sv.supersedes_source_id::text, sv.origin, "
            "sv.decided_at, newer.title, older.title "
            "FROM cmap.source_version sv "
            f"JOIN cmap.source newer ON newer.id = sv.source_id AND {vis_new_sql} "
            f"JOIN cmap.source older ON older.id = sv.supersedes_source_id AND {vis_old_sql} "
            # Not a proposal: another conversation still uses the older text (#3209).
            "WHERE sv.decided_at IS NOT NULL OR sv.origin <> 'intake_update' "
            "ORDER BY sv.decided_at NULLS FIRST, newer.created_at DESC",
            vis_new_params + vis_old_params,
        ).fetchall()
    superseded_by: dict[str, list[dict[str, Any]]] = {}
    supersedes: dict[str, list[dict[str, Any]]] = {}
    for new_id, old_id, origin, decided_at, new_title, old_title in version_rows:
        decided = decided_at is not None
        superseded_by.setdefault(old_id, []).append(
            {
                "source_id": new_id,
                "title": str(new_title),
                "origin": str(origin),
                "decided": decided,
            }
        )
        supersedes.setdefault(new_id, []).append(
            {
                "source_id": old_id,
                "title": str(old_title),
                "origin": str(origin),
                "decided": decided,
            }
        )
    sources = []
    for row in rows:
        item = _row_to_dict(row)
        item["superseded_by"] = superseded_by.get(item["id"], [])
        item["supersedes"] = supersedes.get(item["id"], [])
        sources.append(item)
    return {"sources": sources}


@router.post("/sources")
async def create_source(
    request: Request,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Upload one document, diagram or transcript file.

    Multipart fields: ``file`` (required), optional ``title``,
    ``department_hint`` and ``effective_date``. Oversized bodies are refused
    before the multipart is parsed.
    """
    declared = _declared_size(request)
    if declared is not None and declared > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB cap",
        )
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise HTTPException(
            status_code=400, detail="multipart field 'file' is required"
        )
    if _upload_size(request, upload) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB cap",
        )
    raw_name = upload.filename or "upload"
    data = _read_upload(upload)
    try:
        kind = detect_kind(raw_name, data[:8192])
    except DetectError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if kind in _ZIP_KINDS:
        try:
            await run_in_threadpool(verify_office_zip, io.BytesIO(data), kind)
        except DetectError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc

    def _field(name: str) -> str | None:
        value = form.get(name)
        if isinstance(value, str):
            return value
        return None

    effective = _parse_effective_date(_field("effective_date"))
    try:
        source_role = validate_source_role(_field("source_role"))
        authority_tier = validate_authority_tier(_field("authority_tier"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ingest_bytes(
        kind=kind,
        title=(_field("title") or "").strip() or _safe_name(raw_name),
        original_filename=raw_name,
        data=data,
        department_hint=(_field("department_hint") or "").strip() or None,
        effective_date=effective,
        date_origin=ORIGIN_ADMIN if effective is not None else ORIGIN_UPLOAD,
        uploaded_by=user.auth_user_id,
        source_role=source_role,
        authority_tier=authority_tier,
    )


@router.post("/sources/transcript")
def create_transcript_source(
    body: TranscriptBody,
    user: Annotated[User | None, Depends(admin_or_service)],
) -> dict[str, Any]:
    """Ingest a pasted transcript (VTT, Teams JSON, Recall JSON or speaker lines).

    Admins call this from the Sources page. The Recall.ai meeting route calls
    it as a service (shared token, no user) when a meeting transcript is done;
    that one is only listed on ``/map/meetings``, never added to the map (#593).
    """
    text = body.text or ""
    line_count = text.count("\n") + 1 if text else 0
    if line_count > MAX_TRANSCRIPT_LINES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"transcript has {line_count} lines and the cap is "
                f"{MAX_TRANSCRIPT_LINES}; nothing was ingested"
            ),
        )
    title = (body.title or "").strip() or "Transcript"
    if user is None:
        return stage_recall_transcript(text, title)
    effective = _parse_effective_date(body.effective_date)
    try:
        source_role = validate_source_role(body.source_role)
        authority_tier = validate_authority_tier(body.authority_tier)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ingest_bytes(
        kind="transcript",
        title=title,
        original_filename=f"{_safe_name(title)}.txt",
        data=text.encode("utf-8"),
        department_hint=(body.department_hint or "").strip() or None,
        effective_date=effective,
        date_origin=ORIGIN_ADMIN if effective is not None else ORIGIN_UPLOAD,
        uploaded_by=user.auth_user_id if user is not None else None,
        source_role=source_role,
        authority_tier=authority_tier,
    )


@router.post("/sources/import-bucket")
def import_bucket(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Ingest every Oracle 1 upload already sitting in the storage bucket."""
    store = storage_mod.get_storage()
    imported = 0
    duplicates = 0
    errors: list[dict[str, str]] = []
    for key in store.list(""):
        if key.startswith("cmap/"):
            continue
        name = key.replace("\\", "/").rsplit("/", 1)[-1]
        try:
            data = store.download(key)
            kind = detect_kind(name, data[:8192])
            if kind in _ZIP_KINDS:
                verify_office_zip(io.BytesIO(data), kind)
        except (DetectError, storage_mod.StorageError, httpx.HTTPError) as exc:
            errors.append({"key": key, "error": str(exc) or type(exc).__name__})
            continue
        try:
            result = ingest_bytes(
                kind=kind,
                title=name,
                original_filename=name,
                data=data,
                department_hint=None,
                effective_date=None,
                date_origin=ORIGIN_UPLOAD,
                uploaded_by=user.auth_user_id,
            )
        except Exception as exc:  # noqa: BLE001 - one file never stops the import (#2015)
            logger.exception("import failed for one file")
            errors.append({"key": key, "error": f"not imported: {type(exc).__name__}"})
            continue
        if result.get("duplicate"):
            duplicates += 1
        else:
            imported += 1
    return {
        "imported": imported,
        "duplicates": duplicates,
        "errors": errors,
    }


@router.post("/sources/import-folder")
def import_folder(
    body: ImportFolderBody,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Walk a mounted import folder; the first folder level names the department."""
    root = Path(get_settings().brain_import_dir).resolve()
    try:
        target = Path(body.path).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail="path could not be resolved"
        ) from exc
    if target != root and root not in target.parents:
        raise HTTPException(
            status_code=400,
            detail="path must be inside the configured import directory",
        )
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="path is not a directory")
    imported = 0
    duplicates = 0
    errors: list[dict[str, str]] = []
    for file_path in sorted(target.rglob("*")):
        if not file_path.is_file() or ENTITY_VECTOR_DIR in file_path.parts:
            continue
        relative = file_path.relative_to(target)
        department_hint = relative.parts[0] if len(relative.parts) > 1 else None
        try:
            stat = file_path.stat()
            if stat.st_size > MAX_UPLOAD_BYTES:
                raise DetectError(
                    f"file exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB cap"
                )
            data = file_path.read_bytes()
            kind = detect_kind(file_path.name, data[:8192])
            if kind in _ZIP_KINDS:
                verify_office_zip(io.BytesIO(data), kind)
        except (DetectError, OSError) as exc:
            errors.append({"key": str(relative), "error": str(exc)})
            continue
        # The file's own mtime is the upload-payload metadata date (D1).
        modified = datetime.fromtimestamp(stat.st_mtime, EASTERN).date()
        try:
            result = ingest_bytes(
                kind=kind,
                title=file_path.name,
                original_filename=file_path.name,
                data=data,
                department_hint=department_hint,
                effective_date=modified,
                date_origin=ORIGIN_FILE_META,
                uploaded_by=user.auth_user_id,
            )
        except Exception as exc:  # noqa: BLE001 - one file never stops the import (#2015)
            logger.exception("import failed for one file")
            errors.append({"key": str(relative), "error": f"not imported: {type(exc).__name__}"})
            continue
        if result.get("duplicate"):
            duplicates += 1
        else:
            imported += 1
    return {
        "imported": imported,
        "duplicates": duplicates,
        "errors": errors,
    }


@router.delete("/sources/{source_id}")
def delete_source(
    source_id: UUID,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Delete one source and queue a graph rebuild so its refs drop."""
    pool = get_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT storage_path FROM cmap.source WHERE id = %s",
            (str(source_id),),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="source not found")
        storage_path = row[0]
        touched = touched_entities(conn, str(source_id))
        if touched:
            # Before the deletes: no deadlock with resolve. A person is waiting, so
            # not the jobs' long wait.
            lock_entity_writes(conn, max_wait="2min")
        # #768 1.2: the shared commit-time forgetting helper invalidates derived
        # artifacts, deletes the row and queues the rebuild in ONE transaction.
        retract_or_delete_source_data(conn, [str(source_id)], hard_delete=True)
        # Scoped to this source's entities on purpose: mention-less orphans from
        # earlier deletions are kept (owner decision, comment on #255).
        drop_orphaned(conn, touched)
        conn.commit()
    # Storage objects go only after the commit that invalidated everything.
    if storage_path:
        try:
            storage_mod.get_storage().delete(storage_path)
        except storage_mod.StorageError:
            pass
    return {"id": str(source_id), "deleted": True}


@router.patch("/sources/{source_id}/authority")
def update_source_authority(
    source_id: UUID,
    body: SourceAuthorityBody,
    user: Annotated[User | None, Depends(admin_or_service)],
) -> dict[str, Any]:
    """Update one source's ideal-vs-practice role and/or authority tier."""
    del user
    if body.source_role is None and body.authority_tier is None:
        raise HTTPException(
            status_code=400,
            detail="provide source_role or authority_tier",
        )
    try:
        next_role = (
            validate_source_role(body.source_role)
            if body.source_role is not None
            else None
        )
        next_tier = (
            validate_authority_tier(body.authority_tier)
            if body.authority_tier is not None
            else None
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sid = str(source_id)
    promoted = 0
    project_queued = False
    with get_pool().connection() as conn:
        existing = conn.execute(
            "SELECT source_role, authority_tier FROM cmap.source WHERE id = %s",
            (sid,),
        ).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="source not found")
        final_role = next_role if next_role is not None else str(existing[0])
        final_tier = next_tier if next_tier is not None else str(existing[1])
        updated_row = conn.execute(
            "UPDATE cmap.source SET source_role = %s, authority_tier = %s "
            f"WHERE id = %s RETURNING {_SOURCE_COLUMNS}",
            (final_role, final_tier, sid),
        ).fetchone()
        if final_role == "ideal_policy":
            promoted_rows = conn.execute(
                "UPDATE cmap.relation r SET stance = 'policy' "
                "FROM cmap.chunk ch "
                "WHERE r.chunk_id = ch.id AND ch.source_id = %s "
                "AND r.stance IN ('report', 'practice') "
                "RETURNING r.id",
                (sid,),
            ).fetchall()
            promoted = len(promoted_rows)
        pending_project = conn.execute(
            "SELECT 1 FROM cmap.job "
            "WHERE kind = 'project' AND state IN ('queued', 'running') LIMIT 1"
        ).fetchone()
        conn.commit()
    if pending_project is None:
        enqueue_job("project", {"source_authority_updated": sid})
        project_queued = True
    return {
        "source": _row_to_dict(updated_row),
        "relations_promoted": promoted,
        "project_queued": project_queued,
    }


def _queue_reread(conn: Any, source_ids: list[str]) -> int:
    """Queue ``read_source`` for each source that has none waiting or running."""
    queued = 0
    # Asked for by a person, so no stored answer from before now is used (brain.reuse).
    conn.execute(
        "UPDATE cmap.source SET read_notes = COALESCE(read_notes, '{}'::jsonb) "
        "|| jsonb_build_object('read_again', now()) WHERE id = ANY(%s::uuid[])",
        (source_ids,),
    )
    for source_id in source_ids:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) "
            "SELECT 'read_source', jsonb_build_object('source_id', %s::text) "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'read_source' "
            "AND payload->>'source_id' = %s AND state IN ('queued', 'running')) RETURNING id",
            (source_id, source_id),
        ).fetchone()
        if row is not None:
            conn.execute(
                "UPDATE cmap.source SET read_state = 'queued', read_error = NULL WHERE id = %s",
                (source_id,),
            )
            queued += 1
    return queued


@router.post("/sources/reread-all")
def reread_all_sources(
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Queue a fresh read of every source (repair plan A8).

    The single worker reads them one at a time, so this is throttled by
    construction; each source's old passages and what was extracted from
    them are replaced, never duplicated.
    """
    del user
    with get_pool().connection() as conn:
        ids = [
            str(row[0])
            for row in conn.execute(
                "SELECT id FROM cmap.source WHERE origin IS DISTINCT FROM 'clickup_activity' "
                "AND read_state <> 'skipped' "
                # A conversation without any text stays empty however often it is read.
                "AND NOT (read_state = 'failed' AND COALESCE(read_error, '') "
                "LIKE 'all % transcript JSON turns contained no text') "
                "ORDER BY created_at"
            ).fetchall()
        ]
        queued = _queue_reread(conn, ids)
        conn.commit()
    return {"sources": len(ids), "queued": queued}


@router.post("/sources/{source_id}/reread")
def reread_source(
    source_id: UUID,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Queue a fresh read of one source (the sources page "retry" button)."""
    del user
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT read_state FROM cmap.source WHERE id = %s "
            "AND origin IS DISTINCT FROM 'clickup_activity'",
            (str(source_id),),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="source not found")
        if row[0] == "skipped":
            raise HTTPException(
                status_code=409,
                detail="This source was left out on purpose, so it is not read again.",
            )
        queued = _queue_reread(conn, [str(source_id)])
        conn.commit()
    return {"id": str(source_id), "queued": bool(queued)}


@router.post("/sources/{source_id}/supersession/confirm")
def confirm_supersession(
    source_id: UUID,
    body: SupersessionConfirmBody,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """One-click confirm of a proposed "newer version of X" (repair plan D2).

    The proposal exists as a ``cmap.source_version`` row with ``decided_at``
    NULL (from title or similarity detection). Confirming stamps it decided
    with ``origin='admin'``, recomputes relation statuses and queues a
    projection rebuild so superseded facts leave the current map.
    """
    del user
    newer_id = str(source_id)
    older_id = str(body.supersedes_source_id)
    pool = get_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM cmap.source_version "
            "WHERE source_id = %s AND supersedes_source_id = %s",
            (newer_id, older_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such version proposal")
        result = versions_mod.decide_supersession(
            conn, newer_id, older_id, versions_mod.ORIGIN_ADMIN
        )
        conn.commit()
    return result


@router.post("/sources/backfill-dates")
def backfill_dates(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Stamp D1 dates on sources that predate ``date_origin`` (idempotent).

    Legacy rows holding an admin-entered date are stamped ``admin`` here;
    every other undated source is resolved by the ``backfill_dates`` job
    (full precedence chain, always ending dated). Rows already carrying a
    date and origin are left alone, so a second run is a no-op.
    """
    del user
    pool = get_pool()
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.source SET date_origin = %s "
            "WHERE effective_date IS NOT NULL AND date_origin IS NULL",
            (ORIGIN_ADMIN,),
        )
        pending = int(
            conn.execute(
                "SELECT count(*) FROM cmap.source WHERE effective_date IS NULL"
            ).fetchone()[0]
        )
        queued = 0
        if pending:
            row = conn.execute(
                "INSERT INTO cmap.job (kind, payload) "
                "SELECT 'backfill_dates', '{}'::jsonb "
                "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'backfill_dates' "
                "AND state IN ('queued', 'running')) RETURNING id"
            ).fetchone()
            queued = 1 if row is not None else 0
        conn.commit()
    return {"pending": pending, "queued": bool(queued)}


@router.post("/jobs/retry-failed")
def retry_failed_jobs(
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Put failed jobs back on the queue, at most one copy of each piece of work.

    Two jobs are the same work when their kind and payload are equal (jsonb
    ``=``), so per-source jobs (different ``source_id``) all come back while
    old copies of a whole-company job (payload ``{}``) collapse to one. For
    each (kind, payload) group of failed rows, only the newest is requeued,
    and none if the same work is already queued or running. The others stay
    ``failed`` with ``error`` starting ``superseded``; later clicks skip them.
    Returns ``requeued``, ``by_kind`` (requeued per kind) and ``superseded``.
    """
    del user
    with get_pool().connection() as conn:
        # Lock the candidate rows so two clicks at once cannot both requeue.
        candidates = conn.execute(
            "WITH failed AS ("
            "  SELECT id, kind, payload - 'attachment_vision_batch' AS payload, created_at "
            "  FROM cmap.job WHERE state = 'failed' AND (error IS NULL OR error NOT LIKE 'superseded%') "
            "  FOR UPDATE"
            ") "
            "SELECT f.id, f.kind, "
            "  first_value(f.id) OVER (PARTITION BY f.kind, f.payload "
            "    ORDER BY f.created_at DESC, f.id DESC) AS keeper, "
            "  EXISTS (SELECT 1 FROM cmap.job a WHERE a.kind = f.kind "
            "    AND a.payload - 'attachment_vision_batch' = f.payload "
            "    AND a.state IN ('queued', 'running')) AS active "
            "FROM failed f"
        ).fetchall()
        requeue: list[Any] = []
        kinds: dict[str, int] = {}
        superseded_ids: list[Any] = []
        notes: list[str] = []
        for job_id, kind, keeper, active in candidates:
            if active:
                superseded_ids.append(job_id)
                notes.append("superseded: already queued or running")
            elif job_id == keeper:
                requeue.append(job_id)
                kinds[str(kind)] = kinds.get(str(kind), 0) + 1
            else:
                superseded_ids.append(job_id)
                notes.append(f"superseded by retry of {keeper}")
        if requeue:
            conn.execute(
                "UPDATE cmap.job SET state = 'queued', attempts = 0, run_after = now(), "
                "started_at = NULL, finished_at = NULL WHERE id = ANY(%s)",
                (requeue,),
            )
        if superseded_ids:
            conn.execute(
                "UPDATE cmap.job j SET error = v.note "
                "FROM unnest(%s::uuid[], %s::text[]) AS v(id, note) WHERE j.id = v.id",
                (superseded_ids, notes),
            )
        conn.commit()
    return {
        "requeued": len(requeue),
        "by_kind": kinds,
        "superseded": len(superseded_ids),
    }


def _outdated_uploads(conn: Any) -> list[tuple[Any, ...]]:
    """Read uploads with relations output, none of it from the current method."""
    from brain.extract import pair_relations, relations  # noqa: PLC0415

    current = (
        pair_relations.prompt_hash()
        if pair_relations.enabled(get_settings())
        else relations.relations_prompt_hash()
    )
    return conn.execute(
        "SELECT s.id::text, s.origin, false FROM cmap.source s "
        "WHERE s.origin IS NULL AND s.retracted_at IS NULL "
        "AND NOT s.colab_offload AND s.read_state = 'read' "
        "AND EXISTS (SELECT 1 FROM cmap.chunk c JOIN cmap.extraction e ON e.chunk_id = c.id "
        "  WHERE c.source_id = s.id AND e.stage = 'relations' AND e.error IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.chunk c JOIN cmap.extraction e ON e.chunk_id = c.id "
        "  WHERE c.source_id = s.id AND e.stage = 'relations' AND e.prompt_hash = %s) "
        "ORDER BY s.created_at, s.id",
        (current,),
    ).fetchall()


_RETRY_PARTIAL_LOCK_ID = 768_0001
_ACTIVE_PIPELINE_KINDS = ("read_source", "classify_extract", "relations")


@router.post("/jobs/retry-partial-extractions")
def retry_partial_extractions(
    user: Annotated[User, Depends(require_admin)],
    body: RetryPartialExtractionsBody | None = None,
) -> dict[str, Any]:
    """Queue resumable extraction retries for ``partial``/``failed`` sources.

    Targets only sources in ``partial`` or ``failed`` state that have failed
    ``cmap.extraction`` rows (never deleting chunks, and scoped to ``origins``
    when provided; ``unknown`` means uploads, which have no origin). Skips any
    source with a ``queued`` or ``running`` ``read_source``,
    ``classify_extract``, or ``relations`` job.

    ``outdated_uploads`` instead targets uploads whose connections all came
    from an earlier relations method. Their ``relations`` job replaces them.
    """
    del user
    opts = body or RetryPartialExtractionsBody()
    if opts.outdated_uploads and opts.origins is not None:
        raise HTTPException(400, "outdated_uploads selects uploads; leave origins out")
    origins = (
        [str(origin) for origin in opts.origins] if opts.origins is not None else None
    )
    with get_pool().connection() as conn:
        if not opts.dry_run:
            # Serialize concurrent retries so two requests never double-queue.
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_RETRY_PARTIAL_LOCK_ID,))
        active_rows = conn.execute(
            "SELECT DISTINCT payload->>'source_id' FROM cmap.job "
            "WHERE state IN ('queued', 'running') AND kind = ANY(%s) "
            "AND payload ? 'source_id'",
            (list(_ACTIVE_PIPELINE_KINDS),),
        ).fetchall()
        active_ids = {str(row[0]) for row in active_rows if row[0] is not None}

        candidate_rows = (
            _outdated_uploads(conn)
            if opts.outdated_uploads
            else conn.execute(
                # Start from the few unfinished sources. Joined freely, the planner
                # scanned every chunk and hit the 2-minute statement timeout.
                "WITH unfinished AS MATERIALIZED ("
                "  SELECT id, origin, created_at FROM cmap.source "
                "  WHERE retracted_at IS NULL AND read_state IN ('partial', 'failed') "
                "  AND (%s::text[] IS NULL OR COALESCE(origin, 'unknown') = ANY(%s::text[]))"
                ") "
                "SELECT s.id::text, s.origin, f.has_failed_flat FROM unfinished s "
                "CROSS JOIN LATERAL ("
                "  SELECT bool_or(e.stage = 'flat') AS has_failed_flat "
                "  FROM (SELECT id FROM cmap.chunk WHERE source_id = s.id OFFSET 0) c "
                "  JOIN cmap.extraction e ON e.chunk_id = c.id AND e.error IS NOT NULL"
                ") f WHERE f.has_failed_flat IS NOT NULL "
                "ORDER BY s.created_at, s.id",
                (origins, origins),
            ).fetchall()
        )

        skipped_active = 0
        eligible: list[tuple[str, str | None, bool]] = []
        for source_id, origin, has_failed_flat in candidate_rows:
            if str(source_id) in active_ids:
                skipped_active += 1
                continue
            eligible.append((str(source_id), origin, bool(has_failed_flat)))

        if opts.limit is not None:
            eligible = eligible[: opts.limit]

        classify_queued = 0
        relations_queued = 0
        by_origin: dict[str, int] = {}
        jobs_to_insert: list[tuple[str, Json, str]] = []
        for source_id, origin, has_failed_flat in eligible:
            if has_failed_flat:
                kind = "classify_extract"
                classify_queued += 1
            else:
                kind = "relations"
                relations_queued += 1
            origin_key = str(origin) if origin is not None else "unknown"
            by_origin[origin_key] = by_origin.get(origin_key, 0) + 1
            jobs_to_insert.append((kind, Json({"source_id": source_id}), MAIN_LANE))

        if not opts.dry_run and jobs_to_insert:
            conn.execute(
                "UPDATE cmap.source SET read_state = 'extracting', read_error = NULL "
                "WHERE id = ANY(%s::uuid[])",
                ([source_id for source_id, _, _ in eligible],),
            )
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO cmap.job (kind, payload, lane) VALUES (%s, %s, %s)",
                    jobs_to_insert,
                )
            conn.commit()

    return {
        "dry_run": opts.dry_run,
        "classify_extract_queued": classify_queued,
        "relations_queued": relations_queued,
        "skipped_active": skipped_active,
        "by_origin": by_origin,
    }


_SOURCE_STATES = (
    "queued",
    "reading",
    "extracting",
    "read",
    "partial",
    "failed",
    "skipped",
)
_HEALTH_LIST_CAP = 200
_NY_DAY_START_SQL = (
    "((now() AT TIME ZONE 'America/New_York')::date) AT TIME ZONE 'America/New_York'"
)


def _job_row(row: tuple) -> dict[str, Any]:
    """Shape one ``cmap.job`` row for the health panel."""
    return {
        "id": str(row[0]),
        "kind": row[1],
        "payload": {
            key: val for key, val in row[2].items() if key != "attachment_vision_batch"
        },
        "state": row[3],
        "attempts": int(row[4]),
        "error": row[5],
        "created_at": row[6].isoformat() if row[6] else None,
        "started_at": row[7].isoformat() if row[7] else None,
        "finished_at": row[8].isoformat() if row[8] else None,
    }


class GoOnBody(BaseModel):
    usd: float | None = Field(default=None, gt=0, le=1000)


@router.post("/sources/spending/go-on")
def spending_go_on(
    body: GoOnBody, admin: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    """Let old work go on today although the daily AI limit is reached (Q202)."""
    with get_pool().connection() as conn:
        if not daily_spending.go_on(conn, admin.employee_id, body.usd):
            raise HTTPException(status_code=409, detail="today's limit has not been reached")
        return {"spending_report": daily_spending.report_today(conn)}


@router.get("/sources/kept-passages")
def kept_passages(_: Annotated[User | None, Depends(admin_or_service)]) -> dict[str, int]:
    """How many sources a reading left as they were (``brain.read.kept_marks``)."""
    with get_pool().connection() as conn:
        return {"kept": count_kept(conn)}


@router.get("/sources/health")
def sources_health(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Pipeline health for the sources admin panel (repair plan B4).

    Everything the panel shows is existing state, read four ways:

    - ``sources_by_state`` counts every ``read_state`` (including zero counts).
    - ``jobs.failed`` is ``cmap.job`` rows in ``failed``; ``jobs.retrying`` is
      rows back on the queue with their error kept and ``run_after`` in the
      future (``worker.finish_job``). Error text is returned verbatim.
    - ``failed_extractions`` is ``cmap.extraction`` rows with ``error`` set
      (repair A2: a passage whose model call failed after its retries).
    - ``last_build`` is the newest ``cmap.graph_version`` row, which is written
      only after a successful projection, plus ``map_version`` — the version
      the map pages read (``brain.graph.version.current_graph_version``).
    - ``backlog`` is queued and running ``cmap.job`` counts per stage (job
      kind) with the oldest queued job's age in minutes (evidence plan C3);
      ``waits_until`` is set on one that waits for AI money on purpose (#520).
    - ``steps_without_success`` names the whole-company steps that did not finish
      once in the last day (``brain.chain.steps_without_success``), and the
      ClickUp Docs reading when a day passed without a full success.
    - ``names_waiting`` is how many rare names from email wait to be linked, as
      the last finished linking run counted them (``brain.resolve.waiting``).
    - ``spend_today`` sums the model usage counters each job records in
      ``payload.usage`` for jobs queued in the New York day; ``usage`` is kept
      per counter so nothing is hidden. ``usd``, ``ai_calls`` and
      ``not_priced_calls`` cover every AI call of the day (``brain.ai_cost``).
    """
    del user
    # Asked first: it may need a connection of its own.
    waiting, waits_until = kinds_waiting_for_money(get_settings())
    pool = get_pool()
    with pool.connection() as conn:
        state_rows = conn.execute(
            "SELECT read_state, count(*) FROM cmap.source GROUP BY read_state"
        ).fetchall()
        states = {state: 0 for state in _SOURCE_STATES}
        for state, count in state_rows:
            states[str(state)] = int(count)

        job_columns = "id, kind, payload, state, attempts, error, created_at, started_at, finished_at"
        failed_jobs = [
            _job_row(row)
            for row in conn.execute(
                f"SELECT {job_columns} FROM cmap.job WHERE state = 'failed' "
                f"ORDER BY created_at DESC LIMIT {_HEALTH_LIST_CAP}"
            ).fetchall()
        ]
        retry_rows = conn.execute(
            "SELECT id, kind, payload, state, attempts, error, created_at, started_at, run_after "
            "FROM cmap.job WHERE state = 'queued' AND error IS NOT NULL "
            f"ORDER BY created_at DESC LIMIT {_HEALTH_LIST_CAP}"
        ).fetchall()
        retrying_jobs = [
            {
                "id": str(row[0]),
                "kind": row[1],
                "payload": row[2],
                "state": row[3],
                "attempts": int(row[4]),
                "error": row[5],
                "created_at": row[6].isoformat() if row[6] else None,
                "started_at": row[7].isoformat() if row[7] else None,
                "run_after": row[8].isoformat() if row[8] else None,
            }
            for row in retry_rows
        ]

        failed_extractions = [
            {
                "chunk_id": str(row[0]),
                "source_id": str(row[1]),
                "source_title": row[2],
                "ordinal": int(row[3]),
                "locator": row[4],
                "stage": row[5],
                "error": row[6],
            }
            for row in conn.execute(
                "SELECT c.id, c.source_id, s.title, c.ordinal, c.locator, e.stage, e.error "
                "FROM cmap.extraction e "
                "JOIN cmap.chunk c ON c.id = e.chunk_id "
                "JOIN cmap.source s ON s.id = c.source_id "
                "WHERE e.error IS NOT NULL "
                f"ORDER BY s.title, c.ordinal LIMIT {_HEALTH_LIST_CAP}"
            ).fetchall()
        ]

        build_row = conn.execute(
            "SELECT version, projected_at, node_count, edge_count FROM cmap.graph_version "
            "ORDER BY version DESC LIMIT 1"
        ).fetchone()
        map_version_row = conn.execute(
            "SELECT MAX(graph_version) FROM cmap.community"
        ).fetchone()
        last_build = None
        if build_row is not None:
            last_build = {
                "version": int(build_row[0]),
                "projected_at": build_row[1].isoformat() if build_row[1] else None,
                "node_count": int(build_row[2]) if build_row[2] is not None else None,
                "edge_count": int(build_row[3]) if build_row[3] is not None else None,
                "map_version": (
                    int(map_version_row[0]) if map_version_row[0] is not None else None
                ),
            }

        backlog = [
            {
                "stage": r[0],
                "queued": int(r[1]),
                "running": int(r[2]),
                "oldest_queued_minutes": r[3],
                "waits_until": waits_until.isoformat() if waits_until and r[0] in waiting else None,
            }
            for r in conn.execute(
                "SELECT kind, count(*) FILTER (WHERE state = 'queued'), "
                "count(*) FILTER (WHERE state = 'running'), "
                "floor(extract(epoch FROM now() - min(created_at) "
                "FILTER (WHERE state = 'queued')) / 60)::int "
                "FROM cmap.job WHERE state IN ('queued', 'running') "
                "GROUP BY kind ORDER BY kind"
            ).fetchall()
        ]

        late_steps = steps_without_success(conn) + clickup_docs_daily.without_success(
            conn
        )

        connector_rows = conn.execute(
            "SELECT origin, status, watermark_at, last_success_at, last_error, "
            "consecutive_failures, backoff_until, "
            "CASE WHEN watermark_at IS NULL THEN NULL ELSE "
            "floor(extract(epoch FROM now() - watermark_at) / 60)::int END "
            "FROM cmap.connector_state ORDER BY origin"
        ).fetchall()
        connectors = [
            {
                "origin": r[0],
                "status": r[1],
                "watermark_at": r[2].isoformat() if r[2] else None,
                "last_success_at": r[3].isoformat() if r[3] else None,
                "last_error": r[4],
                "consecutive_failures": int(r[5]),
                "backoff_until": r[6].isoformat() if r[6] else None,
                "lag_minutes": r[7],
            }
            for r in connector_rows
        ]

        waiting_row = conn.execute(
            "SELECT (payload #>> '{usage,names_waiting}')::bigint FROM cmap.job "
            "WHERE kind = 'resolve' AND state = 'done' "
            "AND payload #> '{usage,names_waiting}' IS NOT NULL "
            "ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()

        day_row = conn.execute(
            "SELECT (now() AT TIME ZONE 'America/New_York')::date::text"
        ).fetchone()
        cost_today = ai_cost.day_total(conn)
        spending_report = daily_spending.report_today(conn)
        usage_rows = conn.execute(
            "SELECT payload -> 'usage' FROM cmap.job "
            "WHERE COALESCE((payload->>'queued_at')::timestamptz, created_at) "
            f">= {_NY_DAY_START_SQL}"
        ).fetchall()

    usage_totals: dict[str, float] = {}
    for (usage,) in usage_rows:
        if not isinstance(usage, dict):
            continue
        for key, value in usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                usage_totals[key] = usage_totals.get(key, 0) + value
    tokens = int(
        sum(value for key, value in usage_totals.items() if key.endswith("_tokens"))
    )
    calls = int(
        sum(value for key, value in usage_totals.items() if key.endswith("_calls"))
    )

    return {
        "sources_by_state": states,
        "jobs": {"failed": failed_jobs, "retrying": retrying_jobs},
        "failed_extractions": failed_extractions,
        "last_build": last_build,
        "connectors": connectors,
        "backlog": backlog,
        "steps_without_success": late_steps,
        "names_waiting": int(waiting_row[0]) if waiting_row is not None else None,
        "spending_report": spending_report,
        "spend_today": {
            "day": str(day_row[0]),
            "timezone": "America/New_York",
            "tokens": tokens,
            "calls": calls,
            "usage": usage_totals,
            **cost_today,
        },
    }
