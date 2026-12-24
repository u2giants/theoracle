"""Project verified ClickUp observations into the Company Map without LLM calls."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from threading import Lock
from time import monotonic
from typing import Any
from unicodedata import normalize
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

import httpx
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from brain.db import get_pool, lock_entity_writes
from brain.directory_sync import (
    LEGACY_ALIAS_DOMAINS,
    PRIMARY_EMAIL_DOMAIN,
    _upsert_directory_entity,
)
from brain.extract.events import clickup_scope
from brain.extract.normalize import normalize_name
from brain.intake.clickup_path import ms
from brain.intake.retract import lock_intake_source_changes
from brain.intake.sizing import CLICKUP

PROJECTION = "clickup_activity_v1"
SOURCE_ORIGIN = "clickup_activity"
EMPLOYEE_ALIAS_SOURCE = "directory_employee_identity"
GENERIC_ACTOR_LABELS = {
    "you",
    "system",
    "unknown",
    "n/a",
    "deleted user",
    "automations",
}
BATCH_SIZE = 200
FIELDS = {"created", "status", "list", "assignee", "parent"}
STAGES = {"open": "Open", "custom": "Active", "done": "Done", "closed": "Closed"}

# #768 gap 3: ClickUp status names on the product-development lists, mapped to
# the idea-to-customer journey stage they belong to. Status names are the
# workspace's own (abbreviated) words; generic names such as "complete" or
# "in progress" say nothing about the product and stay unmapped. Statuses on
# lists that are not about products (software sprints, admin, freelancer
# inboxes) are never mapped, whatever their name.
JOURNEY_STAGE_NAMES = (
    "Design",
    "Licensing approval",
    "Sampling",
    "Production",
    "Shipping",
    "Customer",
)
_JOURNEY_STATUS_GROUPS: dict[str, tuple[str, ...]] = {
    "Design": (
        "idea",
        "ideas",
        "idea new prod form",
        "new prod frmt idea",
        "idea adopted",
        "idea adoptd",
        "idea notes",
        "buyers insight",
        "licensor insight",
        "licensorinsight",
        "expansion notes",
        "store shopping",
        "dsn in work",
        "dsn int apprv",
        "design in prog",
        "design brief",
        "design complete",
        "design done",
        "design - done",
        "design -done",
        "prod creation",
        "int apprvd/selections made",
        "int apprvd",
        "sku created",
        "tech packing",
        "tech pack review",
        "factory files",
        "michele appr",
        "michele approval",
        "mishel approval",
        "albert approv",
    ),
    "Licensing approval": (
        "ready to submit",
        "concp subm",
        "concp apprv",
        "concp apprv comments",
        "needs revision",
        "revisions",
        "lsheet ready to submit",
        "lsheet subm",
        "lsheet submited",
        "lsheet apprv",
        "licensor approv",
        "licensor pr request",
        "prepro apprvd",
    ),
    "Sampling": (
        "smpl req",
        "sales asks smpl",
        "smpl recvd",
        "smpl recv",
        "smpl sent lic",
        "smpl revision",
        "smpl shipd",
        "smpl apprvd",
        "sampling",
        "creating rfq",
        "rfq lines",
        "task list rfq",
        "asking factories",
        "sourcing getting details",
        "conversation with factory",
        "waiting for factory",
        "factory cannot",
        "costing sheet elaboration",
        "costing sheet approval",
    ),
    "Production": ("prod apprv", "prod apprvd", "send out art for po", "pps audit"),
    "Shipping": (),
    "Customer": (
        "with buyer for approval",
        "buyer approv",
        "buyer approval",
        "price req/buyer aprroving",
        "check with sales",
        "fwd sales",
        "sales approved",
        "approved for future orders",
        "customer project",
        "cust proj completed",
    ),
}
JOURNEY_STAGES: dict[str, str] = {
    status: stage
    for stage, statuses in _JOURNEY_STATUS_GROUPS.items()
    for status in statuses
}
NON_PRODUCT_LISTS = frozenset(
    {
        "sprint 1",
        "sprint 2",
        "sprint 3",
        "freelancers generic",
        "freelancers licensed",
        "licensing administration tasks",
        "general presentations",
        "list",
        "nathalie - tasks",
        "carlos",
    }
)


def journey_stage(status: str | None, list_name: str | None) -> str | None:
    """The journey stage a ClickUp status name belongs to, or None."""
    if not status:
        return None
    if list_name and list_name.strip().casefold() in NON_PRODUCT_LISTS:
        return None
    return JOURNEY_STAGES.get(" ".join(status.split()).casefold())


WEBHOOK_FIELDS = {
    "taskCreated": "created",
    "taskMoved": "list",
    "taskStatusUpdated": "status",
    "taskAssigneeUpdated": "assignee",
}


class ActorRosterUnavailable(RuntimeError):
    """A bounded refresh cannot clear actors without a complete provider roster."""


@dataclass
class Catalog:
    names: dict[tuple[str, str], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    boards: dict[str, dict] = field(default_factory=dict)
    stages: dict[tuple[str, str], str] = field(default_factory=dict)
    aliases: dict[tuple[str, str], str] = field(default_factory=dict)
    actor_emails: dict[tuple[str, str], str] = field(default_factory=dict)
    verified_workspaces: set[str] = field(default_factory=set)
    direct_people: dict[str, str] = field(default_factory=dict)
    people: dict[tuple[str, str], tuple[str, str | None, datetime | None]] = field(
        default_factory=dict
    )


def _ref(value: Any) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None


def _name(value: Any, key: str) -> str | None:
    return _ref(value.get(key)) if isinstance(value, dict) else _ref(value)


def _event_field(row: dict) -> str | None:
    raw_field = row["field"]
    event = (row["raw"] or {}).get("event")
    # A documented task-created envelope is not evidence that every field in
    # its history items changed. Only use it as a creation observation.
    if row["kind"] == "webhook" and event == "taskCreated":
        return "created"
    if raw_field in FIELDS:
        return raw_field
    return WEBHOOK_FIELDS.get(raw_field)


def _event_identity(row: dict) -> str | None:
    raw = row["raw"] or {}
    if row["kind"] == "webhook":
        return _ref((raw.get("item") or {}).get("id"))
    if row["kind"] == "activity":
        return _ref(raw.get("id"))
    return None


def canonical_events(rows: list[dict], header: dict) -> tuple[list[dict], Counter]:
    """Prefer activity and merge webhook receipts only on source task + item ID."""
    counts: Counter = Counter()
    observed: dict[tuple[str, str], dict] = {}
    creation: list[dict] = []
    activity_times = [row["at"] for row in rows if row["kind"] == "activity"]
    historical_minute = (
        max(activity_times).replace(second=0, microsecond=0) if activity_times else None
    )
    for row in sorted(rows, key=lambda r: (r["kind"] != "activity", r["event_key"])):
        kind = row["kind"]
        field_name = _event_field(row)
        if (
            field_name is None
            or kind == "history"
            or (kind == "inferred" and field_name != "created")
        ):
            counts["supporting_rows"] += 1
            continue
        identity = _event_identity(row)
        raw_item = (row["raw"] or {}).get("item") or {}
        receipt_only = kind == "webhook" and ms(raw_item.get("date")) is None
        if receipt_only:
            counts["raw_receipt_time_webhooks"] += 1
        if kind == "webhook" and identity is None:
            # Unkeyed ClickUp deliveries can be indistinguishable retries.
            counts["unidentified_webhooks"] += 1
            continue
        key = ("source", identity) if identity else ("row", row["event_key"])
        event = {
            **row,
            "field": field_name,
            "timestamp_semantics": (
                "receipt_time"
                if receipt_only
                else "observed_minute"
                if kind == "activity" and identity is None
                else "exact"
            ),
            "external_event_key": (
                f"clickup:source:{identity}" if identity else row["event_key"]
            ),
        }
        if key in observed:
            prior = observed[key]
            if prior["field"] != field_name:
                counts["conflicting_source_ids"] += 1
            elif (prior["kind"], kind) == ("activity", "webhook"):
                counts["matched_webhooks"] += 1
            continue
        if (
            kind == "webhook"
            and field_name != "created"
            and historical_minute
            and row["at"].replace(second=0, microsecond=0) <= historical_minute
        ):
            counts["overlapping_webhook_support"] += 1
            continue
        observed[key] = event
    events = []
    for row in observed.values():
        (creation if row["field"] == "created" else events).append(row)
    if creation:
        first = min(
            creation,
            key=lambda row: (
                row["timestamp_semantics"] == "receipt_time",
                {"activity": 0, "webhook": 1, "inferred": 2}[row["kind"]],
                row["at"],
                row["event_key"],
            ),
        )
        events.append({**first, "external_event_key": "created"})
    elif (at := ms(header.get("date_created"))) is not None:
        events.append(
            {
                "kind": "inferred",
                "field": "created",
                "at": at,
                "before": None,
                "after": None,
                "actor_ref": None,
                "timestamp_semantics": "exact",
                "external_event_key": "created",
            }
        )
    return sorted(
        events, key=lambda row: (row["at"], row["external_event_key"])
    ), counts


def _list_id(value: Any, team: str, catalog: Catalog) -> str | None:
    if isinstance(value, dict):
        return _ref(value.get("id"))
    raw = _ref(value)
    if not raw:
        return None
    if raw in catalog.boards:
        return raw
    candidates = catalog.names.get((team, raw.casefold()), set())
    return next(iter(candidates)) if len(candidates) == 1 else None


def _move(event: dict, team: str, catalog: Catalog) -> tuple[str | None, str | None]:
    return tuple(_list_id(event[side], team, catalog) for side in ("before", "after"))


def _list_timeline(
    events: list[dict], raw: dict, team: str, catalog: Catalog, complete: bool
) -> dict[str, str | None]:
    """Resolve list at an event from affirmative move evidence and complete spans."""
    moves = [event for event in events if event["field"] == "list"]
    anchor = _list_id(raw.get("list"), team, catalog)
    current = _move(moves[0], team, catalog)[0] if complete and moves else None
    anchor_at = ms(raw.get("date_updated"))
    if complete and not moves and events and anchor_at is not None:
        if events[0]["at"] <= anchor_at < events[-1]["at"] + timedelta(minutes=1):
            current = anchor
    counts = Counter(event["at"] for event in events)
    out = {}
    for event in events:
        key = event["external_event_key"]
        at = event["at"]
        if event["field"] == "list":
            before, after = _move(event, team, catalog)
            if event["timestamp_semantics"] == "receipt_time" or counts[at] > 1:
                current = None
            else:
                current = (
                    after if not current or not before or before == current else None
                )
            out[key] = after
        else:
            out[key] = current if complete and counts[at] == 1 else None
    return out


def _actor_label(value: Any) -> str | None:
    raw = _ref(value)
    label = " ".join(normalize("NFC", raw).casefold().split()) if raw else ""
    base = label.removesuffix(" (deactivated)")
    if _is_clickbot(base) or base in GENERIC_ACTOR_LABELS or len(base) < 3:
        return None
    return label


def _is_clickbot(label: str) -> bool:
    return label.startswith("clickbot") and (
        len(label) == len("clickbot") or not label[8].isalnum()
    )


def _actor_email(value: Any) -> str | None:
    raw = _ref(value)
    if not raw or any(ch.isspace() for ch in raw) or raw.count("@") != 1:
        return None
    local, domain = raw.split("@")
    return raw.lower() if local and domain else None


def _actor(
    event: dict,
    team: str,
    catalog: Catalog,
    header: dict | None = None,
    *,
    verified_viewer_event: bool = False,
) -> tuple[str | None, str | None]:
    if team not in catalog.verified_workspaces:
        return None, None
    actor_ref = _ref(event["actor_ref"])
    if actor_ref and _is_clickbot(actor_ref.casefold()):
        return None, None
    label = _actor_label(actor_ref)
    account = catalog.actor_emails.get((team, _actor_email(actor_ref)))
    if label and not account:
        account = catalog.aliases.get((team, label))
    if not account and actor_ref and actor_ref.isascii() and actor_ref.isdecimal():
        account = actor_ref
    match = catalog.people.get((team, account))
    if header and event["timestamp_semantics"] != "receipt_time":
        created = ms(header.get("date_created"))
        birth = (
            event["field"] == "created"
            and created
            and created.replace(second=0, microsecond=0)
            == event["at"].replace(second=0, microsecond=0)
            and (match or not actor_ref or actor_ref.casefold() == "you")
        )
        if birth or verified_viewer_event:
            creator = header.get("creator")
            creator_id = _ref(creator.get("id")) if isinstance(creator, dict) else None
            recorded = catalog.people.get((team, creator_id))
            if recorded and match and match[0] != recorded[0]:
                return None, None
            match = match or recorded
    if match is None:
        return None, None
    person, role, effective_at = match
    # The person's known role stands for all their work unless the role
    # changed later; then earlier steps keep no role (owner, 2026-12-07:
    # learn the process by role, keep the name for drill-down).
    return person, role if effective_at is None or event["at"] >= effective_at else None


def _verified_viewer_events(events: list[dict], header: dict) -> set[str]:
    """Replay only exact viewer lines from the verified single capture."""
    configured = set(header.get("viewer_event_keys") or [])
    created = ms(header.get("date_created"))
    if not configured or not created or not _ref(header.get("team_id")):
        return set()
    anchor_at = created.replace(second=0, microsecond=0)
    if not any(
        event["kind"] == "activity"
        and event["field"] == "created"
        and (_ref(event.get("actor_ref")) or "").casefold() == "you"
        and event["at"].replace(second=0, microsecond=0) == anchor_at
        for event in events
    ):
        return set()
    return {
        event["event_key"]
        for event in events
        if event["kind"] == "activity"
        and event["field"] != "created"
        and (_ref(event.get("actor_ref")) or "").casefold() == "you"
        and event.get("event_key") in configured
    }


def make_projection(
    rows: list[dict], raw: dict, catalog: Catalog, complete: bool
) -> tuple[list[dict], dict, Counter]:
    events, counts = canonical_events(rows, raw)
    verified_viewers = _verified_viewer_events(events, raw)
    team = _ref(raw.get("team_id")) or ""
    timeline = _list_timeline(events, raw, team, catalog, complete)
    tied = Counter(row["at"].replace(second=0, microsecond=0) for row in events)
    steps = Counter(
        row["at"].replace(second=0, microsecond=0)
        for row in events
        if row["field"] in {"created", "status"}
    )
    projected = []
    for event in events:
        list_id = timeline[event["external_event_key"]]
        board = catalog.boards.get(list_id, {})
        field_name = event["field"]
        status = _name(event["after"], "status") if field_name == "status" else None
        stage = catalog.stages.get((list_id, status.casefold())) if status else None
        journey = journey_stage(status, board.get("name"))
        if field_name == "status":
            counts["mapped_stages" if stage else "unmapped_stages"] += 1
            counts["journey_stages" if journey else "no_journey_stage"] += 1
        person, role = _actor(
            event,
            team,
            catalog,
            raw,
            verified_viewer_event=event.get("event_key") in verified_viewers,
        )
        if event["actor_ref"]:
            counts["mapped_actors" if person else "unmapped_actors"] += 1
        elif person:
            counts["mapped_creator_actors"] += 1
        timestamp = event["timestamp_semantics"]
        at_minute = event["at"].replace(second=0, microsecond=0)
        is_tied = tied[at_minute] > 1
        parent = _name(event["after"], "id") if field_name == "parent" else None
        attrs = {
            "projection": PROJECTION,
            "source_kind": event["kind"],
            "field": field_name,
            "process_step": field_name in {"created", "status"}
            and event["kind"] != "webhook",
            "timestamp_semantics": timestamp,
            "tied_timestamp": is_tied,
            "ordering_uncertain": steps[at_minute] > 1 or timestamp == "receipt_time",
            "duration_excluded": not complete or is_tied or event["kind"] == "webhook",
            "original_before": event["before"],
            "original_after": event["after"],
            "stage": stage,
            "journey_stage": journey,
            "status_name": status,
            "list_id": list_id,
            "list_name": board.get("name"),
            "board_id": None,
            "folder_id": board.get("folder_id"),
            "space_id": board.get("space_id"),
            "parent_task_id": parent,
        }
        if person in catalog.direct_people:
            attrs["actor_identity_source"] = "direct_email"
        activity = {
            "created": "Task created",
            "list": "List changed",
            "assignee": "Assignee changed",
            "parent": "Parent changed",
            "status": (
                f"{journey}: {' '.join(status.split()).lower()}"
                if journey and status
                else f"Stage: {stage}"
                if stage
                else "Stage unknown"
            ),
        }[field_name]
        # An exact serialization of the source facts, separate from derived labels.
        evidence = json.dumps(
            {
                "field": field_name,
                "before": event["before"],
                "after": event["after"],
                "at": event["at"].isoformat(),
                "source_kind": event["kind"],
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        projected.append(
            {
                "external_event_key": event["external_event_key"],
                "activity": activity,
                "at": event["at"],
                "attributes": attrs,
                "actor_person_entity_id": person,
                "actor_role_entity_id": role,
                "quote": evidence,
            }
        )
    assumptions = {
        "projection": PROJECTION,
        "capture_complete": complete,
        "tied_timestamp_events": sum(
            row["attributes"]["tied_timestamp"] for row in projected
        ),
        "receipt_time_events": sum(
            row["attributes"]["timestamp_semantics"] == "receipt_time"
            for row in projected
        ),
        "unidentified_webhooks": counts["unidentified_webhooks"],
        "conflicting_source_ids": counts["conflicting_source_ids"],
        "raw_receipt_time_webhooks": counts["raw_receipt_time_webhooks"],
        "event_log_assumptions": {
            "timestamp_semantics": "observed ClickUp activity; tied and receipt times excluded from durations",
            "stage_source": "ClickUp list status category; unavailable or ambiguous status is unknown",
            "journey_stage_source": "ClickUp status name on a product list, mapped by "
            "JOURNEY_STAGES (#768); unmapped names keep the status category",
        },
    }
    return projected, assumptions, counts


def _header_accounts(raw: dict) -> list[dict]:
    accounts = [
        raw.get("creator"),
        *(raw.get("assignees") or []),
        *(raw.get("watchers") or []),
    ]
    for checklist in raw.get("checklists") or []:
        if not isinstance(checklist, dict):
            continue
        accounts.extend(
            item.get("assignee")
            for item in checklist.get("items") or []
            if isinstance(item, dict)
        )
    return [user for user in accounts if isinstance(user, dict)]


_CATALOG_KEYS = (
    "jsonb_strip_nulls(jsonb_build_object("
    "'list', {col}->'list', 'team_id', {col}->'team_id', "
    "'folder', {col}->'folder', 'space', {col}->'space', "
    "'status', {col}->'status', 'creator', {col}->'creator', "
    "'assignees', {col}->'assignees', 'watchers', {col}->'watchers', "
    "'checklists', {col}->'checklists'))"
)


def _load_catalog(
    pool: Any, token: str | None, *, create_people: bool = False
) -> Catalog:
    catalog = Catalog()
    observed_stages: dict[tuple[str, str], set[str]] = defaultdict(set)
    source_accounts: dict[str, list[dict]] = defaultdict(list)
    expected_workspaces: set[str] = set()
    # Database reads and writes each take their own short checkout: the
    # ClickUp HTTP calls below must not pin a pooled connection (#768).
    with pool.connection() as conn:
        # Reading every task header passes the 2-minute limit while the
        # database is IO-bound (#768, 2026-12-08).
        conn.execute("SET LOCAL statement_timeout = '10min'")
        # Only the keys the catalog reads leave the database: whole task headers
        # (descriptions, custom fields) are ~100 MB and made the reload time out.
        for (raw,) in conn.execute(
            f"SELECT {_CATALOG_KEYS.format(col='raw')} FROM cmap.intake_item "
            "WHERE origin = 'clickup' "
            "AND external_id = 'task:' || thread_key || ':header' "
            "AND retracted_at IS NULL UNION ALL "
            f"SELECT {_CATALOG_KEYS.format(col='context')} "
            "FROM cmap.clickup_process_capture "
            "WHERE context IS NOT NULL AND NOT suppressed"
        ):
            raw = raw or {}
            list_info = raw.get("list") or {}
            list_id, name = _ref(list_info.get("id")), _ref(list_info.get("name"))
            team = _ref(raw.get("team_id")) or ""
            if team:
                expected_workspaces.add(team)
                # These are provider account records. They establish aliases and email
                # provenance only; each event must still supply its own actor reference.
                source_accounts[team].extend(_header_accounts(raw))
            if not list_id:
                continue
            if name:
                catalog.names[(team, name.casefold())].add(list_id)
            catalog.boards[list_id] = {
                "name": name,
                "folder_id": _name(raw.get("folder"), "id"),
                "space_id": _name(raw.get("space"), "id"),
            }
            status = raw.get("status") or {}
            label = _ref(status.get("status"))
            if label and (stage := STAGES.get(status.get("type"))):
                observed_stages[(list_id, label.casefold())].add(stage)

        for team, user, assignee, resolver in conn.execute(
            """
            SELECT coalesce(h.raw->>'team_id', cap.context->>'team_id'),
                   i.raw->'user', i.raw->'assignee', i.raw->'resolved_by'
            FROM cmap.intake_item i
            LEFT JOIN cmap.intake_item h ON h.origin = 'clickup'
              AND h.external_id = 'task:' || i.thread_key || ':header' AND h.retracted_at IS NULL
            LEFT JOIN cmap.clickup_process_capture cap ON cap.task_id = i.thread_key AND NOT cap.suppressed
            WHERE i.origin = 'clickup' AND i.retracted_at IS NULL
              AND i.external_id <> 'task:' || i.thread_key || ':header'
              AND (i.raw ? 'user' OR i.raw ? 'assignee' OR i.raw ? 'resolved_by')
            """
        ):
            if team:
                source_accounts[team].extend(
                    user
                    for user in (user, assignee, resolver)
                    if isinstance(user, dict)
                )

        catalog.stages.update(
            (key, next(iter(stages)))
            for key, stages in observed_stages.items()
            if len(stages) == 1
        )
    if not token:
        if create_people:
            raise ActorRosterUnavailable("ClickUp roster verification is unavailable")
        with pool.connection() as conn:
            _load_identities(conn, [], catalog, source_accounts)
        return catalog
    with httpx.Client(headers={"Authorization": token}, timeout=5) as client:
        payload = _clickup_get(client, "/team")
        raw_teams = payload.get("teams") if isinstance(payload, dict) else None
        teams = (
            [team for team in raw_teams if isinstance(team, dict)]
            if isinstance(raw_teams, list)
            else []
        )
        for team in teams:
            team_id = _ref(team.get("id"))
            members = team.get("members")
            if not team_id or not isinstance(members, list) or not members:
                continue
            users = [
                member.get("user") for member in members if isinstance(member, dict)
            ]
            if len(users) == len(members) and all(
                isinstance(user, dict)
                and _ref(user.get("id"))
                and _actor_email(user.get("email"))
                for user in users
            ):
                catalog.verified_workspaces.add(team_id)
        if create_people and (
            not catalog.verified_workspaces
            or not isinstance(raw_teams, list)
            or len(raw_teams) != len(teams)
            or not expected_workspaces.issubset(catalog.verified_workspaces)
        ):
            raise ActorRosterUnavailable(
                "ClickUp returned an incomplete workspace roster"
            )
        list_ids = [] if create_people else list(catalog.boards)
        with ThreadPoolExecutor(thread_name_prefix="brain-job", max_workers=8) as executor:
            list_definitions = executor.map(
                lambda list_id: _clickup_get(
                    client, f"/list/{quote(list_id, safe='')}"
                ),
                list_ids,
            )
            for list_id, definition in zip(list_ids, list_definitions, strict=True):
                for status in definition.get("statuses") or []:
                    label = _ref(status.get("status"))
                    if label and (stage := STAGES.get(status.get("type"))):
                        key = list_id, label.casefold()
                        observed_stages[key].add(stage)
                        if len(observed_stages[key]) == 1:
                            catalog.stages[key] = stage
                        else:
                            catalog.stages.pop(key, None)
    with pool.connection() as conn:
        _load_identities(
            conn, teams, catalog, source_accounts, create_people=create_people
        )
    return catalog


def _clickup_get(client: httpx.Client, path: str) -> dict:
    # Metadata is supplemental. Unavailable definitions remain unknown.
    try:
        response = client.get(f"{CLICKUP}{path}")
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return {}


def _employee_alias(employee_id: str) -> str:
    return "employee:" + hashlib.sha256(employee_id.encode()).hexdigest()


def _account_label(user: dict, field_name: str) -> str | None:
    label = _actor_label(user.get(field_name))
    if label and (
        " " in label.removesuffix(" (deactivated)") or field_name == "username"
    ):
        return label
    return None


def _direct_email_people(conn: Any, addresses: set[str]) -> dict[str, str]:
    """An exact canonical email must have a matching alias and live direct quote."""
    if not addresses:
        return {}
    candidates = defaultdict(set)
    witnessed_aliases = set()
    for address, person, alias, evidence in conn.execute(
        """
        SELECT lower(btrim(e.canonical_name)), e.id::text, a.normalized_name, m.quote
        FROM cmap.entity e
        LEFT JOIN cmap.entity_alias a ON a.entity_id = e.id AND a.entity_type = 'Person'
        JOIN cmap.mention m ON m.entity_id = e.id AND m.entity_type = 'Person'
          AND lower(btrim(m.surface_name)) = lower(btrim(e.canonical_name))
        JOIN cmap.chunk c ON c.id = m.chunk_id
        JOIN cmap.source s ON s.id = c.source_id AND s.retracted_at IS NULL
        WHERE e.entity_type = 'Person' AND lower(btrim(e.canonical_name)) = ANY(%s)
          AND btrim(m.quote) <> '' AND position(m.quote in c.text) > 0
          AND NOT EXISTS (
            SELECT 1 FROM cmap.entity_alias owned WHERE owned.entity_id = e.id
              AND owned.source IN ('directory', %s)
          )
        """,
        (list(addresses), EMPLOYEE_ALIAS_SOURCE),
    ):
        literal = (
            rf"(?<![\w.!#$%&'*+/=?^_`{{|}}~@-]){re.escape(address)}(?![\w@%+-]|\.[\w-])"
        )
        if re.search(literal, evidence, re.IGNORECASE):
            candidates[address].add(person)
            if alias == normalize_name(address, "Person"):
                witnessed_aliases.add((address, person))
    return {
        address: person
        for address, person in witnessed_aliases
        if candidates[address] == {person}
    }


def prune_direct_actor_evidence(conn: Any, source_ids: list[str]) -> None:
    """Clear only ClickUp actors whose final exact email quote was withdrawn."""
    affected = conn.execute(
        """
        SELECT DISTINCT p.id::text, lower(btrim(p.canonical_name))
        FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id
        JOIN cmap.entity p ON p.id = m.entity_id AND p.entity_type = 'Person'
        WHERE c.source_id = ANY(%s::uuid[]) AND m.entity_type = 'Person'
          AND position('@' in p.canonical_name) > 0
          AND lower(btrim(m.surface_name)) = lower(btrim(p.canonical_name))
        """,
        (source_ids,),
    ).fetchall()
    addresses = {address for _, address in affected if _actor_email(address)}
    remaining = _direct_email_people(conn, addresses)
    unsupported = [
        person
        for person, address in affected
        if address in addresses and remaining.get(address) != person
    ]
    if unsupported:
        conn.execute(
            "UPDATE cmap.process_event SET actor_person_entity_id = NULL, actor_role_entity_id = NULL, "
            "attributes = attributes - 'actor_identity_source' "
            "WHERE origin = 'clickup' AND actor_person_entity_id = ANY(%s::uuid[]) "
            "AND attributes->>'actor_identity_source' = 'direct_email'",
            (unsupported,),
        )


def _load_identities(  # noqa: C901 - over the limit before the check existed
    conn: Any,
    teams: list[dict],
    catalog: Catalog,
    source_accounts: dict[str, list[dict]] | None = None,
    *,
    create_people: bool = False,
) -> None:
    if create_people:
        lock_entity_writes(conn)
    # Employee IDs own all verified emails. A directory-backed alias, not the
    # current canonical label of an extracted entity, identifies the Map Person.
    employees: dict[str, set[str]] = defaultdict(set)
    names: dict[str, set[str]] = defaultdict(set)
    employee_names: dict[str, str] = {}
    primary_emails: dict[str, set[str]] = defaultdict(set)
    former_names: dict[str, str] = {}
    for employee_id, name, email, active_primary, is_former in conn.execute(
        """
        SELECT id::text, name, email, disabled_at IS NULL, disabled_at IS NOT NULL
        FROM public.employees WHERE name IS NOT NULL
        UNION ALL
        SELECT e.id::text, e.name, i.email, false, false
        FROM public.employee_identities i JOIN public.employees e ON e.id = i.employee_id
        WHERE e.name IS NOT NULL AND i.email IS NOT NULL
        UNION ALL
        SELECT e.id::text, e.name, r.email, false, false
        FROM cmap.intake_roster r JOIN public.employees e ON e.id = r.employee_id
        WHERE e.name IS NOT NULL AND r.email IS NOT NULL
        """
    ):
        label = normalize_name(name, "Person")
        if not label:
            continue
        employee_names[employee_id] = label
        names[label].add(employee_id)
        if is_former and " " in label:
            former_names[employee_id] = name
        if account_email := _actor_email(email):
            employees[account_email].add(employee_id)
            local, domain = account_email.split("@")
            if active_primary and domain == PRIMARY_EMAIL_DOMAIN:
                primary_emails[local].add(employee_id)

    def directory_matches(email: str) -> set[str]:
        local, domain = email.split("@")
        exact = employees[email]
        if domain in LEGACY_ALIAS_DOMAINS:
            # An exact address match beats the mailbox-name inference.
            return exact or primary_emails[local]
        return exact

    people = dict(
        (label, (person, role, effective))
        for label, person, role, effective in conn.execute(
            "SELECT a.normalized_name, e.id::text, r.role_entity_id::text, r.role_changed_at "
            "FROM cmap.entity_alias a JOIN cmap.entity e ON e.id = a.entity_id "
            "LEFT JOIN cmap.person_role_map r ON r.person_entity_id = e.id "
            "AND r.origin IN ('directory', 'admin') "
            "WHERE a.entity_type = 'Person' AND a.source IN ('directory', %s) "
            "AND e.entity_type = 'Person'",
            (EMPLOYEE_ALIAS_SOURCE,),
        )
    )
    reserved_names = set()
    if create_people:
        reserved_names.update(
            label
            for (label,) in conn.execute(
                "SELECT normalized_name FROM cmap.entity_alias WHERE entity_type = 'Person'"
            )
        )
        reserved_names.update(
            normalize_name(name, "Person")
            for (name,) in conn.execute(
                "SELECT canonical_name FROM cmap.entity WHERE entity_type = 'Person'"
            )
        )

    accounts: dict[str, list[dict]] = defaultdict(list)
    for team_id, users in (source_accounts or {}).items():
        accounts[team_id].extend(users)
    for team in teams:
        if team_id := _ref(team.get("id")):
            accounts[team_id].extend(
                member["user"]
                for member in team.get("members") or []
                if isinstance(member, dict) and isinstance(member.get("user"), dict)
            )

    direct_emails = _direct_email_people(
        conn,
        {
            email
            for users in accounts.values()
            for user in users
            if (email := _actor_email(user.get("email")))
        },
    )
    for team_id, users in accounts.items():
        members: dict[str, set[str]] = defaultdict(set)
        member_emails: dict[str, set[str]] = defaultdict(set)
        member_labels: dict[str, set[str]] = defaultdict(set)
        historical_labels = {
            label.removesuffix(" (deactivated)")
            for user in (source_accounts or {}).get(team_id, [])
            for field_name in ("username", "display_name", "displayName")
            if (label := _account_label(user, field_name))
        }
        historical_ids = {
            _ref(user.get("id")) for user in (source_accounts or {}).get(team_id, [])
        }
        for user in users:
            user_id = _ref(user.get("id"))
            if not user_id:
                continue
            if email := _actor_email(user.get("email")):
                members[user_id].add(email)
                member_emails[email].add(user_id)
            for field_name in ("username", "display_name", "displayName"):
                if label := _account_label(user, field_name):
                    member_labels[label].add(user_id)
                    member_labels[label.removesuffix(" (deactivated)")].add(user_id)

        for user_id, emails in members.items():
            matches = [directory_matches(email) for email in emails]
            if any(len(match) > 1 for match in matches):
                continue
            matched_ids = set().union(*matches)
            if len(matched_ids) > 1:
                continue
            match = None
            if matched_ids:
                employee_id = next(iter(matched_ids))
                name = employee_names[employee_id]
                if len(names[name]) != 1:
                    continue
                identity_alias = _employee_alias(employee_id)
                match = people.get(identity_alias) or people.get(name)
                if match and any(not ids for ids in matches):
                    continue
                if (
                    match is None
                    and create_people
                    and all(matches)
                    and user_id in historical_ids
                    and employee_id in former_names
                    and name not in reserved_names
                ):
                    person, created = _upsert_directory_entity(
                        conn,
                        "Person",
                        former_names[employee_id],
                        "Person in the company directory.",
                    )
                    if person and created:
                        conn.execute(
                            "INSERT INTO cmap.entity_alias "
                            "(entity_id, entity_type, normalized_name, source) VALUES (%s, 'Person', %s, %s)",
                            (person, identity_alias, EMPLOYEE_ALIAS_SOURCE),
                        )
                        match = (person, None, None)
                        people[identity_alias] = match
                        reserved_names.add(name)
            if match is None:
                targets = {direct_emails.get(email) for email in emails}
                if len(targets) == 1 and None not in targets:
                    person = next(iter(targets))
                    match = (person, None, None)
                    catalog.direct_people[person] = min(emails)
            if match:
                catalog.people[team_id, user_id] = match
        for label in historical_labels:
            decorated = label + " (deactivated)"
            if decorated not in member_labels:
                member_labels[decorated] = member_labels[label]
        for references, index in (
            (member_emails, catalog.actor_emails),
            (member_labels, catalog.aliases),
        ):
            for reference, user_ids in references.items():
                targets = {
                    catalog.people.get((team_id, user_id)) for user_id in user_ids
                }
                if None not in targets and len(targets) == 1:
                    index[team_id, reference] = min(user_ids)


def _evidence_chunk(conn: Any, task_id: str, evidence: list[str]) -> tuple[str, str]:
    # Stable IDs let all writes for a page use one pipeline, avoiding a network
    # round trip per source or per event.
    seed = f"clickup_activity:{task_id}"
    digest = hashlib.sha256(seed.encode()).hexdigest()
    source_id = str(uuid5(NAMESPACE_URL, seed))
    chunk_id = str(uuid5(NAMESPACE_URL, f"{seed}:chunk"))
    body = "\n".join(dict.fromkeys(evidence))
    conn.execute(
        "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, "
        "origin, external_ref, read_state, ingest_tier, map_eligible) "
        "VALUES (%s, 'text', 'ClickUp activity evidence', '', %s, %s, %s, %s, 'read', 'rag_only', false) "
        "ON CONFLICT (id) DO UPDATE SET bytes = EXCLUDED.bytes",
        (source_id, digest, len(body.encode()), SOURCE_ORIGIN, task_id),
    )
    conn.execute(
        "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, %s, 0, %s, %s, 0) "
        # #1920: rewriting the same text re-indexes the passage in every index.
        "ON CONFLICT (id) DO UPDATE SET text = EXCLUDED.text "
        "WHERE cmap.chunk.text IS DISTINCT FROM EXCLUDED.text",
        (chunk_id, source_id, Jsonb({"clickup_activity": True}), body),
    )
    conn.execute(
        "INSERT INTO cmap.clickup_process_capture (task_id, complete, source_id) "
        "VALUES (%s, NULL, %s) ON CONFLICT (task_id) DO UPDATE SET source_id = EXCLUDED.source_id",
        (task_id, source_id),
    )
    return source_id, chunk_id


def _context_links(
    task_id: str, rows: list[dict], raw: dict, collected_at: datetime | None
) -> list[dict]:
    links = []

    def link(
        key: str, at: datetime, relation: str, to_type: str, target: str, detail: str
    ) -> None:
        links.append(
            {
                "source_row_key": key,
                "valid_from": at.isoformat(),
                "valid_to": (at + timedelta(microseconds=1)).isoformat(),
                "qualifier": relation,
                "object_type": to_type,
                "target": target,
                "quote": json.dumps(
                    {
                        "task_id": task_id,
                        "related_object": target,
                        "observed_at": at.isoformat(),
                        "association": relation,
                        "evidence": detail,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
        )

    for row in rows:
        attrs = row["attributes"]
        if attrs["timestamp_semantics"] == "receipt_time":
            continue
        key = row["external_event_key"]
        if list_id := attrs["list_id"]:
            link(
                key,
                row["at"],
                "observed_on_list",
                "other",
                f"clickup_list:{list_id}",
                row["quote"],
            )
        if (parent := attrs["parent_task_id"]) and parent != task_id:
            link(key, row["at"], "observed_parent", "task", parent, row["quote"])
    parent = _name(raw.get("parent"), "id")
    if collected_at and parent and parent != task_id:
        link(
            "header_parent",
            collected_at,
            "snapshot_parent",
            "task",
            parent,
            "ClickUp task header",
        )
    return links


def _write_context_links(
    conn: Any,
    scope: str,
    task_id: str,
    source_id: str,
    chunk_id: str,
    links: list[dict],
) -> None:
    args = {
        "links": Jsonb(links),
        "scope": scope,
        "task": task_id,
        "source": source_id,
        "chunk": chunk_id,
    }
    conn.execute(
        """
        DELETE FROM cmap.process_object_link l
        WHERE l.source_id = %(source)s
          AND l.qualifier IN ('observed_on_list', 'observed_parent', 'snapshot_parent')
          AND NOT EXISTS (
            SELECT 1 FROM jsonb_to_recordset(%(links)s) AS x(
              object_type text, target text, qualifier text, source_row_key text
            )
            WHERE l.from_scope = %(scope)s AND l.to_scope = %(scope)s
              AND (l.to_type, l.to_key, l.qualifier, l.source_row_key)
                  = (x.object_type, x.target, x.qualifier, x.source_row_key)
          )
        """,
        args,
    )
    if not links:
        return
    conn.execute(
        """
        INSERT INTO cmap.process_object (scope_key, object_type, object_key)
        SELECT DISTINCT %(scope)s, object_type, target
        FROM jsonb_to_recordset(%(links)s) AS x(object_type text, target text)
        ON CONFLICT DO NOTHING
        """,
        args,
    )
    conn.execute(
        """
        INSERT INTO cmap.process_object_link
          (from_scope, from_type, from_key, to_scope, to_type, to_key, qualifier,
           source_row_key, quote, source_id, chunk_id, valid_from, valid_to)
        SELECT %(scope)s, 'task', %(task)s, %(scope)s, object_type, target,
               qualifier, source_row_key, quote, %(source)s, %(chunk)s, valid_from, valid_to
        FROM jsonb_to_recordset(%(links)s) AS x(
          object_type text, target text, qualifier text, source_row_key text,
          quote text, valid_from timestamptz, valid_to timestamptz
        )
        ON CONFLICT (from_scope, from_type, from_key, to_scope, to_type, to_key,
          qualifier, source_row_key, source_id, chunk_id) DO UPDATE SET
          quote = EXCLUDED.quote, valid_from = EXCLUDED.valid_from, valid_to = EXCLUDED.valid_to,
          retracted_at = NULL
        """,
        args,
    )
    conn.execute(
        """
        INSERT INTO cmap.process_event_object (event_id, object_type, scope_key, object_key, qualifier)
        SELECT e.id, l.to_type, l.to_scope, l.to_key, l.qualifier
        FROM cmap.process_event e JOIN cmap.process_object_link l ON l.source_id = e.source_id
          AND e.external_event_key = 'task:' || %(task)s || ':activity:' || l.source_row_key
        WHERE e.source_id = %(source)s AND l.qualifier IN ('observed_on_list', 'observed_parent')
        ON CONFLICT DO NOTHING
        """,
        args,
    )


def _write_events(
    conn: Any,
    task_id: str,
    scope: str,
    function: str | None,
    rows: list[dict],
    raw: dict,
    collected_at: datetime | None,
    *,
    replace_known_actors: bool = True,
) -> None:
    links = _context_links(task_id, rows, raw, collected_at)
    source_id, chunk_id = _evidence_chunk(
        conn,
        task_id,
        [row["quote"] for row in rows] + [link["quote"] for link in links],
    )
    conn.execute(
        "INSERT INTO cmap.process_object (scope_key, object_type, object_key) "
        "VALUES (%s, 'task', %s) ON CONFLICT DO NOTHING",
        (scope, task_id),
    )
    payload = Jsonb(
        [
            {
                **row,
                "at": row["at"].isoformat(),
                "external_event_key": f"task:{task_id}:activity:{row['external_event_key']}",
            }
            for row in rows
        ]
    )
    conn.execute(
        """
        WITH incoming AS (
          SELECT * FROM jsonb_to_recordset(%(payload)s) AS input(
            activity text, at timestamptz, external_event_key text, attributes jsonb,
            actor_person_entity_id uuid, actor_role_entity_id uuid, quote text
          )
        ), saved AS (
          INSERT INTO cmap.process_event
            (activity, occurred_at, actor_person_entity_id, actor_role_entity_id, function_id,
             origin, scope_key, source_id, chunk_id, external_event_key, attributes, quote)
          SELECT activity, at, actor_person_entity_id, actor_role_entity_id, %(fn)s,
                 'clickup', %(scope)s, %(source)s, %(chunk)s, external_event_key, attributes, quote
          FROM incoming
          ON CONFLICT (origin, scope_key, external_event_key) DO UPDATE SET
            activity = EXCLUDED.activity, occurred_at = EXCLUDED.occurred_at,
            actor_person_entity_id = CASE WHEN %(replace_actor)s OR cmap.process_event.actor_person_entity_id IS NULL
              THEN EXCLUDED.actor_person_entity_id ELSE cmap.process_event.actor_person_entity_id END,
            actor_role_entity_id = CASE WHEN %(replace_actor)s OR cmap.process_event.actor_person_entity_id IS NULL
              THEN EXCLUDED.actor_role_entity_id ELSE cmap.process_event.actor_role_entity_id END,
            function_id = EXCLUDED.function_id,
            attributes = CASE WHEN %(replace_actor)s OR cmap.process_event.actor_person_entity_id IS NULL
              THEN EXCLUDED.attributes ELSE (EXCLUDED.attributes - 'actor_identity_source') ||
              jsonb_strip_nulls(jsonb_build_object(
                'actor_identity_source', cmap.process_event.attributes->>'actor_identity_source'
              )) END,
            source_id = EXCLUDED.source_id, chunk_id = EXCLUDED.chunk_id, quote = EXCLUDED.quote,
            retracted_at = NULL
          RETURNING id
        )
        INSERT INTO cmap.process_event_object (event_id, object_type, scope_key, object_key, qualifier)
        SELECT id, 'task', %(scope)s, %(task)s, 'subject' FROM saved ON CONFLICT DO NOTHING
        """,
        {
            "payload": payload,
            "fn": function,
            "scope": scope,
            "source": source_id,
            "chunk": chunk_id,
            "task": task_id,
            "replace_actor": replace_known_actors,
        },
    )
    # Reattach only qualified, source-backed links valid at the time of this
    # event. Historical provenance remains in process_object_link.
    conn.execute(
        """
        DELETE FROM cmap.process_event_object eo USING cmap.process_event e
        WHERE eo.event_id = e.id AND e.source_id = %s AND eo.qualifier IN ('product', 'observed_on_list', 'observed_parent')
        """,
        (source_id,),
    )
    conn.execute(
        """
        INSERT INTO cmap.process_event_object (event_id, object_type, scope_key, object_key, qualifier)
        SELECT DISTINCT e.id, l.to_type, l.to_scope, l.to_key, 'product'
        FROM cmap.process_event e JOIN cmap.process_object_link l
          ON l.from_scope = e.scope_key AND l.from_type = 'task' AND l.from_key = %(task)s
        JOIN cmap.source s ON s.id = l.source_id AND s.retracted_at IS NULL
        WHERE e.source_id = %(source)s AND e.retracted_at IS NULL
          AND l.to_type = 'sku' AND l.retracted_at IS NULL
          AND e.attributes->>'timestamp_semantics' <> 'receipt_time'
          AND l.valid_from IS NOT NULL AND l.valid_from <= e.occurred_at
          AND (l.valid_to IS NULL OR l.valid_to > e.occurred_at)
        ON CONFLICT DO NOTHING
        """,
        {"source": source_id, "task": task_id},
    )
    _write_context_links(conn, scope, task_id, source_id, chunk_id, links)
    keys = [f"task:{task_id}:activity:{row['external_event_key']}" for row in rows]
    conn.execute(
        "UPDATE cmap.process_event e SET retracted_at = now() "
        "FROM cmap.process_event_object eo WHERE eo.event_id = e.id "
        "AND eo.object_type = 'task' AND eo.object_key = %(task)s AND eo.qualifier = 'subject' "
        "AND e.origin = 'clickup' AND e.retracted_at IS NULL AND "
        "(e.scope_key <> %(scope)s OR e.external_event_key <> ALL(%(keys)s))",
        {"task": task_id, "scope": scope, "keys": keys},
    )
    conn.execute(
        "DELETE FROM cmap.process_coverage WHERE origin = 'clickup' AND object_type = 'task' "
        "AND object_key = %s AND scope_key <> %s",
        (task_id, scope),
    )


def _capture_context(context: dict | None) -> dict | None:
    """Persist only the factual task fields the projector consumes."""
    if context is None:
        return None
    scalar = ("team_id", "date_created", "date_updated", "parent", "collected_at")
    nested = {
        "list": ("id", "name"),
        "folder": ("id",),
        "space": ("id",),
        "status": ("status", "type"),
        "creator": ("id", "username", "email", "display_name", "displayName"),
    }
    out = {}
    viewer_keys = context.get("viewer_event_keys")
    if viewer_keys is not None:
        if (
            not isinstance(viewer_keys, list)
            or len(viewer_keys) > 200
            or any(
                not isinstance(key, str)
                or not re.fullmatch(r"activity:[0-9a-f]{64}", key)
                for key in viewer_keys
            )
        ):
            raise ValueError("invalid viewer event keys")
        out["viewer_event_keys"] = sorted(set(viewer_keys))
    for key in scalar:
        value = _ref(context.get(key))
        if value:
            if len(value) > 256:
                raise ValueError("oversized context field")
            out[key] = value
    for key, fields in nested.items():
        node = context.get(key)
        if node is None:
            continue
        if not isinstance(node, dict):
            raise ValueError("invalid nested context field")
        values = {field_name: _ref(node.get(field_name)) for field_name in fields}
        if any(value and len(value) > 256 for value in values.values()):
            raise ValueError("oversized context field")
        out[key] = {key: value for key, value in values.items() if value}
    return out or None


def record_capture(conn: Any, tasks: list[tuple[str, bool | None, dict | None]]) -> int:
    """Store trusted census results submitted through the authenticated intake API."""
    rows = {
        task_id: {
            "task_id": task_id,
            "complete": complete,
            "context": _capture_context(context),
        }
        for task_id, complete, context in tasks
    }
    return conn.execute(
        """
        INSERT INTO cmap.clickup_process_capture (task_id, complete, context)
        SELECT task_id, complete, context FROM jsonb_to_recordset(%s)
          AS x(task_id text, complete boolean, context jsonb)
        ON CONFLICT (task_id) DO UPDATE SET
          complete = COALESCE(EXCLUDED.complete, cmap.clickup_process_capture.complete),
          context = CASE WHEN EXCLUDED.context IS NULL THEN cmap.clickup_process_capture.context
                         ELSE COALESCE(cmap.clickup_process_capture.context, '{}'::jsonb) || EXCLUDED.context END
        WHERE (EXCLUDED.complete IS NOT NULL
               AND cmap.clickup_process_capture.complete IS DISTINCT FROM EXCLUDED.complete)
           OR (EXCLUDED.context IS NOT NULL AND cmap.clickup_process_capture.context IS DISTINCT FROM
               (COALESCE(cmap.clickup_process_capture.context, '{}'::jsonb) || EXCLUDED.context))
        """,
        (Jsonb(list(rows.values())),),
    ).rowcount


def _write_coverage(
    conn: Any,
    scope: str,
    task_id: str,
    function: str | None,
    complete: bool | None,
    assumptions: dict,
    records: list[dict],
) -> None:
    conn.execute(
        """
        INSERT INTO cmap.process_coverage (object_type, scope_key, object_key, activity_family,
          origin, function_id, observed_from, observed_to, completeness_kind, assumptions)
        VALUES ('task', %s, %s, 'status', 'clickup', %s, %s, %s, %s, %s)
        ON CONFLICT (scope_key, object_type, object_key, activity_family, origin) DO UPDATE
        SET function_id = EXCLUDED.function_id, observed_from = EXCLUDED.observed_from,
          observed_to = EXCLUDED.observed_to, completeness_kind = EXCLUDED.completeness_kind,
          assumptions = EXCLUDED.assumptions, updated_at = now()
        """,
        (
            scope,
            task_id,
            function,
            records[0]["at"],
            records[-1]["at"],
            "reconciled_history" if complete else "partial_snapshot",
            Jsonb(assumptions),
        ),
    )


def _update_actor_fields(conn: Any, rows: list[dict]) -> int:
    if not rows:
        return 0
    return conn.execute(
        """
        UPDATE cmap.process_event e SET actor_person_entity_id = x.person, actor_role_entity_id = x.role,
          attributes = CASE WHEN x.direct THEN
              jsonb_set(e.attributes, '{actor_identity_source}', '"direct_email"'::jsonb)
            ELSE e.attributes - 'actor_identity_source' END
        FROM jsonb_to_recordset(%s) AS x(task_id text, event_key text, person uuid, role uuid, direct boolean)
        JOIN cmap.clickup_process_capture cap ON cap.task_id = x.task_id AND NOT cap.suppressed
        JOIN cmap.source s ON s.id = cap.source_id AND s.retracted_at IS NULL
        WHERE e.source_id = cap.source_id AND e.external_event_key = x.event_key
          AND e.origin = 'clickup' AND e.retracted_at IS NULL AND e.attributes->>'projection' = %s
          AND (e.actor_person_entity_id, e.actor_role_entity_id, e.attributes->>'actor_identity_source')
              IS DISTINCT FROM (x.person, x.role, CASE WHEN x.direct THEN 'direct_email' END)
        """,
        (Jsonb(rows), PROJECTION),
    ).rowcount


def _actor_updates(
    task_id: str, rows: list[dict], raw: dict, catalog: Catalog, counts: Counter
) -> list[dict]:
    matched = []
    team = _ref(raw.get("team_id")) or ""
    if team not in catalog.verified_workspaces:
        counts["unverified_workspace_tasks"] += 1
        return []
    events, _ = canonical_events(rows, raw)
    verified_viewers = _verified_viewer_events(events, raw)
    for event in events:
        person, role = _actor(
            event,
            team,
            catalog,
            raw,
            verified_viewer_event=event.get("event_key") in verified_viewers,
        )
        if _ref(event.get("actor_ref")):
            counts["mapped_actors" if person else "unmapped_actors"] += 1
        elif person:
            counts["mapped_creator_actors"] += 1
        matched.append(
            {
                "task_id": task_id,
                "event_key": f"task:{task_id}:activity:{event['external_event_key']}",
                "person": person,
                "role": role,
                "direct": person in catalog.direct_people,
            }
        )
    return matched


def _projection_header(header: dict | None, context: dict | None) -> dict:
    if not header:
        return context or {}
    if not context:
        return header
    team = _ref(header.get("team_id"))
    created = ms(header.get("date_created"))
    if (
        not team
        or not created
        or team != _ref(context.get("team_id"))
        or created != ms(context.get("date_created"))
    ):
        return header
    raw_creator, context_creator = header.get("creator"), context.get("creator")
    merged = dict(header)
    if isinstance(context_creator, dict) and (
        new_creator := _ref(context_creator.get("id"))
    ):
        old_creator = (
            _ref(raw_creator.get("id")) if isinstance(raw_creator, dict) else None
        )
        if old_creator and old_creator != new_creator:
            merged["creator"] = None
            return merged
        merged["creator"] = context_creator
        merged["viewer_event_keys"] = context.get("viewer_event_keys") or []
    return merged


@contextmanager
def _without_prepared(conn: Any) -> Iterator[None]:
    """No server-side prepared statements for this block (#768 C3).

    Evicting a prepared statement sends a Close ("C") inside the write
    pipeline; the pooler rejected it ("message contents do not agree with
    length in message type C", then lost synchronization) on every full run.
    """
    threshold = conn.prepare_threshold
    conn.prepare_threshold = None
    try:
        yield
    finally:
        conn.prepare_threshold = threshold


def project_batch(
    settings: Any,
    after: str | None,
    limit: int,
    catalog: Catalog,
    *,
    actors_only: bool = False,
    only: list[str] | None = None,
) -> dict:
    """A restartable application-side pass over one private keyset page.

    ``only`` replaces the page with exactly those tasks.
    """
    counts: Counter = Counter()
    with get_pool(settings).connection() as conn:
        lock_intake_source_changes(conn)
        if catalog.direct_people:
            live = _direct_email_people(conn, set(catalog.direct_people.values()))
            withdrawn = set(catalog.direct_people) - set(live.values())
            if withdrawn:
                catalog = replace(
                    catalog,
                    people={
                        key: identity
                        for key, identity in catalog.people.items()
                        if identity[0] not in withdrawn
                    },
                )
        candidates = [(t,) for t in only] if only is not None else conn.execute(
            """
            SELECT task_id FROM (
              (SELECT task_id FROM cmap.clickup_process_capture WHERE task_id > %(after)s
               ORDER BY task_id LIMIT %(limit)s)
              UNION
              (SELECT DISTINCT task_id FROM cmap.clickup_task_event WHERE task_id > %(after)s
               ORDER BY task_id LIMIT %(limit)s)
            ) candidates ORDER BY task_id LIMIT %(limit)s
            """,
            {"after": after or "", "limit": limit},
        ).fetchall()
        task_ids = [r[0] for r in candidates]
        if not task_ids:
            return {"next_after": None, "counts": {}}

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT ids.task_id, cap.complete, COALESCE(cap.suppressed, false) AS suppressed,
                       i.raw, cap.context, i.collected_at, i.retracted_at AS header_retracted,
                       COALESCE(f.function_id, prior.function_id) AS function_id
                FROM unnest(%(task_ids)s::text[]) AS ids(task_id)
                LEFT JOIN cmap.clickup_process_capture cap ON cap.task_id = ids.task_id
                LEFT JOIN cmap.intake_item i ON i.origin = 'clickup'
                  AND i.external_id = 'task:' || ids.task_id || ':header'
                LEFT JOIN cmap.intake_thread t ON t.origin = 'clickup' AND t.thread_key = ids.task_id
                LEFT JOIN cmap.source s ON s.id = t.source_id AND s.retracted_at IS NULL
                LEFT JOIN LATERAL (
                  SELECT cf.function_id::text FROM cmap.chunk c
                  JOIN cmap.chunk_function cf ON cf.chunk_id = c.id
                  WHERE NOT %(actors_only)s AND c.source_id = s.id AND (c.text LIKE 'ClickUp: Task name: %%'
                    OR c.text LIKE 'Task name: %%')
                  ORDER BY cf.weight DESC, c.ordinal, cf.function_id LIMIT 1
                ) f ON true
                LEFT JOIN LATERAL (
                  SELECT e.function_id::text FROM cmap.process_event_object eo
                  JOIN cmap.process_event e ON e.id = eo.event_id
                  JOIN cmap.source es ON es.id = e.source_id AND es.retracted_at IS NULL
                  WHERE NOT %(actors_only)s AND eo.object_type = 'task' AND eo.object_key = ids.task_id
                    AND eo.qualifier = 'subject' AND e.origin = 'clickup'
                    AND e.retracted_at IS NULL AND e.function_id IS NOT NULL
                  ORDER BY e.occurred_at DESC, e.id LIMIT 1
                ) prior ON true
                ORDER BY ids.task_id
                """,
                {"task_ids": task_ids, "actors_only": actors_only},
            )
            tasks = cur.fetchall()
            cur.execute(
                """
                SELECT task_id, kind, event_key, field, before, after, actor_ref, at, raw
                FROM cmap.clickup_task_event WHERE task_id = ANY(%s::text[])
                ORDER BY task_id, at, event_key
                """,
                (task_ids,),
            )
            raw_by_task: dict[str, list[dict]] = defaultdict(list)
            for row in cur:
                raw_by_task[row["task_id"]].append(row)

        pending_actor_updates = []
        with _without_prepared(conn), conn.pipeline():
            for task in tasks:
                task_id = task["task_id"]
                counts["tasks"] += 1
                if task["suppressed"] or task["header_retracted"]:
                    counts["suppressed_tasks"] += 1
                    continue
                complete = task["complete"]
                counts[
                    {True: "complete", False: "incomplete", None: "unknown_history"}[
                        complete
                    ]
                ] += 1
                raw = _projection_header(task["raw"], task["context"])
                if actors_only:
                    pending_actor_updates.extend(
                        _actor_updates(
                            task_id, raw_by_task[task_id], raw, catalog, counts
                        )
                    )
                    continue
                records, assumptions, metrics = make_projection(
                    raw_by_task[task_id], raw, catalog, complete is True
                )
                counts.update(metrics)
                if not records:
                    counts["without_events"] += 1
                    continue
                assumptions["capture_complete"] = complete
                assumptions["last_observed_parent"] = _name(raw.get("parent"), "id")
                collected_at = task["collected_at"]
                if collected_at is None and raw.get("collected_at"):
                    try:
                        collected_at = datetime.fromisoformat(raw["collected_at"])
                        if collected_at.tzinfo is None:
                            collected_at = None
                    except ValueError:
                        collected_at = None
                assumptions["parent_snapshot_observed_at"] = (
                    collected_at.astimezone(UTC).isoformat() if collected_at else None
                )
                assumptions["task_header_updated_at"] = ms(raw.get("date_updated"))
                if assumptions["task_header_updated_at"] is not None:
                    assumptions["task_header_updated_at"] = assumptions[
                        "task_header_updated_at"
                    ].isoformat()
                scope = clickup_scope(raw)
                function = task["function_id"]
                _write_events(
                    conn,
                    task_id,
                    scope,
                    function,
                    records,
                    raw,
                    collected_at,
                    replace_known_actors=(
                        _ref(raw.get("team_id")) in catalog.verified_workspaces
                    ),
                )
                _write_coverage(
                    conn, scope, task_id, function, complete, assumptions, records
                )
                counts["projected_events"] += len(records)
                counts["projected_tasks"] += 1

        if actors_only:
            counts["actor_fields_updated"] = _update_actor_fields(
                conn, pending_actor_updates
            )
        if counts["projected_tasks"] or counts["actor_fields_updated"]:
            conn.execute(
                "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
                "WHERE object_type = 'task' AND invalidated_at IS NULL"
            )
        conn.commit()
    return {
        "next_after": task_ids[-1] if len(task_ids) == limit else None,
        "counts": dict(counts),
    }


def refresh_snapshots(settings: Any, after: str | None, limit: int) -> dict:
    """Publish task reality with the same qualification gate as the normal miner."""
    from brain.process_mining import compute_slice

    with get_pool(settings).connection() as conn:
        counts: Counter = Counter()
        if after is None:
            counts["legacy_only_tasks"] = conn.execute(
                "SELECT count(DISTINCT eo.object_key) FROM cmap.process_event_object eo "
                "JOIN cmap.process_event e ON e.id = eo.event_id "
                "LEFT JOIN cmap.clickup_process_capture cap ON cap.task_id = eo.object_key "
                "WHERE eo.object_type = 'task' AND eo.qualifier = 'subject' "
                "AND e.origin = 'clickup' AND e.retracted_at IS NULL AND cap.source_id IS NULL"
            ).fetchone()[0]
        functions = conn.execute(
            """
            SELECT DISTINCT COALESCE(function_id::text, '-') AS cursor
            FROM cmap.process_coverage WHERE object_type = 'task'
              AND COALESCE(function_id::text, '-') > %s
            ORDER BY cursor LIMIT %s
            """,
            (after or "", limit),
        ).fetchall()
        for (cursor,) in functions:
            lock_intake_source_changes(conn)
            snap = compute_slice(conn, "task", None if cursor == "-" else cursor)
            counts["slices"] += 1
            counts["qualified_slices"] += snap["coverage_qualified"]
            counts["qualifying_cases"] += snap["qualifying_case_count"]
            counts["excluded_cases"] += snap["excluded_unknown_count"]
        conn.commit()
    return {
        "next_after": functions[-1][0] if len(functions) == limit else None,
        "counts": dict(counts),
    }


_catalog_lock = Lock()
_catalog_cache: tuple[float, bool, Catalog] | None = None


def clear_catalog() -> None:
    global _catalog_cache
    with _catalog_lock:
        _catalog_cache = None


# A page takes minutes on a busy database; a 5-minute cache made nearly every
# page reload the whole catalog (#768). Capture changes still clear it.
CATALOG_TTL_SECONDS = 1800


def load_catalog(settings: Any, *, create_people: bool = False) -> Catalog:
    global _catalog_cache
    with _catalog_lock:
        if (
            _catalog_cache is None
            or monotonic() - _catalog_cache[0] > CATALOG_TTL_SECONDS
            or _catalog_cache[1] != create_people
        ):
            _catalog_cache = (
                monotonic(),
                create_people,
                _load_catalog(
                    get_pool(settings),
                    settings.clickup_api_token,
                    create_people=create_people,
                ),
            )
        return _catalog_cache[2]


def run(settings: Any, task_ids: list[str] | None = None) -> dict:
    """Normal worker path. Commits each page so retries can proceed safely.

    With ``task_ids``, only those tasks are projected; snapshots still refresh.
    """
    catalog = load_catalog(settings)
    counts: Counter = Counter()
    after = None
    if task_ids is None:
        while True:
            page = project_batch(settings, after, BATCH_SIZE, catalog)
            counts.update(page["counts"])
            after = page["next_after"]
            if not after:
                break
    else:
        ids = sorted(set(task_ids))
        for start in range(0, len(ids), BATCH_SIZE):
            chunk = ids[start : start + BATCH_SIZE]
            page = project_batch(settings, None, BATCH_SIZE, catalog, only=chunk)
            counts.update(page["counts"])
    after = None
    while True:
        page = refresh_snapshots(settings, after, 5)
        counts.update(page["counts"])
        after = page["next_after"]
        if not after:
            break
    return dict(counts)
