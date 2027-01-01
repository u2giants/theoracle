"""Read historical disagreements and apply question visibility."""

from __future__ import annotations

import uuid
from typing import Any

from brain.mail_privacy import shown_titles
from brain.relation_lookup import relation_ids_touching
from brain.visibility import source_visible_sql, written_from_visible_sql

GAP_WHY_PREFIX = "Sources disagree: "


KIND_TRUE = "true_contradiction"


KIND_POLICY_PRACTICE = "policy_vs_practice"


KIND_CYCLE = "precedes_cycle"


KIND_CHANGED = "changed_over_time"


CONFLICT_KINDS = (KIND_TRUE, KIND_POLICY_PRACTICE, KIND_CYCLE)


MAX_DISAGREEMENTS = 10


def question_shown_sql(
    alias: str, employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """True while this employee may read every document a question came from (#2139).

    An empty list means they are not known, and hides the question from everyone
    (#2342); so does no list on a question from a disagreement. No list on any
    other question means it was not written from documents.
    """
    shown, params = written_from_visible_sql(alias, employee_id)
    return (
        f"(cardinality({alias}.source_ids) > 0 OR {alias}.source_ids IS NULL "
        f"AND NOT starts_with(COALESCE({alias}.why, ''), '{GAP_WHY_PREFIX}')) AND {shown}",
        params,
    )


def _valid_uuids(values: Any) -> list[str]:
    """Return deduplicated canonical UUID strings, skipping malformed values."""
    if isinstance(values, (str, bytes)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        try:
            normalized = str(uuid.UUID(str(item).strip()))
        except (ValueError, AttributeError, TypeError):
            continue
        if normalized not in seen:
            seen.add(normalized)
            out.append(normalized)
    return out


_LIVE_CONFLICT_EVIDENCE = (
    "ra.valid_to IS NULL AND rb.valid_to IS NULL "
    "AND ra.retracted_at IS NULL AND rb.retracted_at IS NULL "
    "AND sa.retracted_at IS NULL AND sb.retracted_at IS NULL"
)


def _both_sides_visible(employee_id: str | None) -> tuple[str, list[Any]]:
    """Predicate for ``sa`` and ``sb``: a conflict is shown only to someone who may
    read both documents, because its summary blends them (#2081). Without an
    employee it means workspace documents only."""
    vis_a, params_a = source_visible_sql("sa", employee_id)
    vis_b, params_b = source_visible_sql("sb", employee_id)
    return f"({vis_a}) AND ({vis_b})", [*params_a, *params_b]


def _disagreement_rows(
    conn: Any, entity_ids: Any | None = None, *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Open conflict rows with both quoted statements and their source titles."""
    visible, visible_params = _both_sides_visible(employee_id)
    scoped_ids = _valid_uuids(entity_ids) if entity_ids is not None else None
    rows = conn.execute(
        "SELECT ct.id::text, ct.kind, ct.summary, "
        "ra.quote, ra.description, ra.rel_type, ra.stance, sa.title, sa.effective_date, "
        "rb.quote, rb.description, rb.rel_type, rb.stance, sb.title, sb.effective_date, "
        "sa.id::text, sb.id::text, ra.id = rb.id "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "WHERE ct.status = 'open' AND ct.kind = ANY(%s) "
        f"AND ({_LIVE_CONFLICT_EVIDENCE}) AND {visible} "
        "AND (%s::uuid[] IS NULL OR EXISTS ("
        "  SELECT 1 FROM cmap.relation r "
        "  JOIN cmap.mention m ON m.id IN (r.from_mention_id, r.to_mention_id) "
        "  WHERE r.id IN (ct.relation_a, ct.relation_b) "
        "  AND m.entity_id = ANY(%s::uuid[]))) "
        "ORDER BY ct.kind, sa.title",
        [list(CONFLICT_KINDS), *visible_params, scoped_ids, scoped_ids],
    ).fetchall()
    return [
        {
            "id": row[0],
            "kind": str(row[1]),
            "source_ids": [row[15], row[16]],
            # The same fact on both sides: employees dispute it (#520 G4).
            "disputed": bool(row[17]),
            "summary": str(row[2]),
            "relation_a": {
                "quote": str(row[3]),
                "description": str(row[4]),
                "rel_type": str(row[5]),
                "stance": str(row[6]),
                "source_title": str(row[7]),
                "effective_date": row[8].isoformat() if row[8] is not None else None,
            },
            "relation_b": {
                "quote": str(row[9]),
                "description": str(row[10]),
                "rel_type": str(row[11]),
                "stance": str(row[12]),
                "source_title": str(row[13]),
                "effective_date": row[14].isoformat() if row[14] is not None else None,
            },
        }
        for row in rows
    ]


def disagreement_evidence(
    conn: Any, entity_ids: Any | None = None, *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Open conflict summaries paired with both contributing sources.

    Reports and answers repeat these lines, so a withheld source is named by its
    system only (#2080)."""
    rows = _disagreement_rows(conn, entity_ids, employee_id=employee_id)[
        :MAX_DISAGREEMENTS
    ]
    titles = shown_titles(
        conn,
        {
            source_id: item[side]["source_title"]
            for item in rows
            for source_id, side in zip(
                item["source_ids"], ("relation_a", "relation_b"), strict=True
            )
        },
    )
    return [
        {
            "text": (
                f"{item['summary']} ({titles[item['source_ids'][0]]})"
                if item["disputed"]
                else f"sources disagree: {item['summary']} "
                f"({' vs '.join(titles[sid] for sid in item['source_ids'])})"
            ),
            "source_ids": item["source_ids"],
        }
        for item in rows
    ]


def disagreement_lines(
    conn: Any, entity_ids: Any | None = None, *, employee_id: str | None = None
) -> list[str]:
    """``sources disagree: ...`` lines for the open conflicts in scope."""
    return [
        item["text"]
        for item in disagreement_evidence(conn, entity_ids, employee_id=employee_id)
    ]


def list_rows(
    conn: Any, *, employee_id: str | None = None, timeline: bool | None = None
) -> list[dict[str, Any]]:
    """Contradiction rows ``employee_id`` may read, with both quoted statements.

    ``timeline`` picks only the recorded changes over time (True) or only the
    rest (False). They are most of the rows, and reading them all from a cold
    disk kept the few real conflicts waiting for half a minute (#1920).
    """
    part = ""
    if timeline is not None:
        part = f"AND ct.kind {'=' if timeline else '<>'} 'changed_over_time' "
    visible, visible_params = _both_sides_visible(employee_id)
    rows = conn.execute(
        "SELECT ct.id::text, ct.kind, ct.status, ct.summary, ct.resolution, "
        "ct.resolved_by::text, "
        "ra.id::text, ra.quote, ra.description, ra.rel_type, ra.stance, "
        "sa.id::text, sa.title, sa.effective_date, "
        "rb.id::text, rb.quote, rb.description, rb.rel_type, rb.stance, "
        "sb.id::text, sb.title, sb.effective_date "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        f"WHERE ct.kind NOT IN ('same', 'refinement') AND ct.repeats IS NULL {part}"
        f"AND (ct.status <> 'open' OR ({_LIVE_CONFLICT_EVIDENCE})) AND {visible} "
        "ORDER BY ct.status, ct.kind, sa.title",
        visible_params,
    ).fetchall()
    # One read for every row's names: two reads per row was 6,000 of them, and
    # the page did not open (#1920).
    members: dict[str, list[dict[str, str]]] = {}
    for rel_id, entity_id, name, entity_type in conn.execute(
        "SELECT DISTINCT r.id::text, m.entity_id::text, e.canonical_name, e.entity_type "
        "FROM cmap.relation r "
        "JOIN cmap.mention m ON m.id = ANY(ARRAY[r.from_mention_id, r.to_mention_id]) "
        "JOIN cmap.entity e ON e.id = m.entity_id "
        "WHERE r.id = ANY(%s::uuid[]) ORDER BY 1, 2",
        (list({rel_id for row in rows for rel_id in (row[6], row[14])}),),
    ).fetchall():
        members.setdefault(rel_id, []).append(
            {"id": entity_id, "name": str(name), "type": str(entity_type)}
        )
    # The other documents that say it too (#3256).
    also: dict[str, list[dict[str, str]]] = {}
    for known_id, source_id, title in conn.execute(
        "SELECT DISTINCT ct.repeats::text, s.id::text, s.title "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "JOIN cmap.source s ON s.id IN (sa.id, sb.id) "
        f"WHERE ct.repeats = ANY(%s::uuid[]) AND {_LIVE_CONFLICT_EVIDENCE} AND {visible} "
        "ORDER BY 1, 3, 2",
        [[row[0] for row in rows if row[1] != KIND_CHANGED], *visible_params],
    ).fetchall():
        also.setdefault(known_id, []).append({"id": source_id, "title": str(title)})
    items: list[dict[str, Any]] = []
    for row in rows:
        entities = list(
            {
                member["id"]: member
                for rel_id in (row[6], row[14])
                for member in members.get(rel_id, [])
            }.values()
        )
        items.append(
            {
                "id": row[0],
                "kind": str(row[1]),
                "status": str(row[2]),
                "summary": str(row[3]),
                "resolution": str(row[4]) if row[4] is not None else None,
                "resolved_by": row[5],
                "relation_a": {
                    "id": row[6],
                    "quote": str(row[7]),
                    "description": str(row[8]),
                    "rel_type": str(row[9]),
                    "stance": str(row[10]),
                    "source_id": row[11],
                    "source_title": str(row[12]),
                    "effective_date": row[13].isoformat()
                    if row[13] is not None
                    else None,
                },
                "relation_b": {
                    "id": row[14],
                    "quote": str(row[15]),
                    "description": str(row[16]),
                    "rel_type": str(row[17]),
                    "stance": str(row[18]),
                    "source_id": row[19],
                    "source_title": str(row[20]),
                    "effective_date": row[21].isoformat()
                    if row[21] is not None
                    else None,
                },
                "entity_ids": [entity["id"] for entity in entities],
                "entities": entities,
                "also_said_in": [
                    source for source in also.get(row[0], []) if source["id"] not in (row[11], row[19])
                ],
            }
        )
    return items


def _entity_contradictions_query(
    entity_id: str, employee_id: str | None = None
) -> tuple[str, list[Any]]:
    """Index-friendly contradiction lookup for one entity (#2289)."""
    rel_sql, rel_params = relation_ids_touching(entity_id)
    visible, visible_params = _both_sides_visible(employee_id)
    sql = (
        f"WITH touched AS MATERIALIZED ({rel_sql}), "
        "ct_ids AS ("
        "  SELECT ct.id FROM cmap.contradiction ct JOIN touched t ON t.id = ct.relation_a "
        "  UNION "
        "  SELECT ct.id FROM cmap.contradiction ct JOIN touched t ON t.id = ct.relation_b"
        ") "
        "SELECT DISTINCT ct.id::text, ct.kind, ct.status, ct.summary, ct.resolution, "
        "sa.title, sb.title, sa.id::text, sb.id::text "
        "FROM ct_ids "
        "JOIN cmap.contradiction ct ON ct.id = ct_ids.id "
        "JOIN cmap.relation ra ON ra.id = ct.relation_a "
        "JOIN cmap.relation rb ON rb.id = ct.relation_b "
        "JOIN cmap.chunk ca ON ca.id = ra.chunk_id "
        "JOIN cmap.chunk cb ON cb.id = rb.chunk_id "
        "JOIN cmap.source sa ON sa.id = ca.source_id "
        "JOIN cmap.source sb ON sb.id = cb.source_id "
        "WHERE ct.status <> 'resolved' AND ct.repeats IS NULL "
        "AND ct.kind NOT IN ('same', 'refinement') "
        f"AND (ct.status <> 'open' OR ({_LIVE_CONFLICT_EVIDENCE})) AND {visible} "
        "ORDER BY ct.kind, sa.title"
    )
    return sql, [*rel_params, *visible_params]


def entity_contradictions(
    conn: Any, entity_id: str, *, employee_id: str | None = None
) -> list[dict[str, Any]]:
    """Contradiction rows touching one entity that ``employee_id`` may read."""
    sql, params = _entity_contradictions_query(entity_id, employee_id)
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "id": row[0],
            "kind": str(row[1]),
            "status": str(row[2]),
            "summary": str(row[3]),
            "resolution": str(row[4]) if row[4] is not None else None,
            "source_a_title": str(row[5]),
            "source_b_title": str(row[6]),
            "source_a_id": row[7],
            "source_b_id": row[8],
        }
        for row in rows
    ]
