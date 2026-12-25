"""Object-centric operational event log & coverage ledger (context-layer Step 2.3).

Zero LLM calls. Two producers write ``cmap.process_event`` rows:

* ClickUp header chunks (``clickup_events``): a task-created event at the
  exact ``date_created`` and one status event per observed status change.
  Polling never yields an exact transition time, so a status event carries
  ``occurred_at_lower`` (the last observation of the previous status, or the
  task's creation) and ``occurred_at_upper`` (this observation); its
  ``occurred_at`` is the upper bound and ``attributes.timestamp_semantics``
  says so. No duration is ever derived from polling.
* CSV/XLSX rows matched by a structured mapping's ``event_col_map``
  (``tabular_events``): one timestamped milestone per row, its objects, and
  the directed, qualified object-to-object links the mapping declares.

Every event and link quotes text that is verified to occur in the chunk it
names, and the ``(chunk_id, source_id)`` pair is enforced by a composite
foreign key. A link is written only when its one row independently names both
endpoints. Duplicate delivery is a no-op; corrected evidence updates the row.

Journey reconstruction (``journey``) follows only declared links outward from
one order: order line → its SKU → shipment fulfilling that line. A sample is
attached to a SKU only when a revision ties it to the line's SKU or it is the
SKU's only sample; otherwise it is reported ``unknown``. It never expands from
a SKU, vendor, customer or licensor into another order.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Json

from brain.db import NETWORK_LIMITS
from brain.extract.event_kinds import event_kind

logger = logging.getLogger(__name__)

OBJECT_TYPES = (
    "order",
    "sku",
    "sample",
    "task",
    "licensor_submission",
    "customer",
    "vendor",
    "order_line",
    "shipment",
    "other",
)
# Parties are evidenced participants at a step; journeys never traverse them.
PARTY_TYPES = ("customer", "vendor")
EVENTS_VERSION = "events:v1"
# Two observations further apart than this are not an uninterrupted poll.
POLL_GAP_BOUND = timedelta(days=2)
MAX_OBSERVATIONS = 50
# Phase 9 gate (plan §13): a slice qualifies with >= 30 complete cases and
# >= 14 days of coverage or a reconciled/full export.
GATE_MIN_CASES = 30
GATE_MIN_DAYS = 14
FULL_KINDS = ("full_export", "reconciled_history")


class EventError(ValueError):
    """An event or link would violate the provenance contract."""


# Recompute every case's window from its surviving live events; a case with
# none left leaves the ledger (retraction, mapping deletion).
PRUNE_COVERAGE_SQL = (
    "WITH w AS (SELECT pc.id, min(COALESCE(e.occurred_at_lower, e.occurred_at)) lo, "
    "max(COALESCE(e.occurred_at_upper, e.occurred_at)) hi "
    "FROM cmap.process_coverage pc LEFT JOIN cmap.process_event_object eo "
    "ON eo.qualifier = 'subject' AND eo.scope_key = pc.scope_key AND eo.object_type = pc.object_type "
    "AND eo.object_key = pc.object_key LEFT JOIN cmap.process_event e "
    "ON e.id = eo.event_id AND e.origin = pc.origin AND e.retracted_at IS NULL "
    "GROUP BY pc.id), gone AS (DELETE FROM cmap.process_coverage pc USING w "
    "WHERE pc.id = w.id AND w.lo IS NULL RETURNING pc.id) "
    "UPDATE cmap.process_coverage pc SET observed_from = w.lo, observed_to = w.hi, "
    "updated_at = now() FROM w WHERE pc.id = w.id AND w.lo IS NOT NULL "
    "AND (pc.observed_from, pc.observed_to) IS DISTINCT FROM (w.lo, w.hi)"
)


def prune_coverage(conn: Any) -> None:
    conn.execute(PRUNE_COVERAGE_SQL)


# ------------------------------------------------------------ validation


def validate_event_col_map(spec: dict[str, Any]) -> None:
    """Reject an ``event_col_map`` the mapper cannot apply."""
    if not spec:
        return
    if not isinstance(spec, dict):
        raise EventError("event_col_map must be an object")
    if not str(spec.get("namespace") or "").strip():
        raise EventError(
            "event_col_map.namespace is required (stable across exports; "
            "never a workbook filename)"
        )
    for key in ("activity_col", "timestamp_col"):
        if not str(spec.get(key) or "").strip():
            raise EventError(f"event_col_map.{key} is required")
    object_cols = spec.get("object_cols") or {}
    if not isinstance(object_cols, dict) or not object_cols:
        raise EventError("event_col_map.object_cols must name at least one column")
    for object_type, column in object_cols.items():
        if object_type not in OBJECT_TYPES:
            raise EventError(f"unknown object type {object_type!r}")
        if not isinstance(column, str) or not column.strip():
            raise EventError(
                f"event_col_map.object_cols.{object_type} must name a column"
            )
    links = spec.get("links", [])
    if not isinstance(links, list):
        raise EventError("event_col_map.links must be a list")
    for link in links:
        if not isinstance(link, dict):
            raise EventError("each link must be an object")
        for end in ("from", "to"):
            endpoint = link.get(end)
            if not isinstance(endpoint, str) or endpoint not in object_cols:
                raise EventError(f"link {end} {endpoint!r} has no object column")
        if not str(link.get("qualifier") or "").strip():
            raise EventError("each link needs a qualifier")
        if link["from"] == link["to"]:
            raise EventError("a link must join two different object types")


def _require_pair(conn: Any, chunk_id: str, source_id: str, quote: str) -> None:
    """The quote must occur in the text of exactly this chunk of this source."""
    row = conn.execute(
        "SELECT text FROM cmap.chunk WHERE id = %s AND source_id = %s",
        (chunk_id, source_id),
    ).fetchone()
    if row is None:
        raise EventError("chunk does not belong to the named source")
    if not quote.strip() or quote not in row[0]:
        raise EventError("quote does not occur in the chunk")


def _ensure_object(conn: Any, scope: str, object_type: str, key: str) -> None:
    if object_type not in OBJECT_TYPES:
        raise EventError(f"unknown object type {object_type!r}")
    conn.execute(
        "INSERT INTO cmap.process_object (scope_key, object_type, object_key) "
        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (scope, object_type, key),
    )


def chunk_function_id(conn: Any, chunk_id: str) -> str | None:
    """The chunk's highest-weight function, deterministically (ties by id)."""
    row = conn.execute(
        "SELECT function_id::text FROM cmap.chunk_function WHERE chunk_id = %s "
        "ORDER BY weight DESC, function_id LIMIT 1",
        (chunk_id,),
    ).fetchone()
    return row[0] if row else None


