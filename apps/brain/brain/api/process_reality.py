"""Process reality API (#768 Step 9.2): observed paths and conformance rules.

``GET /process-reality`` returns the current snapshot per slice with its
denominator, unknown count and qualification. Unqualified slices return
counts only, never paths or rule outcomes. ``/conformance-rules`` is admin-only.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from brain.api.deps import User, current_user, require_admin
from brain.config import get_settings
from brain.db import LIVE_SOURCE_SQL, get_pool
from brain.process_mining import variants_for_zoom

router = APIRouter()

ObjectType = Literal[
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
]
RuleKind = Literal[
    "precedence",
    "response",
    "absence_after",
    "max_duration",
    "forbidden_actor_pair",
    "attribute_threshold",
    "allowed_role",
]


def reality(
    object_type: str | None = None,
    function_id: str | None = None,
    coverage_pct: float = 0.8,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Current snapshots, sliced to the requested coverage zoom."""
    if not get_settings().brain_process_mining_enabled:
        return {"slices": []}
    where = ["s.invalidated_at IS NULL"]
    params: list[Any] = []
    if object_type:
        where.append("s.object_type = %s")
        params.append(object_type)
    if function_id:
        where.append("s.function_id = %s")
        params.append(function_id)
    if limit is not None:
        params.append(limit)
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT s.id::text, s.object_type, s.function_id::text, f.name, "
            "s.qualifying_case_count, s.excluded_unknown_count, s.coverage_qualified, "
            "s.coverage_regressed, s.case_count, s.variant_count, s.top_variants, "
            "s.dfg_edges, s.rework_loops, s.violations, s.rule_outcomes, s.computed_at, "
            "s.replay_manifest FROM cmap.process_reality_snapshot s "
            "LEFT JOIN cmap.function f ON f.id = s.function_id WHERE "
            + " AND ".join(where)
            + " ORDER BY s.object_type, f.name, s.id"
            + (" LIMIT %s" if limit is not None else ""),
            params,
        ).fetchall()
        event_ids = {
            ev["event_id"] for r in rows if r[6] and not r[7]
            for violation in (r[13] or [])[:50] for ev in violation.get("evidence", [])[:2]
        }
        evidence = {}
        if event_ids:
            live = conn.execute(
                "SELECT e.id::text, e.source_id::text, e.quote FROM cmap.process_event e "
                "JOIN cmap.source s ON s.id = e.source_id WHERE e.id = ANY(%s::uuid[]) "
                f"AND e.retracted_at IS NULL AND {LIVE_SOURCE_SQL}",
                (list(event_ids),),
            ).fetchall()
            evidence = {eid: {"event_id": eid, "source_id": sid, "quote": quote}
                        for eid, sid, quote in live}
    slices = []
    for r in rows:
        qualified = bool(r[6]) and not r[7]
        item: dict[str, Any] = {
            "snapshot_id": r[0],
            "object_type": r[1],
            "function_id": r[2],
            "function": r[3],
            "qualifying_case_count": r[4],
            "excluded_unknown_count": r[5],
            "coverage_qualified": qualified,
            "coverage_regressed": bool(r[7]),
            "case_count": r[8],
            "variant_count": r[9],
            "computed_at": r[15].isoformat(),
            "miner_version": (r[16] or {}).get("miner_version"),
        }
        if qualified:  # paths and rule outcomes only for qualified slices
            variants = variants_for_zoom(r[10] or [], coverage_pct)
            shown = {a for v in variants for a in v["path"]}
            item["coverage_pct"] = coverage_pct
            item["variants"] = variants
            item["dfg_edges"] = [
                {k: v for k, v in e.items() if k != "event_ids"}
                for e in (r[11] or [])
                if e["from"] in shown and e["to"] in shown
            ]
            item["rework_loops"] = r[12] or []
            item["rule_outcomes"] = r[14] or []
            item["violations"] = [
                {**v, "evidence": [evidence[e["event_id"]].copy() for e in v.get("evidence", [])[:2]
                                   if e["event_id"] in evidence]}
                for v in (r[13] or [])[:50]
            ]
        slices.append(item)
    return {"slices": slices}


