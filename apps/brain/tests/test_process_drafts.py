"""Keep demo questions out of the live process benchmark."""

import json

import pytest

from brain.eval.process_drafts import _cases, refresh
from brain.eval.run import B1_SEED_PATH, SEED_PATH, load_seed
from brain.extract.designflow_licensing import Item, ingest_item


def test_refresh_uses_actual_chronology_and_preserves_edited_drafts(db, tmp_path):
    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    old_seed = tmp_path / "old-seed.json"
    old_seed.write_text(
        json.dumps({"questions": seed["superseded_questions"][:5]}), encoding="utf-8"
    )
    assert load_seed(old_seed) == 5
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
    examples = [case for rank, case in _cases(db) if rank == 1]
    assert len(examples) == 1
    question, points, sources, _ = examples[0]
    assert "TEST-41" in question and "product licensing" in question
    assert "item number TEST-41" in question and "SKU" not in question
    assert points == ["Concept Approved", "Test party", "3 days"]
    assert len(sources) == 1
    added, retired = refresh(db, (SEED_PATH,))
    assert (added, retired) == (1, 4)
    assert refresh(db, (SEED_PATH,)) == (0, 0)
    assert db.execute(
        "SELECT retired_at FROM cmap.eval_question WHERE expected_points=ARRAY['staff correction']"
    ).fetchone() == (None,)


def _item(*records, legacy_id=41):
    item = Item(legacy_id, number="TEST-41", number_unique=True, description="Sample product")
    for n, (status, when) in enumerate(records):
        item.records.append(
            dict(id=f"{legacy_id}-{n}", status=status, when=when, by="Test party", package=False)
        )
    return item


SUBMITTED = ("Concept Submitted", "10/30/2026, 10:00:00 AM")
APPROVED = ("Concept Approved", "11/2/2026, 10:00:00 AM")


@pytest.mark.parametrize(
    "records",
    [
        [SUBMITTED, ("Concept Approved", "10/30/2026")],
        # Noon is only a stand-in: this one may precede or follow the step beside it.
        [SUBMITTED, ("Concept Needs Revisions", "11/2/2026"), APPROVED],
        [("Concept Resubmitted", "10/30/2026"), ("Concept Submitted", "10/30/2026, 3:00:00 PM"), APPROVED],
    ],
)
def test_no_example_depends_on_a_date_without_a_time(db, records):
    ingest_item(db, _item(*records))
    assert [case for rank, case in _cases(db) if rank == 1] == []


def _rows(db):
    return db.execute(
        "SELECT expected_points, recommendation, retired_at IS NOT NULL "
        "FROM cmap.eval_question WHERE author = 'process_records' ORDER BY question"
    ).fetchall()


REVISION = ("Concept Needs Revisions", "10/31/2026, 10:00:00 AM")


@pytest.mark.parametrize("human", [None, "approved_at = now()", "division = 'CW001'",
                                   "expected_points = ARRAY['a','b','c']",
                                   "question = 'Reworded by staff?'"])
def test_backfilled_revision_corrects_untouched_drafts_and_flags_the_rest(db, human):
    ingest_item(db, _item(SUBMITTED, APPROVED))
    assert refresh(db, ()) == (1, 0)
    if human:
        db.execute(f"UPDATE cmap.eval_question SET {human}")
    before = _rows(db)
    assert refresh(db, ()) == (0, 0)
    assert _rows(db) == before
    ingest_item(db, _item(SUBMITTED, APPROVED, REVISION))
    refresh(db, ())
    after = db.execute(
        "SELECT expected_points, recommendation FROM cmap.eval_question "
        "WHERE draft_evidence->>'question' LIKE '%%Concept Submitted was recorded%%'"
    ).fetchall()
    assert len(after) == 1
    points, note = after[0]
    if human is None:
        assert points == ["Concept Needs Revisions", "Test party", "1 day"]
        assert note is None
    else:
        assert points == before[0][0]
        assert "DesignFlow now shows: Concept Needs Revisions" in note
    again = _rows(db)
    refresh(db, ())
    assert _rows(db) == again  # one flag per change


def test_draft_retires_when_the_records_no_longer_show_its_step(db):
    ingest_item(db, _item(SUBMITTED, APPROVED))
    ingest_item(db, _item(REVISION, APPROVED, legacy_id=42))
    assert refresh(db, ()) == (2, 0)
    ingest_item(db, _item(APPROVED))
    assert refresh(db, ()) == (0, 1)


@pytest.mark.parametrize(("change", "kept"), [
    ("author = author", False),
    ("function = ARRAY['Licensing']", True),
    ("function_id = (SELECT id FROM cmap.function LIMIT 1)", True),
    ("division = 'CW001'", True),
])
def test_assigning_a_stock_draft_preserves_it(db, change, kept):
    ingest_item(db, _item(SUBMITTED, APPROVED))
    db.execute("INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Licensing')")
    item = json.loads(SEED_PATH.read_text(encoding="utf-8"))["questions"][0]
    db.execute(
        "INSERT INTO cmap.eval_question (question, expected_points, expected_source_titles, author) "
        "VALUES (%s, %s, %s, 'seed')",
        (item["question"], item["expected_points"], item["expected_source_titles"]),
    )
    db.execute(f"UPDATE cmap.eval_question SET {change}")
    assert refresh(db, (SEED_PATH,)) == (1, 0 if kept else 1)


@pytest.mark.parametrize(("path", "count"), [(SEED_PATH, 14), (B1_SEED_PATH, 15)])
def test_upgrade_retires_every_earlier_wording(db, tmp_path, path, count):
    """An installation still holding an earlier question set keeps none of it."""
    ingest_item(db, _item(SUBMITTED, APPROVED))
    earlier = json.loads(path.read_text(encoding="utf-8"))["superseded_questions"][-count:]
    for item in earlier:
        db.execute(
            "INSERT INTO cmap.eval_question (question, expected_points, "
            "expected_source_titles, author, abstention, recommendation) "
            "VALUES (%s, %s, %s, 'seed', %s, %s)",
            (item["question"], item["expected_points"], item["expected_source_titles"],
             bool(item.get("abstention")), item.get("recommendation")),
        )
    assert refresh(db, (path,)) == (1, count)
