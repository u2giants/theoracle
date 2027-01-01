"""The ``read_source`` job: read, chunk, embed, hand to extraction (plan step 3).

Every source becomes chunks in ``cmap.chunk``, embedded and ready for the
``classify_extract`` job this handler enqueues. Nothing here gates reading on
approval: a source either becomes chunks or fails with its error recorded.
"""

from __future__ import annotations

import json
import logging
import re
from contextlib import nullcontext
from threading import BoundedSemaphore
from typing import Any

from psycopg.types.json import Json

from brain import function_assign as function_assign_mod
from brain import storage as storage_mod
from brain import versions as versions_mod
from brain.config import get_settings
from brain.db import enqueue_job, get_pool, lock_entity_writes
from brain.embed import embed_and_store
from brain.extract.structured import extract_clickup_header_events
from brain.intake import email_files, held_files
from brain.intake.message_files import (
    secret_in_chunks,
    withhold_private_paper,
    withhold_secret_file,
)
from brain.intake.passwords import clean_passages
from brain.intake.private_papers import (
    CHECKED_ORIGINS,
    KEPT,
    PrivatePaperError,
    check_new_text,
    record_check,
    split_papers,
)
from brain.intake.private_talk import PrivateTalkError, business_of_page
from brain.intake.retract import lock_intake_source_changes
from brain.interview.conversation import source_chain_ended
from brain.job_usage import record_job_usage
from brain.read.archive import (
    read_ai_postscript,
    read_keynote,
    read_psd,
    read_zip_archive,
)
from brain.read.attachment_batch import (
    CHECKPOINT,
    AttachmentBatch,
    AttachmentReadDeferred,
    use_batch,
)
from brain.read.attachment_relevance import (
    CLICKUP_IMAGE_DISABLED_REASON,
    DESIGN_SKIP_REASON,
    EXTRACTED_PDF_SUFFIX,
    TASK_CONTEXT_SQL,
    is_routine_design_attachment,
)
from brain.read.chunk import Chunk, count_tokens, window_chunks
from brain.read.cleanup import drop_orphaned, touched_entities
from brain.read.dates import resolve_and_store, upload_floor
from brain.read.detect import (
    KIND_AI,
    KIND_CSV,
    KIND_DOCX,
    KIND_IMAGE,
    KIND_KEYNOTE,
    KIND_PDF,
    KIND_PPTX,
    KIND_PSD,
    KIND_TEXT,
    KIND_TRANSCRIPT,
    KIND_TSV,
    KIND_XLSX,
    KIND_ZIP,
    read_kind,
)
from brain.read.fill_messages import store_messages
from brain.read.image import read_image
from brain.read.kept_marks import keep, old_passages, puts_back
from brain.read.office import read_delimited, read_docx, read_pptx, read_xlsx
from brain.read.pdf import read_pdf
from brain.read.picture_secrets import PictureSecretError, screen_pictures
from brain.read.state import KEPT_MARKS_ERROR, NO_CONTENT_ERROR, set_read_state
from brain.read.transcript import Turn, read_message_thread, read_transcript
from brain.read.vision import collect_read_notes, note_unreadable, parse_visual_json

logger = logging.getLogger(__name__)

MAX_READ_ERROR_CHARS = 2000
# Attachment batches can retain several large decoded images or documents at once.
# Limit that phase independently of the worker count used for text and extraction.
_clickup_attachment_slots = BoundedSemaphore(2)