@router.get("/process-reality")
def get_process_reality(
    user: Annotated[User, Depends(current_user)],
    object_type: ObjectType | None = None,
    function_id: str | None = None,
    coverage_pct: Annotated[float, Query(ge=0.5, le=1.0)] = 0.8,
) -> dict[str, Any]:
    return reality(object_type, function_id, coverage_pct)


@router.get("/process-reality/task-products")
def task_products(
    user: Annotated[User, Depends(current_user)],
    task_id: Annotated[str, Query(min_length=1, max_length=256)],
) -> dict[str, Any]:
    """Reach source-backed product identities from the task currently under analysis."""
    from brain.intake.clickup_products import current_products

    with get_pool().connection() as conn:
        return {"products": current_products(conn, task_id)}


class RuleBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    object_type: ObjectType
    rule_kind: RuleKind
    activity_a: str = Field(min_length=1)
    activity_b: str | None = None
    max_hours: float | None = Field(default=None, gt=0)
    filter_json: dict[str, Any] = Field(default_factory=dict)
    function_id: str | None = None
    rationale: str = ""
    active: bool = True


_COLS = (
    "name, object_type, rule_kind, activity_a, activity_b, max_hours, filter_json, "
    "function_id, rationale, active"
)


def _values(b: RuleBody) -> tuple[Any, ...]:
    from psycopg.types.json import Json  # noqa: PLC0415

    return (
        b.name,
        b.object_type,
        b.rule_kind,
        b.activity_a,
        b.activity_b,
        b.max_hours,
        Json(b.filter_json),
        b.function_id,
        b.rationale,
        b.active,
    )


def _rule_row(r: tuple[Any, ...]) -> dict[str, Any]:
    keys = ("id", *[c.strip() for c in _COLS.split(",")], "updated_at")
    out = dict(zip(keys, r, strict=True))
    out["updated_at"] = out["updated_at"].isoformat()
    return out


@router.get("/conformance-rules")
def list_rules(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT id::text, {_COLS.replace('function_id', 'function_id::text')}, "
            "updated_at FROM cmap.conformance_rule ORDER BY name"
        ).fetchall()
    return {"rules": [_rule_row(r) for r in rows]}


@router.post("/conformance-rules", status_code=201)
def create_rule(
    body: RuleBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        try:
            rid = conn.execute(
                f"INSERT INTO cmap.conformance_rule ({_COLS}) VALUES "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id::text",
                _values(body),
            ).fetchone()[0]
        except Exception as exc:  # unique name or rule-shape check
            raise HTTPException(status_code=422, detail="rule rejected") from exc
        conn.commit()
    return {"id": rid}


@router.put("/conformance-rules/{rule_id}")
def update_rule(
    rule_id: str, body: RuleBody, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        try:
            row = conn.execute(
                "UPDATE cmap.conformance_rule SET (" + _COLS + ", updated_at) = "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now()) WHERE id = %s RETURNING id::text",
                (*_values(body), rule_id),
            ).fetchone()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="rule rejected") from exc
        if row is None:
            raise HTTPException(status_code=404, detail="rule not found")
        conn.commit()
    return {"id": row[0]}


@router.delete("/conformance-rules/{rule_id}")
def delete_rule(
    rule_id: str, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        row = conn.execute(
            "DELETE FROM cmap.conformance_rule WHERE id = %s RETURNING id::text",
            (rule_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="rule not found")
        conn.commit()
    return {"deleted": row[0]}


@router.get("/item-journey")
def get_item_journey(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """#768 Task C: the end-to-end idea-to-customer-handover journey."""
    from brain.item_journey import build_journey  # noqa: PLC0415

    return build_journey()


@router.get("/item-journey/{item_number}")
def get_item_trace(
    item_number: str, user: Annotated[User, Depends(current_user)]
) -> dict[str, Any]:
    """#768: one item's idea-to-shipment journey with a citation per handoff."""
    from brain.item_trace import build_item_trace, public_trace  # noqa: PLC0415

    from brain.intake.mail_copies import mail_freshness_summary  # noqa: PLC0415

    try:
        trace = public_trace(build_item_trace(item_number))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # C2: the screen shows how current the mail behind the trace is (#768).
    with get_pool().connection() as conn:
        trace["records_freshness"] = mail_freshness_summary(conn)
    return trace
