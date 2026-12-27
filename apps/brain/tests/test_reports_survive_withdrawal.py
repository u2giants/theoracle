"""#1921: a withdrawn source leaves no report readable with its content, and no
department or company report empty."""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from test_communities import (
    FakeReport,
    _assign_function,
    _entity_id,
    _seed_function,
    fake_embeddings,
)
from test_project import _seed_approval_map

from brain.graph import communities as communities_mod
from brain.graph.communities import (
    compose_fallbacks,
    prune_old_versions,
    read_stand_ins_ahead,
    run_communities,
)
from brain.graph.project import run_project
from brain.intake import mail_copies, report_check
from brain.intake.retract import retract_or_delete_source_data
from brain.resolve import resolve as resolve_mod
from brain.translate import translations_for, upsert_translation

SECRET = "WITHDRAWN-SENTENCE"


def _source(db: Any, title: str) -> str:
    return str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, origin, visibility_scope, map_eligible, storage_path, sha256, bytes) "
            "VALUES ('pdf', %s, 'upload', 'workspace', true, '', gen_random_uuid()::text, 0) RETURNING id::text",
            (title,),
        ).fetchone()[0]
    )


def _report(
    db: Any,
    level: int,
    body: str,
    sources: list[str],
    function_id: str | None = None,
    row_id: str | None = None,
) -> str:
    findings = [{"kind": "rule", "text": body, "source_ids": sources}]
    return str(
        db.execute(
            "INSERT INTO cmap.community (id, level, title, report_md, findings, entity_ids, "
            "graph_version, content_hash, function_id, source_ids) VALUES "
            "(COALESCE(%s::uuid, gen_random_uuid()), %s, %s, %s, %s::jsonb, '{}', 1, %s, "
            "%s, %s::uuid[]) RETURNING id::text",
            (
                row_id,
                level,
                body,
                f"# {body}\n\n{body}\n\n## Findings",
                json.dumps(findings),
                body,
                function_id,
                sources,
            ),
        ).fetchone()[0]
    )


def _readable(db: Any) -> str:
    rows = db.execute(
        "SELECT concat_ws(' ', title, report_md, findings::text) FROM cmap.community"
    ).fetchall()
    texts = db.execute("SELECT text FROM cmap.translation").fetchall()
    return " ".join(str(row[0]) for row in [*rows, *texts])


def _board(db: Any) -> dict[str, str]:
    function = _seed_function(db, "licensing-1921", "Licensing 1921")
    bad, good = _source(db, "withdrawn doc"), _source(db, "kept doc")
    _report(db, 0, f"{SECRET} topic", [bad], function)
    _report(db, 0, "surviving topic", [good], function)
    _report(db, 1, f"{SECRET} department", [bad, good], function, row_id=function)
    company = _report(db, 2, f"{SECRET} company", [bad, good])
    db.commit()
    for row_id in (function, company):
        upsert_translation("community", row_id, "summary", "zh-CN", SECRET)
    return {"function": function, "company": company, "bad": bad, "good": good}


def _assert_refilled(db: Any, ids: dict[str, str]) -> None:
    assert SECRET not in _readable(db)
    for key in ("function", "company"):
        report_md, incomplete, sources = db.execute(
            "SELECT report_md, incomplete, source_ids::text[] FROM cmap.community "
            "WHERE id = %s",
            (ids[key],),
        ).fetchone()
        assert "surviving topic" in report_md
        assert incomplete and sources == [ids["good"]]
    assert translations_for("community", ids["company"]) == {}


@pytest.mark.parametrize("path", ["mail", "retraction"])
def test_withdrawal_refills_department_and_company_at_once(db: Any, path: str) -> None:
    ids = _board(db)
    if path == "mail":
        mail_copies.invalidate_reports(db, source_ids=[ids["bad"]])
    else:
        retract_or_delete_source_data(db, [ids["bad"]])
    # Same transaction: no commit separates the withdrawal from the refill.
    db.commit()
    _assert_refilled(db, ids)


