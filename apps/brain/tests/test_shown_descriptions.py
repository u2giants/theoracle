"""#2263: a name's description is shown only to who may open what it was written from."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import mention, source

from brain import visibility
from brain.visibility import shown_descriptions

READER = "00000000-0000-4000-8000-0000000000a1"


def _seed(db: Any) -> tuple[str, str, str]:
    """A name that two documents mention, described without a record of them."""
    first, second = source(db, "Synthetic first"), source(db, "Synthetic second")
    name = db.execute(
        "INSERT INTO cmap.entity (entity_type, canonical_name, description, mention_count, "
        "source_count) VALUES ('Issue', 'Synthetic name', 'private words', 2, 2) "
        "RETURNING id::text"
    ).fetchone()[0]
    for one in (first, second):
        mention(db, one, name, "Synthetic name", "Issue", "Synthetic name is mentioned.")
    db.commit()
    return name, first, second


def _close(db: Any, source_id: str, allowed: list[str] | None = None) -> None:
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = %s::uuid[] WHERE id = %s",
        (allowed or [], source_id),
    )
    db.commit()


def _written_from(db: Any, name: str, *source_ids: str) -> None:
    db.execute(
        "UPDATE cmap.entity SET description_sources = %s::uuid[] WHERE id = %s",
        (list(source_ids), name),
    )
    db.commit()


def test_without_a_record_one_closed_document_hides_it(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    name, first, _ = _seed(db)
    assert shown_descriptions(db, [name]) == {name}
    _close(db, first, [READER])
    assert shown_descriptions(db, [name]) == set()
    assert shown_descriptions(db, [name], READER) == {name}  # may open that document
    _close(db, first)
    assert shown_descriptions(db, [name], READER) == set()
    db.execute("UPDATE cmap.source SET visibility_scope = 'workspace'")
    assert shown_descriptions(db, [name]) == {name}
    monkeypatch.setattr(visibility, "MAX_MENTIONS_CHECKED", 1)  # too many to check
    assert shown_descriptions(db, [name]) == set()


def test_with_a_record_only_its_documents_count(db: Any) -> None:
    name, first, second = _seed(db)
    _written_from(db, name, second)
    _close(db, first)
    assert shown_descriptions(db, [name]) == {name}
    _written_from(db, name, first, second)
    assert shown_descriptions(db, [name]) == set()
    # Withdrawn for a newer copy that is open: still shown. Withdrawn alone: not.
    newer = source(db, "Synthetic newer")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'workspace', retracted_at = now(), "
        "replaced_by = %s WHERE id = %s",
        (newer, first),
    )
    assert shown_descriptions(db, [name]) == {name}
    db.execute("UPDATE cmap.source SET replaced_by = NULL WHERE id = %s", (first,))
    assert shown_descriptions(db, [name]) == set()


def test_no_reader_gives_a_hidden_description(
    db: Any, client: TestClient, admin_headers: dict[str, str]
) -> None:
    from brain.api.mcp_capabilities import get_entity_context
    from brain.insights import _top_issues

    name, first, _ = _seed(db)
    db.execute(
        "INSERT INTO cmap.translation (kind, ref_id, field, lang, text) "
        "VALUES ('entity', %s, 'description', 'zh-CN', 'private words')",
        (name,),
    )
    function = db.execute("SELECT id FROM cmap.function LIMIT 1").fetchone()
    if function is None:
        function = db.execute(
            "INSERT INTO cmap.function (key, name) VALUES ('synthetic', 'Synthetic') RETURNING id"
        ).fetchone()
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) VALUES (%s, %s, 1)",
        (name, function[0]),
    )
    db.commit()

    def given() -> list[str]:
        page = client.get(f"/entities/{name}", headers=admin_headers)
        assert page.status_code == 200, page.text
        return [
            page.text,
            str(get_entity_context({"entity_id": name})),
            str(_top_issues(db)),
        ]

    assert all("private words" in text for text in given())
    _close(db, first)
    texts = given()
    assert all("private words" not in text and "Synthetic name" in text for text in texts)
