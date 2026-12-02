"""Admin CRUD for CSV/XLSX structured mappings (context-layer Step 2.2)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Json
from pydantic import BaseModel, Field

from brain.api.deps import User, require_admin
from brain.db import get_pool
from brain.extract.events import prune_coverage
from brain.extract.structured import (
    MappingError,
    active_mappings,
    delete_mapping_rows,
    validate_mapping,
)

router = APIRouter()


class MappingIn(BaseModel):
    name: str
    match_filename_pattern: str
    primary_entity_type: str
    key_col: str
    entity_type_col: str | None = None
    column_map: dict[str, dict[str, Any]] = Field(default_factory=dict)
    event_col_map: dict[str, Any] = Field(default_factory=dict)
    function_id: UUID | None = None
    active: bool = True


@router.get("/structured-mappings")
def list_mappings(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT id::text, name, match_filename_pattern, entity_type_col, "
            "primary_entity_type, key_col, column_map, event_col_map, function_id::text, active, "
            "updated_at FROM cmap.structured_mapping ORDER BY name"
        )
        names = [d.name for d in rows.description]
        items = [dict(zip(names, r, strict=True)) for r in rows.fetchall()]
    return {"mappings": items, "active": sum(1 for i in items if i["active"])}


@router.post("/structured-mappings")
def upsert_mapping(
    body: MappingIn, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    data = body.model_dump()
    data["name"] = data["name"].strip()
    try:
        validate_mapping(data)
    except MappingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with get_pool().connection() as conn:
        if (
            data["function_id"] is not None
            and not conn.execute(
                "SELECT 1 FROM cmap.function WHERE id = %s", (data["function_id"],)
            ).fetchone()
        ):
            raise HTTPException(status_code=422, detail="function_id is unknown")
        row = conn.execute(
            "INSERT INTO cmap.structured_mapping (name, match_filename_pattern, "
            "entity_type_col, primary_entity_type, key_col, column_map, event_col_map, "
            "function_id, active) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (name) DO UPDATE SET match_filename_pattern = EXCLUDED.match_filename_pattern, "
            "entity_type_col = EXCLUDED.entity_type_col, "
            "primary_entity_type = EXCLUDED.primary_entity_type, key_col = EXCLUDED.key_col, "
            "column_map = EXCLUDED.column_map, event_col_map = EXCLUDED.event_col_map, "
            "function_id = EXCLUDED.function_id, "
            "active = EXCLUDED.active, updated_at = now() RETURNING id::text",
            (
                data["name"],
                data["match_filename_pattern"],
                data["entity_type_col"],
                data["primary_entity_type"],
                data["key_col"],
                Json(data["column_map"]),
                Json(data["event_col_map"]),
                data["function_id"],
                data["active"],
            ),
        ).fetchone()
        conn.commit()
    return {"id": row[0]}


@router.delete("/structured-mappings/{mapping_id}")
def delete_mapping(
    mapping_id: UUID, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    with get_pool().connection() as conn:
        row = conn.execute(
            "DELETE FROM cmap.structured_mapping WHERE id = %s RETURNING name",
            (mapping_id,),
        ).fetchone()
        n = 0
        if row is not None:
            n = 1
            # Everything the mapping produced goes with it.
            if delete_mapping_rows(conn, row[0]):
                prune_coverage(conn)
                conn.execute(
                    "INSERT INTO cmap.job (kind, payload) SELECT 'project', '{}'::jsonb "
                    "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'project' "
                    "AND state = 'queued')"
                )
        conn.commit()
    if not n:
        raise HTTPException(status_code=404, detail="mapping not found")
    return {"deleted": str(mapping_id)}


__all__ = ["router", "active_mappings"]