def test_withdrawing_a_read_but_uncited_source_still_refills(db: Any) -> None:
    """A report records every source it was written from, cited or not."""
    ids = _board(db)
    db.execute(
        "UPDATE cmap.community SET findings = jsonb_set(findings, '{0,source_ids}', "
        "to_jsonb(ARRAY[%s])) WHERE level > 0",
        (ids["good"],),
    )
    mail_copies.invalidate_reports(db, source_ids=[ids["bad"]])
    db.commit()
    _assert_refilled(db, ids)


def test_nothing_is_composed_from_a_dead_source(db: Any) -> None:
    ids = _board(db)
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (ids["good"],))
    mail_copies.invalidate_reports(db, source_ids=[ids["bad"]])
    compose_fallbacks(db)
    db.commit()
    assert SECRET not in _readable(db)
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE level > 0 AND report_md IS NOT NULL"
    ).fetchone()[0] == 0


def _fake(monkeypatch: pytest.MonkeyPatch, hook: Any = None, **kwargs: Any) -> FakeReport:
    fake = FakeReport(**kwargs)

    def call(messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000) -> Any:
        if hook is not None:
            hook(str(messages[-1]["content"]))
        return fake(messages, settings, max_tokens)

    monkeypatch.setattr(resolve_mod, "_post_chat", call)
    return fake


def _two_departments(db: Any) -> list[str]:
    _seed_approval_map(db)
    first = _seed_function(db, "one-1921", "Department One")
    second = _seed_function(db, "two-1921", "Department Two")
    run_project()
    _assign_function(db, _entity_id(db, "approval step"), first)
    _assign_function(db, _entity_id(db, "Jessica Smith (Licensing Manager)"), second)
    db.commit()
    return [first, second]


