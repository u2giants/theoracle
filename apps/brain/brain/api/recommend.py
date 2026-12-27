"""Recommendation endpoints (plan step 13).

``GET /recommendations`` lists the cards for every logged-in employee, the most
worthwhile first (#520 I3); rejected and merged cards are hidden, and so is
every card written from a source this employee may not read (#2263).
``POST /recommendations/{id}/status`` (admin) records the decision with an
owner, a date and a note. Marking one done schedules Oracle's own checks.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from brain.api.deps import User, current_user, require_admin
from brain.api.map import _source_titles
from brain.db import get_pool
from brain.metrics import describe, load_metrics, monthly, recent_change
from brain.recommend.follow_up import card_shown_sql, record_status
from brain.visibility import written_from_visible_sql

router = APIRouter()


class StatusBody(BaseModel):
    """New status for one recommendation."""

    status: Literal["proposed", "accepted", "rejected", "running", "implemented", "measured"]
    note: str | None = Field(default=None, max_length=2000)
    owner: str | None = Field(default=None, max_length=200)
    target_date: date | None = None


def _json(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, str) else raw


def _cited(items: list[dict[str, Any]]) -> set[str]:
    return {
        str(source_id)
        for item in items
        for key in ("support", "against")
        for source_id in item.get(key) or []
    }


# How much of the benefit is left after the work of the cheapest real change.
EFFORT_SHARE = {"low": 1.0, "med": 0.6, "high": 0.3}


def _worsening(metric: dict[str, Any] | None) -> float:
    """Share by which the linked number got worse lately, 0 to 1."""
    if metric is None:
        return 0.0
    change = recent_change(metric)
    if change is None or metric["better"] is None or not change[1]:
        return 0.0
    moved = (change[0] - change[1]) / abs(change[1])
    return min(max(moved if metric["better"] == "lower" else -moved, 0.0), 1.0)


def _worth(
    insight_score: float | None,
    breadth: int,
    sources: int,
    options: list[dict[str, Any]],
    metric: dict[str, Any] | None = None,
) -> float:
    """Weak point score x departments touched x ease of the easiest change.

    A linked number that is getting worse raises it, at most twofold (#520 J2).

    A card without a weak point is scored the way a weak point seen in one place
    is (``Insight.score``).
    """
    score = insight_score if insight_score is not None else 10.0 + min(sources, 50)
    shares = [
        EFFORT_SHARE.get(str(o.get("effort")), EFFORT_SHARE["med"])
        for o in options
        if not o.get("includes_no_change")
    ]
    ease = max(shares, default=EFFORT_SHARE["med"])
    return score * max(breadth, 1) * ease * (1 + _worsening(metric))


def _follow_up(conn: Any) -> tuple[dict[str, list[Any]], dict[str, list[Any]]]:
    """Status history and checks per recommendation, oldest first."""
    history: dict[str, list[Any]] = {}
    for rec_id, status, note, at in conn.execute(
        "SELECT recommendation_id::text, status, note, changed_at "
        "FROM cmap.recommendation_event ORDER BY changed_at, id"
    ).fetchall():
        history.setdefault(rec_id, []).append(
            {"status": status, "note": note, "at": at.isoformat()}
        )
    checks: dict[str, list[Any]] = {}
    for rec_id, days, due, checked, verdict, summary in conn.execute(
        "SELECT recommendation_id::text, after_days, due_at, checked_at, verdict, summary "
        "FROM cmap.recommendation_check ORDER BY after_days"
    ).fetchall():
        checks.setdefault(rec_id, []).append(
            {
                "after_days": days,
                "due_at": due.isoformat(),
                "checked_at": checked.isoformat() if checked else None,
                "verdict": verdict,
                "summary": summary,
            }
        )
    return history, checks


@router.get("/recommendations")
def list_recommendations(
    user: Annotated[User, Depends(current_user)],
) -> dict[str, Any]:
    """Every open recommendation, the most worthwhile first."""
    insight_sql, insight_params = written_from_visible_sql("i", user.employee_id)
    card_sql, card_params = card_shown_sql("r", user.employee_id)
    kept_sql, kept_params = card_shown_sql("kept", user.employee_id)
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT r.id::text, r.community_id::text, c.title, r.problem, r.explanations, "
            "r.options, r.experiment, r.status, r.created_at, r.source_ids::text[], "
            "r.owner, r.target_date, r.decision_note, r.decided_at, "
            "i.id::text, i.title, i.score, cardinality(i.function_ids), i.evidence->'flows', "
            "r.metric_id::text "
            "FROM cmap.recommendation r LEFT JOIN cmap.community c ON c.id = r.community_id "
            f"LEFT JOIN cmap.insight i ON i.id = r.insight_id AND {insight_sql} "
            f"WHERE r.status <> 'rejected' AND {card_sql} "
            # A merged card may stand in for a hidden card unless it was rejected.
            "AND NOT EXISTS (SELECT 1 FROM cmap.recommendation kept "
            f"WHERE kept.id = r.merged_into AND (kept.status = 'rejected' OR {kept_sql}))",
            [*insight_params, *card_params, *kept_params],
        ).fetchall()
        history, checks = _follow_up(conn)
        metrics = {m["id"]: m for m in load_metrics(conn) if monthly(m)}
        parsed = [
            (row, _json(row[4]) or [], _json(row[5]) or [], _json(row[6]) or {})
            for row in rows
        ]
        all_ids: set[str] = set()
        for row, explanations, options, experiment in parsed:
            all_ids |= _cited([*explanations, *options, experiment]) | set(row[9])
        titles = _source_titles(conn, all_ids, employee_id=user.employee_id)
    cards: list[dict[str, Any]] = []
    for row, explanations, options, experiment in parsed:
        metric = metrics.get(row[19])
        cited = [*explanations, *options, experiment]
        sources = sorted((_cited(cited) | set(row[9])) & titles.keys())
        for item in cited:
            for key in ("support", "against") if "hypothesis" in item else ("support",):
                item[key] = [
                    {"id": source_id, "title": titles[source_id]}
                    for source_id in item.get(key) or []
                    if source_id in titles
                ]
        cards.append(
            {
                "id": row[0],
                "community_id": row[1],
                "community_title": row[2],
                "problem": row[3],
                "explanations": explanations,
                "options": options,
                "experiment": experiment,
                "status": row[7],
                "created_at": row[8].isoformat() if row[8] else None,
                "owner": row[10],
                "target_date": row[11].isoformat() if row[11] else None,
                "decision_note": row[12],
                "decided_at": row[13].isoformat() if row[13] else None,
                "weak_point": (
                    {"id": row[14], "title": row[15], "flows": row[18] or []}
                    if row[14]
                    else None
                ),
                "history": history.get(row[0], []),
                "checks": checks.get(row[0], []),
                "size": describe(metric) if metric else None,
                "worth": round(
                    _worth(row[16], row[17] or 0, len(sources), options, metric), 1
                ),
                "source_count": len(sources),
                "sources": [
                    {"id": source_id, "title": titles[source_id]}
                    for source_id in sources
                ],
            }
        )
    cards.sort(
        key=lambda card: (-card["worth"], -card["source_count"], card["created_at"] or "")
    )
    return {"recommendations": cards, "is_admin": user.is_admin}


@router.post("/recommendations/{recommendation_id}/status")
def set_status(
    recommendation_id: str,
    body: StatusBody,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    """Admin: record a decision or its progress; every change is kept."""
    try:
        rec_id = str(UUID(recommendation_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail="invalid recommendation id"
        ) from exc
    with get_pool().connection() as conn:
        found = record_status(
            conn,
            rec_id,
            body.status,
            note=(body.note or "").strip() or None,
            by=user.employee_id,
            owner=(body.owner or "").strip() or None,
            target_date=body.target_date,
        )
        conn.commit()
    if not found:
        raise HTTPException(status_code=404, detail="recommendation not found")
    return {"id": rec_id, "status": body.status}