def _unique_entity(conn: Any, entity_type: str, name: str) -> str | None:
    """An entity id only when exactly one entity of the type carries the name."""
    from brain.extract.normalize import normalize_name  # noqa: PLC0415

    norm = normalize_name(name, entity_type)
    if not norm:
        return None
    rows = conn.execute(
        "SELECT DISTINCT entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = %s AND normalized_name = %s LIMIT 2",
        (entity_type, norm),
    ).fetchall()
    return rows[0][0] if len(rows) == 1 else None


# --------------------------------------------------------------- writers


def upsert_event(
    conn: Any,
    *,
    origin: str,
    scope: str,
    external_event_key: str,
    activity: str,
    occurred_at: datetime,
    source_id: str,
    chunk_id: str,
    quote: str,
    objects: list[tuple[str, str, str]],
    lower: datetime | None = None,
    upper: datetime | None = None,
    attributes: dict[str, Any] | None = None,
    function_id: str | None = None,
    actor_person_entity_id: str | None = None,
) -> str:
    """Insert or correct one event; a duplicate delivery changes nothing.

    ``objects`` is ``[(object_type, object_key, qualifier)]`` in ``scope``.
    Returns the event id. Does not commit.
    """
    _require_pair(conn, chunk_id, source_id, quote)
    attrs = dict(attributes or {})
    row = conn.execute(
        "INSERT INTO cmap.process_event (activity, occurred_at, occurred_at_lower, "
        "occurred_at_upper, actor_person_entity_id, function_id, origin, scope_key, "
        "source_id, chunk_id, external_event_key, attributes, quote) "
        "VALUES (%(activity)s, %(at)s, %(lo)s, %(hi)s, %(actor)s, %(fn)s, %(origin)s, "
        "%(scope)s, %(source)s, %(chunk)s, %(key)s, %(attrs)s, %(quote)s) "
        "ON CONFLICT (origin, scope_key, external_event_key) DO UPDATE SET "
        "activity = EXCLUDED.activity, occurred_at = EXCLUDED.occurred_at, "
        "occurred_at_lower = EXCLUDED.occurred_at_lower, "
        "occurred_at_upper = EXCLUDED.occurred_at_upper, "
        "actor_person_entity_id = EXCLUDED.actor_person_entity_id, "
        "function_id = EXCLUDED.function_id, source_id = EXCLUDED.source_id, "
        "chunk_id = EXCLUDED.chunk_id, attributes = EXCLUDED.attributes, "
        "quote = EXCLUDED.quote, retracted_at = NULL, observed_at = now() "
        "WHERE (cmap.process_event.activity, cmap.process_event.occurred_at, "
        "cmap.process_event.occurred_at_lower, cmap.process_event.occurred_at_upper, "
        "cmap.process_event.actor_person_entity_id, cmap.process_event.function_id, "
        "cmap.process_event.source_id, cmap.process_event.chunk_id, "
        "cmap.process_event.attributes, cmap.process_event.quote, "
        "cmap.process_event.retracted_at) IS DISTINCT FROM "
        "(EXCLUDED.activity, EXCLUDED.occurred_at, EXCLUDED.occurred_at_lower, "
        "EXCLUDED.occurred_at_upper, EXCLUDED.actor_person_entity_id, "
        "EXCLUDED.function_id, EXCLUDED.source_id, EXCLUDED.chunk_id, "
        "EXCLUDED.attributes, EXCLUDED.quote, NULL::timestamptz) "
        "RETURNING id::text",
        {
            "activity": activity,
            "at": occurred_at,
            "lo": lower,
            "hi": upper,
            "actor": actor_person_entity_id,
            "fn": function_id,
            "origin": origin,
            "scope": scope,
            "source": source_id,
            "chunk": chunk_id,
            "key": external_event_key,
            "attrs": Json(attrs),
            "quote": quote,
        },
    ).fetchone()
    if row is None:  # unchanged duplicate delivery
        row = conn.execute(
            "SELECT id::text FROM cmap.process_event WHERE origin = %s "
            "AND scope_key = %s AND external_event_key = %s",
            (origin, scope, external_event_key),
        ).fetchone()
    event_id = row[0]
    wanted = {(t, k, q) for t, k, q in objects}
    current = {
        (t, k, q)
        for t, k, q in conn.execute(
            "SELECT object_type, object_key, qualifier FROM cmap.process_event_object "
            "WHERE event_id = %s",
            (event_id,),
        ).fetchall()
    }
    for t, k, q in current - wanted:
        conn.execute(
            "DELETE FROM cmap.process_event_object WHERE event_id = %s "
            "AND object_type = %s AND object_key = %s AND qualifier = %s",
            (event_id, t, k, q),
        )
    for t, k, q in wanted - current:
        _ensure_object(conn, scope, t, k)
        conn.execute(
            "INSERT INTO cmap.process_event_object "
            "(event_id, object_type, scope_key, object_key, qualifier) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (event_id, t, scope, k, q),
        )
    return event_id


