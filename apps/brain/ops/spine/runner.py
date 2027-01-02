"""Sync the Master Spine once, or run it periodically with --interval-seconds.

The service needs OPS_SPINE_DESIGNFLOW_DATABASE_URL and OPS_SPINE_ORACLE_SOURCE_DATABASE_URL
for the read-only source roles. OPS_SPINE_COLDLION_DATABASE_URL defaults to the
DesignFlow source, where ColdLion usually lands. DATABASE_URL is the ops writer.
The collector must supply explicit ClickUp lifecycle evidence to remove a task.
"""

import argparse
import json
import os
import re
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
from psycopg.rows import TupleRow

from ops.db import connect
from ops.spine.project_edges import sync_recorded_edges
from ops.spine.sync_clickup import Change, TaskChange, sync_task_history
from ops.spine.sync_coldlion import sync_order_history
from ops.spine.sync_designflow import sync_live_designflow
from ops.spine.sync_directory_and_rules import (
    Expectation,
    live_stage_expectations,
    reconcile_expectations,
    sync_live_directory,
)

REPOSITORY = "https://api.github.com/repos/popcre/shared-db"
RULE_FOLDER = "docs/business-rules"
RULE_REF = "https://github.com/popcre/shared-db/blob"
DECISION = re.compile(r"<!--\s*kb-decision\s+(\{[^\n]+\})\s*-->")
HEADING = re.compile(r"^#{2,6}\s+(.+)\s*$", re.MULTILINE)
SETTLED = re.compile(r"^\s*(?:\*\*)?(?:Status:\s*(?:\*\*)?\s*)?Settled\b[^\n]*", re.IGNORECASE)