def test_build_reports_top_topics_only_and_converges(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    monkeypatch.setattr(communities_mod, "L0_TOPICS_PER_AREA", 1)
    _fake(monkeypatch)
    stats = run_communities()
    areas = db.execute(
        "SELECT count(*) FROM cmap.community WHERE level = 0 GROUP BY function_id"
    ).fetchall()
    assert areas and all(count == 1 for (count,) in areas)
    assert stats["l0_deferred"] == 0 and stats["l0_remaining"] == 0


def test_a_blanked_topic_is_not_retitled_none(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    _fake(monkeypatch)
    run_communities()
    mail_copies.invalidate_reports(db)
    db.commit()
    run_communities()
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE title = 'None' OR report_md IS NULL "
        "AND level = 0"
    ).fetchone()[0] == 0


def test_retraction_during_the_build_leaves_no_blank_and_no_content(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    source = str(
        db.execute(
            "SELECT ch.source_id::text FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id WHERE m.entity_id = %s LIMIT 1",
            (_entity_id(db, "approval step"),),
        ).fetchone()[0]
    )
    fired: list[bool] = []

    def hook(prompt: str) -> None:
        # Retract while the company report is being written.
        if communities_mod.SCOPE_L2 in prompt and not fired:
            fired.append(True)
            retract_or_delete_source_data(db, [source])
            db.commit()

    _fake(monkeypatch, hook=hook)
    run_communities()
    assert fired
    leaked = db.execute(
        "SELECT count(*) FROM cmap.community WHERE report_md IS NOT NULL "
        "AND %s::uuid = ANY(source_ids)",
        (source,),
    ).fetchone()[0]
    assert leaked == 0


def _decision(db: Any, function_id: str, source_id: str, text: str) -> None:
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 1) RETURNING id",
        (source_id, text),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.decision_record (kind, title, summary, function_id, "
        "source_id, chunk_id, quote, confidence) "
        "VALUES ('decision', %s, %s, %s, %s, %s, %s, 0.9)",
        (text, text, function_id, source_id, chunk, "raw quote"),
    )


@pytest.mark.parametrize("path", ["mail", "retraction"])
def test_a_source_in_every_topic_still_leaves_no_blank(db: Any, path: str) -> None:
    function = _seed_function(db, "licensing-1921", "Licensing 1921")
    shared, other = _source(db, "in every topic"), _source(db, "other doc")
    _report(db, 0, f"{SECRET} topic one", [shared, other], function)
    _report(db, 0, f"{SECRET} topic two", [shared], function)
    _report(db, 1, f"{SECRET} department", [shared, other], function, row_id=function)
    company = _report(db, 2, f"{SECRET} company", [shared, other])
    _decision(db, function, shared, f"{SECRET} decision")
    _decision(db, function, other, "kept decision")
    db.commit()
    if path == "mail":
        mail_copies.invalidate_reports(db, source_ids=[shared])
    else:
        retract_or_delete_source_data(db, [shared])
    db.commit()
    for row_id in (function, company):
        report_md, sources = db.execute(
            "SELECT report_md, source_ids::text[] FROM cmap.community WHERE id = %s",
            (row_id,),
        ).fetchone()
        assert "kept decision" in report_md and "raw quote" not in report_md
        assert SECRET not in report_md and sources == [other]


def test_a_withdrawal_costs_one_topic_report_not_the_chunk(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    asked: list[bool] = []
    refused: list[bool] = []
    real = mail_copies.require_current_map_report_inputs

    def require(*args: Any, **kwargs: Any) -> None:
        if asked and not refused:
            refused.append(True)
            raise mail_copies.ReportInputsWithdrawn("withdrawn mid-run")
        real(*args, **kwargs)

    def hook(prompt: str) -> None:
        if communities_mod.SCOPE_L0 in prompt:
            asked.append(True)

    monkeypatch.setattr(mail_copies, "require_current_map_report_inputs", require)
    _fake(monkeypatch, hook=hook)
    stats = run_communities()
    assert refused and stats["communities_l0"] > 1
    assert stats["l0_completed"] > 0 and stats["l0_remaining"] == 1


def test_sources_are_locked_before_each_report_row(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A withdrawal locks source then report; the build must do the same."""
    _two_departments(db)
    events: list[str] = []
    real_require = mail_copies.require_current_map_report_inputs
    real_store = communities_mod._store

    def require(*args: Any, **kwargs: Any) -> None:
        events.append("lock")
        real_require(*args, **kwargs)

    def store(*args: Any, **kwargs: Any) -> Any:
        events.append(f"store {args[1]}")
        return real_store(*args, **kwargs)

    monkeypatch.setattr(mail_copies, "require_current_map_report_inputs", require)
    monkeypatch.setattr(communities_mod, "_store", store)
    _fake(monkeypatch)
    run_communities()
    stores = [i for i, event in enumerate(events) if event.startswith("store")]
    assert {events[i] for i in stores} == {"store 0", "store 1", "store 2"}
    assert all(events[i - 1] == "lock" for i in stores)


@pytest.mark.parametrize("level", [0, 1, 2])
def test_a_report_whose_source_was_withdrawn_is_not_written(
    monkeypatch: pytest.MonkeyPatch, db: Any, level: int
) -> None:
    _two_departments(db)
    source = str(
        db.execute(
            "SELECT ch.source_id::text FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id WHERE m.entity_id = %s LIMIT 1",
            (_entity_id(db, "approval step"),),
        ).fetchone()[0]
    )
    scope = (communities_mod.SCOPE_L0, communities_mod.SCOPE_L1, communities_mod.SCOPE_L2)
    fired: list[bool] = []
    written: list[int] = []
    lock = threading.Lock()
    real_store = communities_mod._store

    def hook(prompt: str) -> None:
        with lock:
            if scope[level] in prompt and not fired:
                retract_or_delete_source_data(db, [source])
                db.commit()
                fired.append(True)

    def store(*args: Any, **kwargs: Any) -> Any:
        if fired and source in (kwargs.get("source_ids") or []):
            written.append(args[1])
        return real_store(*args, **kwargs)

    monkeypatch.setattr(communities_mod, "_store", store)
    _fake(monkeypatch, hook=hook)
    run_communities()
    assert fired and written == []
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE report_md IS NOT NULL "
        "AND %s::uuid = ANY(source_ids)",
        (source,),
    ).fetchone()[0] == 0


def test_a_report_and_its_questions_are_saved_together(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A restart after one report keeps that report's questions."""
    _two_departments(db)
    fake_embeddings(monkeypatch)
    stored: list[int] = []
    real_store = communities_mod._store

    def store(*args: Any, **kwargs: Any) -> Any:
        if stored:
            raise RuntimeError("restart")
        stored.append(args[1])
        return real_store(*args, **kwargs)

    monkeypatch.setattr(communities_mod, "_store", store)
    _fake(monkeypatch, open_questions=["Who owns the sign-off?"])
    with pytest.raises(RuntimeError, match="restart"):
        run_communities()
    db.commit()
    assert db.execute("SELECT count(*) FROM cmap.open_question").fetchone()[0] == 1


def test_a_stand_in_repeats_no_decision_the_private_check_refuses(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Q126: recorded decisions are asked about where the stand-in is composed."""
    seen: list[str] = []

    def refuse(texts: list[str], **kw: Any) -> set[int]:
        seen.extend(texts)
        return {n for n, text in enumerate(texts) if "let go" in text}

    monkeypatch.setattr(report_check, "private_texts", refuse)
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name) VALUES ('x', 'X') RETURNING id"
        ).fetchone()[0]
    )
    source = _source(db, "decisions")
    _decision(db, function_id, source, "Ship the autumn line early")
    _decision(db, function_id, _source(db, "staffing"), "Chris was let go")
    db.execute(
        "INSERT INTO cmap.community (id, level, function_id, entity_ids, graph_version) "
        "VALUES (%s, 1, %s, '{}', 1)",
        (function_id, function_id),
    )
    db.commit()
    compose_fallbacks(db)
    db.commit()

    md = db.execute(
        "SELECT report_md FROM cmap.community WHERE id = %s", (function_id,)
    ).fetchone()[0]
    assert seen and "autumn line" in md and "let go" not in md


def _department_on_one_source(db: Any) -> tuple[str, str]:
    """A department whose topic and report all rest on one source."""
    # Kept answers outlive a test: the per-test clean-up leaves this table.
    db.execute("DELETE FROM cmap.private_check WHERE rule = 'standin'")
    function = _seed_function(db, "licensing-1921", "Licensing 1921")
    shared = _source(db, "in every topic")
    _report(db, 0, f"{SECRET} topic", [shared], function)
    _report(db, 1, f"{SECRET} department", [shared], function, row_id=function)
    return function, shared


def _department_md(db: Any, function: str) -> str | None:
    return db.execute(
        "SELECT report_md FROM cmap.community WHERE id = %s", (function,)
    ).fetchone()[0]


def _check_stopped(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The model cannot be paid for; returns what was still asked of it."""
    calls: list[list[str]] = []
    monkeypatch.setattr(report_check, "private_texts", lambda texts, **kw: calls.append(texts))
    return calls


def test_a_withdrawal_while_the_money_is_stopped_fills_the_department(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    function, shared = _department_on_one_source(db)
    _decision(db, function, _source(db, "other doc"), "Ship the autumn line early")
    db.commit()
    assert read_stand_ins_ahead() == {"stand_ins_ready": 1, "stand_ins_unread": 0}
    calls = _check_stopped(monkeypatch)

    retract_or_delete_source_data(db, [shared])
    db.commit()

    md = _department_md(db, function)
    assert md and "autumn line" in md and SECRET not in md and calls == []


def test_a_decision_that_did_not_pass_is_never_shown(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    function, shared = _department_on_one_source(db)
    _decision(db, function, _source(db, "a"), "Ship the autumn line early")
    _decision(db, function, _source(db, "b"), "Chris was let go")
    db.commit()
    monkeypatch.setattr(
        report_check,
        "private_texts",
        lambda texts, **kw: {n for n, text in enumerate(texts) if "let go" in text},
    )
    assert read_stand_ins_ahead() == {"stand_ins_ready": 1, "stand_ins_unread": 0}
    _decision(db, function, _source(db, "c"), "Nobody has read this one")
    db.commit()
    _check_stopped(monkeypatch)
    assert read_stand_ins_ahead() == {"stand_ins_ready": 1, "stand_ins_unread": 2}

    retract_or_delete_source_data(db, [shared])
    db.commit()

    md = _department_md(db, function)
    assert md and "autumn line" in md
    assert "let go" not in md and "Nobody has read" not in md


def test_with_nothing_read_and_no_money_the_department_stays_blank(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    function, shared = _department_on_one_source(db)
    _decision(db, function, _source(db, "other doc"), "Ship the autumn line early")
    db.commit()
    _check_stopped(monkeypatch)

    retract_or_delete_source_data(db, [shared])
    db.commit()

    assert _department_md(db, function) is None


def test_a_topic_records_what_it_was_written_from_and_a_withdrawal_keeps_it(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_departments(db)
    recorded, unrecorded = _entity_id(db, "approval step"), None
    mentioned = [
        str(row[0])
        for row in db.execute(
            "SELECT DISTINCT ch.source_id::text FROM cmap.mention m "
            "JOIN cmap.chunk ch ON ch.id = m.chunk_id"
        ).fetchall()
    ]
    # A source behind one name's description that names none of the members.
    elsewhere = _source(db, "behind a description only")
    db.execute(
        "UPDATE cmap.entity SET description = 'known', description_sources = %s::uuid[] "
        "WHERE id = %s",
        ([elsewhere], recorded),
    )
    unrecorded = str(
        db.execute(
            "UPDATE cmap.entity SET description = 'old', description_sources = NULL "
            "WHERE id <> %s RETURNING id::text",
            (recorded,),
        ).fetchone()[0]
    )
    db.commit()
    _fake(monkeypatch)
    run_communities()

    def records() -> list[dict[str, Any]]:
        return [
            row[0]
            for row in db.execute(
                "SELECT read_record FROM cmap.community WHERE level = 0"
            ).fetchall()
        ]

    written = records()
    assert written and all(record["quotes"] for record in written)
    assert set().union(*(record["quotes"] for record in written)) <= set(mentioned)
    assert any(elsewhere in record.get("descriptions", []) for record in written)
    assert any(unrecorded in record.get("unrecorded", []) for record in written)
    assert not any(recorded in record.get("unrecorded", []) for record in written)
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE level > 0 AND read_record IS NOT NULL"
    ).fetchone()[0] == 0

    retract_or_delete_source_data(db, [mentioned[0]])
    db.commit()
    assert sorted(records(), key=json.dumps) == sorted(written, key=json.dumps)


def test_the_newest_text_of_a_department_and_the_company_is_not_pruned(db: Any) -> None:
    """#1921: kept until a newer one has text, and a withdrawal still reaches it."""
    source = _source(db, "old")
    function_id = str(
        db.execute(
            "INSERT INTO cmap.function (key, name) VALUES ('y', 'Y') RETURNING id"
        ).fetchone()[0]
    )

    def row(level: int, version: int, text: str | None, function: str | None) -> str:
        return str(
            db.execute(
                "INSERT INTO cmap.community (level, function_id, title, report_md, "
                "findings, entity_ids, graph_version, source_ids) "
                "VALUES (%s, %s, 't', %s, '[]', '{}', %s, %s::uuid[]) RETURNING id",
                (level, function, text, version, [source]),
            ).fetchone()[0]
        )

    department = row(1, 1, "# Y", function_id)
    older_company = row(2, 1, "# old", None)
    company = row(2, 2, "# company", None)
    row(2, 9, None, None)  # a newer one with no text takes nothing away
    topic = row(0, 1, "# topic", function_id)
    db.commit()

    prune_old_versions(db, 9, [])
    db.commit()
    left = {str(r[0]) for r in db.execute("SELECT id FROM cmap.community").fetchall()}
    assert {department, company} <= left and not {older_company, topic} & left

    retract_or_delete_source_data(db, [source])
    db.commit()
    assert db.execute(
        "SELECT report_md FROM cmap.community WHERE id = %s", (department,)
    ).fetchone() in (None, (None,))
