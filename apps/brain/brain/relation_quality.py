"""Relation-quality metric (#768 Step 3.4). Read-only SQL, zero LLM.

``relation_mix`` says how much of the map is the vague catch-all
``APPLIES_TO`` versus real structural edges, overall and per business
function. A relation belongs to a function through its chunk
(``cmap.chunk_function``). Only active relations count: ``status='current'``
and not expired or retracted (Step 3.3).

"Who does what" counts relations with a Person or Role on one end and a
Process, Step or Decision on the other. Step 3.1's ``cmap.person_role_map``
links are not relations; they are reported separately as
``person_role_links``.
"""

from __future__ import annotations

from typing import Any

CATCH_ALL = "APPLIES_TO"
ACTOR_TYPES = ("Person", "Role")
WORK_TYPES = ("Process", "Step", "Decision")
STEP_TYPES = ("Step", "Process")
COVERAGE_TYPES = ("Person", "Role", "Process", "Step")

_ACTIVE = "r.status = 'current' AND r.valid_to IS NULL AND r.retracted_at IS NULL"

_EDGES = f"""
WITH edges AS (
  SELECT r.id, r.rel_type, ef.entity_type AS from_type, et.entity_type AS to_type,
         mf.entity_id AS from_id, mt.entity_id AS to_id
  FROM cmap.relation r
  JOIN cmap.mention mf ON mf.id = r.from_mention_id
  JOIN cmap.mention mt ON mt.id = r.to_mention_id
  LEFT JOIN cmap.entity ef ON ef.id = mf.entity_id
  LEFT JOIN cmap.entity et ON et.id = mt.entity_id
  WHERE {_ACTIVE}
    AND (%(fid)s::uuid IS NULL OR EXISTS (
      SELECT 1 FROM cmap.chunk_function cf
      WHERE cf.chunk_id = r.chunk_id AND cf.function_id = %(fid)s::uuid))
)
"""


def _summary(conn: Any, function_id: str | None) -> dict[str, Any]:
    params = {
        "fid": function_id,
        "actor": list(ACTOR_TYPES),
        "work": list(WORK_TYPES),
        "step": list(STEP_TYPES),
        "cov": list(COVERAGE_TYPES),
    }
    by_type = {
        row[0]: int(row[1])
        for row in conn.execute(
            _EDGES + "SELECT rel_type, count(*) FROM edges GROUP BY rel_type "
            "ORDER BY count(*) DESC",
            params,
        ).fetchall()
    }
    row = conn.execute(
        _EDGES
        + """
SELECT
  count(*) FILTER (WHERE (from_type = ANY(%(actor)s) AND to_type = ANY(%(work)s))
                      OR (to_type = ANY(%(actor)s) AND from_type = ANY(%(work)s))),
  count(*) FILTER (WHERE from_type = ANY(%(step)s) AND to_type = ANY(%(step)s)
                     AND (from_type = 'Step' OR to_type = 'Step'))
FROM edges
""",
        params,
    ).fetchone()
    coverage_rows = conn.execute(
        _EDGES
        + """
, linked AS (SELECT from_id AS id FROM edges UNION SELECT to_id FROM edges)
SELECT e.entity_type, count(*), count(l.id)
FROM cmap.entity e LEFT JOIN linked l ON l.id = e.id
WHERE e.entity_type = ANY(%(cov)s)
  AND (%(fid)s::uuid IS NULL OR EXISTS (
    SELECT 1 FROM cmap.entity_function x
    WHERE x.entity_id = e.id AND x.function_id = %(fid)s::uuid))
GROUP BY e.entity_type
""",
        params,
    ).fetchall()
    total = sum(by_type.values())
    coverage = {
        kind: {"total": 0, "with_relation": 0, "share": 0.0} for kind in COVERAGE_TYPES
    }
    for kind, count, linked in coverage_rows:
        coverage[kind] = {
            "total": int(count),
            "with_relation": int(linked),
            "share": round(int(linked) / int(count), 4) if count else 0.0,
        }
    return {
        "total": total,
        "by_type": by_type,
        "catch_all": by_type.get(CATCH_ALL, 0),
        "catch_all_share": round(by_type.get(CATCH_ALL, 0) / total, 4)
        if total
        else 0.0,
        "who_does_what": int(row[0] or 0),
        "step_to_step": int(row[1] or 0),
        "coverage": coverage,
    }


def relation_mix(conn: Any, function_id: str | None = None) -> dict[str, Any]:
    """The relation mix, overall plus one entry per active function.

    With ``function_id`` only that function is measured (``functions`` holds
    just it).
    """
    if function_id is not None:
        rows = conn.execute(
            "SELECT id::text, key, name FROM cmap.function WHERE id = %s",
            (function_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id::text, key, name FROM cmap.function WHERE active "
            "ORDER BY sort, name"
        ).fetchall()
    links = conn.execute("SELECT count(*) FROM cmap.person_role_map").fetchone()
    return {
        "overall": _summary(conn, function_id),
        "person_role_links": int(links[0]),
        "functions": [
            {"id": fid, "key": key, "name": name, **_summary(conn, fid)}
            for fid, key, name in rows
        ],
    }