def add_object_link(
    conn: Any,
    *,
    scope: str,
    from_type: str,
    from_key: str,
    from_raw: str,
    to_type: str,
    to_key: str,
    to_raw: str,
    qualifier: str,
    source_row_key: str,
    source_id: str,
    chunk_id: str,
    quote: str,
    valid_from: datetime | None = None,
) -> bool:
    """One directed, qualified link supported by one quoted assertion.

    The quote must name both endpoints (``from_raw`` and ``to_raw`` as they
    appear in the source); corroboration from another row or chunk is a
    separate row. Returns True when a new row was written. Does not commit.
    """
    _require_pair(conn, chunk_id, source_id, quote)
    if from_raw not in quote or to_raw not in quote:
        raise EventError("one assertion must name both link endpoints")
    _ensure_object(conn, scope, from_type, from_key)
    _ensure_object(conn, scope, to_type, to_key)
    row = conn.execute(
        "INSERT INTO cmap.process_object_link (from_scope, from_type, from_key, "
        "to_scope, to_type, to_key, qualifier, source_row_key, quote, source_id, "
        "chunk_id, valid_from) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (from_scope, from_type, from_key, to_scope, to_type, to_key, "
        "qualifier, source_row_key, source_id, chunk_id) DO UPDATE SET "
        "quote = EXCLUDED.quote, valid_from = EXCLUDED.valid_from, retracted_at = NULL "
        "WHERE (cmap.process_object_link.quote, cmap.process_object_link.valid_from, "
        "cmap.process_object_link.retracted_at) IS DISTINCT FROM "
        "(EXCLUDED.quote, EXCLUDED.valid_from, NULL::timestamptz) "
        "RETURNING (xmax = 0)",
        (
            scope,
            from_type,
            from_key,
            scope,
            to_type,
            to_key,
            qualifier,
            source_row_key,
            quote,
            source_id,
            chunk_id,
            valid_from,
        ),
    ).fetchone()
    return bool(row and row[0])


