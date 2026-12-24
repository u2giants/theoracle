"""ClickUp typed custom-field decoding and formatting (#768 Step 6).

Decodes populated ClickUp custom fields without dropping falsy numeric ``0``
or boolean ``False`` values, resolves ``drop_down`` (by ``orderindex`` or
option ``id``) and ``labels`` (by option UUID ``id``), handles timezone-aware
and ``date_only`` dates, marks missing/deleted option IDs explicitly as
``unresolved_option(...)``, and renders deterministic ``Field [<id>] <name>: <value>``
header lines for ``brain.intake.clickup.header_text``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from brain.graph_ms import get_retry
from brain.intake.sizing import CLICKUP

logger = logging.getLogger(__name__)

_WS_RE = re.compile(r"\s+")
UNRESOLVED_PREFIX = "unresolved_option("


def _one_line(value: Any) -> str:
    if value is None:
        return ""
    return _WS_RE.sub(" ", str(value)).strip()


def _is_unset(value: Any) -> bool:
    """True only when a ClickUp field value is genuinely unset.

    Crucially preserves integer ``0``, float ``0.0``, string ``"0"``, and
    boolean ``False`` as populated values.
    """
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return False
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0
    return False


@dataclass(frozen=True)
class DecodedCustomField:
    field_id: str
    name: str
    field_type: str
    display_value: str
    raw_value: Any
    date_precision: str | None = None
    unresolved: bool = False
    semantic_role: str | None = None

    def to_header_line(self) -> str:
        return f"Field [{self.field_id}] {_one_line(self.name)}: {_one_line(self.display_value)}"


def fetch_list_fields(
    client: httpx.Client,
    list_id: str,
    *,
    cache: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch and index custom field definitions for one ClickUp list by field ID."""
    lid = str(list_id or "")
    if not lid:
        return {}
    if cache is not None and lid in cache:
        return cache[lid]
    try:
        resp = get_retry(client, f"{CLICKUP}/list/{lid}/field").json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 404):
            mapping: dict[str, dict[str, Any]] = {}
            if cache is not None:
                cache[lid] = mapping
            return mapping
        raise
    fields = resp.get("fields") or []
    mapping = {
        str(f["id"]): f
        for f in fields
        if isinstance(f, dict) and f.get("id") is not None
    }
    if cache is not None:
        cache[lid] = mapping
    return mapping


def _semantic_role(field_name: str) -> str | None:
    norm = _one_line(field_name).casefold()
    if not norm:
        return None
    if "customer" in norm or "retailer" in norm:
        return "customer"
    if "buyer" in norm:
        return "buyer_role"
    if "sample" in norm:
        return "sample_request"
    return None


def _merged_type_config(
    cf: dict[str, Any], list_schema: dict[str, dict[str, Any]] | None
) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    fid = str(cf.get("id") or "")
    if list_schema and fid in list_schema:
        sc = list_schema[fid].get("type_config")
        if isinstance(sc, dict):
            cfg.update(sc)
    local_cfg = cf.get("type_config")
    if isinstance(local_cfg, dict):
        # Preserve local keys while falling back to list options if local lacks options.
        for k, v in local_cfg.items():
            if k == "options" and not v and cfg.get("options"):
                continue
            cfg[k] = v
    return cfg


def _resolve_dropdown(val: Any, cfg: dict[str, Any]) -> tuple[str, bool]:
    options = [opt for opt in (cfg.get("options") or []) if isinstance(opt, dict)]
    if isinstance(val, dict):
        if val.get("name"):
            return str(val["name"]), False
        if val.get("label"):
            return str(val["label"]), False
        raw_lookup = (
            val.get("orderindex")
            if val.get("orderindex") is not None
            else val.get("id")
        )
    else:
        raw_lookup = val

    for opt in options:
        if opt.get("id") is not None and str(opt["id"]) == str(raw_lookup):
            return str(opt.get("name") or opt.get("label") or opt["id"]), False
        oi = opt.get("orderindex")
        if oi is not None:
            if oi == raw_lookup or str(oi) == str(raw_lookup):
                return str(opt.get("name") or opt.get("label") or oi), False

    return f"unresolved_option({raw_lookup})", True


def _resolve_labels(val: Any, cfg: dict[str, Any]) -> tuple[str, bool]:
    options = [opt for opt in (cfg.get("options") or []) if isinstance(opt, dict)]
    by_id = {
        str(opt["id"]): str(opt.get("label") or opt.get("name") or opt["id"])
        for opt in options
        if opt.get("id") is not None
    }
    by_idx = {
        str(opt["orderindex"]): str(
            opt.get("label") or opt.get("name") or opt["orderindex"]
        )
        for opt in options
        if opt.get("orderindex") is not None
    }
    items = val if isinstance(val, list) else [val]
    parts: list[str] = []
    any_unresolved = False
    for item in items:
        if isinstance(item, dict):
            if item.get("label") or item.get("name"):
                parts.append(str(item.get("label") or item.get("name")))
                continue
            key = str(
                item.get("id")
                if item.get("id") is not None
                else item.get("orderindex", "")
            )
        else:
            key = str(item)
        if key in by_id:
            parts.append(by_id[key])
        elif key in by_idx:
            parts.append(by_idx[key])
        else:
            parts.append(f"unresolved_option({key})")
            any_unresolved = True
    return ", ".join(parts), any_unresolved


