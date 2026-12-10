"""Decide which routine ClickUp design attachments need no process reading."""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

DESIGN_SKIP_REASON = "dropped:clickup_design_asset"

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
    r"instructions?|audit(?:s)?)\b"
)
_DESIGN_EXTENSIONS = {".ai", ".psd", ".eps", ".indd", ".cdr", ".ait", ".psb"}
_SEPARATORS = re.compile(r"[\W_]+", re.UNICODE)

# A missing title keeps the attachment eligible. A source may have several
# parents, and any process-bearing parent keeps it eligible as well.
TASK_CONTEXT_SQL = """
SELECT t.title
FROM cmap.source_parent_link l
LEFT JOIN cmap.intake_thread t
  ON t.origin = 'clickup'
 AND t.thread_key = coalesce(
       nullif(l.locator->>'task_id', ''),
       CASE WHEN l.parent_type = 'task' THEN l.parent_id END
     )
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
    named_design = bool(_DESIGN_NAME.search(name))
    if not named_design and path.suffix.lower() not in _DESIGN_EXTENSIONS:
        return False
    contexts = [_words(title or "") for title in task_titles]
    if not contexts or any(not title or _PROCESS_NAME.search(title) for title in contexts):
        return False
    return named_design or all(_DESIGN_NAME.search(title) for title in contexts)
