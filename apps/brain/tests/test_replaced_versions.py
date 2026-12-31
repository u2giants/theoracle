"""A conversation's version that a newer one replaced costs nothing (#520)."""

from __future__ import annotations

from typing import Any

import pytest
from test_flat import _seed_text

from brain.chain import run_ensure_chain
from brain.versions import REPLACED, skip_if_replaced
from tests.test_held_copies import _run, _saved
from tests.test_held_copies import boxes as boxes
from tests.test_held_copies import privacy_checks as privacy_checks
from tests.test_numbers_back import _cut


def _two_versions(db: Any) -> tuple[str, str]:
    """A version nobody has read to the end yet, and the newer one in its place."""
    old = _seed_text(db, "Jessica manages licensing proofs.", "replaced-old")
    new = _seed_text(db, "Jessica manages licensing proofs. Yes.", "replaced-new")
    db.execute(
        "UPDATE cmap.source SET origin = 'email', external_ref = 'talk', "
        "read_state = 'extracting' WHERE id = ANY(%s::uuid[])",
        ([old, new],),
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "VALUES ('email', 'talk', 'kept', 1, %s) ON CONFLICT (origin, thread_key) "
        "DO UPDATE SET source_id = EXCLUDED.source_id",
        (new,),
    )
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now())",
        (new, old),
    )
    db.commit()
    return old, new


def _state(db: Any, source_id: str) -> tuple[str, str | None]:
    row = db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone()
    db.commit()
    return row


def _jobs_of(db: Any, source_id: str) -> int:
    row = db.execute(
        "SELECT count(*) FROM cmap.job WHERE payload->>'source_id' = %s", (source_id,)
    ).fetchone()
    db.commit()
    return row[0]


