"""Decide which routine ClickUp design attachments need no process reading."""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

from psycopg import Connection

from brain.config import get_settings
from brain.db import MAIN_LANE, insert_job

DESIGN_SKIP_REASON = "dropped:clickup_design_asset"
CLICKUP_IMAGE_DISABLED_REASON = "skipped:clickup_image_reading_disabled"
# Text taken from a PDF too large to store, one "## Page N" heading per page.
EXTRACTED_PDF_SUFFIX = ".extracted.md"

_DESIGN_NAME = re.compile(
    r"\b(?:tech ?packs?|mock ?ups?|renders?|renderings?|die ?lines?|cut ?lines?|"
    r"art ?works?|production art|mechanicals?|print ready|vector art|"
    r"product photos?|product photography|pack ?shots?|logos?|word ?marks?|"
    r"color ?ways?|colour ?ways?|swatch(?:es)?|"
    r"packaging|hang ?tags?|stickers?|labels?)\b"
)
_PROCESS_NAME = re.compile(
    r"\b(?:sops?|procedures?|work ?flows?|work instructions?|training|checklists?|"
    r"guidelines?|sign ?offs?|approv(?:al|als|ed|e)|reviews?|inspections?|"
    r"requirements?|process(?:es)?|handoffs?|hand ?offs?|decision(?:s)?|minutes|"
    r"instructions?|audit(?:s)?|spec(?:s|ifications?)?)\b|审批|審批"
)
_DESIGN_EXTENSIONS = {".ai", ".psd", ".eps", ".indd", ".cdr", ".ait", ".psb"}
_VISUAL_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".svg"}
_DESIGN_CONTEXT = re.compile(
    r"\b(?:art ?works?|mock ?ups?|renders?|renderings?|die ?lines?|tech ?packs?|"
    r"product photos?|product photography|pack ?shots?)\b"
)
_DESIGN_TASK = re.compile(r"\b(?:product design|graphic design|design production)\b")
_SEPARATORS = re.compile(r"[\W_]+", re.UNICODE)

# A missing title keeps the attachment eligible. A source may have several
# parents, and any process-bearing parent keeps it eligible as well.
_TASK_ID_SQL = """
coalesce(nullif(l.locator->>'task_id', ''),
         CASE WHEN l.parent_type = 'task' THEN l.parent_id END)
"""
TASK_CONTEXT_SQL = f"""
SELECT t.title
FROM cmap.source_parent_link l
LEFT JOIN cmap.intake_thread t
  ON t.origin = 'clickup'
 AND t.thread_key = {_TASK_ID_SQL}
WHERE l.source_id = %s AND l.origin = 'clickup' AND l.retracted_at IS NULL
"""


def _words(value: str) -> str:
    return _SEPARATORS.sub(" ", value.casefold()).strip()


def is_routine_design_attachment(filename: str, task_titles: Iterable[str | None]) -> bool:
    """Skip clear assets only when every linked task context is available."""
    path = PurePosixPath(filename.replace("\\", "/"))
    name = _words(path.stem)
    if _PROCESS_NAME.search(name):
        return False
    suffix = path.suffix.lower()
    named_design = bool(_DESIGN_NAME.search(name))
    if suffix not in _DESIGN_EXTENSIONS and not (
        suffix in _VISUAL_EXTENSIONS and named_design
    ):
        return False
    contexts = [_words(title or "") for title in task_titles]
    if not contexts or any(not title or _PROCESS_NAME.search(title) for title in contexts):
        return False
    return all(
        _DESIGN_CONTEXT.search(title) or (named_design and _DESIGN_TASK.search(title))
        for title in contexts
    )


def queue_unread(conn: Connection, source_id: str) -> bool:
    """Queue a readable ClickUp source that no job has read.

    Two cases never produce a new version to read: a source first stored while
    quarantined and later allowed, and a file skipped while ClickUp image
    reading was off and wanted now that it is on.
    """
    row = conn.execute(
        "SELECT read_state, read_error FROM cmap.source s "
        "WHERE id = %s AND origin = 'clickup' AND retracted_at IS NULL "
        "AND visibility_scope <> 'quarantined' "
        "AND NOT EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id) "
        "FOR NO KEY UPDATE",
        (source_id,),
    ).fetchone()
    if row is None:
        return False
    image_wanted = (
        tuple(row) == ("skipped", CLICKUP_IMAGE_DISABLED_REASON)
        and get_settings().brain_clickup_image_reading_enabled
    )
    if row[0] != "queued" and not image_wanted:
        return False
    if conn.execute(
        "SELECT 1 FROM cmap.job WHERE kind = 'read_source' "
        "AND state IN ('queued', 'running') AND payload->>'source_id' = %s LIMIT 1",
        (str(source_id),),
    ).fetchone():
        return False
    conn.execute(
        "UPDATE cmap.source SET read_state = 'queued', read_error = NULL WHERE id = %s",
        (source_id,),
    )
    insert_job(conn, "read_source", {"source_id": str(source_id)}, lane=MAIN_LANE)
    return True


def reconsider_design_skip(conn: Connection, source_id: str) -> None:
    """Reopen a skipped attachment if its current task context calls for reading."""
    # Serialize with the reader's context check and skip decision.
    row = conn.execute(
        "SELECT original_filename, read_state, read_error FROM cmap.source "
        "WHERE id = %s AND origin = 'clickup' AND provider_item_type = 'attachment' "
        "AND retracted_at IS NULL AND visibility_scope <> 'quarantined' FOR NO KEY UPDATE",
        (source_id,),
    ).fetchone()
    if row is None or row[1:] != ("skipped", DESIGN_SKIP_REASON):
        return
    parents = conn.execute(TASK_CONTEXT_SQL, (source_id,)).fetchall()
    if is_routine_design_attachment(row[0] or "", (parent[0] for parent in parents)):
        return
    conn.execute(
        "UPDATE cmap.source SET read_state = 'queued', read_error = NULL WHERE id = %s",
        (source_id,),
    )
    # The job that made the skip decision may still be recording its completion.
    insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)


def reconsider_task_design_skips(conn: Connection, task_id: str) -> None:
    sources = conn.execute(
        "SELECT DISTINCT l.source_id::text FROM cmap.source_parent_link l "
        f"WHERE l.origin = 'clickup' AND l.retracted_at IS NULL AND {_TASK_ID_SQL} = %s "
        "ORDER BY 1",
        (task_id,),
    ).fetchall()
    for (source_id,) in sources:
        reconsider_design_skip(conn, source_id)