@contextmanager
def read_source(dsn: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Set server-side read-only defaults at startup and share one consistent snapshot."""
    with psycopg.connect(
        dsn, connect_timeout=10,
        options="-c default_transaction_read_only=on -c statement_timeout=30000 -c timezone=UTC",
    ) as source:
        source.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        source.read_only = True
        yield source


def _rule_versions(revision: str, files: Mapping[str, str]) -> Iterator[Expectation]:
    for filename, body in sorted(files.items()):
        locator = f"{RULE_REF}/{revision}/{RULE_FOLDER}/{filename}"
        if filename == "standard-terms.md":
            yield from _standard_terms(locator, body)
            continue
        anchored: set[str] = set()
        for raw in DECISION.findall(body):
            rule = json.loads(raw)
            if rule.get("kind") != "rule" or rule.get("status") != "settled":
                continue
            key = str(rule["id"])
            _, _, anchor = str(rule["source"]).partition("#")
            anchored.add(anchor)
            yield Expectation(
                "business_rule", key, f"{locator}#{anchor}" if anchor else locator,
                payload={field: rule[field] for field in
                         ("status", "authority", "date", "includes", "excludes", "exception_to", "supersedes")
                         if field in rule},
            )
        headings = list(HEADING.finditer(body))
        slugs: dict[str, int] = {}
        for index, heading in enumerate(headings):
            title = heading[1].strip()
            slug = re.sub(r"[^\w\s-]", "", title.casefold()).replace(" ", "-")
            occurrence = slugs.get(slug, 0)
            slugs[slug] = occurrence + 1
            anchor = f"{slug}-{occurrence}" if occurrence else slug
            if anchor in anchored:
                continue
            end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
            passage = re.sub(r"<!--.*?-->", "", body[heading.end():end], flags=re.DOTALL).strip()
            status_line = SETTLED.match(passage)
            if not status_line or re.search(r"\b(proposed|unknown|historical|retired)\b", status_line[0], re.I):
                continue
            yield Expectation(
                "business_rule", f"{filename}#{anchor}", f"{locator}#{anchor}", title,
                payload={"status": "settled", "passage": passage},
            )


def _standard_terms(locator: str, body: str) -> Iterator[Expectation]:
    header: list[str] = []
    seen: set[str] = set()
    for line in body.splitlines():
        if not line.startswith("|"):
            header = []
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not header:
            header = [cell.casefold().removeprefix("standard ") for cell in cells]
            continue
        row = dict(zip(header, cells, strict=False))
        meaning = row.get("meaning", "")
        for name in re.findall(r"\*\*(.+?)\*\*", row.get("term", "")):
            key = name.casefold()
            if meaning and key not in seen:
                seen.add(key)
                yield Expectation(
                    "standard_term", key, locator, name,
                    payload={"definition": meaning, "aliases": row.get("also fine", ""),
                             "avoid": row.get("do not use", ""), "authority": row.get("settled in", "")},
                )


def load_shared_rules() -> list[Expectation]:
    """Read the complete canonical rule library at one immutable revision."""
    with httpx.Client(timeout=15, headers={"Accept": "application/vnd.github+json"}) as client:
        branch = client.get(f"{REPOSITORY}/commits/main")
        branch.raise_for_status()
        revision: str = branch.json()["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("shared-db returned an invalid revision")
        listing = client.get(f"{REPOSITORY}/contents/{RULE_FOLDER}", params={"ref": revision})
        listing.raise_for_status()
        files = {}
        for entry in listing.json():
            name = entry["name"]
            if entry["type"] != "file" or not re.fullmatch(r"[\w.-]+\.md", name):
                continue
            if name in {"README.md", "application-map.md"} or name.startswith("audit-inventory"):
                continue
            response = client.get(
                f"https://raw.githubusercontent.com/popcre/shared-db/{revision}/{RULE_FOLDER}/{name}"
            )
            response.raise_for_status()
            files[name] = response.text
    rows = list(_rule_versions(revision, files))
    if {row.expectation_kind for row in rows} != {"business_rule", "standard_term"}:
        raise ValueError("shared-db snapshot lacks settled rules or standard terms")
    return rows


def read_clickup(source: psycopg.Connection[TupleRow]) -> Iterator[TaskChange]:
    """Read explicit task events, archive observations and dated reply metadata."""
    status_types = {"open", "custom", "done", "closed"}
    for key, task, origin, field, after, at, action, parent, field_id, before_status, after_status in source.execute("""
        SELECT event_key, task_id, kind, field, "after", at, raw->>'event',
               raw #>> '{item,comment,parent}', raw #>> '{item,custom_field,id}',
               lower(CASE jsonb_typeof("before")
                   WHEN 'object' THEN "before"->>'type'
                   WHEN 'string' THEN "before" #>> '{}'
               END),
               lower(CASE jsonb_typeof("after")
                   WHEN 'object' THEN "after"->>'type'
                   WHEN 'string' THEN "after" #>> '{}'
               END)
        FROM cmap.clickup_task_event
        """):
        change: Change
        field = field.casefold()
        if action == "taskDeleted" or field == "taskdeleted":
            change = "deleted"
        elif field == "archived" and type(after) is bool:
            change = "archived" if after else "restored"
        elif field in {"taskarchived", "taskunarchived"}:
            change = "archived" if field == "taskarchived" else "restored"
        elif field in {"comment_reply", "commentreply"} or (action == "taskCommentPosted" and parent and parent != task):
            change = "comment_reply"
        elif field in {"status", "status_now", "done", "closed", "taskstatusupdated"}:
            change = "status"
        elif field in {"custom_field", "customfield"} or field.startswith("date:") or field_id:
            change = "custom_field"
        else:
            continue
        yield TaskChange(
            key, task, at, change, origin, field_id,
            before_status if change == "status" and before_status in status_types else None,
            after_status if change == "status" and after_status in status_types else None,
        )
    for key, task, millis, archived in source.execute("""
        SELECT id::text, thread_key, raw->>'date_updated', raw->'archived'
        FROM cmap.intake_item WHERE origin = 'clickup' AND external_id = 'task:' || thread_key || ':header'
          AND retracted_at IS NULL AND jsonb_typeof(raw->'archived') = 'boolean'
          AND raw->>'date_updated' ~ '^[0-9]{1,14}$'
        """):
        at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(millis))
        yield TaskChange(f"intake:{key}:{millis}:{archived}", task, at,
                         "archived" if archived else "restored", "snapshot")
    for key, task, at in source.execute("""
        SELECT external_id, thread_key, sent_at
        FROM cmap.intake_item WHERE origin = 'clickup' AND retracted_at IS NULL
          AND sent_at IS NOT NULL AND external_id LIKE 'comment:%' AND raw ? 'parent_comment_id'
        """):
        yield TaskChange(f"intake:{key}", task, at, "comment_reply", "collector")


def sync_once(
    target: psycopg.Connection[TupleRow], designflow: psycopg.Connection[TupleRow],
    coldlion: psycopg.Connection[TupleRow], oracle_source: psycopg.Connection[TupleRow],
    rules: Iterable[Expectation], *, clickup: Iterable[TaskChange] | None = None,
) -> dict[str, int]:
    """Publish a complete run atomically. The ClickUp collector may pass dated rows."""
    with target.transaction():
        target.execute("SELECT pg_advisory_xact_lock(hashtext('ops.master_spine_runner'))")
        observed_at = datetime.now(UTC)
        counts = sync_live_designflow(target, designflow, observed_at)
        counts["coldlion_order_history"] = sync_order_history(target, coldlion)
        counts["recorded_edges"] = sync_recorded_edges(target)
        counts["directory_assignments"] = sync_live_directory(target, oracle_source, observed_at)
        counts["expectations"] = reconcile_expectations(
            target, [*live_stage_expectations(designflow), *rules], observed_at,
        )
        counts["clickup_history"] = sync_task_history(target, read_clickup(oracle_source) if clickup is None else clickup)
    return counts


def refresh_spine(target: psycopg.Connection[TupleRow]) -> dict[str, int]:
    """Run the configured source readers against the worker's target."""
    designflow_dsn = os.environ.get("OPS_SPINE_DESIGNFLOW_DATABASE_URL") or os.environ["DFLOW_DIRECTORY_DATABASE_URL"]
    oracle_dsn = os.environ.get("OPS_SPINE_ORACLE_SOURCE_DATABASE_URL") or os.environ["DATABASE_URL"]
    coldlion_dsn = (
        os.environ.get("OPS_SPINE_COLDLION_DATABASE_URL")
        or os.environ.get("ORDER_HISTORY_DATABASE_URL")
        or designflow_dsn
    )
    rules = load_shared_rules()
    with ExitStack() as stack:
        designflow = stack.enter_context(read_source(designflow_dsn))
        coldlion = designflow if coldlion_dsn == designflow_dsn else stack.enter_context(read_source(coldlion_dsn))
        oracle_source = stack.enter_context(read_source(oracle_dsn))
        return sync_once(target, designflow, coldlion, oracle_source, rules)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval-seconds", type=int, default=0, help="0 runs once")
    interval = parser.parse_args().interval_seconds
    if not 0 <= interval <= 1800:
        parser.error("interval must be between 0 and 1800 seconds")
    while True:
        with connect() as target:
            counts = refresh_spine(target)
        print(json.dumps(counts, sort_keys=True), flush=True)
        if interval == 0:
            return
        time.sleep(interval)


if __name__ == "__main__":
    main()
