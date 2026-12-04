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

# NULL scope counts every row once, including rows assigned to zero or several
# functions. Scoped relation membership comes from chunks, coverage from entities.
_MIX = f"""
WITH functions AS (
  SELECT id, key, name, sort FROM cmap.function
  WHERE CASE WHEN %(fid)s::uuid IS NULL THEN active ELSE id = %(fid)s::uuid END
), active_edges AS (
  SELECT r.chunk_id, r.rel_type, mf.entity_id AS from_id, mt.entity_id AS to_id,
         ef.entity_type AS from_type, et.entity_type AS to_type
  FROM cmap.relation r
  JOIN cmap.mention mf ON mf.id = r.from_mention_id
  JOIN cmap.mention mt ON mt.id = r.to_mention_id
  LEFT JOIN cmap.entity ef ON ef.id = mf.entity_id
  LEFT JOIN cmap.entity et ON et.id = mt.entity_id
  WHERE {_ACTIVE}
    AND (%(fid)s::uuid IS NULL OR EXISTS (
      SELECT 1 FROM cmap.chunk_function cf
      WHERE cf.chunk_id = r.chunk_id AND cf.function_id = %(fid)s::uuid))
), edges AS (
  SELECT NULL::uuid AS fid, e.* FROM active_edges e WHERE %(fid)s::uuid IS NULL
  UNION ALL
  SELECT cf.function_id, e.* FROM active_edges e
  JOIN cmap.chunk_function cf ON cf.chunk_id = e.chunk_id
  JOIN functions f ON f.id = cf.function_id
), counts AS (
  SELECT fid, rel_type, count(*) AS n,
    count(*) FILTER (WHERE (from_type = ANY(%(actor)s) AND to_type = ANY(%(work)s))
                        OR (to_type = ANY(%(actor)s) AND from_type = ANY(%(work)s))) AS who,
    count(*) FILTER (WHERE from_type = ANY(%(step)s) AND to_type = ANY(%(step)s)
                       AND (from_type = 'Step' OR to_type = 'Step')) AS steps
  FROM edges GROUP BY fid, rel_type
), totals AS (
  SELECT fid, jsonb_object_agg(rel_type, n) AS by_type,
         sum(who) AS who, sum(steps) AS steps
  FROM counts GROUP BY fid
), linked AS (
  SELECT fid, from_id AS id FROM edges UNION SELECT fid, to_id FROM edges
), entities AS (
  SELECT NULL::uuid AS fid, id, entity_type FROM cmap.entity
  WHERE %(fid)s::uuid IS NULL AND entity_type = ANY(%(cov)s)
  UNION ALL
  SELECT x.function_id, e.id, e.entity_type FROM cmap.entity_function x
  JOIN functions f ON f.id = x.function_id
  JOIN cmap.entity e ON e.id = x.entity_id WHERE e.entity_type = ANY(%(cov)s)
), coverage AS (
  SELECT e.fid, e.entity_type, count(*) AS n, count(l.id) AS with_relation
  FROM entities e
  LEFT JOIN linked l ON l.id = e.id AND l.fid IS NOT DISTINCT FROM e.fid
  GROUP BY e.fid, e.entity_type
), coverage_by_scope AS (
  SELECT fid, jsonb_object_agg(entity_type, jsonb_build_array(n, with_relation)) AS counts
  FROM coverage GROUP BY fid
), scopes AS (
  SELECT id, key, name, sort FROM functions
  UNION ALL SELECT NULL::uuid, NULL, NULL, NULL WHERE %(fid)s::uuid IS NULL
)
SELECT s.id::text, s.key, s.name, t.by_type, t.who, t.steps, c.counts
FROM scopes s
LEFT JOIN totals t ON t.fid IS NOT DISTINCT FROM s.id
LEFT JOIN coverage_by_scope c ON c.fid IS NOT DISTINCT FROM s.id
ORDER BY s.sort, s.name
"""


def _summary(by_type: dict, who: int, steps: int, counts: dict) -> dict[str, Any]:
    total = sum(by_type.values())
    catch_all = by_type.get(CATCH_ALL, 0)
    coverage = {}
    for kind in COVERAGE_TYPES:
        count, linked = counts.get(kind, (0, 0))
        coverage[kind] = {
            "total": count,
            "with_relation": linked,
            "share": round(linked / count, 4) if count else 0.0,
        }
    return {
        "total": total,
        "by_type": dict(sorted(by_type.items(), key=lambda item: -item[1])),
        "catch_all": catch_all,
        "catch_all_share": round(catch_all / total, 4) if total else 0.0,
        "who_does_what": int(who),
        "step_to_step": int(steps),
        "coverage": coverage,
    }


def relation_mix(conn: Any, function_id: str | None = None) -> dict[str, Any]:
    """Report all active functions, or just the requested function.

    A scoped person-role link counts once if either endpoint belongs to it.
    """
    rows = conn.execute(
        _MIX,
        {
            "fid": function_id,
            "actor": list(ACTOR_TYPES),
            "work": list(WORK_TYPES),
            "step": list(STEP_TYPES),
            "cov": list(COVERAGE_TYPES),
        },
    ).fetchall()
    overall = _summary({}, 0, 0, {})
    functions = []
    for fid, key, name, by_type, who, steps, counts in rows:
        summary = _summary(by_type or {}, who or 0, steps or 0, counts or {})
        if fid is None or function_id is not None:
            overall = summary
        if fid is not None:
            functions.append({"id": fid, "key": key, "name": name, **summary})
    links = conn.execute(
        """
        SELECT count(*) FROM cmap.person_role_map m
        WHERE %(fid)s::uuid IS NULL OR EXISTS (
          SELECT 1 FROM cmap.entity_function x WHERE x.function_id = %(fid)s::uuid
            AND x.entity_id IN (m.person_entity_id, m.role_entity_id))
        """,
        {"fid": function_id},
    ).fetchone()
    return {"overall": overall, "person_role_links": int(links[0]), "functions": functions}