def _decode_date(val: Any, cfg: dict[str, Any]) -> tuple[str, str]:
    raw = val.get("value") if isinstance(val, dict) else val
    try:
        ms = int(str(raw).strip())
        dt_utc = datetime.fromtimestamp(ms / 1000.0, tz=UTC)
    except (TypeError, ValueError, OSError):
        return _one_line(raw), "raw"

    tz_name = str(cfg.get("time_zone") or cfg.get("timezone") or "").strip()
    tz = UTC
    if tz_name:
        try:
            tz = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            tz = UTC
    dt_local = dt_utc.astimezone(tz)
    include_time = bool(cfg.get("include_time"))
    if include_time:
        return dt_local.isoformat(timespec="seconds"), "datetime"
    return dt_local.date().isoformat(), "date_only"


def _decode_number(val: Any, ftype: str, cfg: dict[str, Any]) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        num_str = str(val)
    elif isinstance(val, float):
        num_str = str(int(val)) if val.is_integer() else str(val)
    else:
        num_str = _one_line(val)
    if ftype == "currency":
        ccy = str(cfg.get("currency_type") or cfg.get("default") or "").strip()
        return f"{ccy} {num_str}".strip() if ccy else num_str
    return num_str


def _decode_users(val: Any) -> str:
    items = val if isinstance(val, list) else [val]
    names: list[str] = []
    for item in items:
        if isinstance(item, dict):
            label = item.get("username") or item.get("email") or item.get("id")
            if label is not None and str(label).strip():
                names.append(str(label).strip())
        elif item is not None and str(item).strip():
            names.append(str(item).strip())
    return ", ".join(names)


def _decode_relationships(val: Any) -> str:
    items = val if isinstance(val, list) else [val]
    parts: list[str] = []
    for item in items:
        if isinstance(item, dict):
            tid = item.get("id") or item.get("task_id")
            tname = item.get("name") or item.get("title")
            if tname and tid:
                parts.append(f"{tname} ({tid})")
            elif tname or tid:
                parts.append(str(tname or tid))
        elif item is not None:
            parts.append(str(item))
    return ", ".join(parts)


def _decode_attachments(val: Any) -> str:
    items = val if isinstance(val, list) else [val]
    names: list[str] = []
    for item in items:
        if isinstance(item, dict):
            label = (
                item.get("title")
                or item.get("name")
                or item.get("file_name")
                or item.get("filename")
                or item.get("url")
                or item.get("id")
            )
            if label:
                names.append(str(label))
        elif item is not None:
            names.append(str(item))
    return ", ".join(names)


def decode_custom_field(
    cf: dict[str, Any],
    *,
    list_schema: dict[str, dict[str, Any]] | None = None,
) -> DecodedCustomField | None:
    """Decode one ClickUp custom field dict into typed readable text."""
    if not isinstance(cf, dict):
        return None
    val = cf.get("value")
    if _is_unset(val):
        return None

    fid = str(cf.get("id") or "")
    if not fid:
        return None
    name = _one_line(cf.get("name") or fid) or fid
    ftype = str(cf.get("type") or "text").lower().strip()
    cfg = _merged_type_config(cf, list_schema)

    date_precision: str | None = None
    unresolved = False

    if ftype in ("drop_down", "dropdown"):
        display, unresolved = _resolve_dropdown(val, cfg)
    elif ftype in ("labels", "label"):
        display, unresolved = _resolve_labels(val, cfg)
    elif ftype == "checkbox":
        if isinstance(val, str):
            lowered = val.strip().lower()
            if lowered in ("false", "0", "no"):
                display = "false"
            elif lowered in ("true", "1", "yes"):
                display = "true"
            else:
                display = lowered
        else:
            display = "true" if bool(val) else "false"
    elif ftype == "date":
        display, date_precision = _decode_date(val, cfg)
    elif ftype in (
        "number",
        "currency",
        "progress",
        "manual_progress",
        "emoji",
        "rating",
    ):
        if ftype == "emoji" and isinstance(val, dict):
            display = _one_line(val.get("value") or val.get("code_point") or val)
        else:
            display = _decode_number(val, ftype, cfg)
    elif ftype == "users":
        display = _decode_users(val)
    elif ftype in ("tasks", "relationship", "list_relationship"):
        display = _decode_relationships(val)
    elif ftype in ("attachment", "attachments", "file", "files"):
        display = _decode_attachments(val)
    elif ftype == "location" and isinstance(val, dict):
        display = _one_line(
            val.get("formatted_address")
            or val.get("address")
            or val.get("location")
            or val
        )
    elif isinstance(val, dict):
        display = _one_line(
            val.get("value")
            or val.get("name")
            or val.get("label")
            or val.get("text")
            or val
        )
    elif isinstance(val, list):
        display = ", ".join(_one_line(item) for item in val if not _is_unset(item))
    else:
        display = _one_line(val)

    if _is_unset(display):
        return None

    return DecodedCustomField(
        field_id=fid,
        name=name,
        field_type=ftype,
        display_value=display,
        raw_value=val,
        date_precision=date_precision,
        unresolved=unresolved,
        semantic_role=_semantic_role(name),
    )


def decode_task_custom_fields(
    task: dict[str, Any],
    *,
    list_schema: dict[str, dict[str, Any]] | None = None,
) -> list[DecodedCustomField]:
    """Decode all populated custom fields on one ClickUp task in deterministic order."""
    decoded: list[DecodedCustomField] = []
    for cf in task.get("custom_fields") or []:
        if not isinstance(cf, dict):
            continue
        item = decode_custom_field(cf, list_schema=list_schema)
        if item is not None:
            decoded.append(item)
    return decoded


def format_custom_field_lines(
    task: dict[str, Any],
    *,
    list_schema: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Return formatted ``Field [<id>] <name>: <value>`` header lines for a task."""
    return [
        d.to_header_line()
        for d in decode_task_custom_fields(task, list_schema=list_schema)
    ]
