"""#1921: text whose source was replaced by a copy the same people may read is
kept and marked to be rewritten; every other withdrawal still blanks it."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from test_clickup_permissions import (
    ADMIN,
    PDF,
    _candidate,
    _ingest,
)
from test_communities import fake_embeddings
from test_reports_survive_withdrawal import (
    _fake,
    _report,
    _source,
    _two_departments,
)
from test_resolve import (
    _described_pair,
    _mention,
    _run_orphan_jobs,
    _seed_text,
    _texts,
    _unit,
    frontier_env,  # noqa: F401 - fixture
    name_vectors,  # noqa: F401 - fixture
)

from brain import db as db_mod
from brain.graph import communities as communities_mod
from brain.graph.communities import run_communities
from brain.intake import message_files, retract
from brain.intake.retract import (
    quarantine_or_revoke_source,
    retract_or_delete_source_data,
)
from brain.kept_log import safe_value
from brain.resolve.resolve import _drop_unrewritable, run_resolve
from brain.translate import upsert_translation
from brain.visibility import _set_visibility, replaced_visible_sql

TEXT = "KEPT-SENTENCE"


def _row(db: Any, row_id: str) -> tuple[Any, ...]:
    """(report text, cited sources, what it waits on, cited by its finding)."""
    row = db.execute(
        "SELECT report_md, source_ids::text[], rewrite_sources::text[], "
        "findings->0->'source_ids' FROM cmap.community WHERE id = %s",
        (row_id,),
    ).fetchone()
    db.rollback()
    return tuple(row)


def _cited(db: Any) -> tuple[str, str, str]:
    """A report citing one source, and a second source to replace it with."""
    old, new = _source(db, "old copy"), _source(db, "new copy")
    report = _report(db, 0, f"{TEXT} topic", [old])
    db.commit()
    return report, old, new


def _replace(db: Any, old: str, new: str, **kwargs: Any) -> None:
    retract_or_delete_source_data(db, [old], replaced_by={old: new}, **kwargs)
    db.commit()


def test_a_replaced_source_keeps_the_report_and_marks_it(db: Any) -> None:
    report, old, new = _cited(db)
    _replace(db, old, new)
    report_md, sources, waiting, finding = _row(db, report)
    assert TEXT in report_md
    assert sources == [new] and sorted(waiting) == sorted([old, new])
    assert finding == [new]


@pytest.mark.parametrize(
    "change",
    [
        "visibility_scope = 'restricted', map_eligible = false",
        "visibility_scope = 'quarantined', map_eligible = false",
        "map_eligible = false",
        "retracted_at = now()",
    ],
)
def test_a_copy_not_everyone_may_read_blanks_as_before(db: Any, change: str) -> None:
    report, old, new = _cited(db)
    db.execute(f"UPDATE cmap.source SET {change} WHERE id = %s", (new,))
    _replace(db, old, new)
    assert _row(db, report)[0] is None


def test_an_erasure_ignores_a_replacement(db: Any) -> None:
    report, old, new = _cited(db)
    _replace(db, old, new, hard_delete=True)
    assert _row(db, report)[0] is None


def test_a_report_of_unknown_lineage_is_blanked(db: Any) -> None:
    report, old, new = _cited(db)
    db.execute("UPDATE cmap.community SET source_ids = NULL")
    _replace(db, old, new)
    assert _row(db, report)[0] is None


@pytest.mark.parametrize("later", ["withdrawn", "refused", "restricted", "old erased"])
def test_a_marked_report_still_goes_with_a_later_withdrawal(
    db: Any, later: str
) -> None:
    report, old, new = _cited(db)
    _replace(db, old, new)
    if later == "withdrawn":
        retract_or_delete_source_data(db, [new])
    elif later == "refused":
        quarantine_or_revoke_source(db, new, "test")
    elif later == "restricted":
        _set_visibility(db, new, "restricted", [ADMIN], None, False)
    else:
        retract_or_delete_source_data(db, [old], hard_delete=True)
    db.commit()
    report_md, _sources, waiting, _finding = _row(db, report)
    assert report_md is None and waiting is None


def test_replaced_twice_the_mark_follows_the_newest_copy(db: Any) -> None:
    report, old, new = _cited(db)
    newest = _source(db, "newest copy")
    _replace(db, old, new)
    _replace(db, new, newest)
    report_md, sources, waiting, _finding = _row(db, report)
    assert TEXT in report_md and sources == [newest]
    assert sorted(waiting) == sorted([old, new, newest])
    retract_or_delete_source_data(db, [newest])
    db.commit()
    assert _row(db, report)[0] is None


def test_a_report_that_only_waits_on_a_source_follows_it_too(db: Any) -> None:
    report, old, new = _cited(db)
    behind, newer = _source(db, "behind a description"), _source(db, "its new copy")
    db.execute("UPDATE cmap.community SET rewrite_sources = ARRAY[%s::uuid]", (behind,))
    _replace(db, behind, newer)
    _report_md, sources, waiting, _finding = _row(db, report)
    assert sorted(sources) == sorted([old, newer])
    assert sorted(waiting) == sorted([behind, newer])
    retract_or_delete_source_data(db, [newer])
    db.commit()
    assert _row(db, report)[0] is None


def test_a_new_copy_withdrawn_during_the_build_is_not_written_back(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    _fake(monkeypatch)
    run_communities()
    old = str(
        db.execute(
            "SELECT unnest(source_ids)::text FROM cmap.community WHERE level = 0 LIMIT 1"
        ).fetchone()[0]
    )
    new = _source(db, "new copy")
    _replace(db, old, new)
    fired: list[bool] = []

    def hook(prompt: str) -> None:
        if communities_mod.SCOPE_L0 in prompt and not fired:
            fired.append(True)
            retract_or_delete_source_data(db, [new])
            db.commit()

    _fake(monkeypatch, hook=hook)
    run_communities()
    assert fired
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.community WHERE report_md IS NOT NULL "
            "AND (%s::uuid = ANY(source_ids) OR %s::uuid = ANY(rewrite_sources))",
            (new, new),
        ).fetchone()[0]
        == 0
    )


def test_the_build_sweep_keeps_the_mark_until_the_new_copy_goes(db: Any) -> None:
    report, old, new = _cited(db)
    _replace(db, old, new)
    communities_mod._repair_reports(db)
    db.commit()
    assert TEXT in _row(db, report)[0]
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (new,))
    communities_mod._repair_reports(db)
    db.commit()
    assert _row(db, report)[0] is None


def test_marked_topic_refreshes_title_and_translations_with_same_sources(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    fake = _fake(monkeypatch)
    run_communities()
    topic = db.execute(
        "UPDATE cmap.community SET rewrite_sources = source_ids "
        "WHERE level = 0 AND cardinality(source_ids) > 0 RETURNING id::text"
    ).fetchone()[0]
    for field in ("title", "summary"):
        upsert_translation("community", topic, field, "zh-CN", "旧内容", conn=db)
    db.commit()
    fake.title = "Revised approval process"
    run_communities()
    assert db.execute(
        "SELECT title, rewrite_sources FROM cmap.community WHERE id = %s", (topic,)
    ).fetchone() == (fake.title, None)
    assert not db.execute(
        "SELECT 1 FROM cmap.translation WHERE kind = 'community' "
        "AND ref_id = %s AND lang = 'zh-CN'", (topic,)
    ).fetchone()


def test_the_next_build_rewrites_a_marked_report(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    fake = _fake(monkeypatch)
    run_communities()
    old = str(
        db.execute(
            "SELECT unnest(source_ids)::text FROM cmap.community WHERE level = 0 LIMIT 1"
        ).fetchone()[0]
    )
    # The same bytes under a new row, with no passages read yet.
    new = _source(db, "new copy")
    _replace(db, old, new)
    marked = db.execute(
        "SELECT count(*) FROM cmap.community WHERE rewrite_sources IS NOT NULL "
        "AND report_md IS NOT NULL"
    ).fetchone()[0]
    db.rollback()
    assert marked
    waiting = "SELECT count(*) FROM cmap.community WHERE rewrite_sources IS NOT NULL"
    # A topic written while a member's description still waits keeps waiting.
    asked = fake.report_calls
    run_communities()
    assert fake.report_calls > asked
    assert db.execute(waiting).fetchone()[0]
    # The describe step rewrites the descriptions (tested below).
    db.execute("UPDATE cmap.entity SET rewrite_sources = NULL")
    db.commit()
    run_communities()
    assert db.execute(waiting).fetchone()[0] == 0


def test_a_replaced_source_keeps_descriptions_until_rewritten(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,  # noqa: F811
) -> None:
    old, ids = _described_pair(db, monkeypatch)
    for eid in ids:
        upsert_translation("entity", eid, "description", "zh-CN", "旧内容", conn=db)
    new = _seed_text(db, "artwork log and swatch book, revised", "new-1921")
    _replace(db, old, new)
    assert _texts(db) == ["old", "old"]
    db.execute("UPDATE cmap.source SET read_state = 'read' WHERE id = %s", (new,))
    db.commit()
    # The new copy names only one of the two.
    _mention(db, new, "System", "artwork log", _unit("x"))
    db.execute(
        "UPDATE cmap.mention m SET entity_id = e.id FROM cmap.entity e "
        "WHERE m.entity_id IS NULL AND e.canonical_name = m.surface_name"
    )
    db.commit()
    run_resolve()
    rows = dict(
        db.execute(
            "SELECT canonical_name, description FROM cmap.entity "
            "WHERE rewrite_sources IS NULL"
        ).fetchall()
    )
    assert len(rows) == 2, "no mark is left"
    assert rows["Swatch Book"] is None, "nothing left to rewrite it from"
    assert rows["Artwork Log"] not in (None, "old")
    assert not db.execute(
        "SELECT 1 FROM cmap.translation WHERE kind = 'entity' "
        "AND ref_id = ANY(%s::uuid[]) AND lang = 'zh-CN'", (ids,)
    ).fetchone()


def test_a_kept_description_waits_while_the_new_copy_has_no_text(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,  # noqa: F811
) -> None:
    old, _ids = _described_pair(db, monkeypatch)
    # A replacement is never cleared ahead, however large the source.
    monkeypatch.setattr(retract, "PRECLEAR_OVER", 0)
    new = _source(db, "not read yet")
    db.execute("UPDATE cmap.source SET read_state = 'queued' WHERE id = %s", (new,))
    _replace(db, old, new)
    run_resolve()
    assert _texts(db) == ["old", "old"]


@pytest.mark.parametrize("later", ["withdrawn", "old erased"])
def test_a_marked_description_still_goes_with_a_later_withdrawal(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,  # noqa: F811
    later: str,
) -> None:
    old, _ids = _described_pair(db, monkeypatch)
    new = _source(db, "new copy")
    _replace(db, old, new)
    if later == "withdrawn":
        # No mention in it yet: only the mark ties the descriptions to it.
        retract_or_delete_source_data(db, [new])
    else:
        retract_or_delete_source_data(db, [old], hard_delete=True)
    db.commit()
    _run_orphan_jobs(db)
    assert _texts(db) == [None, None]


def test_a_withdrawal_that_is_no_replacement_still_clears_descriptions(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,  # noqa: F811
) -> None:
    old, _ids = _described_pair(db, monkeypatch)
    fake_embeddings(monkeypatch)
    retract_or_delete_source_data(db, [old])
    db.commit()
    assert _texts(db) == [None, None]


@pytest.mark.parametrize("new_audience", ["workspace", "restricted"])
def test_a_new_file_version_keeps_reports_only_for_the_same_audience(
    db: Any,
    storage: Any,
    new_audience: str,
) -> None:
    old = _ingest(db, _candidate("a1"))["source_id"]
    report = _report(db, 0, f"{TEXT} topic", [old])
    db.commit()
    over: dict[str, Any] = {}
    if new_audience == "restricted":
        over = {"visibility_scope": "restricted", "allowed_employee_ids": [ADMIN]}
    new = _ingest(db, _candidate("a1", **over), PDF + b"%v2\n")["source_id"]
    assert new != old
    report_md, sources, _waiting, _finding = _row(db, report)
    if new_audience == "workspace":
        assert TEXT in report_md and sources == [new]
    else:
        assert report_md is None


def test_a_file_now_stored_under_another_attachment_keeps_reports(
    db: Any,
    storage: Any,
) -> None:
    old = _ingest(db, _candidate("a1", "T1"))["source_id"]
    other = _ingest(db, _candidate("a2", "T2"), PDF + b"%v2\n")["source_id"]
    report = _report(db, 0, f"{TEXT} topic", [old])
    db.commit()
    assert _ingest(db, _candidate("a1", "T1"), PDF + b"%v2\n")["source_id"] == other
    report_md, sources, _waiting, _finding = _row(db, report)
    assert TEXT in report_md and sources == [other]


def test_bytes_a_second_live_attachment_carries_change_nothing(
    db: Any,
    storage: Any,
) -> None:
    old = _ingest(db, _candidate("a1", "T1"))["source_id"]
    _ingest(db, _candidate("a2", "T2"))
    report = _report(db, 0, f"{TEXT} topic", [old])
    db.commit()
    _ingest(db, _candidate("a1", "T1"), PDF + b"%v2\n")
    report_md, sources, waiting, _finding = _row(db, report)
    assert TEXT in report_md and sources == [old] and waiting is None


@pytest.mark.parametrize("repointed", [True, False])
def test_a_message_now_pointing_to_another_copy_keeps_reports(
    db: Any, repointed: bool
) -> None:
    old, new = _source(db, "old copy"), _source(db, "new copy")
    db.execute(
        "TRUNCATE cmap.intake_item, cmap.intake_thread, cmap.message_file CASCADE"
    )
    db.execute(
        "INSERT INTO cmap.intake_item (origin, thread_key, external_id, author_ref, "
        "body_text, raw, content_hash) VALUES ('teams_chat', 'C1', 'M1', 'Synthetic', "
        "'Synthetic', '{}', 'h1')"
    )
    ref = message_files.FileRef(file_ref="f1", surface="link", name="sheet.xlsx")

    def point(source_id: str) -> None:
        db.execute(
            "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, "
            "parent_type, parent_id, surface) VALUES (%s, 'teams_chat', %s, "
            "'message', 'M1', 'link') ON CONFLICT DO NOTHING",
            (source_id, message_files.WORKSPACE),
        )
        message_files._record(
            db, "teams_chat", "M1", "C1", ref, status="ready", source_id=source_id
        )

    point(old)
    report = _report(db, 0, f"{TEXT} topic", [old])
    if repointed:
        point(new)
        keep = ["f1"]
    else:
        keep = []
    message_files.withdraw_message_files(db, "teams_chat", "M1", keep=keep)
    db.commit()
    report_md, sources, _waiting, _finding = _row(db, report)
    if repointed:
        assert TEXT in report_md and sources == [new]
    else:
        assert report_md is None


def test_a_session_limit_does_not_follow_the_connection_back(db: Any) -> None:
    db.execute("SET idle_in_transaction_session_timeout = '5min'")
    db.commit()
    db.limits_set = True
    db_mod._restore_session(db)
    value = db.execute("SHOW idle_in_transaction_session_timeout").fetchone()[0]
    assert value == "0" and db.limits_set is False


def _replaced(db: Any, source_id: str, employee_id: str | None = None) -> bool:
    sql, params = replaced_visible_sql("listed.id", employee_id)
    row = db.execute(
        f"SELECT {sql} FROM (SELECT %s::uuid AS id) listed", (*params, source_id)
    ).fetchone()
    db.rollback()
    return bool(row[0])


def test_a_replaced_source_names_its_newest_copy(db: Any) -> None:
    _report_id, old, new = _cited(db)
    newest = _source(db, "newest copy")
    db.commit()
    assert not _replaced(db, old)
    _replace(db, old, new)
    assert _replaced(db, old) and _replaced(db, old, ADMIN)
    assert not _replaced(db, new), "a live source was not replaced"
    _replace(db, new, newest)
    assert _replaced(db, old) and _replaced(db, new)
    assert (
        db.execute(
            "SELECT replaced_by::text FROM cmap.source WHERE id = %s", (old,)
        ).fetchone()[0]
        == newest
    )


@pytest.mark.parametrize("which", ["old", "new"])
@pytest.mark.parametrize("later", ["deleted", "refused", "restricted", "erased"])
def test_any_other_withdrawal_forgets_the_replacement(
    db: Any, later: str, which: str
) -> None:
    _report_id, old, new = _cited(db)
    _replace(db, old, new)
    target = old if which == "old" else new
    if later == "deleted":
        retract_or_delete_source_data(db, [target])
    elif later == "refused":
        quarantine_or_revoke_source(db, target, "test")
    elif later == "restricted":
        _set_visibility(db, target, "restricted", [ADMIN], None, False)
    else:
        retract_or_delete_source_data(db, [target], hard_delete=True)
    db.commit()
    assert not _replaced(db, old) and not _replaced(db, old, ADMIN)


@pytest.mark.parametrize("how", ["no replacement", "narrower copy", "erasure"])
def test_no_other_withdrawal_names_a_replacement(db: Any, how: str) -> None:
    _report_id, old, new = _cited(db)
    if how == "no replacement":
        retract_or_delete_source_data(db, [old])
        db.commit()
    elif how == "narrower copy":
        db.execute(
            "UPDATE cmap.source SET visibility_scope = 'restricted', "
            "map_eligible = false WHERE id = %s",
            (new,),
        )
        _replace(db, old, new)
    else:
        _replace(db, old, new, hard_delete=True)
    assert not _replaced(db, old)


def test_a_file_that_comes_back_is_not_marked_replaced(db: Any, storage: Any) -> None:
    first = _ingest(db, _candidate("a1"))["source_id"]
    second = _ingest(db, _candidate("a1"), PDF + b"%v2\n")["source_id"]
    assert _replaced(db, first)
    assert _ingest(db, _candidate("a1"))["source_id"] == first
    assert _replaced(db, second) and not _replaced(db, first)


def test_a_kept_description_waits_for_the_new_copys_names_to_be_linked(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    frontier_env,  # noqa: F811
) -> None:
    old, ids = _described_pair(db, monkeypatch)
    new = _seed_text(db, "artwork log and swatch book, revised", "new-1921")
    db.execute("UPDATE cmap.source SET read_state = 'read' WHERE id = %s", (new,))
    _replace(db, old, new)
    _mention(db, new, "System", "swatch book", _unit("y"))
    _drop_unrewritable(db, ids)
    db.commit()
    assert _texts(db) == ["old", "old"]
    # A rare name that waits for linking does not hold them for good (#768).
    db.execute("UPDATE cmap.mention SET waits_since = now() WHERE entity_id IS NULL")
    _drop_unrewritable(db, ids)
    db.commit()
    assert _texts(db) == [None, None]


def test_each_blanking_logs_its_source_reason_and_count(
    db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="brain.intake.mail_copies")
    _, old, new = _cited(db)
    _replace(db, old, new)
    assert "reports blanked" not in caplog.text  # kept and marked: nothing to count

    retract_or_delete_source_data(db, [new])
    # By message: another test's handler may already have rendered the record.
    said = [r.getMessage() for r in caplog.records]
    assert f"reports blanked: reason=withdrawn source={new} sources=1 reports=1" in said
    # The kept log leaves out free text; the id and the code word must survive it.
    assert safe_value(new) == new and safe_value("withdrawn") == "withdrawn"
