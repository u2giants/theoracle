"""Keep demo questions out of the live process benchmark."""

import json

from brain.eval.process_drafts import process_examples, refresh
from brain.eval.run import B1_SEED_PATH, SEED_PATH, load_seed
from brain.extract.designflow_licensing import Item, ingest_item


def test_refresh_uses_actual_chronology_and_preserves_edited_drafts(db):
    load_seed()
    db.execute(
        "UPDATE cmap.eval_question SET expected_points=ARRAY['staff correction'] "
        "WHERE question='Where does licensing approval stall and why?'"
    )
    assert refresh(db, (SEED_PATH,)) == (0, 0)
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
    added, retired = refresh(db, (SEED_PATH,))
    assert added == 1 and retired > 0
    assert refresh(db, (SEED_PATH,)) == (0, 0)
    assert db.execute(
        "SELECT retired_at FROM cmap.eval_question WHERE expected_points=ARRAY['staff correction']"
    ).fetchone() == (None,)


def test_refresh_retires_superseded_drafts_from_previous_release(db, monkeypatch):
    paths = (SEED_PATH, B1_SEED_PATH)
    previous = [
        item
        for path in paths
        for item in json.loads(path.read_text(encoding="utf-8"))["superseded_questions"]
    ]
    assert len(previous) == 17
    for item in previous:
        db.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, expected_source_titles,"
            " author, abstention, recommendation) VALUES (%s,%s,%s,'seed',%s,%s)",
            (
                item["question"],
                item["expected_points"],
                item["expected_source_titles"],
                item.get("abstention", False),
                item.get("recommendation"),
            ),
        )
    monkeypatch.setattr(
        "brain.eval.process_drafts.process_examples",
        lambda conn: [("What happened next?", ["Approved"], ["Licensing record"], None)],
    )
    assert refresh(db, paths) == (1, 17)
    assert refresh(db, paths) == (0, 0)
