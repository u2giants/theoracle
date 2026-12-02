"""Concept-level authority rules (#768 Step 3.2). Zero model calls.

Loads active ``cmap.authority_rule`` rows and picks the ones whose scope
applies to a piece of evidence: a ``function`` rule by function key, an
``entity_type`` rule by entity type, a ``concept`` rule by the entity's
normalised canonical name. Scoring lives in ``brain.scoring``.
"""

from __future__ import annotations

from typing import Any

RULE_COLUMNS = (
    "id::text, scope_kind, scope_key, authoritative_origin, authoritative_system, "
    "authoritative_role, weight_multiplier, rationale, active, updated_by::text, "
    "updated_at"
)
RULE_FIELDS = (
    "id",
    "scope_kind",
    "scope_key",
    "authoritative_origin",
    "authoritative_system",
    "authoritative_role",
    "weight_multiplier",
    "rationale",
    "active",
    "updated_by",
    "updated_at",
)


def norm_key(value: str | None) -> str:
    return " ".join(str(value or "").strip().lower().split())


def rule_dict(row: tuple) -> dict[str, Any]:
    out = dict(zip(RULE_FIELDS, row, strict=True))
    out["weight_multiplier"] = float(out["weight_multiplier"])
    if out["updated_at"] is not None:
        out["updated_at"] = out["updated_at"].isoformat()
    return out


def load_active_rules(conn: Any) -> list[dict[str, Any]]:
    """Every active rule; empty when the table does not exist yet."""
    if conn.execute("SELECT to_regclass('cmap.authority_rule')").fetchone()[0] is None:
        return []
    rows = conn.execute(
        f"SELECT {RULE_COLUMNS} FROM cmap.authority_rule WHERE active "
        "ORDER BY scope_kind, scope_key"
    ).fetchall()
    return [rule_dict(row) for row in rows]


def rules_for(
    rules: list[dict[str, Any]],
    *,
    function_keys: set[str] | None = None,
    entity_types: set[str] | None = None,
    concepts: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The rules whose scope applies to evidence with these attributes."""
    wanted = {
        "function": {norm_key(x) for x in function_keys or set()},
        "entity_type": {norm_key(x) for x in entity_types or set()},
        "concept": {norm_key(x) for x in concepts or set()},
    }
    return [
        rule
        for rule in rules
        if norm_key(rule["scope_key"]) in wanted.get(rule["scope_kind"], set())
    ]


def entity_scopes(
    conn: Any, entity_ids: list[str]
) -> dict[str, tuple[str, str, set[str]]]:
    """entity id -> (entity_type, normalised canonical name, function keys)."""
    if not entity_ids:
        return {}
    out: dict[str, tuple[str, str, set[str]]] = {}
    for entity_id, entity_type, name in conn.execute(
        "SELECT id::text, entity_type, canonical_name FROM cmap.entity "
        "WHERE id = ANY(%s::uuid[])",
        (entity_ids,),
    ).fetchall():
        out[str(entity_id)] = (str(entity_type), norm_key(name), set())
    for entity_id, key in conn.execute(
        "SELECT ef.entity_id::text, f.key FROM cmap.entity_function ef "
        "JOIN cmap.function f ON f.id = ef.function_id "
        "WHERE ef.entity_id = ANY(%s::uuid[]) AND f.active",
        (entity_ids,),
    ).fetchall():
        if str(entity_id) in out:
            out[str(entity_id)][2].add(str(key))
    return out