def refresh_coverage(
    conn: Any,
    *,
    scope: str,
    object_type: str,
    object_key: str,
    activity_family: str,
    origin: str,
    completeness_kind: str,
    function_id: str | None,
    assumptions: dict[str, Any],
) -> None:
    """Recompute one case's observed window from its live events."""
    row = conn.execute(
        "SELECT min(COALESCE(e.occurred_at_lower, e.occurred_at)), "
        "max(COALESCE(e.occurred_at_upper, e.occurred_at)) "
        "FROM cmap.process_event e JOIN cmap.process_event_object eo ON eo.event_id = e.id "
        "WHERE e.retracted_at IS NULL AND e.origin = %s AND eo.scope_key = %s "
        "AND eo.qualifier = 'subject' AND eo.object_type = %s AND eo.object_key = %s",
        (origin, scope, object_type, object_key),
    ).fetchone()
    if row is None or row[0] is None:
        conn.execute(
            "DELETE FROM cmap.process_coverage WHERE scope_key = %s AND object_type = %s "
            "AND object_key = %s AND activity_family = %s AND origin = %s",
            (scope, object_type, object_key, activity_family, origin),
        )
        return
    _ensure_object(conn, scope, object_type, object_key)
    conn.execute(
        "INSERT INTO cmap.process_coverage (object_type, scope_key, object_key, "
        "activity_family, origin, function_id, observed_from, observed_to, "
        "completeness_kind, assumptions) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (scope_key, object_type, object_key, activity_family, origin) "
        "DO UPDATE SET function_id = COALESCE(EXCLUDED.function_id, "
        "cmap.process_coverage.function_id), observed_from = EXCLUDED.observed_from, "
        "observed_to = EXCLUDED.observed_to, completeness_kind = EXCLUDED.completeness_kind, "
        "assumptions = EXCLUDED.assumptions, updated_at = now()",
        (
            object_type,
            scope,
            object_key,
            activity_family,
            origin,
            function_id,
            row[0],
            row[1],
            completeness_kind,
            Json(assumptions),
        ),
    )


# --------------------------------------------------------------- ClickUp


def _ms(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def clickup_scope(task: dict[str, Any]) -> str:
    """Stable namespace: the ClickUp workspace, else the list, else ClickUp."""
    team = task.get("team_id")
    if team:
        return f"clickup:team:{team}"
    list_id = (task.get("list") or {}).get("id")
    if list_id:
        return f"clickup:list:{list_id}"
    return "clickup"


def _line(text: str, label: str) -> str | None:
    for raw in text.split("\n"):
        stripped = raw.strip()
        if stripped.startswith("ClickUp: "):
            stripped = stripped[len("ClickUp: ") :]
        if stripped.startswith(f"{label}: "):
            return stripped
    return None


def clickup_events(
    conn: Any, source_id: str, chunk_id: str, chunk_text: str
) -> dict[str, Any] | None:
    """Emit the bounded OCEL events of one ClickUp header chunk. Does not commit."""
    thread = conn.execute(
        "SELECT t.thread_key, i.raw, s.created_at FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id "
        "LEFT JOIN cmap.intake_item i ON i.origin = 'clickup' "
        "AND i.external_id = 'task:' || t.thread_key || ':header' "
        "WHERE t.origin = 'clickup' AND t.source_id = %s",
        (source_id,),
    ).fetchone()
    if thread is None:
        return None
    task_id, raw, observed = str(thread[0]), thread[1] or {}, thread[2]
    from brain.intake.retract import lock_intake_source_changes

    lock_intake_source_changes(conn)
    if conn.execute(
        "SELECT 1 FROM cmap.clickup_process_capture WHERE task_id = %s "
        "AND (source_id IS NOT NULL OR suppressed)",
        (task_id,),
    ).fetchone():
        return None
    name_line = _line(chunk_text, "Task name")
    status_line = _line(chunk_text, "Status")
    if name_line is None or status_line is None:
        return None
    status = status_line[len("Status: ") :].strip()
    scope = clickup_scope(raw)
    function_id = chunk_function_id(conn, chunk_id)
    created = _ms(raw.get("date_created"))
    objects = [("task", task_id, "subject")]
    written = 0
    if created is not None:
        upsert_event(
            conn,
            origin="clickup",
            scope=scope,
            external_event_key=f"task:{task_id}:created",
            activity="Task created",
            occurred_at=created,
            source_id=source_id,
            chunk_id=chunk_id,
            quote=name_line,
            objects=objects,
            attributes={"timestamp_semantics": "exact", "field": "date_created"},
            function_id=function_id,
        )
        written += 1
    cov = conn.execute(
        "SELECT assumptions FROM cmap.process_coverage WHERE scope_key = %s "
        "AND object_type = 'task' AND object_key = %s AND activity_family = 'status' "
        "AND origin = 'clickup'",
        (scope, task_id),
    ).fetchone()
    prior = (cov[0] if cov else None) or {}
    observations = [
        o for o in prior.get("observations") or [] if o.get("source_id") != source_id
    ]
    last = observations[-1] if observations else None
    if last is None or last.get("status") != status:
        lower = datetime.fromisoformat(last["at"]) if last else created
        if lower is not None and lower > observed:
            lower = observed
        upsert_event(
            conn,
            origin="clickup",
            scope=scope,
            external_event_key=f"task:{task_id}:status:{status}:src:{source_id}",
            activity=f"Status: {status}",
            occurred_at=observed,
            lower=lower,
            upper=observed,
            source_id=source_id,
            chunk_id=chunk_id,
            quote=status_line,
            objects=objects,
            attributes={
                "status": status,
                "previous_status": last.get("status") if last else None,
                "timestamp_semantics": "poll_bounded",
            },
            function_id=function_id,
        )
        written += 1
    observations.append(
        {"at": observed.isoformat(), "status": status, "source_id": source_id}
    )
    observations = observations[-MAX_OBSERVATIONS:]
    gaps = [
        datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])
        for a, b in zip(observations, observations[1:], strict=False)
    ]
    uninterrupted = bool(gaps) and max(gaps) <= POLL_GAP_BOUND
    assumptions = {
        "event_log_assumptions": {
            "version": EVENTS_VERSION,
            "preprocessing_window": "observations of this task's header turn",
            "id_normalization": "ClickUp task id, scoped by workspace or list id",
            "timestamp_semantics": (
                "status changes are bounded by consecutive observations; "
                "no exact transition time or duration is derived from polling"
            ),
            "poll_gap_bound_hours": POLL_GAP_BOUND.total_seconds() / 3600,
            "time_in_status": "not collected",
            "mapped_object_keys": "task only; no order/SKU/sample field mapped",
        },
        "observations": observations,
    }
    refresh_coverage(
        conn,
        scope=scope,
        object_type="task",
        object_key=task_id,
        activity_family="status",
        origin="clickup",
        completeness_kind="prospective_poll" if uninterrupted else "partial_snapshot",
        function_id=function_id,
        assumptions=assumptions,
    )
    return {"events": written}


