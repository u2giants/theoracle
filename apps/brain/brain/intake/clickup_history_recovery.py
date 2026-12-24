"""Read-only cohort audit and uncertainty-preserving history recovery (#768 Step 8).

Strict evidentiary boundaries:
- Observed events come only from ClickUp ``activity``, ``history``, or ``webhook``.
- Inferred events (``kind='inferred'``) are kept separate and are NEVER
  promoted into observed history.
- Relative-only timestamps and ambiguous actors are held separately with
  explicit uncertainty metadata rather than guessed or backfilled.
- An event at the creation minute alone never marks the oldest boundary complete.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import httpx

from brain.graph_ms import get_retry
from brain.intake.clickup_path import history_events
from brain.intake.sizing import CLICKUP

OBSERVED_KINDS = frozenset({"activity", "history", "webhook"})


def assess_event_uncertainty(event: dict[str, Any]) -> dict[str, Any]:
    """Annotate one task event with explicit provenance, time & actor certainty."""
    kind = str(event.get("kind") or "inferred")
    provenance = "observed" if kind in OBSERVED_KINDS else "inferred"
    raw = event.get("raw") if isinstance(event.get("raw"), dict) else {}
    at = event.get("at")

    relative_flag = bool(
        event.get("relative_time")
        or raw.get("relative_only")
        or (isinstance(raw.get("date_text"), str) and at is None)
    )
    if relative_flag:
        time_precision = "relative_unanchored"
    elif at is not None:
        time_precision = "exact"
    else:
        time_precision = "unknown"

    actor_ref = event.get("actor_ref")
    actor_entity = event.get("actor_person_entity_id")
    actor_ambiguous = bool(event.get("actor_ambiguous") or raw.get("ambiguous_actor"))
    if actor_ambiguous:
        actor_certainty = "ambiguous"
    elif actor_entity or (isinstance(actor_ref, str) and "@" in actor_ref):
        actor_certainty = "verified"
    else:
        actor_certainty = "unknown"

    held = bool(
        event.get("held") or raw.get("held") or actor_ambiguous or relative_flag
    )
    out = dict(event)
    out["provenance"] = provenance
    out["time_precision"] = time_precision
    out["actor_certainty"] = actor_certainty
    out["held"] = held
    return out


def _stable_event_key(task_id: str, event: dict[str, Any]) -> str:
    if event.get("event_key"):
        return str(event["event_key"])
    payload = [
        task_id,
        str(event.get("kind") or ""),
        str(event.get("field") or ""),
        event.get("before"),
        event.get("after"),
        str(event.get("at") or ""),
    ]
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    return f"{event.get('kind') or 'event'}:{digest[:24]}"


def merge_task_history(
    task_id: str,
    observed: Sequence[dict[str, Any]],
    inferred: Sequence[dict[str, Any]],
    *,
    existing_complete: bool = False,
) -> dict[str, Any]:
    """Combine observed, held, and inferred task events without manufacturing completeness."""
    seen_keys: set[str] = set()
    observed_events: list[dict[str, Any]] = []
    held_events: list[dict[str, Any]] = []
    inferred_events: list[dict[str, Any]] = []
    duplicates_skipped = 0

    for raw_ev in observed:
        kind = str(raw_ev.get("kind") or "")
        if kind not in OBSERVED_KINDS:
            # Never promote an inferred record into observed history.
            ev_copy = dict(raw_ev)
            ev_copy["kind"] = "inferred"
            assessed = assess_event_uncertainty(ev_copy)
            k = _stable_event_key(task_id, assessed)
            if k not in seen_keys:
                seen_keys.add(k)
                inferred_events.append(assessed)
            else:
                duplicates_skipped += 1
            continue

        assessed = assess_event_uncertainty(raw_ev)
        k = _stable_event_key(task_id, assessed)
        if k in seen_keys:
            duplicates_skipped += 1
            continue
        seen_keys.add(k)
        assessed["event_key"] = k
        if assessed["held"]:
            held_events.append(assessed)
        else:
            observed_events.append(assessed)

    for raw_inf in inferred:
        inf_copy = dict(raw_inf)
        inf_copy["kind"] = "inferred"
        assessed = assess_event_uncertainty(inf_copy)
        k = _stable_event_key(task_id, assessed)
        if k in seen_keys:
            duplicates_skipped += 1
            continue
        seen_keys.add(k)
        assessed["event_key"] = k
        inferred_events.append(assessed)

    # An event at the creation minute (or history status log alone) never proves
    # complete history without an observed creation event on the timeline.
    has_observed_creation = any(
        ev.get("kind") == "activity"
        and ev.get("field") == "created"
        and ev.get("time_precision") == "exact"
        and not ev.get("held")
        for ev in observed_events
    )
    has_relative_gap = any(
        ev.get("time_precision") == "relative_unanchored"
        for ev in (*observed_events, *held_events)
    )
    boundary_complete = bool(
        (existing_complete or has_observed_creation) and not has_relative_gap
    )
    gap_reason = (
        None
        if boundary_complete
        else (
            "relative_unanchored_time"
            if has_relative_gap
            else "unverified_oldest_boundary"
        )
    )
    return {
        "task_id": task_id,
        "observed_events": observed_events,
        "inferred_events": inferred_events,
        "held_events": held_events,
        "duplicates_skipped": duplicates_skipped,
        "boundary_complete": boundary_complete,
        "gap_reason": gap_reason,
    }


def audit_incomplete_cohort_readonly(
    ro_conn: Any,
    client: httpx.Client,
    *,
    sample_limit: int | None = None,
) -> dict[str, Any]:
    """Read-only reconciliation of the incomplete ClickUp process capture cohort.

    Checks official ``/task/bulk_time_in_status/task_ids`` across the incomplete
    cohort without modifying ClickUp or production database tables.
    """
    rows = ro_conn.execute(
        "SELECT cap.task_id, COALESCE(cap.suppressed, false), "
        "COALESCE(i.raw->'status'->>'status', '(none)') "
        "FROM cmap.clickup_process_capture cap "
        "LEFT JOIN cmap.intake_item i "
        "  ON i.origin = 'clickup' AND i.external_id = 'task:' || cap.task_id || ':header' "
        "WHERE cap.complete IS NOT TRUE "
        "ORDER BY cap.task_id"
    ).fetchall()

    cohort_total = len(rows)
    suppressed_count = sum(1 for _tid, supp, _st in rows if supp)
    target_rows = rows[:sample_limit] if sample_limit is not None else rows
    task_ids = [str(r[0]) for r in target_rows]
    status_by_tid = {str(r[0]): str(r[2]) for r in target_rows}

    existing_keys_by_tid: dict[str, set[str]] = {tid: set() for tid in task_ids}
    if task_ids:
        for tid, ekey in ro_conn.execute(
            "SELECT task_id, event_key FROM cmap.clickup_task_event "
            "WHERE task_id = ANY(%s)",
            (task_ids,),
        ).fetchall():
            existing_keys_by_tid.setdefault(str(tid), set()).add(str(ekey))

    new_history_events = 0
    tasks_with_new_history = 0
    history_api_errors: Counter[str] = Counter()
    per_task_private: list[dict[str, Any]] = []

    for i in range(0, len(task_ids), 100):
        batch = task_ids[i : i + 100]
        try:
            resp = get_retry(
                client,
                f"{CLICKUP}/task/bulk_time_in_status/task_ids",
                params=[("task_ids", t) for t in batch],
            )
            body = resp.json() or {}
        except httpx.HTTPStatusError as exc:
            history_api_errors[f"http_{exc.response.status_code}"] += 1
            continue

        for tid in batch:
            tbody = body.get(tid) or {}
            evs = list(history_events(tid, tbody))
            new_evs = [
                ev
                for ev in evs
                if ev["event_key"] not in existing_keys_by_tid.get(tid, set())
            ]
            if new_evs:
                tasks_with_new_history += 1
                new_history_events += len(new_evs)
            per_task_private.append(
                {
                    "task_id": tid,
                    "status": status_by_tid.get(tid),
                    "existing_events": len(existing_keys_by_tid.get(tid, set())),
                    "official_history_total": len(evs),
                    "new_official_history": len(new_evs),
                }
            )

    residual_buckets = Counter(status_by_tid.values())
    return {
        "summary": {
            "checked_at": datetime.now(UTC).isoformat(),
            "cohort_total": cohort_total,
            "suppressed_in_cohort": suppressed_count,
            "probed_tasks": len(task_ids),
            "tasks_with_new_official_history": tasks_with_new_history,
            "new_official_history_events": new_history_events,
            # bulk_time_in_status alone lacks the creation minute so boundary remains incomplete.
            "newly_complete_verified": 0,
            "unchanged_incomplete": len(task_ids),
            "history_api_errors": dict(history_api_errors),
            "residual_top_statuses": residual_buckets.most_common(10),
        },
        "private_tasks": per_task_private,
    }


def _uncertainty_raw(event: dict[str, Any], gap_reason: str | None) -> dict[str, Any]:
    raw = dict(event.get("raw") or {}) if isinstance(event.get("raw"), dict) else {}
    raw["recovery"] = {
        "source": "bulk_time_in_status",
        "provenance": event["provenance"],
        "time_precision": event["time_precision"],
        "actor_certainty": event["actor_certainty"],
        "held": event["held"],
        # Status history never shows the creation minute: the oldest boundary
        # stays unverified and the capture row's complete flag is untouched.
        "boundary_complete": False,
        "gap_reason": gap_reason,
    }
    return raw


def writeback_incomplete_page(
    conn: Any,
    client: httpx.Client,
    *,
    after: str | None = None,
    limit: int = 200,
    task_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Persist official status history for one bounded page of the incomplete cohort.

    Idempotent (``ON CONFLICT (event_key) DO NOTHING``). Writes only
    ``cmap.clickup_task_event`` rows of kind ``history``, each carrying its
    uncertainty assessment; never sets ``clickup_process_capture.complete``.
    A failed ClickUp request stops the page: ``failed`` is true and
    ``next_after`` resumes at the batch that was not read.
    """
    from brain.intake.clickup_path import insert_events

    params: dict[str, Any] = {"after": after or "", "limit": limit}
    sql = (
        "SELECT cap.task_id FROM cmap.clickup_process_capture cap "
        "WHERE cap.complete IS NOT TRUE AND NOT COALESCE(cap.suppressed, false) "
        "AND cap.task_id > %(after)s "
    )
    if task_ids is not None:
        sql += "AND cap.task_id = ANY(%(ids)s::text[]) "
        params["ids"] = list(task_ids)
    sql += "ORDER BY cap.task_id LIMIT %(limit)s"
    ids = [str(r[0]) for r in conn.execute(sql, params).fetchall()]

    counts: Counter[str] = Counter()
    gap_reasons: Counter[str] = Counter()
    api_errors: Counter[str] = Counter()
    next_after = ids[-1] if ids and len(ids) == limit else None
    done = len(ids)
    for i in range(0, len(ids), 100):
        batch = ids[i : i + 100]
        try:
            resp = get_retry(
                client,
                f"{CLICKUP}/task/bulk_time_in_status/task_ids",
                params=[("task_ids", t) for t in batch],
            )
            body = resp.json() or {}
        except httpx.HTTPStatusError as exc:
            api_errors[f"http_{exc.response.status_code}"] += 1
            next_after = ids[i - 1] if i else (after or "")
            done = i
            break
        # A task may be withdrawn while ClickUp answers; hold the rest until commit.
        eligible = {
            str(r[0])
            for r in conn.execute(
                "SELECT task_id FROM cmap.clickup_process_capture "
                "WHERE task_id = ANY(%s) AND complete IS NOT TRUE "
                "AND NOT COALESCE(suppressed, false) FOR SHARE",
                (batch,),
            ).fetchall()
        }
        for tid in batch:
            if tid not in eligible:
                counts["withdrawn_during_read"] += 1
                continue
            evs = list(history_events(tid, body.get(tid) or {}))
            merged = merge_task_history(tid, evs, [], existing_complete=False)
            gap = merged["gap_reason"]
            gap_reasons[str(gap)] += 1
            counts["held_events"] += len(merged["held_events"])
            counts["inferred_rejected"] += len(merged["inferred_events"])
            counts["duplicates_skipped"] += merged["duplicates_skipped"]
            to_write = [
                {
                    "event_key": ev["event_key"],
                    "task_id": tid,
                    "kind": ev["kind"],
                    "field": ev.get("field"),
                    "before": ev.get("before"),
                    "after": ev.get("after"),
                    "actor_ref": ev.get("actor_ref"),
                    "at": ev["at"],
                    "raw": _uncertainty_raw(ev, gap),
                }
                for ev in (*merged["observed_events"], *merged["held_events"])
                if ev.get("at") is not None
            ]
            counts["official_events"] += len(to_write)
            written = insert_events(conn, to_write)
            counts["events_written"] += written
            counts["duplicates_skipped"] += len(to_write) - written
            if written:
                counts["tasks_with_new_events"] += 1
            if merged["boundary_complete"]:
                counts["boundary_complete_claimed"] += 1
        conn.commit()
    counts["tasks"] = done
    return {
        "next_after": next_after,
        "failed": bool(api_errors),
        "counts": dict(counts),
        "gap_reasons": dict(gap_reasons),
        "history_api_errors": dict(api_errors),
        "newly_complete_verified": 0,
    }
