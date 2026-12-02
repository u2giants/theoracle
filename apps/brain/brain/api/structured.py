"""Admin CRUD for CSV/XLSX structured mappings (context-layer Step 2.2)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Json
from pydantic import BaseModel, Field

from brain.api.deps import User, require_admin
from brain.db import get_pool
from brain.extract.structured import MappingError, active_mappings, validate_mapping

router = APIRouter()


class MappingIn(BaseModel):
    name: str
    match_filename_pattern: str
    primary_entity_type: str
    key_col: str
    entity_type_col: str | None = None
    column_map: dict[str, dict[str, Any]] = Field(default_factory=dict)
    function_id: UUID | None = None
    active: bool = True


@router.get("/structured-mappings")
def list_mappings(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT id::text, name, match_filename_pattern, entity_type_col, "
            "primary_entity_type, key_col, column_map, function_id::text, active, "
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
    try:
        validate_mapping(data)
    except MappingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.structured_mapping (name, match_filename_pattern, "
            "entity_type_col, primary_entity_type, key_col, column_map, function_id, active) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (name) DO UPDATE SET match_filename_pattern = EXCLUDED.match_filename_pattern, "
            "entity_type_col = EXCLUDED.entity_type_col, "
            "primary_entity_type = EXCLUDED.primary_entity_type, key_col = EXCLUDED.key_col, "
            "column_map = EXCLUDED.column_map, function_id = EXCLUDED.function_id, "
            "active = EXCLUDED.active, updated_at = now() RETURNING id::text",
            (
                data["name"],
                data["match_filename_pattern"],
                data["entity_type_col"],
                data["primary_entity_type"],
                data["key_col"],
                Json(data["column_map"]),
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
        n = conn.execute(
            "DELETE FROM cmap.structured_mapping WHERE id = %s", (mapping_id,)
        ).rowcount
        conn.commit()
    if not n:
        raise HTTPException(status_code=404, detail="mapping not found")
    return {"deleted": str(mapping_id)}


__all__ = ["router", "active_mappings"]