# -------------------------------------------------------------- CSV/XLSX


def _parse_ts(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    for candidate in (text, text.replace("Z", "+00:00")):
        try:
            ts = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    for fmt in ("%m/%d/%Y", "%m/%d/%Y %H:%M", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def object_keys(spec: dict[str, Any], values: dict[str, str]) -> dict[str, str]:
    """Stable, collision-free keys for the row's objects.

    An order line's number is only unique inside its order, so its key is
    prefixed with the order key; a SKU with a mapped revision is keyed per
    revision, so two revisions of one SKU are different objects.
    """
    cols: dict[str, str] = spec.get("object_cols") or {}
    keys = {t: values.get(c, "").strip() for t, c in cols.items()}
    keys = {t: k for t, k in keys.items() if k}
    if "order_line" in keys and keys.get("order"):
        keys["order_line"] = f"{keys['order']}#{keys['order_line']}"
    revision_col = spec.get("revision_col")
    revision = values.get(revision_col, "").strip() if revision_col else ""
    if revision and "sku" in keys:
        keys["sku"] = f"{keys['sku']}@rev:{revision}"
    return keys


def clear_mapping_rows(conn: Any, chunk_id: str, mapping_name: str) -> int:
    """Remove one mapping's events and links and return the number of events deleted."""
    conn.execute(
        "DELETE FROM cmap.process_object_link WHERE chunk_id = %s "
        "AND starts_with(source_row_key, %s)",
        (chunk_id, f"{mapping_name}:"),
    )
    return conn.execute(
        "DELETE FROM cmap.process_event WHERE chunk_id = %s AND origin = 'csv_export' "
        "AND attributes->>'mapping' = %s",
        (chunk_id, mapping_name),
    ).rowcount


def tabular_events(
    conn: Any,
    mapping: dict[str, Any],
    source_id: str,
    chunk_id: str,
    rows: list[tuple[str, dict[str, str]]],
) -> dict[str, Any]:
    """Milestone events and object links for mapped rows. Does not commit.

    ``rows`` is ``[(exact row line, {column: cell})]``. Rows lacking an
    activity or a parseable timestamp are returned as errors, not guessed.
    """
    spec: dict[str, Any] = mapping.get("event_col_map") or {}
    counts: dict[str, Any] = {"events": 0, "links": 0, "errors": []}
    if not spec:
        return counts
    scope = str(spec["namespace"]).strip()
    name = mapping["name"]
    function_id = mapping.get("function_id") or chunk_function_id(conn, chunk_id)
    family = str(spec.get("activity_family") or "milestone")
    touched: set[tuple[str, str]] = set()
    for line, values in rows:
        activity = values.get(spec["activity_col"], "").strip()
        when = _parse_ts(values.get(spec["timestamp_col"], ""))
        keys = object_keys(spec, values)
        if not activity or when is None or not keys:
            counts["errors"].append(
                {
                    "mapping": name,
                    "chunk_id": chunk_id,
                    "row": line[:500],
                    "reason": "event row needs an activity, a timestamp and an object key",
                }
            )
            continue
        row_key_col = spec.get("row_key_col")
        row_key = values.get(row_key_col, "").strip() if row_key_col else ""
        if not row_key:
            row_key = activity + "|" + "|".join(f"{t}={keys[t]}" for t in sorted(keys))
        actor_col = spec.get("actor_col")
        actor = values.get(actor_col, "").strip() if actor_col else ""
        upsert_event(
            conn,
            origin="csv_export",
            scope=scope,
            external_event_key=f"{name}:{row_key}",
            activity=activity,
            occurred_at=when,
            source_id=source_id,
            chunk_id=chunk_id,
            quote=line,
            objects=[(t, k, "subject") for t, k in sorted(keys.items())],
            attributes={"mapping": name, "timestamp_semantics": "exact"},
            function_id=function_id,
            actor_person_entity_id=_unique_entity(conn, "Person", actor)
            if actor
            else None,
        )
        counts["events"] += 1
        touched.update(keys.items())
        raw = {
            t: values.get(c, "").strip()
            for t, c in (spec.get("object_cols") or {}).items()
        }
        for link in spec.get("links") or []:
            frm, to = link["from"], link["to"]
            if frm not in keys or to not in keys:
                continue
            if add_object_link(
                conn,
                scope=scope,
                from_type=frm,
                from_key=keys[frm],
                from_raw=raw[frm],
                to_type=to,
                to_key=keys[to],
                to_raw=raw[to],
                qualifier=str(link["qualifier"]),
                source_row_key=f"{name}:{row_key}",
                source_id=source_id,
                chunk_id=chunk_id,
                quote=line,
                valid_from=when,
            ):
                counts["links"] += 1
    assumptions = {
        "event_log_assumptions": {
            "version": EVENTS_VERSION,
            "mapping": name,
            "preprocessing_window": "every row of the mapped export",
            "id_normalization": (
                "cell values trimmed; order lines keyed within their order; "
                "SKUs keyed per revision when a revision column is mapped"
            ),
            "timestamp_semantics": "exact timestamps from the export",
        }
    }
    for object_type, key in sorted(touched):
        refresh_coverage(
            conn,
            scope=scope,
            object_type=object_type,
            object_key=key,
            activity_family=family,
            origin="csv_export",
            completeness_kind="full_export",
            function_id=function_id,
            assumptions=assumptions,
        )
    return counts


# --------------------------------------------------------- journey / OCEL

_LIVE_LINK = (
    "l.retracted_at IS NULL AND NOT EXISTS (SELECT 1 FROM cmap.source s "
    "WHERE s.id = l.source_id AND s.retracted_at IS NOT NULL)"
)


def _links(conn: Any, where: str, params: tuple) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT l.from_type, l.from_key, l.to_type, l.to_key, l.qualifier, "
        "l.source_id::text, l.chunk_id::text, l.quote FROM cmap.process_object_link l "
        f"WHERE {_LIVE_LINK} AND {where} ORDER BY l.from_key, l.to_key, l.source_row_key",
        params,
    )
    names = [d.name for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def journey(conn: Any, scope: str, order_key: str) -> dict[str, Any]:
    """One order's journey with per-edge evidence; never crosses into other orders."""
    lines = _links(
        conn,
        "l.from_scope = %s AND l.from_type = 'order_line' AND l.to_type = 'order' "
        "AND l.to_key = %s",
        (scope, order_key),
    )
    out: dict[str, Any] = {"order": order_key, "lines": []}
    for line_key in dict.fromkeys(row["from_key"] for row in lines):
        evidence = [r for r in lines if r["from_key"] == line_key]
        skus = _links(
            conn,
            "l.from_scope = %s AND l.from_type = 'order_line' AND l.from_key = %s "
            "AND l.to_type = 'sku'",
            (scope, line_key),
        )
        shipments = _links(
            conn,
            "l.from_scope = %s AND l.from_type = 'shipment' AND l.to_type = 'order_line' "
            "AND l.to_key = %s",
            (scope, line_key),
        )
        parties = _links(
            conn,
            "l.from_scope = %s AND ((l.from_type IN ('order_line','order') "
            "AND l.from_key IN (%s, %s) AND l.to_type = ANY(%s)) OR "
            "(l.to_type IN ('order_line','order') AND l.to_key IN (%s, %s) "
            "AND l.from_type = ANY(%s)))",
            (
                scope,
                line_key,
                order_key,
                list(PARTY_TYPES),
                line_key,
                order_key,
                list(PARTY_TYPES),
            ),
        )
        sku_items = []
        for sku_key in dict.fromkeys(r["to_key"] for r in skus):
            samples = _links(
                conn,
                "l.from_scope = %s AND l.from_type IN ('sample','licensor_submission') "
                "AND l.to_type = 'sku' AND l.to_key = %s",
                (scope, sku_key),
            )
            keys_by_type: dict[str, set[str]] = {}
            for row in samples:
                keys_by_type.setdefault(row["from_type"], set()).add(row["from_key"])
            tied = "@rev:" in sku_key or all(
                len(keys) <= 1 for keys in keys_by_type.values()
            )
            sku_items.append(
                {
                    "sku": sku_key,
                    "evidence": [r for r in skus if r["to_key"] == sku_key],
                    "artifacts": samples if tied else "unknown",
                }
            )
        out["lines"].append(
            {
                "order_line": line_key,
                "evidence": evidence,
                "skus": sku_items,
                "shipments": shipments,
                "parties": parties,
            }
        )
    return out


def _oid(scope: str, object_type: str, key: str) -> str:
    return f"{scope}|{object_type}|{key}"


def export_ocel(conn: Any, scope: str | None = None) -> dict[str, Any]:
    """A versioned OCEL 2.0 (JSON) snapshot of live events and object links."""
    scope_sql = "" if scope is None else " AND e.scope_key = %(scope)s"
    params = {"scope": scope}
    events = conn.execute(
        "SELECT e.id::text, e.activity, e.occurred_at, e.occurred_at_lower, "
        "e.occurred_at_upper, e.attributes, e.origin, e.scope_key, "
        "COALESCE(jsonb_agg(jsonb_build_array(eo.object_type, eo.object_key, eo.qualifier) "
        "ORDER BY eo.object_type, eo.object_key, eo.qualifier) "
        "FILTER (WHERE eo.event_id IS NOT NULL), '[]'::jsonb) "
        "FROM cmap.process_event e "
        "JOIN cmap.source s ON s.id = e.source_id AND s.retracted_at IS NULL "
        "LEFT JOIN cmap.process_event_object eo ON eo.event_id = e.id "
        f"WHERE e.retracted_at IS NULL{scope_sql} "
        "GROUP BY e.id ORDER BY e.occurred_at, e.external_event_key",
        params,
    ).fetchall()
    link_scope = "" if scope is None else " AND l.from_scope = %(scope)s"
    links = conn.execute(
        "SELECT DISTINCT l.from_scope, l.from_type, l.from_key, l.to_scope, l.to_type, "
        f"l.to_key, l.qualifier FROM cmap.process_object_link l WHERE {_LIVE_LINK}"
        f"{link_scope} ORDER BY 1, 2, 3, 4, 5, 6, 7",
        params,
    ).fetchall()
    objects: dict[str, dict[str, Any]] = {}

    def obj(s: str, t: str, k: str) -> dict[str, Any]:
        oid = _oid(s, t, k)
        return objects.setdefault(
            oid,
            {
                "id": oid,
                "type": t,
                "attributes": [
                    {"name": "key", "value": k, "time": "1970-01-01T00:00:00Z"}
                ],
                "relationships": [],
            },
        )

    ocel_events = []
    for eid, activity, at, lo, hi, attrs, origin, s, rels in events:
        attributes = [
            {"name": "origin", "value": origin},
            {"name": "kind", "value": event_kind(activity)},
        ]
        if lo is not None:
            attributes.append({"name": "occurred_at_lower", "value": lo.isoformat()})
        if hi is not None:
            attributes.append({"name": "occurred_at_upper", "value": hi.isoformat()})
        semantics = (attrs or {}).get("timestamp_semantics")
        if semantics:
            attributes.append({"name": "timestamp_semantics", "value": semantics})
        relationships = []
        for t, k, q in rels:
            obj(s, t, k)
            relationships.append({"objectId": _oid(s, t, k), "qualifier": q})
        ocel_events.append(
            {
                "id": eid,
                "type": activity,
                "time": at.isoformat(),
                "attributes": attributes,
                "relationships": relationships,
            }
        )
    for fs, ft, fk, ts, tt, tk, q in links:
        obj(ts, tt, tk)
        obj(fs, ft, fk)["relationships"].append(
            {"objectId": _oid(ts, tt, tk), "qualifier": q}
        )
    doc = {
        "objectTypes": [
            {"name": t, "attributes": [{"name": "key", "type": "string"}]}
            for t in sorted({o["type"] for o in objects.values()})
        ],
        "eventTypes": [
            {
                "name": a,
                "attributes": [
                    {"name": "origin", "type": "string"},
                    {"name": "kind", "type": "string"},
                    {"name": "occurred_at_lower", "type": "time"},
                    {"name": "occurred_at_upper", "type": "time"},
                    {"name": "timestamp_semantics", "type": "string"},
                ],
            }
            for a in sorted({e["type"] for e in ocel_events})
        ],
        "objects": [objects[k] for k in sorted(objects)],
        "events": ocel_events,
    }
    return doc


def ocel_version(doc: dict[str, Any]) -> str:
    """Content hash of an OCEL snapshot (test helper): changes whenever any event or link does."""
    return hashlib.sha256(
        json.dumps(doc, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


def ocel_sets(doc: dict[str, Any]) -> dict[str, set]:
    """Re-import an OCEL document into comparable sets (test helper)."""
    return {
        "event_links": {
            (e["type"], e["time"], r["objectId"], r["qualifier"])
            for e in doc["events"]
            for r in e["relationships"]
        },
        "object_links": {
            (o["id"], r["objectId"], r["qualifier"])
            for o in doc["objects"]
            for r in o["relationships"]
        },
    }


# --------------------------------------------------------------- ledger


def coverage_ledger(conn: Any) -> list[dict[str, Any]]:
    """Per (object_type, function) slice: complete cases versus the Phase 9 gate.

    A case is complete when its coverage is not a partial snapshot and at least
    two live events bound it. Aggregate counts only.
    """
    rows = conn.execute(
        "WITH cases AS ("
        "  SELECT pc.object_type, pc.function_id, pc.scope_key, pc.object_key, "
        "  pc.completeness_kind, pc.observed_from, pc.observed_to, "
        "  (SELECT count(DISTINCT e.id) FROM cmap.process_event_object eo "
        "   JOIN cmap.process_event e ON e.id = eo.event_id AND e.retracted_at IS NULL "
        "   AND e.origin = pc.origin WHERE eo.qualifier = 'subject' AND eo.scope_key = pc.scope_key "
        "   AND eo.object_type = pc.object_type AND eo.object_key = pc.object_key) AS events "
        "  FROM cmap.process_coverage pc"
        ") SELECT c.object_type, c.function_id::text, f.name, count(*), "
        "count(*) FILTER (WHERE c.completeness_kind <> 'partial_snapshot' AND c.events >= 2), "
        "bool_or(c.completeness_kind = ANY(%s)), "
        "EXTRACT(EPOCH FROM max(c.observed_to) - min(c.observed_from)) / 86400.0 "
        "FROM cases c LEFT JOIN cmap.function f ON f.id = c.function_id "
        "GROUP BY 1, 2, 3 ORDER BY 1, 3",
        (list(FULL_KINDS),),
    ).fetchall()
    out = []
    for object_type, function_id, function, cases, complete, full, days in rows:
        days = float(days or 0)
        out.append(
            {
                "object_type": object_type,
                "function_id": function_id,
                "function": function,
                "cases": int(cases),
                "complete_cases": int(complete),
                "span_days": round(days, 1),
                "has_full_export": bool(full),
                "qualifies": complete >= GATE_MIN_CASES
                and (days >= GATE_MIN_DAYS or bool(full)),
            }
        )
    return out


def _main() -> None:
    import argparse  # noqa: PLC0415

    import psycopg  # noqa: PLC0415

    from brain.config import get_settings  # noqa: PLC0415

    ap = argparse.ArgumentParser(description="Step 2.3 coverage ledger (counts only)")
    ap.add_argument("command", choices=["ledger"])
    ap.parse_args()
    with psycopg.connect(get_settings().database_url, **NETWORK_LIMITS) as conn:
        print(json.dumps(coverage_ledger(conn), indent=2))


if __name__ == "__main__":
    _main()