@pytest.mark.parametrize("step", ["read_source", "classify_extract", "relations"])
def test_a_replaced_version_is_not_read(
    db: Any, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Five half-built versions of two conversations were read for nothing."""
    from brain.worker import HANDLERS

    def paid(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a replaced version was read")

    monkeypatch.setattr("brain.extract.flat._load_chunks", paid)
    monkeypatch.setattr("brain.extract.relations._pending_windows", paid)
    monkeypatch.setattr("brain.read.pipeline.read_message_thread", paid)
    old, _new = _two_versions(db)
    before = _jobs_of(db, old)
    HANDLERS[step]({"payload": {"source_id": old}})
    assert _state(db, old) == ("skipped", REPLACED)
    run_ensure_chain()  # and the hourly repair does not bring it back
    assert _state(db, old) == ("skipped", REPLACED) and _jobs_of(db, old) == before


@pytest.mark.parametrize(
    "held_back",
    [
        "visibility_scope = 'quarantined', quarantine_reason = 'held', map_eligible = false",
        "visibility_scope = 'restricted', map_eligible = false",
        "retracted_at = now()",
        "read_state = 'failed'",
        "read_state = 'skipped', read_error = 'only private talk'",
        "map_eligible = false",
    ],
)
def test_the_version_before_one_that_is_held_back_is_read(db: Any, held_back: str) -> None:
    """Otherwise its text is lost: nothing newer was read, or will be."""
    old, new = _two_versions(db)
    assert skip_if_replaced(old)
    db.execute(f"UPDATE cmap.source SET {held_back} WHERE id = %s", (new,))
    db.commit()
    assert not skip_if_replaced(old)
    run_ensure_chain()
    assert _state(db, old) == ("queued", None)


def test_the_version_a_conversation_uses_is_always_read(db: Any) -> None:
    """A conversation can return to an earlier version."""
    old, new = _two_versions(db)
    assert not skip_if_replaced(new)
    db.execute("UPDATE cmap.intake_thread SET source_id = %s WHERE thread_key = 'talk'", (old,))
    db.commit()
    assert not skip_if_replaced(old)


def test_another_conversation_still_uses_the_same_text(db: Any) -> None:
    old, new = _two_versions(db)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "VALUES ('email', 'other', 'kept', 1, %s)",
        (old,),
    )
    db.commit()
    assert not skip_if_replaced(old)
    db.execute("UPDATE cmap.intake_thread SET source_id = %s WHERE thread_key = 'other'", (new,))
    db.commit()
    assert skip_if_replaced(old)


def test_replaced_mentions_do_not_make_a_rare_name_common(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_resolve import _mention

    from brain.resolve import waiting

    monkeypatch.setattr(waiting, "rare_names_may_wait", lambda: True)
    old, new = _two_versions(db)
    for _ in range(waiting.RARE_BELOW - 1):
        _mention(db, old, "System", "ClickUp", None)
    current = _mention(db, new, "System", "ClickUp", None)
    assert waiting.set_rare_aside([(current, "System", "clickup")]) == {current}


@pytest.mark.parametrize("waiting", [False, True])
def test_known_names_still_link_for_free_on_replaced_versions(
    db: Any, monkeypatch: pytest.MonkeyPatch, waiting: bool
) -> None:
    from test_resolve import _admin_entity, _alias, _entity_of, _mention

    from brain.resolve import resolve

    monkeypatch.setattr(resolve, "_known_after", [])
    old, _new = _two_versions(db)
    entity = _admin_entity(db, "System", "ClickUp")
    _alias(db, entity, "System", "clickup")
    mention = _mention(db, old, "System", "ClickUp", None)
    if waiting:
        db.execute("UPDATE cmap.mention SET waits_since = now() WHERE id = %s", (mention,))
        db.commit()
    link = resolve._link_waiting_names if waiting else resolve._link_known_names
    link(resolve.load_corrections(db), resolve.EntityVectorCache(), {})
    assert _entity_of(db, mention) == entity


def test_names_of_a_replaced_version_are_not_matched(db: Any) -> None:
    """About 13 of 100 matching decisions of 2026-12-30 were for such names."""
    from brain.resolve.resolve import _load_unresolved
    from brain.resolve.waiting import names_are_due

    old, new = _two_versions(db)
    for source_id in (old, new):
        db.execute(
            "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
            "quote) SELECT id, 'Person', 'Jessica', 'jessica', 'Jessica' FROM cmap.chunk "
            "WHERE source_id = %s ORDER BY ordinal LIMIT 1",
            (source_id,),
        )
    db.commit()
    assert not names_are_due(db, old)
    assert names_are_due(db, new)
    assert len(_load_unresolved(db)) == 1
    db.execute("UPDATE cmap.source SET read_state = 'failed' WHERE id = %s", (new,))
    assert names_are_due(db, old)
    db.commit()


def _waiting(db: Any) -> tuple[int, int]:
    """How many rebuilds of the conversation wait, and how many of them may start."""
    row = db.execute(
        "SELECT count(*), count(*) FILTER (WHERE run_after <= now()) FROM cmap.job "
        "WHERE kind = 'intake_ingest' AND state = 'queued'"
    ).fetchone()
    db.commit()
    return row


def test_a_conversation_is_rebuilt_once_all_its_emails_are_done(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild between two emails made a version that was replaced at once."""
    from brain.intake import numbers_back

    ids = sorted([_cut(db, "one", "a"), _cut(db, "two", "a")])
    db.execute("UPDATE cmap.intake_item SET thread_key = 'one'")
    db.commit()
    seen: list[tuple[int, int]] = []
    real = numbers_back._matching_copy

    def looked(*args: Any) -> Any:
        seen.append(_waiting(db))
        return real(*args)

    monkeypatch.setattr(numbers_back, "_matching_copy", looked)
    _run(mode="numbers_back", ids=ids, act=True)
    assert _saved(db, "numbers_back")["put_back"] == ids
    assert seen == [(0, 0), (1, 0)]  # none may start while the second email is read
    assert _waiting(db) == (1, 1)


def test_a_rebuild_is_not_lost_when_the_job_dies(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _cut(db, "one", "a")
    monkeypatch.setattr("brain.intake.held_copies._start_rebuilds", lambda *_args: None)
    _run(mode="numbers_back", ids=[item], act=True)
    assert _waiting(db) == (1, 0)
    soon = db.execute(
        "SELECT run_after <= now() + interval '30 minutes' FROM cmap.job "
        "WHERE kind = 'intake_ingest'"
    ).fetchone()
    db.commit()
    assert soon == (True,)