def _decode_text(data: bytes) -> str:
    """Decode a text source: UTF-8 (with BOM), then GB18030, then replace."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gb18030")
    except UnicodeDecodeError:
        return data.decode("utf-8-sig", errors="replace")


_EXTRACTED_PAGE = re.compile(r"^## Page (\d+)$", re.MULTILINE)
_PAGES_INSPECTED = re.compile(r"^Pages inspected: (\d+) of (\d+)$", re.MULTILINE)


def read_extracted_pdf(text: str) -> list[Chunk]:
    """Read text taken from an oversized PDF, each passage keeping its page."""
    head, *pages = _EXTRACTED_PAGE.split(text)
    if not pages:
        return window_chunks(text, {})
    covered = _PAGES_INSPECTED.search(head)
    if covered and int(covered[1]) < int(covered[2]):
        note_unreadable(
            {"page": int(covered[1]) + 1},
            f"Only the first {covered[1]} of {covered[2]} pages were read.",
        )
    chunks: list[Chunk] = []
    for number, body in zip(pages[::2], pages[1::2], strict=True):
        chunks.extend(window_chunks(body.strip(), {"page": int(number)}))
    return chunks


def read_chunks(
    kind: str, data: bytes, usage: dict[str, int] | None = None, *, page_vision: bool = True
) -> list[Chunk]:
    """Read one stored source into its chunks, whatever the kind."""
    if kind == KIND_PDF:
        return read_pdf(data, usage, page_vision=page_vision)
    if kind == KIND_IMAGE:
        return read_image(data, usage)
    if kind == KIND_DOCX:
        return read_docx(data, usage)
    if kind == KIND_XLSX:
        return read_xlsx(data, usage)
    if kind == KIND_PPTX:
        return read_pptx(data, usage)
    if kind == KIND_TRANSCRIPT:
        return read_transcript(_decode_text(data))
    if kind == KIND_ZIP:
        return read_zip_archive(data, usage, page_vision=page_vision)
    if kind == KIND_PSD:
        return read_psd(data, usage)
    if kind == KIND_AI:
        return read_ai_postscript(data)
    if kind == KIND_KEYNOTE:
        return read_keynote(data, usage)
    if kind in (KIND_CSV, KIND_TSV):
        return read_delimited(_decode_text(data), kind)
    if kind == KIND_TEXT:
        return window_chunks(_decode_text(data), {})
    raise ValueError(f"unsupported source kind {kind!r}")


def _cut_passwords_in_file(storage_path: str, data: bytes) -> bytes:
    """A stored ClickUp conversation without its passwords, in the store as well.

    Its passages are cut from this file at every reading, so a password left in the
    file could come back with the next one (#520). Email and Teams lose theirs before
    the file is made.
    """
    stored = json.loads(data)
    # After a deleted message the file says so beside its messages.
    messages = stored["turns"] if isinstance(stored, dict) else stored
    said = [message.get("text") or "" for message in messages]
    texts = clean_passages(said)
    if texts == said:
        return data
    for message, old, new in zip(messages, said, texts, strict=True):
        if new != old:
            message["text"] = new
    data = json.dumps(stored, ensure_ascii=False, indent=0).encode("utf-8")
    storage_mod.get_storage().upload(storage_path, data, "application/json")
    return data


def _store_chunks(
    source_id: str,
    chunks: list[Chunk],
    turns: list[Turn] | None = None,
    compared: list[str] | None = None,
) -> list[tuple[str, str]] | None:
    """Replace the source's chunks and return ``(chunk_id, text)`` pairs.

    ``compared``: the old passages the caller looked through for marks. None, and no
    change, when something was taken out of them since that the new ones put back.
    """
    pool = get_pool()
    pairs: list[tuple[str, str]] = []
    with pool.connection() as conn:
        # A re-read replaces the old passages; whatever only they supported
        # (entities with no mention left, aliases) goes with them (repair A7).
        touched = touched_entities(conn, source_id)
        if touched:
            lock_entity_writes(conn)  # before the deletes: no deadlock with resolve
        # Serialize a complete generation replacement with terminal writers.
        conn.execute(
            "SELECT id FROM cmap.source WHERE id = %s FOR NO KEY UPDATE", (source_id,)
        )
        if compared is not None:
            now = old_passages(conn, source_id, lock=True)
            if now != compared and puts_back(now, [c.text for c in chunks]):
                conn.rollback()
                return None
        conn.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (source_id,))
        drop_orphaned(conn, touched)
        for ordinal, chunk in enumerate(chunks):
            row = conn.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (
                    source_id,
                    ordinal,
                    Json(chunk.locator),
                    chunk.text,
                    chunk.token_count,
                ),
            ).fetchone()
            pairs.append((str(row[0]), chunk.text))
        conn.execute("DELETE FROM cmap.conversation_messages WHERE source_id = %s", (source_id,))
        if turns:
            store_messages(conn, source_id, turns)
        conn.commit()
    return pairs


def _assign_source_functions(source_id: str) -> None:
    try:
        function_assign_mod.assign_sources_functions([source_id], settings=get_settings())
    except Exception as exc:  # noqa: BLE001 - function tagging must never block a read
        logger.warning("per-source function assignment failed for %s: %s", source_id, exc)


def _finish_frozen_read(
    source_id: str, origin: str | None, pairs: list[tuple[str, str]], *, error: str | None = None
) -> None:
    """Publish an indexed source and its deterministic header events together."""
    with get_pool().connection() as conn:
        if origin == "clickup":
            lock_intake_source_changes(conn)
        if conn.execute(
            "UPDATE cmap.source SET read_state = 'read', read_error = %s, "
            "ingest_tier = CASE WHEN ingest_tier = 'rag_only' THEN ingest_tier "
            "ELSE 'indexed_unextracted' END "
            "WHERE id = %s AND retracted_at IS NULL AND visibility_scope <> 'quarantined' "
            "AND EXISTS (SELECT 1 FROM cmap.chunk WHERE source_id = %s AND id = %s) "
            "RETURNING id",
            (error, source_id, source_id, pairs[0][0]),
        ).fetchone() and origin == "clickup":
            extract_clickup_header_events(conn, source_id, *pairs[0])
        conn.commit()


def _record_read_notes(source_id: str, notes: list[dict[str, Any]]) -> None:
    """Store what the readers could not read on the source (repair plan A6)."""
    pool = get_pool()
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.source SET read_notes = %s::jsonb || jsonb_strip_nulls("
            "jsonb_build_object('read_again', read_notes->'read_again')) WHERE id = %s",
            (Json({"unreadable_regions": notes} if notes else {}), source_id),
        )
        conn.commit()


def handle_read_source(job: dict[str, Any]) -> AttachmentReadDeferred | None:  # noqa: C901 - over the limit before the check existed
    """Read one source: chunk, embed, mark extracting, queue extraction."""
    payload = job.get("payload") or {}
    source_id = str(payload.get("source_id") or "")
    if not source_id:
        raise ValueError("read_source job has no source_id")
    pool = get_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT id, kind, original_filename, storage_path, effective_date, "
            "date_origin, created_at, origin, ingest_tier, provider_item_type, retracted_at "
            "FROM cmap.source WHERE id = %s",
            (source_id,),
        ).fetchone()
    if row is None:
        if payload.get(CHECKPOINT) is not None:
            batch = AttachmentBatch(job, get_settings())
            return None if batch.abandon() else AttachmentReadDeferred()
        raise ValueError(f"source {source_id} not found")
    kind, storage_path = row[1], row[3]
    origin, source_tier, provider_item_type, retracted_at = row[7:]
    is_message_source = bool(origin)
    ingest_tier = str(source_tier or "full")
    frozen = get_settings().brain_legacy_graphrag_frozen
    usage: dict[str, int] = {}
    with pool.connection() as conn:
        # D1: a source is never left undated, even when reading fails later.
        conn.execute(
            "UPDATE cmap.source SET date_origin = 'admin' WHERE id = %s "
            "AND effective_date IS NOT NULL AND date_origin IS NULL",
            (source_id,),
        )
        conn.execute(
            "UPDATE cmap.source SET effective_date = %s, date_origin = 'upload_time' "
            "WHERE id = %s AND effective_date IS NULL",
            (upload_floor(row[6]), source_id),
        )
        conn.commit()
    # Luna vision runs through Straitly (no batch tier, owner ruling 2026-12-11);
    # a batch already submitted before the switch is still collected.
    is_attachment = provider_item_type == "attachment"
    if is_attachment and (
        retracted_at is not None
        or (origin == "email" and email_files.skip_unless_allowed(source_id))
    ):
        if payload.get(CHECKPOINT) is None:
            return None
        batch = AttachmentBatch(job, get_settings())
        return None if batch.abandon() else AttachmentReadDeferred()
    batch = AttachmentBatch(job, get_settings(), collect_only=True) if is_attachment else None
    # Finish collecting already-authorized work before reevaluating design context.
    if batch is not None and payload.get(CHECKPOINT) is not None:
        try:
            collected = batch.collect(parse_visual_json)
            if collected is None:
                return None
            if not collected:
                return AttachmentReadDeferred()
        except Exception as exc:
            if retracted_at is None:
                set_read_state(source_id, "failed", str(exc)[:MAX_READ_ERROR_CHARS])
            raise
    if origin == "clickup" and provider_item_type == "attachment":
        if kind == KIND_IMAGE and not get_settings().brain_clickup_image_reading_enabled:
            with pool.connection() as conn:
                # An image read earlier keeps its passages and is simply done.
                conn.execute(
                    "UPDATE cmap.source s SET "
                    "read_state = CASE WHEN c.found THEN 'read' ELSE 'skipped' END, "
                    "read_error = CASE WHEN c.found THEN NULL ELSE %s END "
                    "FROM (SELECT EXISTS (SELECT 1 FROM cmap.chunk "
                    "WHERE source_id = %s) AS found) c WHERE s.id = %s",
                    (CLICKUP_IMAGE_DISABLED_REASON, source_id, source_id),
                )
                conn.commit()
            return None
        with pool.connection() as conn:
            conn.execute(
                "SELECT id FROM cmap.source WHERE id = %s FOR NO KEY UPDATE", (source_id,)
            )
            parents = conn.execute(TASK_CONTEXT_SQL, (source_id,)).fetchall()
            if is_routine_design_attachment(row[2] or "", (p[0] for p in parents)):
                skipped = conn.execute(
                    "UPDATE cmap.source SET read_state = 'skipped', read_error = %s "
                    "WHERE id = %s AND NOT EXISTS "
                    "(SELECT 1 FROM cmap.chunk WHERE source_id = %s) RETURNING id",
                    (DESIGN_SKIP_REASON, source_id, source_id),
                ).fetchone()
                conn.commit()
                if skipped is not None:
                    return
    if is_message_source and versions_mod.skip_if_replaced(source_id):
        return None
    set_read_state(source_id, "reading", None)
    turns: list[Turn] | None = None
    # Mail and Teams files are withheld for a credential, wherever it is found.
    is_message_file = origin in ("email", "teams_chat") and is_attachment
    is_checked_file = origin in CHECKED_ORIGINS and is_attachment
    try:
        slot = (
            _clickup_attachment_slots
            if origin == "clickup" and provider_item_type == "attachment"
            else nullcontext()
        )
        with slot, collect_read_notes() as notes:
            data = storage_mod.get_storage().download(storage_path)
            if is_message_source and kind == KIND_TRANSCRIPT:
                # Message threads are packed into full passages (intake plan 1.6).
                if origin == "clickup":
                    data = _cut_passwords_in_file(storage_path, data)
                chunks, turns = read_message_thread(_decode_text(data))
            elif origin == "clickup" and storage_path.endswith(EXTRACTED_PDF_SUFFIX):
                chunks = read_extracted_pdf(_decode_text(data))
            else:
                reader = read_kind(kind, storage_path)
                page_vision = (
                    origin != "clickup" or get_settings().brain_clickup_image_reading_enabled
                )
                with (
                    use_batch(batch) if batch is not None else nullcontext(),
                    screen_pictures(is_message_file),
                ):
                    chunks = read_chunks(
                        reader, data, usage, page_vision=page_vision
                    )
                if not chunks and not page_vision and reader in (KIND_PDF, KIND_ZIP):
                    _record_read_notes(source_id, notes)
                    set_read_state(source_id, "skipped", CLICKUP_IMAGE_DISABLED_REASON)
                    return
            if is_message_file and secret_in_chunks([c.text for c in chunks]):
                # B2/B3: a credential seen only after reading removes the file;
                # nothing reaches chunks or models.
                raise PictureSecretError("the file shows a credential")
            if is_checked_file and kind == KIND_XLSX:
                chunks = held_files.only_chosen_sheets(source_id, chunks)
            if origin == "clickup" and turns is None:
                # Pages, tasks and files: only the value goes, the rest is read.
                texts = clean_passages([c.text for c in chunks])
                chunks = [
                    c if c.text == text else Chunk(c.locator, text, count_tokens(text))
                    for c, text in zip(chunks, texts, strict=True)
                ]
            all_private = False
            if origin == "clickup" and provider_item_type == "doc_page" and chunks:
                kept = business_of_page(None, [c.text for c in chunks])
                if kept is None:
                    raise PrivateTalkError("the money for the private-talk check is spent")
                chunks = [
                    c if c.text == kept[n] else Chunk(c.locator, kept[n], count_tokens(kept[n]))
                    for n, c in enumerate(chunks)
                    if n in kept
                ]
                all_private = not chunks
            checked = None
            if is_checked_file and chunks:
                papers = split_papers((c.text, c.locator) for c in chunks)
                checked = check_new_text(source_id, papers)
                if checked in KEPT and held_files.hold_for_pay(source_id, papers, len(chunks)):
                    record_job_usage(job.get("id"), usage)
                    return
            if checked is not None and checked not in KEPT:
                raise PrivatePaperError(checked)
            _record_read_notes(source_id, notes)
            with pool.connection() as conn:
                old = old_passages(conn, source_id)
            pairs = None
            if not puts_back(old, (c.text for c in chunks)):
                pairs = _store_chunks(source_id, chunks, turns, old)
            if pairs is None:
                unfinished, bare = keep(source_id)
                embed_and_store(bare, usage=usage)
                record_job_usage(job.get("id"), usage)
                if unfinished and frozen:
                    with pool.connection() as conn:
                        kept = conn.execute(
                            "SELECT id::text, text FROM cmap.chunk WHERE source_id = %s "
                            "ORDER BY ordinal LIMIT 1", (source_id,),
                        ).fetchall()
                    if kept:
                        _finish_frozen_read(source_id, origin, kept, error=KEPT_MARKS_ERROR)
                elif unfinished:
                    enqueue_job("classify_extract", {"source_id": source_id})
                else:
                    source_chain_ended(source_id, failed=False)
                return
            if is_checked_file:
                record_check(source_id, checked)
            with pool.connection() as conn:
                resolve_and_store(
                    conn, row[:7], data=data, settings=get_settings(), usage=usage
                )
                conn.commit()
            del data
        if all_private:
            set_read_state(source_id, "skipped", "only private talk")
            record_job_usage(job.get("id"), usage)
            return
        if not pairs:
            # Nothing to extract: never show an empty source as read.
            set_read_state(source_id, "failed", NO_CONTENT_ERROR)
            record_job_usage(job.get("id"), usage)
            source_chain_ended(source_id, failed=True)
            return
        embed_and_store(pairs, usage=usage)
        if frozen:
            _finish_frozen_read(source_id, origin, pairs)
        else:
            _assign_source_functions(source_id)
        # Message-intake sources version deterministically by thread_key.
        if not is_message_source:
            try:
                with get_pool().connection() as conn:
                    versions_mod.detect_similarity(conn, source_id)
                    conn.commit()
            except Exception as exc:  # noqa: BLE001 - marking must never block a read
                logger.warning(
                    "supersession similarity detection failed for %s: %s", source_id, exc
                )
        if frozen:
            record_job_usage(job.get("id"), usage)
            return
        if ingest_tier == "indexed_unextracted":
            with pool.connection() as conn:
                conn.execute(
                    "UPDATE cmap.source SET ingest_tier = 'full' WHERE id = %s",
                    (source_id,),
                )
                conn.commit()
        if ingest_tier == "rag_only":
            # Routine searchable threads skip entity/relation extraction (#607 phase 1),
            # staying embedded and function-tagged for /answer retrieval only.
            set_read_state(source_id, "read", None)
            with get_pool().connection() as conn:
                has_active_fa = conn.execute(
                    "SELECT 1 FROM cmap.job WHERE kind = 'function_assign' "
                    "AND state IN ('queued', 'running') LIMIT 1"
                ).fetchone()
            if not has_active_fa:
                enqueue_job("function_assign", {})
            record_job_usage(job.get("id"), usage)
            return
        # "read" is set only when extraction has finished (relations job).
        set_read_state(source_id, "extracting", None)
    except PictureSecretError:
        with pool.connection() as conn:
            withhold_secret_file(conn, source_id)
            conn.commit()
        return
    except PrivatePaperError as exc:
        with pool.connection() as conn:
            withhold_private_paper(conn, source_id, str(exc))
            conn.commit()
        return
    except Exception as exc:
        set_read_state(source_id, "failed", str(exc)[:MAX_READ_ERROR_CHARS])
        raise
    enqueue_job("classify_extract", {"source_id": source_id})
    record_job_usage(job.get("id"), usage)
