"""#768 Step 3.3 gate: deterministic bi-temporal expiry and the prior-context gate.

Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from graph_sql_seed import _entity, _mention, _relation
from test_flat import _seed_text

from brain.answer import answer as answer_mod
from brain.config import Settings, get_settings
from brain.disagreement_read import _disagreement_rows, entity_contradictions, list_rows
from brain.embed import vector_literal
from brain.extract import relations as rel_mod
from brain.graph import sql_read as project_mod
from brain.intake.retract import retract_or_delete_source_data
from brain.resolve import bitemporal
from brain.resolve.bitemporal import expire_exclusive_relations


def _exclusive(db: Any, cardinality: str = "exclusive_per_subject") -> None:
    db.execute(
        "UPDATE cmap.relation_cardinality SET cardinality = %s WHERE rel_type = 'OWNS'",
        (cardinality,),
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

    # Retraction marks the source without scheduling a retired graph rebuild.
    retract_or_delete_source_data(db, [new_src])
    db.commit()
    assert _state(db)["old owner"][1] == new_id
    assert db.execute("SELECT 1 FROM cmap.job WHERE kind = 'project'").fetchone() is None
    assert (
        db.execute(
            "SELECT retracted_at IS NOT NULL FROM cmap.relation WHERE description = 'new owner'"
        ).fetchone()[0]
        is True
    )
    expire_exclusive_relations(db)
    db.commit()
    assert _state(db)["old owner"] == (None, None)
    assert _state(db)["again owner"] == (None, None)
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
    assert expire_exclusive_relations(db)["contradictions"] == 2
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.contradiction WHERE status = 'open'"
        ).fetchone()[0]
        == 3
    )

    newer = _owns(db, "d", "Alpha Lead", alpha, budget, "2026-04-01")
    expire_exclusive_relations(db)
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.contradiction WHERE status = 'resolved'"
        ).fetchone()[0]
        == 2
    )
    # Hard deletion clears the FK before projection. The derived end date
    # still belongs to the resolver, and the old conflict can open again.
    retract_or_delete_source_data(db, [newer], hard_delete=True)
    db.commit()
    expire_exclusive_relations(db)
    assert _state(db)["b owner"] == (None, None)
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.contradiction WHERE status = 'open'"
        ).fetchone()[0]
        == 3
    )

    _exclusive(db, "non_exclusive")
    assert expire_exclusive_relations(db)["expired"] == 0


def test_expired_evidence_hides_open_conflicts_from_current_views(db: Any) -> None:
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    beta = _entity(db, "Role", "Beta Lead")
    _owns(db, "a", "Alpha Lead", alpha, budget, "2026-01-01")
    _owns(db, "b", "Beta Lead", beta, budget, "2026-01-01")
    db.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary) "
        "SELECT a.id, b.id, 'true_contradiction', 'Conflicting reports' "
        "FROM cmap.relation a CROSS JOIN cmap.relation b "
        "WHERE a.description = 'a owner' AND b.description = 'b owner'"
    )
    assert len(_disagreement_rows(db)) == 1
    assert len(entity_contradictions(db, budget)) == 1
    assert len(list_rows(db)) == 1
    db.execute(
        "UPDATE cmap.relation SET valid_to = '2026-02-01' WHERE description = 'a owner'"
    )
    assert _disagreement_rows(db) == []
    assert entity_contradictions(db, budget) == []
    assert list_rows(db) == []


def test_replacement_chain_keeps_interval_starts_and_curated_end(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    monkeypatch.setattr(bitemporal, "RETRACTION_BATCH", 3)  # four relations: two batches
    _exclusive(db)
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    beta = _entity(db, "Role", "Beta Lead")
    old = _owns(db, "a", "Alpha Lead", alpha, budget, "2026-01-01")
    _owns(db, "b", "Beta Lead", beta, budget, "2026-02-01")
    _owns(db, "c", "Alpha Lead", alpha, budget, "2026-03-01")
    _owns(db, "curated", "Beta Lead", beta, budget, "2026-04-01")
    db.execute(
        "UPDATE cmap.relation SET valid_to = '2026-05-01' WHERE description = 'curated owner'"
    )
    assert expire_exclusive_relations(db)["valid_from_initialized"] == 4
    db.execute(
        "UPDATE cmap.source SET effective_date = '2026-06-01' WHERE id = %s", (old,)
    )
    assert expire_exclusive_relations(db)["valid_from_initialized"] == 0
    rows = db.execute(
        "SELECT description, valid_from::text, valid_to::text FROM cmap.relation "
        "ORDER BY description"
    ).fetchall()
    assert rows == [
        ("a owner", "2026-01-01", "2026-02-01"),
        ("b owner", "2026-02-01", "2026-03-01"),
        ("c owner", "2026-03-01", None),
        ("curated owner", "2026-04-01", "2026-05-01"),
    ]
    _exclusive(db, "non_exclusive")
    expire_exclusive_relations(db)
    assert str(_state(db)["curated owner"][0]) == "2026-05-01"


def test_pair_exclusivity_expires_only_older_assertions_of_same_pair(db: Any) -> None:
    _exclusive(db, "exclusive_per_pair")
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    beta = _entity(db, "Role", "Beta Lead")
    _owns(db, "old", "Alpha Lead", alpha, budget, "2026-01-01")
    _owns(db, "other", "Beta Lead", beta, budget, "2026-02-01")
    _owns(db, "new", "Alpha Lead", alpha, budget, "2026-03-01")
    assert expire_exclusive_relations(db)["expired"] == 1
    state = _state(db)
    assert str(state["old owner"][0]) == "2026-03-01"
    assert state["other owner"] == (None, None)
    assert state["new owner"] == (None, None)


def test_current_answers_exclude_expired_passages_and_all_their_quotes(db: Any) -> None:
    budget = _entity(db, "Artifact", "Sample budget")
    alpha = _entity(db, "Role", "Alpha Lead")
    gone = _owns(db, "gone", "Alpha Lead", alpha, budget, "2026-01-01")
    db.execute("UPDATE cmap.relation SET valid_to = '2026-02-01'")
    vector = [1.0] + [0.0] * 1023
    db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector", (vector_literal(vector),)
    )
    db.commit()
    assert answer_mod._select_chunks(vector, [gone]) == []
    chunks = answer_mod._select_chunks(vector, [gone], include_history=True)
    assert [chunk["source_id"] for chunk in chunks] == [gone]
    assert answer_mod._quotes_for(chunks) == []
    thread_hit = {
        "id": "neighbor",
        "source_id": gone,
        "ordinal": 1,
        "origin": "clickup",
    }
    assert answer_mod._expand_parent_threads([thread_hit], db, 1000) == []
    neighbors = answer_mod._expand_parent_threads([thread_hit], db, 1000, True)
    assert [item["id"] for item in neighbors] == [chunks[0]["id"]]
    assert {item["quote"] for item in answer_mod._quotes_for(chunks, True)} == {
        "Alpha Lead was mentioned.",
        "sample budget was mentioned.",
        "quoted line",
    }
    retract_or_delete_source_data(db, [gone])
    db.commit()
    assert answer_mod._quotes_for(chunks, True) == []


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
    assert not rel_mod._prior_map_contexts({"0": known}, get_settings()).get("0")
    assert rel_mod.build_prompt("chunk", known, "", "") == base
    assert rel_mod.build_message_prompt("chunk", known, "", "") == (
        rel_mod.build_message_prompt("chunk", known, "")
    )

    monkeypatch.setenv("BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED", "true")
    get_settings.cache_clear()
    block = rel_mod._prior_map_contexts({"0": known}, get_settings())["0"]
    assert rel_mod._prior_map_contexts(
        {"both": known, "one": known[:1], "again": known}, get_settings()
    ) == {"both": block, "again": block}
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


def test_whole_table_retraction_sync_changes_only_differing_rows(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1921: one pass plus keyed batches selects what the single update did."""
    subject = _entity(db, "Vendor", "Batch Vendor")
    keep = _seed_text(db, "Batch Vendor keeps the order.", "keep")
    gone = _seed_text(db, "Batch Vendor lost the order.", "gone")
    for source, names in ((keep, ("kept",)), (gone, ("lost one", "lost two", "lost three"))):
        for name in names:
            target = _entity(db, "Role", name)
            _relation(
                db,
                source,
                _mention(db, source, "Vendor", "Batch Vendor", subject),
                _mention(db, source, "Role", name, target),
                "DEPENDS_ON",
                name,
            )
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    monkeypatch.setattr(bitemporal, "RETRACTION_BATCH", 2)
    before = db.execute("SHOW enable_nestloop").fetchone()[0]

    assert bitemporal.sync_relation_retraction(db) == 3
    assert bitemporal.sync_relation_retraction(db) == 0
    assert db.execute("SHOW enable_nestloop").fetchone()[0] == before
    assert db.execute(
        "SELECT array_agg(description ORDER BY description) FROM cmap.relation "
        "WHERE retracted_at IS NOT NULL"
    ).fetchone()[0] == ["lost one", "lost three", "lost two"]

    db.execute("UPDATE cmap.source SET retracted_at = NULL WHERE id = %s", (gone,))
    assert bitemporal.sync_relation_retraction(db) == 3


def test_retraction_deletes_exactly_the_conflicts_that_touch_its_sources(
    db: Any,
) -> None:
    budget = _entity(db, "Artifact", "Sample budget")
    lead = _entity(db, "Role", "Alpha Lead")
    gone = [_owns(db, tag, "Alpha Lead", lead, budget, None) for tag in ("x", "y")]
    for tag in ("p", "q"):
        _owns(db, tag, "Alpha Lead", lead, budget, None)
    # Either side, both sides, and neither side in the retracted sources.
    for a, b in ("xp", "py", "xy", "pq"):
        db.execute(
            "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary) "
            "SELECT a.id, b.id, 'true_contradiction', %s FROM cmap.relation a, "
            "cmap.relation b WHERE a.description = %s AND b.description = %s",
            (a + b, f"{a} owner", f"{b} owner"),
        )
    db.commit()
    retract_or_delete_source_data(db, gone)
    db.commit()
    left = db.execute("SELECT summary FROM cmap.contradiction").fetchall()
    assert [r[0] for r in left] == ["pq"]
