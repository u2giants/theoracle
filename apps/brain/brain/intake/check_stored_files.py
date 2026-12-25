"""Check the email, chat and ClickUp files already stored for private papers (#2047).

Run inside the brain container:

    python -m brain.intake.check_stored_files --limit 1000            counts only
    python -m brain.intake.check_stored_files --limit 1000 --write    keeps the answers

``--origin clickup`` takes the files of one place only. ``--again tables`` takes instead
the workbooks and ZIPs that an older version of the check kept, ``--again all`` every file.

``--write`` marks a file ``passed`` or ``unreadable`` and closes a private one the
reversible way (``visibility.close_private_paper``). It takes files not checked
yet, so it can stop and go on at any time. Prints counts, never names.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from brain.db import get_pool
from brain.intake import private_papers as papers

THREADS = 4

PENDING_SQL = """
SELECT s.id::text FROM cmap.source s
WHERE s.origin = ANY(%s) AND s.provider_item_type = 'attachment'
AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace' AND {which}
AND EXISTS (SELECT 1 FROM cmap.chunk c WHERE c.source_id = s.id)
ORDER BY s.id LIMIT %s
"""
UNCHECKED = "s.file_check IS NULL"
OLDER = (
    "s.file_check IS NOT NULL AND s.file_check_version IS NOT NULL "
    f"AND s.file_check_version NOT IN ('{papers.VERSION}', '{papers.BY_HAND}')"
)
TABLES = r" AND s.original_filename ~* '\.(xlsx|xls|xlsm|xlsb|csv|ods|zip)$'"
WHICH = {None: UNCHECKED, "all": OLDER, "tables": OLDER + TABLES}


def _check(source_id: str, write: bool) -> str:
    try:
        checked = papers.stored_verdict(source_id)
        if checked is None:
            return "no text"
        if write:
            papers.settle(source_id, checked)
    except Exception as exc:  # noqa: BLE001 - one file must not stop the rest; it stays unchecked
        return f"failed: {type(exc).__name__}"
    return checked


def run(
    limit: int, *, write: bool = False, origin: str | None = None, again: str | None = None
) -> Counter[str]:
    origins = [origin] if origin else list(papers.CHECKED_ORIGINS)
    with get_pool().connection() as conn:
        pending = PENDING_SQL.format(which=WHICH[again])
        rows = conn.execute(pending, (origins, limit)).fetchall()
    with ThreadPoolExecutor(THREADS) as pool:
        return Counter(pool.map(lambda row: _check(row[0], write), rows))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, required=True)
    parser.add_argument("--origin", choices=papers.CHECKED_ORIGINS)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--again", choices=("tables", "all"))
    args = parser.parse_args()
    found = run(args.limit, write=args.write, origin=args.origin, again=args.again)
    for name, count in found.most_common():
        print(f"{count:6} {name}")


if __name__ == "__main__":
    main()
