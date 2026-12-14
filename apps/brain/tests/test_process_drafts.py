"""Keep demo questions out of the live process benchmark."""

from brain.eval.process_drafts import process_examples, refresh
from brain.eval.run import SEED_PATH, SUPERSEDED_SEED_PATH, load_seed
from brain.extract.designflow_licensing import Item, ingest_item


def test_refresh_uses_actual_chronology_and_preserves_edited_drafts(db):
    load_seed()
    legacy_count = load_seed(SUPERSEDED_SEED_PATH)
    assert legacy_count == 18
    paths = (SEED_PATH, SUPERSEDED_SEED_PATH)
    db.execute(
        "UPDATE cmap.eval_question SET approved_at=now() "
        "WHERE question='How long does a licensing sheet automation run take end to end?'"
    )
    db.execute(
        "UPDATE cmap.eval_question SET expected_points=ARRAY['staff correction'] "
        "WHERE question='Where does licensing approval stall and why?'"
    )
    assert refresh(db, paths) == (0, 0)
    item = Item(41, number="TEST-41", number_unique=True, description="Sample product")
    for key, status, when, packaging in [
        ("e1", "Concept Approved", "11/2/2026, 10:00:00 AM", False),
        ("e2", "Packaging Concept Approved", "10/31/2026, 10:00:00 AM", True),
        ("e3", "Concept Submitted", "10/30/2026, 10:00:00 AM", False),
    ]:
        item.records.append(
            dict(id=key, status=status, when=when, by="Test party", package=packaging)
        )
    ingest_item(db, item)
    examples = process_examples(db)
    assert len(examples) == 1
    question, points, sources, _ = examples[0]
    assert "TEST-41" in question and "product licensing" in question
    assert points == ["Concept Approved", "3 days"]
    assert len(sources) == 1
    added, retired = refresh(db, paths)
    assert added == 1 and retired > 0
    assert refresh(db, paths) == (0, 0)
    assert db.execute(
        "SELECT question FROM cmap.eval_question "
        "WHERE author='seed' AND retired_at IS NULL ORDER BY question"
    ).fetchall() == [
        ("How long does a licensing sheet automation run take end to end?",),
        ("Where does licensing approval stall and why?",),
    ]
