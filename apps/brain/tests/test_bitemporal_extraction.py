"""#768 Step 3.3 gate: deterministic bi-temporal expiry and the prior-context gate.

Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_flat import _seed_text
from test_project import _entity, _mention, _relation

from brain.config import Settings, get_settings
from brain.extract import relations as rel_mod
from brain.graph import project as project_mod
from brain.intake.retract import retract_or_delete_source_data
from brain.resolve.bitemporal import expire_exclusive_relations


def _exclusive(db: Any, rel_type: str = "OWNS") -> None:
    db.execute(
        "UPDATE cmap.relation_cardinality SET cardinality = 'exclusive_per_subject' "
        "WHERE rel_type = %s",
        (rel_type,),
    )
    db.commit()


def _owns(
    db: Any, tag: str, owner: str, owner_id: str, thing_id: str, date: str | None
) -> str:
    source = _seed_text(db, f"{owner} owns the sample budget.", tag)
    db.execute(
        "UPDATE cmap.source SET effective_date = %s WHERE id = %s", (date, source)
    )
    db.commit()
    _relation(
        db,
        source,
        _mention(db, source, "Artifact", "sample budget", thing_id),
        _mention(db, source, "Role", owner, owner_id),
        "OWNS",
        f"{tag} owner",
    )
    return source


def _state(db: Any) -> dict[str, tuple[Any, Any]]:
    rows = db.execute(
        "SELECT description, valid_to, superseded_by_relation_id::text FROM cmap.relation"
    ).fetchall()
    return {str(d): (v, s) for d, v, s in rows}


def test_exclusive_replacement_vs_corroboration_and_retraction_restore(db: Any) -> None:
    _exclusive(db)
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    beta = _entity(db, "Role", "Beta Lead")
    _owns(db, "old", "Alpha Lead", alpha, budget, "2026-01-10")
    _owns(db, "again", "Alpha Lead", alpha, budget, "2026-02-10")  # corroboration
    stats = expire_exclusive_relations(db)
    db.commit()
    assert stats["expired"] == 0 and stats["corroborated"] == 1
    assert all(v == (None, None) for v in _state(db).values())

    new_src = _owns(db, "new", "Beta Lead", beta, budget, "2026-03-01")
    stats = expire_exclusive_relations(db)
    db.commit()
    state = _state(db)
    new_id = db.execute(
        "SELECT id::text FROM cmap.relation WHERE description = 'new owner'"
    ).fetchone()[0]
    assert stats["expired"] == 2
    assert (
        str(state["old owner"][0]) == "2026-03-01" and state["old owner"][1] == new_id
    )
    assert state["again owner"][1] == new_id
    assert state["new owner"] == (None, None)
    # Expired edges leave the current graph.
    described = {d for e in project_mod._load_edges(db) for d in e["descriptions"]}
    assert described == {"new owner"}

    # Retracting the superseding source restores the predecessors.
    retract_or_delete_source_data(db, [new_src])
    db.commit()
    state = _state(db)
    assert state["old owner"] == (None, None)
    assert state["again owner"] == (None, None)
    assert (
        db.execute(
            "SELECT retracted_at IS NOT NULL FROM cmap.relation WHERE description = 'new owner'"
        ).fetchone()[0]
        is True
    )
    described = {d for e in project_mod._load_edges(db) for d in e["descriptions"]}
    assert described == {"old owner", "again owner"}


def test_overlapping_dates_create_contradiction_not_silent_expiry(db: Any) -> None:
    _exclusive(db)
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    beta = _entity(db, "Role", "Beta Lead")
    gamma = _entity(db, "Role", "Gamma Lead")
    _owns(db, "a", "Alpha Lead", alpha, budget, "2026-03-01")
    _owns(db, "b", "Beta Lead", beta, budget, "2026-03-01")  # same date
    stats = expire_exclusive_relations(db)
    db.commit()
    assert stats["expired"] == 0 and stats["contradictions"] == 1
    assert all(v == (None, None) for v in _state(db).values())
    # Re-running never duplicates the contradiction.
    assert expire_exclusive_relations(db)["contradictions"] == 0
    # An undated source cannot be proven older: contradiction, not expiry.
    _owns(db, "c", "Gamma Lead", gamma, budget, None)
    db.execute("DELETE FROM cmap.contradiction")
    db.commit()
    stats = expire_exclusive_relations(db)
    db.commit()
    assert stats["expired"] == 0
    assert stats["contradictions"] >= 1
    # Non-exclusive predicates are never expired.
    db.execute("UPDATE cmap.relation_cardinality SET cardinality = 'non_exclusive'")
    assert expire_exclusive_relations(db)["expired"] == 0
    db.commit()


def test_028_replay_preserves_independent_retracted_at(db: Any) -> None:
    """Re-applying 028 (status check reinstall) and 048 keeps retracted_at/valid_to."""
    _exclusive(db)
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    beta = _entity(db, "Role", "Beta Lead")
    gone = _owns(db, "gone", "Alpha Lead", alpha, budget, "2026-01-01")
    _owns(db, "kept", "Beta Lead", beta, budget, "2026-02-01")
    expire_exclusive_relations(db)
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    expire_exclusive_relations(db)
    db.commit()
    before = db.execute(
        "SELECT description, status, retracted_at IS NOT NULL FROM cmap.relation "
        "ORDER BY description"
    ).fetchall()
    sql_dir = Path(__file__).resolve().parents[1] / "brain" / "sql"
    for name in ("028_source_versions.sql", "048_role_lifting_and_authority_rules.sql"):
        db.execute((sql_dir / name).read_text())
    db.commit()
    after = db.execute(
        "SELECT description, status, retracted_at IS NOT NULL FROM cmap.relation "
        "ORDER BY description"
    ).fetchall()
    assert after == before
    assert ("gone owner", "current", True) in after


def test_prior_context_disabled_by_default_and_never_breaks_quotes(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Settings().brain_relations_prior_context_enabled is False
    source = _seed_text(db, "Alpha Lead approves the sample budget.", "prior")
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    m_budget = _mention(db, source, "Artifact", "sample budget", budget)
    m_alpha = _mention(db, source, "Role", "Alpha Lead", alpha)
    _relation(
        db, source, m_alpha, m_budget, "OWNS", "existing", quote="Alpha Lead owns it"
    )
    known = [
        rel_mod.KnownMention("m1", m_alpha, "Role", "Alpha Lead", "alpha lead"),
        rel_mod.KnownMention(
            "m2", m_budget, "Artifact", "sample budget", "sample budget"
        ),
    ]
    base = rel_mod.build_prompt("chunk", known, "")
    assert rel_mod.prior_map_context(known) == ""
    assert (
        rel_mod.build_prompt("chunk", known, "", rel_mod.prior_map_context(known))
        == base
    )
    assert rel_mod.build_message_prompt("chunk", known, "", "") == (
        rel_mod.build_message_prompt("chunk", known, "")
    )

    monkeypatch.setenv("BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED", "true")
    get_settings.cache_clear()
    block = rel_mod.prior_map_context(known)
    assert block == "- Alpha Lead OWNS Sample budget"
    for builder in (rel_mod.build_prompt, rel_mod.build_message_prompt):
        prompt = builder("chunk", known, "", block)
        assert prompt.endswith(f"{rel_mod.PRIOR_CONTEXT_HEADER}\n{block}\n")

    # A quote copied from the reference block (not in the source text) is dropped.
    window = [("c1", "Alpha Lead approves the sample budget.")]
    payload = {
        "relations": [
            {
                "from": "m1",
                "to": "m2",
                "type": "OWNS",
                "description": "copied",
                "stance": "report",
                "confidence": 0.9,
                "quote": "Alpha Lead OWNS Sample budget",
            },
            {
                "from": "m1",
                "to": "m2",
                "type": "OWNS",
                "description": "grounded",
                "stance": "report",
                "confidence": 0.9,
                "quote": "Alpha Lead approves the sample budget.",
            },
        ]
    }
    kept, _new, _drops = rel_mod.validate_response(
        window, {k.key: k for k in known}, payload
    )
    assert [r.description for r in kept] == ["grounded"]
    get_settings.cache_clear()
