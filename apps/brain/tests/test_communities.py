"""Community detection and hierarchical reports (plan step 8).

Seeds projected maps straight into Postgres, runs the ``communities`` job with
replayed frontier reports and asserts the Leiden grouping, the small-community
merge and the finding/source rules from the step's done-when. No test calls a
real model.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from conftest import fake_embeddings, fake_relations, fake_scaledown
from test_flat import PDF_FIXTURE, TRANSCRIPT_FIXTURE, _seed_fixture, _seed_text
from test_project import _entity, _mention, _relation, _seed_approval_map
from test_resolve import _fake as _fake_resolve
from test_standard_terms import PAGE

from brain import constitution, standard_terms, worker
from brain import db as db_mod
from brain.config import get_settings
from brain.extract.flat import handle_classify_extract
from brain.extract.relations import handle_relations
from brain.graph import communities as communities_mod
from brain.graph.communities import edge_rank, run_communities
from brain.graph.project import run_project
from brain.intake import mail_copies, private_reports, report_check
from brain.intake.retract import retract_or_delete_source_data
from brain.llm import background_pricing, is_background
from brain.resolve import index as index_mod
from brain.resolve import resolve as resolve_mod
from brain.resolve.index import EntityVectorCache
from brain.resolve.resolve import run_resolve

DEFAULT_SUMMARY = "The approval moves from Design to Licensing and stalls at sign-off."


class FakeReport:
    """Replay one canned community report for every frontier call.

    Also answers the map-reduce summarisation prompts (``context_summary.md``)
    and the knowledge-check vetting prompts; pass ``summarise`` to control how
    batches are compressed and ``numbered`` to give every report a distinct
    title (Area 1, Area 2, …).
    """

    def __init__(
        self,
        title: str = "Licensing approval hand-off",
        findings: list[dict[str, Any]] | None = None,
        open_questions: list[str] | None = None,
        summary: str = DEFAULT_SUMMARY,
        numbered: bool = False,
        summarise: Callable[[str], str] | None = None,
    ) -> None:
        self.title = title
        self.findings = findings if findings is not None else []
        self.open_questions = open_questions if open_questions is not None else []
        self.summary = summary
        self.numbered = numbered
        self.summarise = summarise
        self.report_calls = 0
        self.prompts: list[str] = []
        self.answered: list[str] = []
        self.importance: dict[str, int] = {}
        self.department = ""

    @staticmethod
    def _candidates(prompt: str) -> list[str]:
        body = prompt.split("CANDIDATES:\n<<<", 1)[1].rsplit(">>>", 1)[0]
        return [block.split("\n", 1)[0] for block in body.strip().split("\n\n")]

    @staticmethod
    def _default_summarise(prompt: str) -> str:
        body = prompt.split("<<<", 1)[-1].rsplit(">>>", 1)[0]
        titles = [line for line in body.splitlines() if line.startswith("## ")]
        return " ".join(titles) + " | " + " ".join(body.split())[:200]

    def __call__(
        self, messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del settings
        prompt = str(messages[-1]["content"])
        self.prompts.append(prompt)
        if prompt.startswith("You are compressing"):
            summariser = self.summarise or self._default_summarise
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({"summary": summariser(prompt)})
                        }
                    }
                ],
                "usage": {"total_tokens": 5},
            }
        if prompt.startswith("ENGLISH QUESTION REWRITE"):
            body = prompt.split("<<<", 1)[1].rsplit(">>>", 1)[0].strip()
            return {
                "choices": [
                    {"message": {"content": json.dumps({"question_en": body})}}
                ],
                "usage": {"total_tokens": 5},
            }
        if prompt.startswith("QUESTION VETTING"):
            results = [
                {
                    "n": n,
                    "answered": any(a in line for a in self.answered),
                    "importance": next(
                        (v for k, v in self.importance.items() if k in line), 4
                    ),
                    "person": "",
                    "department": self.department,
                }
                for n, line in enumerate(self._candidates(prompt), start=1)
            ]
            return {
                "choices": [{"message": {"content": json.dumps({"results": results})}}],
                "usage": {"total_tokens": 5},
            }
        self.report_calls += 1
        answer = {
            "title": f"Area {self.report_calls}" if self.numbered else self.title,
            "summary": self.summary,
            "findings": self.findings,
            "open_questions": self.open_questions,
        }
        return {
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"total_tokens": 50},
        }


def _fake(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> FakeReport:
    fake = FakeReport(**kwargs)
    monkeypatch.setattr(resolve_mod, "_post_chat", fake)
    return fake


def test_level0_loads_vectors_only_for_leftovers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        communities_mod.leidenalg,
        "find_partition",
        lambda graph, *_args, **_kwargs: SimpleNamespace(membership=[0, 0, 0]),
    )
    monkeypatch.setattr(communities_mod, "MIN_COMMUNITY", 1)
    skipped: list[list[str]] = []
    result = communities_mod._level0_membership(
        [], ["a", "b", "c"], vector_loader=lambda ids: skipped.append(ids) or {}
    )
    assert result == {"a": 0, "b": 0, "c": 0}
    assert skipped == []

    monkeypatch.setattr(
        communities_mod.leidenalg,
        "find_partition",
        lambda graph, *_args, **_kwargs: SimpleNamespace(membership=[0, 1]),
    )
    monkeypatch.setattr(communities_mod, "MIN_COMMUNITY", 3)
    monkeypatch.setattr(communities_mod, "_fold_leftovers", lambda *args: None)
    loaded: list[list[str]] = []
    communities_mod._level0_membership(
        [], ["a", "b"], vector_loader=lambda ids: loaded.append(ids) or {}
    )
    assert loaded == [["a", "b"]]


def test_community_bulk_reads_are_single_sequential_passes(db: Any) -> None:
    """#1921: no per-slice probing, and the session's planner settings come back."""
    source = _seed_text(db, "Sample Vendor ships the order.", "bulk")
    vendor = str(_entity(db, "Vendor", "Sample Vendor"))
    buyer = str(_entity(db, "Role", "Sample Buyer"))
    _relation(
        db,
        source,
        _mention(db, source, "Vendor", "Sample Vendor", vendor),
        _mention(db, source, "Role", "Sample Buyer", buyer),
        "DEPENDS_ON",
        "bulk edge",
    )
    before = db.execute("SHOW enable_nestloop").fetchone()[0]

    index = communities_mod._load_content_hash_index(db)
    sources = communities_mod._entity_sources(db)

    assert sources[vendor] == {str(source)}
    assert sources[buyer] == {str(source)}
    assert len(index.rels_by_entity[vendor]) == 1
    assert index.rels_by_entity[vendor] == index.rels_by_entity[buyer]
    assert db.execute("SHOW enable_nestloop").fetchone()[0] == before


def test_the_content_hash_relations_read_mention_once(db: Any) -> None:
    """#1920: one row per relation with a resolved end, from one pass over mention."""
    source = _seed_text(db, "Sample Vendor ships the order.", "once")
    vendor = str(_entity(db, "Vendor", "Sample Vendor"))
    shipper = _mention(db, source, "Vendor", "Sample Vendor", vendor)
    unresolved = _mention(db, source, "Role", "Unknown Buyer", None)
    nobody = _mention(db, source, "Role", "Another Buyer", None)
    _relation(db, source, unresolved, shipper, "DEPENDS_ON", "one end")
    _relation(db, source, shipper, shipper, "DEPENDS_ON", "itself")
    _relation(db, source, unresolved, nobody, "DEPENDS_ON", "no end")
    ids = {
        description: str(relation)
        for description, relation in db.execute(
            "SELECT description, id FROM cmap.relation"
        ).fetchall()
    }
    one_end, itself = ids["one end"], ids["itself"]

    with communities_mod.bulk_read(db):
        rows = db.execute(communities_mod._CONTENT_HASH_RELATIONS).fetchall()
        plan = "\n".join(
            row[0]
            for row in db.execute("EXPLAIN " + communities_mod._CONTENT_HASH_RELATIONS)
        )

    assert {(row[0], row[2], row[3]) for row in rows} == {
        (one_end, None, vendor),
        (itself, vendor, vendor),
    }
    assert plan.count("on mention") == 1, plan
    index = communities_mod._load_content_hash_index(db)
    assert sorted(entry[0] for entry in index.rels_by_entity[vendor]) == sorted(
        [one_end, itself]
    )


@pytest.mark.parametrize("withdrawals", [1, 2])
@pytest.mark.parametrize("level", [1, 2])
def test_a_parent_report_rejected_by_a_withdrawal_is_tried_once_more(
    monkeypatch: pytest.MonkeyPatch, db: Any, level: int, withdrawals: int
) -> None:
    """#1921: a source withdrawn during the call must not cost the whole report."""
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    _seed_second_cluster(db)
    others = [_entity_id(db, name) for name in ("Acme Factory", "Big Box", "Line 7")]
    for entity_id in [*entities.values(), *others]:
        _assign_function(db, entity_id, licensing)
    run_project()
    _fake(monkeypatch)
    ask = communities_mod._ask_with_retry
    scope = {1: communities_mod.SCOPE_L1, 2: communities_mod.SCOPE_L2}[level]
    gone: list[str] = []

    def withdrawing(*args: Any) -> Any:
        report = ask(*args)
        if args[1] != scope:
            return report
        call = len(gone) + 1
        if call > withdrawals:
            gone.append("")
        else:
            # One source of a topic that still has its text.
            source = db.execute(
                "SELECT source_ids[1]::text FROM cmap.community "
                "WHERE level = 0 AND report_md IS NOT NULL ORDER BY id LIMIT 1"
            ).fetchone()[0]
            retract_or_delete_source_data(db, [source])
            db.commit()
            gone.append(source)
        return {**report, "summary": f"parent call {call}"}

    monkeypatch.setattr(communities_mod, "_ask_with_retry", withdrawing)

    run_communities()

    assert len(gone) == 2  # never a third try
    rows = db.execute(
        "SELECT report_md, source_ids::text[] FROM cmap.community "
        "WHERE level = %s AND report_md IS NOT NULL",
        (level,),
    ).fetchall()
    published = [md for md, _sources in rows if "parent call" in md]
    if withdrawals == 1:
        assert [("parent call 2" in md) for md in published] == [True]
    else:
        assert published == []
    for _md, sources in rows:
        assert not set(gone) & set(sources)


def test_a_department_left_on_an_older_version_is_moved_to_the_new_one(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A stand-in written while the new version had no rows kept the old number."""
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, licensing)
    run_project()
    _fake(monkeypatch)
    ask = communities_mod._ask_with_retry

    def behind(*args: Any) -> Any:
        if args[1] == communities_mod.SCOPE_L2:
            db.execute(
                "UPDATE cmap.community SET graph_version = graph_version - 1 "
                "WHERE level = 1"
            )
            db.commit()
        return ask(*args)

    monkeypatch.setattr(communities_mod, "_ask_with_retry", behind)

    run_communities()

    assert db.execute(
        "SELECT graph_version = (SELECT max(graph_version) FROM cmap.community) "
        "FROM cmap.community WHERE level = 1"
    ).fetchall() == [(True,)]


def _written_departments(db: Any, without: str, levels: tuple[int, ...] = (1, 2)) -> None:
    """The department and the company are written now, without that source."""
    for level in levels:
        row = db.execute(
            "SELECT content_hash IS NOT NULL, %s = ANY(source_ids::text[]), "
            "graph_version = (SELECT max(graph_version) FROM cmap.community) "
            "FROM cmap.community WHERE level = %s ORDER BY graph_version DESC LIMIT 1",
            (without, level),
        ).fetchone()
        assert row == (True, False, True), level


def test_a_child_that_is_not_read_adds_no_source_to_its_department(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: an old topic text on a closed conversation blocked every department."""
    source = _locked_source_map(monkeypatch, db)
    ask = communities_mod._ask_with_retry
    # The second topic stays due for a report: it keeps one open source.
    other = _seed_text(db, "The line feeds Acme, which ships to Big Box.", "still-open")
    acme, box, line = (
        _mention(db, other, kind, name, _entity_id(db, name))
        for kind, name in (
            ("Vendor", "Acme Factory"),
            ("Customer", "Big Box"),
            ("System", "Line 7"),
        )
    )
    _relation(db, other, acme, box, "PRODUCES", "the factory ships", confidence=0.9)
    _relation(db, other, line, acme, "DEPENDS_ON", "the line feeds", confidence=0.9)
    db.commit()
    run_project()
    run_communities()
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false "
        "WHERE id = %s",
        (source,),
    )
    db.execute(
        "UPDATE cmap.community SET incomplete = true, content_hash = 'old' "
        "WHERE level IN (0, 1, 2)"
    )
    db.commit()

    def no_topics(*args: Any) -> Any:
        return None if args[1] == communities_mod.SCOPE_L0 else ask(*args)

    monkeypatch.setattr(communities_mod, "_ask_with_retry", no_topics)
    run_communities()

    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE level = 0 "
        "AND report_md IS NOT NULL AND %s = ANY(source_ids::text[])",
        (source,),
    ).fetchone()[0]  # the old text still rests on it
    _written_departments(db, source)


def test_a_source_closed_during_a_build_does_not_block_its_department(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    source = _locked_source_map(monkeypatch, db)
    ask = communities_mod._ask_with_retry

    def close(*args: Any) -> Any:
        if args[1] == communities_mod.SCOPE_L1:
            db.execute(
                "UPDATE cmap.source SET visibility_scope = 'restricted', "
                "map_eligible = false WHERE id = %s",
                (source,),
            )
            db.commit()
        return ask(*args)

    monkeypatch.setattr(communities_mod, "_ask_with_retry", close)
    run_communities()

    _written_departments(db, source)


def test_a_department_reads_a_topic_cleared_for_a_closed_source(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: asked and found clean, the topic is read and keeps the source listed."""
    source = _locked_source_map(monkeypatch, db)
    ask = communities_mod._ask_with_retry
    other = _seed_text(db, "The line feeds Acme, which ships to Big Box.", "still-open")
    acme, box, line = (
        _mention(db, other, kind, name, _entity_id(db, name))
        for kind, name in (
            ("Vendor", "Acme Factory"),
            ("Customer", "Big Box"),
            ("System", "Line 7"),
        )
    )
    _relation(db, other, acme, box, "PRODUCES", "the factory ships", confidence=0.9)
    _relation(db, other, line, acme, "DEPENDS_ON", "the line feeds", confidence=0.9)
    db.commit()
    run_project()
    run_communities()
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false "
        "WHERE id = %s",
        (source,),
    )
    db.execute(
        "UPDATE cmap.community SET cleared_ids = ARRAY[%s::uuid] "
        "WHERE level = 0 AND %s = ANY(source_ids::text[])",
        (source, source),
    )
    db.execute(
        "UPDATE cmap.community SET incomplete = true, content_hash = 'old' "
        "WHERE level IN (0, 1, 2)"
    )
    db.commit()

    def no_topics(*args: Any) -> Any:
        return None if args[1] == communities_mod.SCOPE_L0 else ask(*args)

    monkeypatch.setattr(communities_mod, "_ask_with_retry", no_topics)
    assert run_communities()["topics_left_closed"] == 0

    for level in (1, 2):
        assert db.execute(
            "SELECT content_hash IS NOT NULL, %s = ANY(source_ids::text[]), "
            "%s = ANY(cleared_ids::text[]) FROM cmap.community WHERE level = %s "
            "ORDER BY graph_version DESC LIMIT 1",
            (source, source, level),
        ).fetchone() == (True, True, True), level


def test_a_build_stores_no_report_the_private_talk_check_refuses(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921, Q126: written once more, and still refused, so nothing is stored."""
    _locked_source_map(monkeypatch, db)
    monkeypatch.setattr(report_check, "private_texts", lambda texts, **kw: set(range(4)))
    run_project()
    db.execute("DELETE FROM cmap.community")  # nothing to reuse
    db.commit()
    stats = run_communities()

    assert stats["reports_refused_private"] == stats["reports_rewritten_private"] > 0
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE content_hash IS NOT NULL "
        "AND report_md IS NOT NULL"
    ).fetchone() == (0,)


def _locked_source_map(monkeypatch: pytest.MonkeyPatch, db: Any) -> str:
    """Two topics, their department and the company, all due for a rewrite.

    Returns the one source of the second topic.
    """
    from brain.intake import mail_copies

    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    _seed_second_cluster(db)
    others = [_entity_id(db, name) for name in ("Acme Factory", "Big Box", "Line 7")]
    for entity_id in [*entities.values(), *others]:
        _assign_function(db, entity_id, licensing)
    run_project()
    _fake(monkeypatch)
    ask = communities_mod._ask_with_retry
    built: list[int] = []

    def numbered(*args: Any) -> Any:
        return {**ask(*args), "summary": f"build {len(built)} report"}

    monkeypatch.setattr(communities_mod, "_ask_with_retry", numbered)
    run_communities()
    built.append(1)
    db.execute("UPDATE cmap.community SET content_hash = 'old', input_key = 'old', "
               "incomplete = false")
    source = db.execute(
        "SELECT source_ids[1]::text FROM cmap.community c "
        "JOIN cmap.entity e ON e.id = ANY(c.entity_ids) "
        "WHERE c.level = 0 AND e.canonical_name = 'Acme Factory'"
    ).fetchone()[0]
    db.commit()
    monkeypatch.setattr(mail_copies, "REPORT_LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(communities_mod, "LOCK_RETRY_SECONDS", 0.0123)
    # What a change of the source's scope takes.
    db.execute("SELECT 1 FROM cmap.source WHERE id = %s FOR NO KEY UPDATE", (source,))
    return source


def _on_retry(monkeypatch: pytest.MonkeyPatch, action: Any) -> None:
    sleep = communities_mod.time.sleep

    def waiting(seconds: float) -> None:
        if seconds == communities_mod.LOCK_RETRY_SECONDS:
            action()
        else:
            sleep(seconds)

    monkeypatch.setattr(communities_mod.time, "sleep", waiting)


def _newest_reports(db: Any) -> list[tuple[int, str, bool, list[str]]]:
    return db.execute(
        "SELECT level, report_md, incomplete, source_ids::text[] FROM cmap.community c "
        "WHERE graph_version = (SELECT max(graph_version) FROM cmap.community o "
        "WHERE o.level = c.level)"
    ).fetchall()


def test_a_report_whose_sources_stay_locked_keeps_its_text_and_stays_marked(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: a lock someone else holds must not end a build of hours."""
    source = _locked_source_map(monkeypatch, db)
    waits: list[int] = []
    _on_retry(monkeypatch, lambda: waits.append(1))

    run_communities()
    db.rollback()

    rows = _newest_reports(db)
    assert sorted(level for level, *_ in rows) == [0, 0, 1, 2]
    for _level, report_md, incomplete, sources in rows:
        if source in sources:
            assert "build 0 report" in report_md
            assert incomplete
        else:
            assert "build 1 report" in report_md
    assert sum(source in sources for *_, sources in rows) == 3
    assert len(waits) % 2 == 0 and waits  # two waits for every three tries


def test_a_withdrawal_behind_a_lock_still_counts_as_one(
    monkeypatch: pytest.MonkeyPatch, db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    source = _locked_source_map(monkeypatch, db)
    done: list[int] = []

    def withdraw() -> None:
        if not done:
            done.append(1)
            retract_or_delete_source_data(db, [source])
            db.commit()

    _on_retry(monkeypatch, withdraw)

    run_communities()

    assert done
    assert "a source was withdrawn" in caplog.text
    assert "stayed locked" not in caplog.text
    for _level, report_md, _incomplete, sources in _newest_reports(db):
        assert report_md is None or source not in sources


def _community_of(db: Any, entity_name: str) -> str:
    row = db.execute(
        "SELECT c.id FROM cmap.community c "
        "JOIN cmap.entity e ON e.id = ANY(c.entity_ids) "
        "WHERE c.level = 0 AND e.canonical_name = %s",
        (entity_name,),
    ).fetchone()
    return str(row[0])


def _seed_second_cluster(db: Any) -> None:
    """A vendor/customer/factory trio far away from the approval cluster."""
    source = _seed_text(db, "The vendor ships to the customer.", "vendor")
    vendor = _entity(db, "Vendor", "Acme Factory", mentions=2, sources=1)
    customer = _entity(db, "Customer", "Big Box", mentions=2, sources=1)
    factory = _entity(db, "System", "Line 7", mentions=2, sources=1)
    v_m = _mention(db, source, "Vendor", "Acme Factory", vendor)
    c_m = _mention(db, source, "Customer", "Big Box", customer)
    f_m = _mention(db, source, "System", "Line 7", factory)
    _relation(db, source, v_m, c_m, "PRODUCES", "the factory ships", confidence=0.9)
    _relation(
        db, source, f_m, v_m, "DEPENDS_ON", "the line feeds the vendor", confidence=0.9
    )


def test_leiden_groups_fixture_approval_nodes_together(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """The approval entities land in one level-0 community, apart from the rest."""
    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    _fake(monkeypatch)
    run_communities()
    lineage = db.execute(
        "SELECT level, count(*), bool_and(source_ids IS NOT NULL) "
        "FROM cmap.community GROUP BY level"
    ).fetchall()
    assert {level for level, _count, _lineage in lineage} >= {0, 2}
    assert all(lineage_ok for _level, _count, lineage_ok in lineage)
    jessica = _community_of(db, "Jessica Smith (Licensing Manager)")
    assert jessica == _community_of(db, "approval step")
    assert jessica == _community_of(db, "the approval step is the bottleneck")
    assert jessica != _community_of(db, "Acme Factory")


def test_second_pass_reuses_stored_reports(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A rerun over the same graph reuses every report and asks nothing."""
    _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    first = run_communities()
    prompts_after_first = len(fake.prompts)
    rows_after_first = db.execute("SELECT count(*) FROM cmap.community").fetchone()[0]
    second = run_communities()
    assert len(fake.prompts) == prompts_after_first
    assert (
        db.execute("SELECT count(*) FROM cmap.community").fetchone()[0]
        == rows_after_first
    )
    assert first["reports"] == rows_after_first
    assert second["reports_reused"] == second["reports"]
    assert second["reports_failed"] == 0
    assert second.get("frontier_calls", 0) == 0


def _topic_asks(fake: FakeReport) -> int:
    return sum(communities_mod.SCOPE_L0 in prompt for prompt in fake.prompts)


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        ("SELECT 1", True),
        # Read by the writer: a description, a name, a check rule.
        ("UPDATE cmap.entity SET description = 'something new was learned'", False),
        ("UPDATE cmap.entity SET canonical_name = canonical_name || ' two'", False),
        ("RULES", False),
        # Text that may not be carried on, though its input is the same.
        ("UPDATE cmap.community SET rewrite_sources = source_ids WHERE level = 0", False),
        ("UPDATE cmap.community SET source_ids = source_ids || gen_random_uuid() "
         "WHERE level = 0", False),
        ("UPDATE cmap.community SET incomplete = true WHERE level = 0", False),
        ("UPDATE cmap.community SET input_key = NULL WHERE level = 0", False),
        ("BLANK", False),
    ],
)
def test_a_topic_whose_input_is_the_same_is_not_written_again(
    monkeypatch: pytest.MonkeyPatch, db: Any, change: str, kept: bool
) -> None:
    """#3254: a name that was only counted again had its reports rewritten."""
    _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    query = (
        "SELECT id, title, report_md, findings, entity_ids, input_key "
        "FROM cmap.community WHERE level = 0 ORDER BY id"
    )
    before = db.execute(query).fetchall()
    asked = _topic_asks(fake)
    assert asked and all(row[5] for row in before)
    # What a recount does: only the time mark moves, so the quick test fails.
    db.execute("UPDATE cmap.entity SET updated_at = now() + interval '1 minute'")
    if change == "BLANK":
        mail_copies._clear_reports(db, " AND level = 0")
        assert not db.execute(
            "SELECT 1 FROM cmap.community WHERE level = 0 AND input_key IS NOT NULL"
        ).fetchone()
    elif change == "RULES":
        monkeypatch.setattr(communities_mod, "REPORT_RULES", 0)
    else:
        db.execute(change)
    db.commit()
    again = run_communities()
    assert (_topic_asks(fake) == asked) is kept
    assert again["reports_same_input"] == (len(before) if kept else 0)
    if kept:
        assert db.execute(query).fetchall() == before


def test_changed_rules_alone_write_every_topic_again(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3254: nothing on the map changed, only how a report is written."""
    _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    asked = _topic_asks(fake)
    monkeypatch.setattr(communities_mod, "REPORT_RULES", 0)
    run_communities()
    assert _topic_asks(fake) == 2 * asked


def test_a_topic_with_a_withdrawn_source_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3254: the same words never carry a report past a withdrawal."""
    _seed_approval_map(db)
    run_project()
    _fake(monkeypatch)
    run_communities()
    db.execute("UPDATE cmap.entity SET updated_at = now() + interval '1 minute'")
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (_first_source(db),))
    db.commit()
    assert run_communities().get("reports_same_input", 0) == 0


def test_the_input_key_ignores_order_and_the_daily_score() -> None:
    rules = communities_mod._rules_key(get_settings())
    lines = ["ENTITIES:", "- a -[PRECEDES]-> b weight=2 score=1.52 stances={} x"]
    key = communities_mod._input_key(lines, rules)
    aged = [lines[1].replace("1.52", "1.49"), lines[0]]
    assert communities_mod._input_key(aged, rules) == key
    more = [lines[0], lines[1].replace("weight=2", "weight=3")]
    assert communities_mod._input_key(more, rules) != key


def test_small_communities_merged(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    """A 2-entity community with only one neighbour folds into it."""
    source = _seed_text(db, "cluster seed", "clusters")
    big = [
        _entity(db, "Step", f"Big step {index}", mentions=1, sources=1)
        for index in range(4)
    ]
    big_mentions = [
        _mention(db, source, "Step", f"Big step {index}", entity_id)
        for index, entity_id in enumerate(big)
    ]
    for first, second in ((0, 1), (1, 2), (2, 3), (3, 0), (0, 2)):
        _relation(
            db,
            source,
            big_mentions[first],
            big_mentions[second],
            "PRECEDES",
            "chain",
            confidence=0.9,
        )
    small_a = _entity(db, "Rule", "Tiny rule A", mentions=1, sources=1)
    small_b = _entity(db, "Rule", "Tiny rule B", mentions=1, sources=1)
    sa = _mention(db, source, "Rule", "Tiny rule A", small_a)
    sb = _mention(db, source, "Rule", "Tiny rule B", small_b)
    _relation(db, source, sa, sb, "APPLIES_TO", "tiny pair", confidence=0.9)
    _relation(db, source, sa, big_mentions[0], "APPLIES_TO", "bridge", confidence=0.9)
    run_project()
    _fake(monkeypatch)
    run_communities()
    communities = db.execute(
        "SELECT cardinality(entity_ids) FROM cmap.community WHERE level = 0"
    ).fetchall()
    assert all(size >= 3 for (size,) in communities)
    assert _community_of(db, "Tiny rule A") == _community_of(db, "Big step 0")


def test_report_findings_cite_sources(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    """Findings without a real source_id never reach the stored report."""
    fake_embeddings(monkeypatch)
    _seed_approval_map(db)
    real_source = str(
        db.execute("SELECT id FROM cmap.source ORDER BY title LIMIT 1").fetchone()[0]
    )
    run_project()
    fake = _fake(
        monkeypatch,
        findings=[
            {
                "text": "The sign-off stalls the release.",
                "kind": "bottleneck",
                "stance": "report",
                "entity_ids": [],
                "source_ids": [real_source],
            },
            {
                "text": "An uncited claim.",
                "kind": "rule",
                "stance": "policy",
                "entity_ids": [],
                "source_ids": [],
            },
            {
                "text": "A claim citing nothing real.",
                "kind": "rule",
                "stance": "policy",
                "entity_ids": [],
                "source_ids": ["00000000-0000-4000-8000-0000000000ff"],
            },
        ],
        open_questions=["Who owns the sign-off?"],
    )
    stats = run_communities()
    assert stats["findings_dropped"] == 2 * stats["reports"]
    rows = db.execute("SELECT findings FROM cmap.community").fetchall()
    for (findings,) in rows:
        for finding in findings:
            assert finding["source_ids"]
            assert all(
                source_id != "00000000-0000-4000-8000-0000000000ff"
                for source_id in finding["source_ids"]
            )
    questions = db.execute(
        "SELECT question, why, state FROM cmap.open_question"
    ).fetchall()
    assert questions == [
        ("Who owns the sign-off?", "Licensing approval hand-off", "open")
    ]
    # It keeps the documents of its report that it can come from (#2342).
    assert db.execute(
        "SELECT cardinality(q.source_ids) > 0 AND EXISTS (SELECT 1 FROM cmap.community c "
        "WHERE c.title = q.why AND c.source_ids @> q.source_ids) FROM cmap.open_question q"
    ).fetchall() == [(True,)]
    company_prompt = fake.prompts[-1]
    assert "Top 10 cross-department issues" in company_prompt
    assert "the whole company" in company_prompt
    level0_prompts = [
        prompt
        for prompt in fake.prompts
        if "one area of how a company operates" in prompt
    ]
    assert level0_prompts


def test_fixture_report_context_covers_pdf_and_transcript(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Done-when shape: one community's context carries both real sources."""
    monkeypatch.setenv("BRAIN_SCALEDOWN_ENABLED", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "test-scaledown-key")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    fake_embeddings(monkeypatch)
    fake_scaledown(monkeypatch, "transcript.json", "pdf.json")
    fake_relations(monkeypatch)
    transcript = _seed_fixture(db, TRANSCRIPT_FIXTURE, "transcript")
    pdf = _seed_fixture(db, PDF_FIXTURE, "pdf")
    handle_classify_extract({"payload": {"source_id": transcript}})
    handle_classify_extract({"payload": {"source_id": pdf}})
    handle_relations({"payload": {"source_id": transcript}})
    handle_relations({"payload": {"source_id": pdf}})
    _fake_resolve(monkeypatch)
    run_resolve()
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    transcript_ids = [
        str(row[0])
        for row in db.execute(
            "SELECT id FROM cmap.source WHERE title LIKE '%teams-approval%'"
        ).fetchall()
    ]
    pdf_ids = [
        str(row[0])
        for row in db.execute(
            "SELECT id FROM cmap.source WHERE title LIKE '%licensing-approval-procedure%'"
        ).fetchall()
    ]
    assert transcript_ids and pdf_ids
    level0_prompts = [
        prompt
        for prompt in fake.prompts
        if "one area of how a company operates" in prompt
    ]
    assert any(
        any(source_id in prompt for source_id in transcript_ids)
        and any(source_id in prompt for source_id in pdf_ids)
        for prompt in level0_prompts
    ), "no level-0 community sees both the transcript and the PDF procedure"
    assert "Top 10 cross-department issues" in fake.prompts[-1]


def test_question_the_brain_can_answer_is_not_stored(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Owner 2026-11-10: if the brain already knows the answer, there is no question."""
    from brain.config import get_settings
    from brain.graph import communities as comm
    from brain.resolve.resolve import _Frontier

    fake_embeddings(monkeypatch)

    fake = _fake(monkeypatch)
    fake.answered = ["Who owns the sign-off?"]
    report = {
        "title": "r",
        "open_questions": ["Who owns the sign-off?", "When is the cutoff?"],
    }
    written = comm._store_open_questions(
        db, report, [], [], _Frontier(get_settings(), "reports"), get_settings(), set()
    )
    db.commit()
    rows = [
        r[0] for r in db.execute("SELECT question FROM cmap.open_question").fetchall()
    ]
    assert written == 1
    assert rows == ["When is the cutoff?"]


def test_only_the_few_important_questions_are_kept(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Owner 2026-11-10: not a question for every small gap — the few that matter."""
    from brain.config import get_settings
    from brain.graph import communities as comm
    from brain.resolve.resolve import _Frontier

    fake_embeddings(monkeypatch)
    fake = _fake(monkeypatch)
    fake.importance = {"trivia": 2, "core": 5}
    fake.department = ""
    report = {
        "title": "r",
        "open_questions": ["trivia one?", "ok a?", "ok b?", "ok c?", "core gap?"],
    }
    written = comm._store_open_questions(
        db, report, [], [], _Frontier(get_settings(), "reports"), get_settings(), set()
    )
    db.commit()
    rows = db.execute(
        "SELECT question, priority, department FROM cmap.open_question ORDER BY priority DESC"
    ).fetchall()
    assert written == comm.MAX_QUESTIONS_PER_AREA == len(rows)
    assert rows[0] == ("core gap?", 5, "")
    assert all("trivia" not in row[0] for row in rows)


def test_failed_knowledge_check_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    from brain.config import get_settings
    from brain.graph import communities as comm
    from brain.resolve.resolve import _Frontier

    fake_embeddings(monkeypatch)

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("model down")

    monkeypatch.setattr(resolve_mod, "_post_chat", _boom)
    report = {"title": "r", "open_questions": ["When is the cutoff?"]}
    written = comm._store_open_questions(
        db, report, [], [], _Frontier(get_settings(), "reports"), get_settings(), set()
    )
    assert written == 0


def test_rerun_retires_answered_and_replaced_questions(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Old unasked questions go when their area is rebuilt or the brain learns the answer."""
    from brain.config import get_settings
    from brain.graph import communities as comm
    from brain.resolve.resolve import _Frontier

    fake_embeddings(monkeypatch)

    fake = _fake(monkeypatch)
    kept = "00000000-0000-4000-8000-000000000001"
    for text, ids in (
        ("Rebuilt area question?", ["00000000-0000-4000-8000-000000000002"]),
        ("Now answered question?", [kept]),
        ("Still unknown question?", [kept]),
    ):
        db.execute(
            "INSERT INTO cmap.open_question (question, why, entity_ids, created_at) "
            "VALUES (%s, 'old', %s, now() - interval '1 day')",
            (text, ids),
        )
    report = db.execute(
        "INSERT INTO cmap.community (level, title, entity_ids, graph_version) "
        "VALUES (0, 'Kept area', %s::uuid[], 1) RETURNING id::text",
        ([kept],),
    ).fetchone()[0]
    db.commit()
    fake.answered = ["Now answered question?"]
    retired = comm._refresh_open_questions(
        db,
        db.execute("SELECT now()").fetchone()[0],
        {report},
        _Frontier(get_settings(), "reports"),
        get_settings(),
    )
    states = dict(
        db.execute("SELECT question, state FROM cmap.open_question").fetchall()
    )
    assert retired == 2
    assert states == {
        "Rebuilt area question?": "dismissed",
        "Now answered question?": "dismissed",
        "Still unknown question?": "open",
    }


def _stale_report(db: Any, version: int, title: str, level: int = 1) -> str:
    row = db.execute(
        "INSERT INTO cmap.community (level, title, report_md, findings, "
        "entity_ids, graph_version) VALUES (%s, %s, '# x', '[]', '{}', %s) RETURNING id",
        (level, title, version),
    ).fetchone()
    db.commit()
    return str(row[0])


def test_old_versions_pruned(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    """Repair A1: a successful build deletes reports older than two versions.

    Reports a recommendation or a review flag still points at are kept, and a
    report left on the current version that this build did not choose stops
    counting as current.
    """
    _seed_approval_map(db)
    for _ in range(3):
        run_project()
    current = db.execute("SELECT MAX(version) FROM cmap.graph_version").fetchone()[0]
    assert current >= 3
    ancient = _stale_report(db, current - 2, "ancient")
    ancient_child = _stale_report(db, current - 2, "ancient child", level=0)
    previous = _stale_report(db, current - 1, "previous")
    recommended = _stale_report(db, current - 2, "has a recommendation")
    flagged = _stale_report(db, current - 2, "has a review flag")
    leftover = _stale_report(db, current, "same version, not chosen")
    db.execute(
        "UPDATE cmap.community SET parent_id = %s WHERE id = %s",
        (ancient, ancient_child),
    )
    db.execute(
        "UPDATE cmap.community SET parent_id = %s WHERE id = %s", (ancient, previous)
    )
    db.execute(
        "INSERT INTO cmap.recommendation (community_id, problem, explanations, "
        "options, experiment) VALUES (%s, 'p', '[]', '[]', '{}')",
        (recommended,),
    )
    db.execute(
        "INSERT INTO cmap.review_flag (item_type, item_id) VALUES ('community', %s)",
        (flagged,),
    )
    db.commit()
    _fake(monkeypatch)
    stats = run_communities()
    left = {
        str(row[0]): int(row[1])
        for row in db.execute("SELECT id, graph_version FROM cmap.community").fetchall()
    }
    assert ancient not in left and ancient_child not in left
    assert stats["communities_pruned"] == 2
    assert left[previous] == current - 1
    assert recommended in left and flagged in left
    assert left[leftover] == current - 1
    built = [version for version in left.values() if version == current]
    assert len(built) == stats["reports"]
    assert (
        db.execute(
            "SELECT parent_id FROM cmap.community WHERE id = %s", (previous,)
        ).fetchone()[0]
        is None
    )


def test_a_department_kept_on_the_map_is_not_moved_back(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#2524: a department this build could not write stays in the newest version."""
    _two_topic_map(db)
    _fake(monkeypatch)
    run_communities()
    current = "SELECT max(graph_version) FROM cmap.community"
    departments = (
        "SELECT count(*), min(graph_version) FROM cmap.community WHERE level = 1 "
        "AND report_md IS NOT NULL AND id IN (SELECT id FROM cmap.function WHERE active)"
    )
    version = db.execute(current).fetchone()[0]
    count, _ = db.execute(departments).fetchone()
    assert count
    communities_mod.prune_old_versions(db, version, [])
    assert db.execute(departments).fetchone() == (count, version)
    db.rollback()


def test_prune_can_be_switched_off(monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
    """BRAIN_COMMUNITY_PRUNE_ENABLED=false keeps every old report."""
    monkeypatch.setenv("BRAIN_COMMUNITY_PRUNE_ENABLED", "false")
    get_settings.cache_clear()
    try:
        _seed_approval_map(db)
        for _ in range(3):
            run_project()
        current = db.execute("SELECT MAX(version) FROM cmap.graph_version").fetchone()[
            0
        ]
        ancient = _stale_report(db, current - 2, "ancient")
        _fake(monkeypatch)
        stats = run_communities()
        assert "communities_pruned" not in stats
        assert db.execute(
            "SELECT 1 FROM cmap.community WHERE id = %s", (ancient,)
        ).fetchone()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# --- Repair C3: clusters inside functions, stable identities ---------------


def _seed_function(db: Any, key: str, name: str) -> str:
    """One curated business function; return its id."""
    row = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES (%s, %s) RETURNING id",
        (key, name),
    ).fetchone()
    db.commit()
    return str(row[0])


def _assign_function(
    db: Any, entity_id: str, function_id: str, weight: float = 1.0
) -> None:
    """Assign one entity to one function (C2's entity_function table)."""
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
        "VALUES (%s, %s, %s) "
        "ON CONFLICT (entity_id, function_id) DO UPDATE SET weight = EXCLUDED.weight",
        (entity_id, function_id, weight),
    )
    db.commit()


def _entity_id(db: Any, name: str) -> str:
    row = db.execute(
        "SELECT id FROM cmap.entity WHERE canonical_name = %s", (name,)
    ).fetchone()
    return str(row[0])


def _mention_id(db: Any, entity_id: str) -> str:
    row = db.execute(
        "SELECT id FROM cmap.mention WHERE entity_id = %s ORDER BY id LIMIT 1",
        (entity_id,),
    ).fetchone()
    return str(row[0])


def _first_source(db: Any) -> str:
    return str(db.execute("SELECT id FROM cmap.source LIMIT 1").fetchone()[0])


def test_function_report_id_stable_across_rebuilds(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair C3: a function report's id IS the function id, for ever.

    A content change regenerates the same row in place, and the title stays
    the function name even when the model offers another one.
    """
    entities = _seed_approval_map(db)
    function_id = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, function_id)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    row = db.execute(
        "SELECT id, title, incomplete, content_hash FROM cmap.community WHERE level = 1"
    ).fetchone()
    assert row is not None
    assert str(row[0]) == function_id
    assert row[1] == "Licensing"
    assert row[2] is False
    first_hash = row[3]
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        _mention_id(db, entities["issue"]),
        "HANDS_OFF_TO",
        "a new hand-off link",
    )
    run_project()
    fake.title = "A different area title"
    run_communities()
    rows = db.execute(
        "SELECT id, title, content_hash FROM cmap.community WHERE level = 1"
    ).fetchall()
    assert len(rows) == 1
    assert str(rows[0][0]) == function_id
    assert rows[0][1] == "Licensing"
    assert rows[0][2] != first_hash
    # A rebuild with no content change reuses every report as it is.
    run_project()
    prompts_before = len(fake.prompts)
    third = run_communities()
    assert third["reports_reused"] == third["reports"]
    assert len(fake.prompts) == prompts_before


def test_cluster_id_reused_on_small_change(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair C3: a small membership change keeps the cluster's id and title."""
    entities = _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    before = db.execute(
        "SELECT id, title FROM cmap.community WHERE level = 0"
    ).fetchone()
    cluster_id, title = str(before[0]), before[1]
    # One more entity linked into the same area: Jaccard 3/4 keeps the identity.
    extra = _entity(db, "Step", "second checkpoint", mentions=1, sources=1)
    extra_mention = _mention(db, _first_source(db), "Step", "second checkpoint", extra)
    for key in ("jessica", "step", "issue"):
        _relation(
            db,
            _first_source(db),
            extra_mention,
            _mention_id(db, entities[key]),
            "PRECEDES",
            "linked into the same area",
        )
    run_project()
    fake.title = "A different title entirely"
    run_communities()
    after = db.execute(
        "SELECT c.id, c.title FROM cmap.community c "
        "JOIN cmap.entity e ON e.id = ANY(c.entity_ids) "
        "WHERE c.level = 0 AND e.canonical_name = 'second checkpoint'"
    ).fetchone()
    assert str(after[0]) == cluster_id
    assert after[1] == title
    assert (
        db.execute("SELECT count(*) FROM cmap.community WHERE level = 0").fetchone()[0]
        == 1
    )


def test_a_carried_over_title_is_put_in_pop_words(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """A rewritten report keeps its title, which may be older than the glossary."""
    fake_embeddings(monkeypatch)
    entities = _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    fake.title = "Sample sign-off and licensor release"
    run_communities()
    old = "SELECT title FROM cmap.community WHERE level = 0"
    assert db.execute(old).fetchall() == [(fake.title,)]  # no glossary yet
    standard_terms.sync_page(db, PAGE)
    db.commit()
    constitution.clear_cache()
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        _mention_id(db, entities["issue"]),
        "HANDS_OFF_TO",
        "a new hand-off link",
    )
    run_project()
    fake.title = "A different title entirely"
    fake.open_questions = ["Who releases the samples?"]
    run_communities()
    said = ("Sample approval and licensor release",)
    assert db.execute(old).fetchall() == [said]
    beside = db.execute(
        "SELECT DISTINCT why FROM cmap.open_question WHERE state = 'open'"
    ).fetchall()
    assert said in beside
    assert ("Sample sign-off and licensor release",) not in beside


def test_new_relation_regenerates_report(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair C3: the content hash covers relations, not just the entity set."""
    entities = _seed_approval_map(db)
    run_project()
    _fake(monkeypatch)
    first = run_communities()
    before = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE level = 0"
    ).fetchone()
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        _mention_id(db, entities["issue"]),
        "HANDS_OFF_TO",
        "a new hand-off link",
    )
    run_project()
    fake = _fake(monkeypatch)
    second = run_communities()
    after = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE level = 0"
    ).fetchone()
    assert str(after[0]) == str(before[0])
    assert after[1] != before[1]
    assert second["reports_reused"] == 0
    assert second["reports"] == first["reports"]
    assert len(fake.prompts) == second["reports"]


def test_failed_child_does_not_poison_parent(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair C3: a failed child marks its parents incomplete; they regenerate."""
    names = [
        "Jessica Smith (Licensing Manager)",
        "approval step",
        "the approval step is the bottleneck",
    ]
    _seed_approval_map(db)
    _seed_second_cluster(db)
    function_id = _seed_function(db, "ops", "Operations")
    for name in (*names, "Acme Factory", "Big Box", "Line 7"):
        _assign_function(db, _entity_id(db, name), function_id)
    run_project()

    real = FakeReport()

    def _flaky(
        messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        prompt = str(messages[-1]["content"])
        if "Acme Factory" in prompt and "one area of how a company operates" in prompt:
            raise RuntimeError("model down for the vendor area")
        return real(messages, settings, max_tokens)

    monkeypatch.setattr(resolve_mod, "_post_chat", _flaky)
    first = run_communities()
    assert first["reports_failed"] == 1
    l1 = db.execute(
        "SELECT id, title, incomplete FROM cmap.community WHERE level = 1"
    ).fetchone()
    assert str(l1[0]) == function_id
    assert l1[2] is True
    assert (
        db.execute("SELECT incomplete FROM cmap.community WHERE level = 2").fetchone()[
            0
        ]
        is True
    )

    # Same graph: the failed child is retried and both parents regenerate —
    # they are never cached without it.
    fake = _fake(monkeypatch)
    second = run_communities()
    assert second["reports_failed"] == 0
    assert second["reports_reused"] == 1
    assert len(fake.prompts) == 3
    l1b = db.execute(
        "SELECT id, incomplete FROM cmap.community WHERE level = 1"
    ).fetchone()
    assert str(l1b[0]) == function_id
    assert l1b[1] is False
    assert (
        db.execute("SELECT incomplete FROM cmap.community WHERE level = 2").fetchone()[
            0
        ]
        is False
    )


def test_company_input_never_truncated(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair C3: over-budget company input is map-reduced, never truncated."""
    from brain.graph import communities as comm

    monkeypatch.setattr(comm, "MAX_CONTEXT_TOKENS", 200)
    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    fake = _fake(
        monkeypatch,
        summary=("detail-line " * 60) + "UNIQUEMARK",
        numbered=True,
        summarise=lambda prompt: (
            " ".join(line for line in prompt.splitlines() if line.startswith("## "))
            or "batch-digest"
        ),
    )
    run_communities()
    summarise_prompts = [
        prompt for prompt in fake.prompts if prompt.startswith("You are compressing")
    ]
    assert summarise_prompts
    assert any("UNIQUEMARK" in prompt for prompt in summarise_prompts)
    assert all("context truncated" not in prompt for prompt in fake.prompts)
    company_prompt = fake.prompts[-1]
    assert "Area 1" in company_prompt
    assert "Area 2" in company_prompt


def test_recommendation_and_flag_references_survive_regeneration(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Repair C3 key-change gotcha: reports regenerate in place.

    ``cmap.recommendation`` and ``cmap.review_flag`` keep pointing at the same
    live rows across rebuilds and content changes — nothing is orphaned or
    re-pointed because the stable id never moves.
    """
    entities = _seed_approval_map(db)
    function_id = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, function_id)
    run_project()
    _fake(monkeypatch)
    run_communities()
    l0_id = _community_of(db, "Jessica Smith (Licensing Manager)")
    db.execute(
        "INSERT INTO cmap.recommendation (community_id, problem, explanations, "
        "options, experiment) VALUES (%s, 'the sign-off stalls', '[]', '[]', '{}')",
        (l0_id,),
    )
    db.execute(
        "INSERT INTO cmap.review_flag (item_type, item_id) VALUES ('community', %s)",
        (function_id,),
    )
    db.commit()
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        _mention_id(db, entities["step"]),
        "HANDS_OFF_TO",
        "a new hand-off link",
    )
    run_project()
    _fake(monkeypatch)
    run_communities()
    assert db.execute("SELECT 1 FROM cmap.community WHERE id = %s", (l0_id,)).fetchone()
    assert db.execute(
        "SELECT 1 FROM cmap.community WHERE id = %s", (function_id,)
    ).fetchone()
    rec = db.execute("SELECT community_id FROM cmap.recommendation").fetchone()
    assert str(rec[0]) == l0_id
    flag = db.execute("SELECT item_id FROM cmap.review_flag").fetchone()
    assert flag[0] == function_id


# --- Repair E4: boundary hand-offs and the company hand-off matrix ----------


def _seed_board(db: Any) -> tuple[str, str]:
    """One entity outside every function: (entity id, its mention id)."""
    source = _seed_text(db, "The package goes to the review board.", "board")
    board = _entity(db, "Role", "Review Board", mentions=1, sources=1)
    board_m = _mention(db, source, "Role", "Review Board", board)
    return board, board_m


def _report_prompt(fake: FakeReport, scope: str, needle: str | None = None) -> str:
    """The report prompt for one scope; ``needle`` picks among several."""
    matches = [
        prompt
        for prompt in fake.prompts
        if scope in prompt
        and not prompt.startswith("You are compressing")
        and not prompt.startswith("QUESTION VETTING")
        and (needle is None or needle in prompt)
    ]
    assert matches, f"no report prompt for scope {scope!r} with {needle!r}"
    return matches[-1]


def _seed_flow(
    db: Any,
    function_id: str,
    steps: list[tuple[str, str]],
    sources: list[str] | None = None,
) -> str:
    """One E2 process flow over the given (step entity, performer) steps."""
    process = _entity(db, "Process", "package approval process", mentions=1, sources=1)
    flow_id = str(
        db.execute(
            "INSERT INTO cmap.process_flow "
            "(process_entity_id, function_id, title, sources) "
            "VALUES (%s, %s, 'Package approval flow', %s::uuid[]) RETURNING id",
            (process, function_id, sources or [_first_source(db)]),
        ).fetchone()[0]
    )
    for ordinal, (step_entity_id, performer_id) in enumerate(steps, start=1):
        db.execute(
            "INSERT INTO cmap.flow_step (flow_id, ordinal, step_entity_id, "
            "performer_entity_id) VALUES (%s, %s, %s, %s)",
            (flow_id, ordinal, step_entity_id, performer_id),
        )
    db.commit()
    return flow_id


def test_boundary_handoffs_in_function_report(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """E4: level-0 and level-1 reports receive their boundary edges.

    A relation from a function's entity to one outside it is listed under
    "Hand-offs in / out" in the report's context and in the stored report
    text, so cross-boundary work reaches the summaries written from them.
    """
    entities = _seed_approval_map(db)
    function_id = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, function_id)
    board, board_m = _seed_board(db)
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        board_m,
        "HANDS_OFF_TO",
        "Jessica hands the package to the review board",
    )
    run_project()
    fake = _fake(monkeypatch)
    run_communities()

    l1_prompt = _report_prompt(fake, "one part of the company")
    assert "Hand-offs in / out" in l1_prompt
    assert "out:" in l1_prompt
    assert "Review Board" in l1_prompt
    assert "HANDS_OFF_TO" in l1_prompt
    l1_md = db.execute(
        "SELECT report_md FROM cmap.community WHERE level = 1"
    ).fetchone()[0]
    assert "## Hand-offs in / out" in l1_md
    assert "Review Board" in l1_md
    assert "- out:" in l1_md

    l0_prompt = _report_prompt(
        fake,
        "one area of how a company operates",
        needle="Jessica Smith (Licensing Manager)",
    )
    assert "Hand-offs in / out" in l0_prompt
    assert "Review Board" in l0_prompt
    l0_id = _community_of(db, "Jessica Smith (Licensing Manager)")
    l0_md = db.execute(
        "SELECT report_md FROM cmap.community WHERE id = %s", (l0_id,)
    ).fetchone()[0]
    assert "## Hand-offs in / out" in l0_md
    assert "Review Board" in l0_md


def test_company_report_has_handoff_matrix(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """E4: the company report receives the function-to-function matrix.

    The matrix is computed from relations and from E2's flow-step hand-offs:
    a cross-function relation contributes its cell and a pair of consecutive
    flow steps performed in different functions contributes another.
    """
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    operations = _seed_function(db, "operations", "Operations")
    for entity_id in entities.values():
        _assign_function(db, entity_id, licensing)
    _seed_second_cluster(db)
    for name in ("Acme Factory", "Big Box", "Line 7"):
        _assign_function(db, _entity_id(db, name), operations)
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        _mention_id(db, _entity_id(db, "Acme Factory")),
        "HANDS_OFF_TO",
        "the package moves from licensing to the factory",
    )
    factory_step = _entity(db, "Step", "factory run", mentions=1, sources=1)
    _seed_flow(
        db,
        licensing,
        [
            (entities["step"], entities["jessica"]),
            (factory_step, _entity_id(db, "Acme Factory")),
        ],
    )
    run_project()
    fake = _fake(monkeypatch)
    run_communities()

    company_prompt = _report_prompt(fake, "the whole company")
    assert "Hand-offs in / out" in company_prompt
    assert "Licensing -> Operations" in company_prompt
    assert "relations x1 (HANDS_OFF_TO x1)" in company_prompt
    assert "flow steps x1" in company_prompt
    company_md = db.execute(
        "SELECT report_md FROM cmap.community WHERE level = 2"
    ).fetchone()[0]
    assert "## Hand-offs in / out" in company_md
    assert "Licensing -> Operations" in company_md
    assert "flow steps x1" in company_md


def test_boundary_relation_regenerates_report(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """E4: the content hash covers boundary edges.

    A relation crossing the cluster/function boundary changes the hash of the
    reports that list it — under the old inside-only hash the new hand-off
    line would have been stale — while an unchanged rebuild reuses everything
    and the stable ids survive both.
    """
    entities = _seed_approval_map(db)
    function_id = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, function_id)
    board, board_m = _seed_board(db)
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        board_m,
        "HANDS_OFF_TO",
        "Jessica hands the package to the review board",
    )
    run_project()
    _fake(monkeypatch)
    run_communities()
    l1_first = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE level = 1"
    ).fetchone()
    l0_id = _community_of(db, "Jessica Smith (Licensing Manager)")
    l0_first = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE id = %s", (l0_id,)
    ).fetchone()

    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["step"]),
        board_m,
        "PRECEDES",
        "the board follows the step",
    )
    run_project()
    _fake(monkeypatch)
    second = run_communities()
    l1_after = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE level = 1"
    ).fetchone()
    l0_after = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE id = %s", (l0_id,)
    ).fetchone()
    assert str(l1_after[0]) == function_id
    assert l1_after[1] != l1_first[1]
    assert str(l0_after[0]) == str(l0_first[0])
    assert l0_after[1] != l0_first[1]
    assert second["reports_reused"] == 0

    run_project()
    fake = _fake(monkeypatch)
    third = run_communities()
    assert third["reports_reused"] == third["reports"]
    assert fake.prompts == []
    assert db.execute("SELECT 1 FROM cmap.community WHERE id = %s", (l0_id,)).fetchone()
    assert db.execute(
        "SELECT 1 FROM cmap.community WHERE id = %s", (function_id,)
    ).fetchone()


def test_flow_change_regenerates_company_report(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """E4: the company hash covers the flow-step matrix inputs.

    A flow-step performer change alters the hand-off matrix even when no
    entity or relation moved, so the company report must regenerate (the
    level-0/1 reports, whose hand-offs are relations only, are reused).
    """
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    operations = _seed_function(db, "operations", "Operations")
    for entity_id in entities.values():
        _assign_function(db, entity_id, licensing)
    _seed_second_cluster(db)
    for name in ("Acme Factory", "Big Box", "Line 7"):
        _assign_function(db, _entity_id(db, name), operations)
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["jessica"]),
        _mention_id(db, _entity_id(db, "Acme Factory")),
        "HANDS_OFF_TO",
        "the package moves from licensing to the factory",
    )
    factory_step = _entity(db, "Step", "factory run", mentions=1, sources=1)
    flow_id = _seed_flow(
        db,
        licensing,
        [
            (entities["step"], entities["jessica"]),
            (factory_step, _entity_id(db, "Acme Factory")),
        ],
    )
    run_project()
    _fake(monkeypatch)
    run_communities()
    first = db.execute(
        "SELECT id, content_hash FROM cmap.community WHERE level = 2"
    ).fetchone()
    first_md = db.execute(
        "SELECT report_md FROM cmap.community WHERE level = 2"
    ).fetchone()[0]
    assert "flow steps x1" in first_md

    db.execute(
        "UPDATE cmap.flow_step SET performer_entity_id = %s "
        "WHERE flow_id = %s AND ordinal = 2",
        (entities["jessica"], flow_id),
    )
    db.commit()
    run_project()
    _fake(monkeypatch)
    second = run_communities()
    after = db.execute(
        "SELECT id, content_hash, report_md FROM cmap.community WHERE level = 2"
    ).fetchone()
    assert str(after[0]) == str(first[0])
    assert after[1] != first[1]
    assert second["reports_reused"] == second["reports"] - 1
    # The same-function flow pair is no longer a hand-off: the matrix in the
    # regenerated report lost its flow-step cell.
    assert "Licensing -> Operations" in after[2]
    assert "flow steps" not in after[2]


def test_edge_cap_keeps_once_stated_sequence(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """E4: edge caps rank by kind weight x source count.

    A once-stated PRECEDES survives a tight edge cap above a MENTIONS link
    repeated across several sources — the old source-count ranking cut the
    sequence and kept the generic mention (the shared ``edge_rank`` key is
    what ``answer/answer.py``'s cap sorts by too).
    """
    from brain.graph import communities as comm

    assert edge_rank({"rel_type": "PRECEDES", "weight": 1}) > edge_rank(
        {"rel_type": "MENTIONS", "weight": 3}
    )
    assert edge_rank({"rel_type": "HANDS_OFF_TO", "weight": 1}) > edge_rank(
        {"rel_type": "MENTIONS", "weight": 5}
    )
    assert edge_rank({"rel_type": "PRECEDES", "weight": 1}) > edge_rank(
        {"rel_type": "USES", "weight": 2}
    )

    entities = _seed_approval_map(db)
    _relation(
        db,
        _first_source(db),
        _mention_id(db, entities["step"]),
        _mention_id(db, entities["issue"]),
        "PRECEDES",
        "the review comes before the bottleneck",
    )
    j_m = _mention_id(db, entities["jessica"])
    s_m = _mention_id(db, entities["step"])
    for title in ("generic one", "generic two", "generic three"):
        source = _seed_text(db, "Jessica and the approval step are named.", title)
        _relation(db, source, j_m, s_m, "MENTIONS", "a generic mention")
    run_project()
    monkeypatch.setattr(comm, "MAX_EDGES_IN_CONTEXT", 1)
    fake = _fake(monkeypatch)
    run_communities()
    prompt = _report_prompt(
        fake,
        "one area of how a company operates",
        needle="Jessica Smith (Licensing Manager)",
    )
    edges_part = prompt.split("EDGES:", 1)[1].split("SOURCES", 1)[0]
    assert "PRECEDES" in edges_part
    assert "MENTIONS" not in edges_part


# --- #586: the map-reduce converges; the hard fallback marks incomplete ------


NEVER_SHRINKS = ("unshrinkable batch digest. " * 18).strip()


def test_map_reduce_converges_and_says_what_was_cut(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#586: a never-shrinking summariser still yields a finished job.

    The pathological frontier answers every summarisation batch with the same
    over-budget text, so no reduce round can fit the company context under
    the token budget — the input that used to raise "context map-reduce did
    not converge under the token budget" and hold the worker for ~90
    minutes. Now the reduce stays within its bounded rounds, the context is
    hard-fitted under the budget at sentence boundaries with a visible cut
    marker, and the report row is stored incomplete=true (so the next run
    regenerates it) instead of failing the job.
    """
    from brain.config import get_settings
    from brain.graph import communities as comm
    from brain.resolve.resolve import _Frontier

    monkeypatch.setattr(comm, "MAX_CONTEXT_TOKENS", 200)
    assert comm._tokens(NEVER_SHRINKS) > 100  # each batch digest stays fat

    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    fake = _fake(
        monkeypatch,
        summary=("detail-line " * 60) + "UNIQUEMARK",
        numbered=True,
        summarise=lambda prompt: NEVER_SHRINKS,
    )

    real_batch_lines = comm._batch_lines
    batch_rounds: list[int] = []

    def _counting_batch_lines(lines: list[str], budget_tokens: int) -> list[list[str]]:
        batches = real_batch_lines(lines, budget_tokens)
        batch_rounds.append(len(batches))
        return batches

    monkeypatch.setattr(comm, "_batch_lines", _counting_batch_lines)
    stats = run_communities()  # the old code raised here (#586)
    assert stats["reports_failed"] == 0
    del batch_rounds[:]
    # The pathological company context: exactly the bounded rounds ran, then
    # the hard fallback fitted the combined digests under the budget.
    context, incomplete = comm._fit(
        [f"## Area {number}\n{NEVER_SHRINKS}" for number in range(1, 4)],
        _Frontier(get_settings(), "reports"),
    )
    assert len(batch_rounds) == comm.MAX_SUMMARY_ROUNDS
    assert incomplete is True
    assert comm._tokens(context) <= comm.MAX_CONTEXT_TOKENS
    assert comm.CONTEXT_CUT_MARKER in context
    assert context.startswith("COMBINED SUMMARIES") or "unshrinkable" in context

    # #1921: a cut report is as complete as it can be. It is not marked
    # unfinished; the model saw the marker and its reader sees a plain line.
    text, incomplete = db.execute(
        "SELECT report_md, incomplete FROM cmap.community WHERE level = 2"
    ).fetchone()
    assert incomplete is False and comm.CUT_NOTE in text
    assert comm.CUT_NOTE in comm._split_report_md(text)[1]
    assert any(comm.CONTEXT_CUT_MARKER in prompt for prompt in fake.prompts)
    assert all("context truncated" not in prompt for prompt in fake.prompts)

    # So the next run keeps it instead of writing it again.
    before = db.execute(
        "SELECT report_md FROM cmap.community WHERE level = 2"
    ).fetchone()[0]
    run_communities()
    db.commit()
    assert db.execute(
        "SELECT report_md FROM cmap.community WHERE level = 2"
    ).fetchone()[0] == before


def test_a_parent_report_is_not_fed_a_childs_cut_note() -> None:
    from brain.graph import communities as comm

    stored = {
        "title": "t",
        "summary": f"body\n\n{comm.CUT_NOTE}",
        "findings": [],
    }
    assert comm._summary_of(stored)["summary"] == "body"


def test_many_children_that_fit_are_read_whole() -> None:
    """#1921: grouping condenses findings, so it happens only when needed."""
    from brain.graph import communities as comm

    rows = [
        {
            "title": f"Area {i:02d}",
            "summary": "handles one step.",
            "findings": [{"kind": "rule", "text": f"Rule {i}.", "source_ids": []}],
            "source_ids": [],
        }
        for i in range(comm.MAX_L1_CHILDREN + 1)
    ]
    ctx, incomplete = comm._context_reports(rows, frontier=None)
    assert incomplete is False and "## Group" not in ctx
    assert all(f"Rule {i}." in ctx for i in range(len(rows)))


def test_hard_fallback_fits_at_sentence_boundaries() -> None:
    """#586: the hard fallback keeps whole sentences, CJK included, in order.

    The budget is a hard guarantee: the fitted text (with its visible cut
    marker) never exceeds it, sentences are kept whole from the top, and a
    first sentence larger than the whole budget is cut at word boundaries
    inside itself rather than emptying the context.
    """
    from brain.graph import communities as comm

    budget = 60
    sentences = [
        "First sentence stays. ",
        "第二句保留。 ",
        "Third sentence stays too. ",
        "The fourth sentence is dropped at the boundary. ",
    ] * 6
    fitted, cut = comm._fit_sentences("".join(sentences), budget)
    assert cut is True
    assert comm._tokens(fitted) <= budget
    assert fitted.startswith("First sentence stays.")
    assert "第二句保留。" in fitted
    assert "The fourth sentence is dropped" not in fitted
    assert comm.CONTEXT_CUT_MARKER in fitted

    # A single sentence larger than the whole budget: word-cut, never empty.
    huge = "word " * 400
    fitted_huge, cut_huge = comm._fit_sentences(huge, budget)
    assert cut_huge is True
    assert comm._tokens(fitted_huge) <= budget
    assert fitted_huge.startswith("word word")
    assert fitted_huge.endswith(comm.CONTEXT_CUT_MARKER)

    # Nothing dropped, nothing marked: a fitting text passes through intact.
    small = "One small sentence. Another one."
    fitted_small, cut_small = comm._fit_sentences(small, 60)
    assert cut_small is False
    assert "One small sentence." in fitted_small
    assert comm.CONTEXT_CUT_MARKER not in fitted_small


def test_company_report_builds_from_level1_functions(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """When functions exist, Level 2 rolls up Level-1 function reports, not unassigned L0s."""
    entities = _seed_approval_map(db)
    _seed_second_cluster(db)  # unassigned cluster (no function assignment)
    function_id = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, function_id)
    run_project()
    fake = _fake(monkeypatch, numbered=True)
    run_communities()
    company_prompt = _report_prompt(fake, "the whole company")
    assert "## Licensing" in company_prompt
    # Unassigned L0 clusters do not hijack the company-wide rollup when L1 reports exist.
    assert "Area 2" not in company_prompt
    lineage = db.execute(
        "SELECT level, bool_and(source_ids IS NOT NULL) "
        "FROM cmap.community GROUP BY level"
    ).fetchall()
    assert {level for level, _ok in lineage} >= {0, 1, 2}
    assert all(ok for _level, ok in lineage)


def test_source_aliases_collision_free_and_6x_rollup_never_overflows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#607 phase 1: s<uuid8> aliasing survives prefix collisions and 240 clusters fit cleanly."""
    from brain.graph import communities as comm

    # Collision check: two distinct UUIDs sharing first 8 hex digits.
    u1 = "12345678-0000-4000-8000-000000000001"
    u2 = "12345678-1111-4000-8000-000000000002"
    u_to_a, a_to_u = comm._build_source_aliases([u1, u2])
    assert u_to_a[u1] != u_to_a[u2]
    assert a_to_u[u_to_a[u1]] == u1
    assert a_to_u[u_to_a[u2]] == u2
    report = {"findings": [{"text": "rule", "source_ids": [u_to_a[u1]]}]}
    comm._resolve_source_aliases(report, a_to_u)
    assert report["findings"][0]["source_ids"] == [u1]

    # 6x scale: 240 L0 child reports (> MAX_L1_CHILDREN=40) roll up in groups of 10 with incomplete=False.
    class _FakeSummaryFrontier:
        def __init__(self) -> None:
            self.calls = 0

        def ask(self, prompt: str) -> dict[str, Any]:
            self.calls += 1
            return {"summary": f"Rollup summary {self.calls} preserving key hand-offs."}

    rows = [
        {
            "title": f"Cluster {i:03d}",
            "summary": f"Area {i} handles licensing step {i} and factory handoff.",
            "findings": [
                {
                    "text": f"Rule {i}-{j} controls artwork review.",
                    "kind": "rule",
                    "source_ids": [f"{i:08x}-0000-4000-8000-{j:012x}"],
                }
                for j in range(5)
            ],
            "source_ids": [f"{i:08x}-0000-4000-8000-{j:012x}" for j in range(5)],
        }
        for i in range(240)
    ]
    monkeypatch.setattr(comm, "MAX_CONTEXT_TOKENS", 12_000)
    frontier = _FakeSummaryFrontier()
    aliases: dict[str, str] = {}
    ctx, incomplete = comm._context_reports(
        rows,
        frontier,
        header="FUNCTION: Licensing",
        max_findings_per_row=comm.MAX_L2_FINDINGS_PER_FUNCTION,
        alias_map=aliases,
    )
    assert incomplete is False
    assert frontier.calls >= 24  # 240 / 10 deterministic rollup groups (+ optional _fit pass)
    assert comm._tokens(ctx) <= comm.MAX_CONTEXT_TOKENS
    assert "Group 1" in ctx or "Rollup summary" in ctx
    assert len(aliases) == 1200

    # Verify max_findings_per_row=3 caps findings per function when <= 40 rows
    # and retains canonical UUIDs directly for small scopes.
    small_aliases: dict[str, str] = {}
    small_ctx, small_inc = comm._context_reports(
        rows[:2], frontier, max_findings_per_row=3, alias_map=small_aliases
    )
    assert small_inc is False
    assert small_ctx.count("- [rule]") == 6  # 3 findings x 2 functions
    assert small_aliases == {}
    assert rows[0]["source_ids"][0] in small_ctx


def test_vet_question_groups_batches_identical_people_and_isolates_distinct(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Groups sharing a people list pack into one CHECK_BATCH prompt; distinct lists isolate."""
    from brain.config import get_settings
    from brain.graph import communities as comm

    fake_embeddings(monkeypatch)
    seen_prompts: list[str] = []

    class _FakeFrontier:
        def ask(self, prompt: str) -> dict[str, Any]:
            seen_prompts.append(prompt)
            results = []
            for idx in range(1, comm.CHECK_BATCH + 1):
                if f"\n{idx}. " in prompt:
                    results.append(
                        {
                            "n": idx,
                            "answered": False,
                            "importance": 4,
                            "person": "Alice" if "Alice" in prompt else "",
                            "department": "",
                        }
                    )
            return {"results": results}

    verdicts = comm._vet_question_groups(
        db,
        [
            (["Q1?", "Q2?"], []),
            (["Q3?"], []),
            (["Q4?"], ["Alice"]),
        ],
        _FakeFrontier(),
        get_settings(),
        departments=[],
    )
    # Two empty-people groups merge into 1 call; the Alice group gets its own call.
    assert len(seen_prompts) == 2
    assert set(verdicts[0]) == {"Q1?", "Q2?"}
    assert set(verdicts[1]) == {"Q3?"}
    assert verdicts[2]["Q4?"]["person"] == "Alice"


def test_store_open_questions_chunk_dedupes_and_inserts(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Chunk vetting dedupes repeated questions across clusters and stores kept ones."""
    from brain.config import get_settings
    from brain.graph import communities as comm
    from brain.resolve.resolve import _Frontier

    fake_embeddings(monkeypatch)
    fake = _fake(monkeypatch)
    fake.importance = {"Low priority?": 2}
    seen: set[str] = set()
    entries = [
        (
            {
                "title": "Area A",
                "open_questions": ["Shared gap?", "Low priority?"],
            },
            [],
        ),
        (
            {
                "title": "Area B",
                "open_questions": ["  shared gap? ", "Unique area B gap?"],
            },
            [],
        ),
    ]
    written = comm._store_open_questions_chunk(
        db,
        entries,
        [[], []],
        _Frontier(get_settings(), "reports"),
        get_settings(),
        seen,
        departments=[],
    )
    db.commit()
    rows = db.execute(
        "SELECT question, why FROM cmap.open_question ORDER BY why, question"
    ).fetchall()
    assert written == 2
    assert rows == [
        ("Shared gap?", "Area A"),
        ("Unique area B gap?", "Area B"),
    ]


def test_fit_parallel_batches_preserve_order() -> None:
    """Multi-batch map-reduce summarization preserves exact batch ordering."""
    from brain.graph import communities as comm

    class _OrderedFrontier:
        def ask(self, prompt: str) -> dict[str, Any]:
            markers = ",".join(
                line.split(":", 1)[0]
                for line in prompt.splitlines()
                if line.startswith("ITEM-")
            )
            return {"summary": f"Summary({markers})"}

    big_budget = comm.MAX_CONTEXT_TOKENS // 2
    filler = "word " * (big_budget // 2)
    lines = [f"ITEM-{i}: {filler}" for i in range(6)]
    text, incomplete = comm._fit(lines, _OrderedFrontier())
    assert incomplete is False
    positions = [text.index(f"ITEM-{i}") for i in range(6)]
    assert positions == sorted(positions)


def test_area_people_filters_lane_headers_and_resolves_employees(db: Any) -> None:
    """#589: lane headers, roles, emails, and non-employees never reach PEOPLE."""
    from uuid import uuid4

    from brain.graph import communities as comm

    emp_ids = [str(uuid4()), str(uuid4()), str(uuid4())]
    try:
        db.execute(
            "INSERT INTO public.employees (id, email, name) VALUES "
            "(%s::uuid, 'laura.area@test.invalid', 'Laura Arevalo'), "
            "(%s::uuid, 'adweck@popcre.com', 'Adam Dweck'), "
            "(%s::uuid, 'ilona.area@test.invalid', 'Ilona Kereki')",
            tuple(emp_ids),
        )
        entity_ids = [
            _entity(db, "Person", "Ilona Kereki (Licensing Manager)"),
            _entity(db, "Person", "Laura Arévalo"),
            _entity(db, "Person", "adweck@popcre.com"),
            _entity(db, "Person", "Erica Martina Deborah Elizabeth Derrick"),
            _entity(db, "Person", "Liz/Maria"),
            _entity(db, "Person", "Adam Dweck and Albert"),
            _entity(db, "Person", "Albert :)"),
            _entity(db, "Person", "designer"),
            _entity(db, "Person", "Design Team"),
            _entity(db, "Person", "The Oracle"),
            _entity(db, "Person", "Selina Liang (Buyer)"),
        ]
        db.commit()
        assert sorted(set(comm._area_people_bulk(db, entity_ids).values())) == [
            "Adam Dweck",
            "Ilona Kereki",
            "Laura Arevalo",
        ]
        for polluted in (
            "Erica Martina Deborah Elizabeth Derrick",
            "Liz/Maria",
            "Adam Dweck and Albert",
            "Albert :)",
            "designer",
            "Design Team",
            "The Oracle",
        ):
            assert comm._clean_area_person(polluted) is None
    finally:
        db.execute(
            "DELETE FROM public.employees WHERE id = ANY(%s::uuid[])",
            (emp_ids,),
        )
        db.commit()


def test_cap_defers_level0_but_writes_company_report(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Near the per-job cap, level 0 stops early and the company report still lands."""
    from brain.graph import communities as communities_mod

    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    _fake(monkeypatch)
    monkeypatch.setenv("BRAIN_MAX_FRONTIER_CALLS_PER_JOB", "50")
    get_settings.cache_clear()
    monkeypatch.setattr(communities_mod, "L0_CALLS_PER_REPORT", 1000)
    monkeypatch.setattr(communities_mod, "TOP_LEVEL_RESERVE", 10)
    stats = run_communities()
    get_settings.cache_clear()
    assert stats["l0_completed"] == stats["reports_failed"] == 0
    assert stats["l0_deferred"] > 0
    assert stats.get("frontier_calls", 0) <= 50
    # Nothing was done, so no continuation follows: a repair must find them.
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE level = 0 AND report_md IS NULL"
    ).fetchone()[0] == stats["l0_deferred"]
    company = db.execute(
        "SELECT count(*) FROM cmap.community WHERE level = 2 AND incomplete"
    ).fetchone()[0]
    assert company == 1


def test_saved_clusters_reject_reassignment_at_same_graph_version() -> None:
    saved = [["design", ["a", "b"]], ["sales", ["c"]]]
    row = (saved, True, None)
    conn = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: row))
    design = [{"id": "a"}, {"id": "b"}]
    sales = [{"id": "c"}]
    buckets: list[dict[str, Any]] = [
        {"function_id": "design", "function_name": "Design", "nodes": design},
        {"function_id": "sales", "function_name": "Sales", "nodes": sales},
    ]
    assert communities_mod._saved_clusters(conn, 7, buckets) is not None

    sales.append(design[-1])
    assert communities_mod._saved_clusters(conn, 7, buckets) is None
    design.pop()
    assert communities_mod._saved_clusters(conn, 7, buckets) is None


def test_interrupted_build_reuses_its_saved_grouping(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1921: a restart skips the grouping, and a finished build keeps nothing."""
    _fake(monkeypatch)
    _seed_approval_map(db)
    db.commit()
    run_project()
    group = communities_mod._level0_membership

    def _count() -> int:
        db.commit()
        return db.execute("SELECT count(*) FROM cmap.community_clustering").fetchone()[0]

    def _stop(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("restarted")

    with monkeypatch.context() as patch:
        patch.setattr(communities_mod, "_previous_l0_rows", _stop)
        with pytest.raises(RuntimeError, match="restarted"):
            run_communities()
    assert _count() == 1

    monkeypatch.setattr(communities_mod, "_level0_membership", _stop)
    stats = run_communities()
    assert stats["clustering_reused"] == 1
    assert stats["reports"] > 0
    assert _count() == 0

    monkeypatch.setattr(communities_mod, "_level0_membership", group)
    assert run_communities()["clustering_reused"] == 0


def test_build_pauses_between_units_for_a_question(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1920/#1921: a build holding one connection still yields to a question."""
    _seed_approval_map(db)
    db.commit()
    run_project()
    _fake(monkeypatch)
    pauses: list[None] = []
    monkeypatch.setattr(communities_mod, "pause_job_thread", lambda: pauses.append(None))
    stats = run_communities()
    assert stats["reports"] > 0
    assert len(pauses) >= 3  # grouping, then each report level


def test_trimmed_quote_load_picks_what_the_full_load_picks(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1921: one pass keeps only the quotes a report can use, and no others."""
    vendor = str(_entity(db, "Vendor", "Sample Vendor"))
    for number in range(4):
        source = _seed_text(db, f"Sample Vendor file {number}.", f"trim-{number}")
        for line in range(5):
            mention = _mention(db, source, "Vendor", "Sample Vendor", vendor)
            db.execute(
                "UPDATE cmap.mention SET quote = %s WHERE id = %s",
                (f"line {number}-{line}", mention),
            )
    monkeypatch.setattr(communities_mod, "MAX_QUOTES_IN_CONTEXT", 2)

    loaded = communities_mod._quote_rows_bulk(db, [vendor])

    assert len(loaded[vendor]) < 20
    assert communities_mod._pick_quotes_from_rows(
        loaded[vendor]
    ) == communities_mod._quote_rows(db, [vendor])

    gone = loaded[vendor][0][2]
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (gone,))
    readable = communities_mod._still_readable(db, loaded, [vendor])[vendor]
    assert readable
    assert gone not in {row[2] for row in readable}


def test_build_reads_quotes_once_for_all_report_groups(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _seed_approval_map(db)
    _seed_second_cluster(db)
    db.commit()
    run_project()
    _fake(monkeypatch)
    reads: list[int] = []
    load = communities_mod._quote_rows_bulk
    monkeypatch.setattr(
        communities_mod,
        "_quote_rows_bulk",
        lambda conn, ids: reads.append(len(ids)) or load(conn, ids),
    )
    monkeypatch.setattr(communities_mod, "L0_ASK_CHUNK", 1)

    stats = run_communities()

    assert stats["l0_completed"] >= 2
    assert len(reads) == 1


def test_a_report_on_a_cleared_description_is_rewritten_once_it_has_one(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: waiting for a description marks the topic incomplete, not cut."""
    _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    entity = _entity_id(db, "approval step")
    db.execute(
        "UPDATE cmap.entity SET description = NULL, described_at_count = 0 "
        "WHERE id = %s",
        (entity,),
    )
    db.commit()
    reports = (
        "SELECT level, incomplete, report_md FROM cmap.community "
        "WHERE level = 0 AND %s = ANY(entity_ids) OR level = 2"
    )
    first = run_communities()
    rows = db.execute(reports, (entity,)).fetchall()
    assert {level for level, _, _ in rows} == {0, 2}
    assert all(incomplete for level, incomplete, _ in rows if level == 0)
    assert not any(incomplete for level, incomplete, _ in rows if level == 2)
    assert not any(communities_mod.CUT_NOTE in text for _, _, text in rows)
    waiting = db.execute(
        "SELECT count(*) FROM cmap.community WHERE level = 0 AND incomplete"
    ).fetchone()[0]
    assert first["l0_remaining"] == waiting > 0

    db.execute(
        "UPDATE cmap.entity SET description = 'Rewritten.', described_at_count = 1 "
        "WHERE id = %s",
        (entity,),
    )
    db.commit()
    asked = len(fake.prompts)
    run_communities()
    assert any("Rewritten." in prompt for prompt in fake.prompts[asked:])
    assert not any(row[1] for row in db.execute(reports, (entity,)).fetchall())


def test_a_waiting_name_leaves_its_department_and_company_complete(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: they read topic reports, and on live some name is always waiting."""
    _seed_approval_map(db)
    function_id = _seed_function(db, "ops", "Operations")
    for name in (
        "Jessica Smith (Licensing Manager)",
        "approval step",
        "the approval step is the bottleneck",
    ):
        _assign_function(db, _entity_id(db, name), function_id)
    run_project()
    _fake(monkeypatch)
    db.execute(
        "UPDATE cmap.entity SET description = NULL, described_at_count = 0 "
        "WHERE id = %s",
        (_entity_id(db, "approval step"),),
    )
    db.commit()
    run_communities()
    marks = db.execute(
        "SELECT level, bool_or(incomplete) FROM cmap.community GROUP BY level"
    ).fetchall()
    assert dict(marks) == {0: True, 1: False, 2: False}

    # The description comes back: the department and the company are written again.
    above = "SELECT level, content_hash FROM cmap.community WHERE level > 0"
    before = dict(db.execute(above).fetchall())
    db.commit()
    _fake_resolve(monkeypatch)
    fake_embeddings(monkeypatch)
    frontier = resolve_mod._Frontier(resolve_mod.get_settings())
    assert resolve_mod._describe(db, frontier, only_marked=True) == 1
    db.commit()
    _fake(monkeypatch)
    run_communities()
    after = dict(db.execute(above).fetchall())
    assert after[1] != before[1]
    assert after[2] != before[2]


def test_a_report_uses_the_description_as_it_is_when_written(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: a withdrawal and rewrite after members load must not be missed."""
    _seed_approval_map(db)
    run_project()
    fake = _fake(monkeypatch)
    entity = _entity_id(db, "approval step")
    set_text = "UPDATE cmap.entity SET description = %s WHERE id = %s"
    db.execute(set_text, ("OLD-WITHDRAWN", entity))
    db.commit()
    load = communities_mod._load_entities

    def load_then_rewrite(conn: Any) -> Any:
        nodes = load(conn)
        db.execute(set_text, ("NEW-REWRITTEN", entity))
        db.commit()
        return nodes

    monkeypatch.setattr(communities_mod, "_load_entities", load_then_rewrite)
    run_communities()
    prompts = " ".join(fake.prompts)
    assert "NEW-REWRITTEN" in prompts
    assert "OLD-WITHDRAWN" not in prompts


# --- #1894, #1890: what a report is written from, and what it costs ----------


def _disagree(db: Any) -> None:
    db.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary) "
        "SELECT a.id, b.id, 'true_contradiction', 'They differ on the review' "
        "FROM cmap.relation a CROSS JOIN cmap.relation b "
        "WHERE a.description = 'Jessica reviews the package' "
        "AND b.description = 'Jessica records the sign-off'"
    )


def _supersede(db: Any, older: str) -> None:
    newer = _seed_text(db, "The newer version of that conversation.", "newer")
    db.execute(
        "INSERT INTO cmap.source_version "
        "(source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now())",
        (newer, older),
    )


def _behind(found: dict[str, dict[str, set[str]]], entity_id: str) -> set[str]:
    return {source for ids in found[entity_id].values() for source in ids}


WITHDRAWN = {
    "withdrawn": "UPDATE cmap.source SET retracted_at = now() WHERE id = %s",
    "private": "UPDATE cmap.source SET visibility_scope = 'restricted', "
    "map_eligible = false WHERE id = %s",
}


@pytest.mark.parametrize("change", sorted(WITHDRAWN))
def test_a_disagreement_keeps_routine_sources_and_drops_withdrawn_ones(
    db: Any, change: str
) -> None:
    entities = _seed_approval_map(db)
    _disagree(db)
    jessica = entities["jessica"]
    both = {
        str(row[0])
        for row in db.execute(
            "SELECT DISTINCT c.source_id FROM cmap.relation r "
            "JOIN cmap.chunk c ON c.id = r.chunk_id WHERE r.description IN "
            "('Jessica reviews the package', 'Jessica records the sign-off')"
        ).fetchall()
    }
    assert len(both) == 2
    assert len(communities_mod._load_disagreements_by_entity(db)[jessica]) == 1
    assert _behind(communities_mod._load_disagreements_by_entity(db), jessica) == both

    # Routine mail and an older version stay, with both sides recorded.
    db.execute(
        "UPDATE cmap.source SET map_eligible = false WHERE id = %s", (min(both),)
    )
    _supersede(db, max(both))
    assert len(communities_mod._load_disagreements_by_entity(db)[jessica]) == 1
    assert _behind(communities_mod._load_disagreements_by_entity(db), jessica) == both

    db.execute(WITHDRAWN[change], (min(both),))
    assert communities_mod._load_disagreements_by_entity(db) == {}


@pytest.mark.parametrize("change", sorted(WITHDRAWN))
def test_company_report_tracks_the_flows_it_uses(
    monkeypatch: pytest.MonkeyPatch, db: Any, change: str
) -> None:
    """The matrix, the hash and the lineage come from the same flows."""
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    operations = _seed_function(db, "operations", "Operations")
    for entity_id in entities.values():
        _assign_function(db, entity_id, licensing)
    _seed_second_cluster(db)
    for name in ("Acme Factory", "Big Box", "Line 7"):
        _assign_function(db, _entity_id(db, name), operations)
    shared = _seed_text(db, "Only the flow was read from this.", "flow-a")
    other = _seed_text(db, "And from this.", "flow-b")
    factory_step = _entity(db, "Step", "factory run", mentions=1, sources=1)
    flow_id = _seed_flow(
        db,
        licensing,
        [
            (entities["step"], entities["jessica"]),
            (factory_step, _entity_id(db, "Acme Factory")),
        ],
        sources=[shared, other],
    )
    run_project()
    _fake(monkeypatch)

    def company() -> tuple[str, set[str]]:
        run_communities()
        md, sources = db.execute(
            "SELECT report_md, source_ids::text[] FROM cmap.community WHERE level = 2"
        ).fetchone()
        db.commit()
        return md, set(sources)

    md, sources = company()
    assert "flow steps x1" in md
    assert {shared, other} <= sources

    # Routine mail and an older version still count, and stay recorded.
    db.execute("UPDATE cmap.source SET map_eligible = false WHERE id = %s", (other,))
    _supersede(db, shared)
    db.commit()
    md, sources = company()
    assert "flow steps x1" in md
    assert {shared, other} <= sources
    cited = db.execute(
        "SELECT findings::text FROM cmap.community WHERE level = 2"
    ).fetchone()[0]
    assert other not in (cited or "")
    db.commit()

    db.execute(WITHDRAWN[change], (other,))
    db.commit()
    md, sources = company()
    assert "flow steps" not in md
    assert not {shared, other} & sources

    db.execute("UPDATE cmap.process_flow SET sources = '{}' WHERE id = %s", (flow_id,))
    db.commit()
    assert "flow steps x1" in company()[0]  # no recorded source: as before


@pytest.mark.parametrize("level", [1, 2])
def test_upper_report_is_rewritten_when_its_lineage_is_not_covered(
    monkeypatch: pytest.MonkeyPatch, db: Any, level: int
) -> None:
    """Text written from a source today's inputs lack is not carried forward."""
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, licensing)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    written = fake.report_calls
    run_communities()
    assert fake.report_calls == written  # nothing changed: everything is reused

    extra = _seed_text(db, "An older report was written from this.", "older")
    db.execute(
        "UPDATE cmap.community SET source_ids = source_ids || %s::uuid "
        "WHERE level = %s",
        (extra, level),
    )
    db.commit()
    run_communities()
    assert fake.report_calls > written
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.community WHERE %s::uuid = ANY(source_ids)",
            (extra,),
        ).fetchone()[0]
        == 0
    )


def test_reports_are_rewritten_when_only_a_disagreement_changes(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#2049: older reports recorded one side of a disagreement, or none."""
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, licensing)
    run_project()
    fake = _fake(monkeypatch)
    levels = ("one area of how a company operates", "one part of the company", "the whole company")

    def written() -> list[int]:
        fake.prompts.clear()
        run_communities()
        return [sum(level in prompt for prompt in fake.prompts) for level in levels]

    assert all(written())
    assert not any(written())  # nothing changed: every report is kept
    _disagree(db)
    db.commit()
    assert all(written())
    assert not any(written())
    db.execute("UPDATE cmap.contradiction SET status = 'explained'")
    db.commit()
    assert all(written())


def test_report_calls_keep_the_background_price(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#891: a pool thread starts without the job's flag unless it is handed over."""
    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    fake = FakeReport(open_questions=["Who signs the package?", "谁批准包装？"])
    flags: list[tuple[bool, bool]] = []

    def post(*args: Any, **kwargs: Any) -> dict[str, Any]:
        in_pool = threading.current_thread() is not threading.main_thread()
        flags.append((in_pool, is_background()))
        return fake(*args, **kwargs)

    monkeypatch.setattr(resolve_mod, "_post_chat", post)
    with background_pricing():
        run_communities()
    assert any(in_pool for in_pool, _ in flags)
    assert all(background for _, background in flags)


def test_grouping_reads_the_shared_vector_cache(db: Any) -> None:
    """#1921: the vectors linking already holds are not read a second time."""
    first = str(_entity(db, "Vendor", "Sample Vendor"))
    bare = str(_entity(db, "Role", "Sample Buyer"))
    db.execute("UPDATE cmap.entity SET embedding = NULL")
    db.execute(
        "UPDATE cmap.entity SET embedding = "
        "(SELECT array_agg(0.5)::vector FROM generate_series(1, %s)) WHERE id = %s",
        (get_settings().brain_embed_dims, first),
    )
    db.commit()
    cache = EntityVectorCache()
    loaded = cache.load_all()
    assert set(loaded) == {first}
    assert loaded[first].itemsize == 2
    # One embedded since, without a new version, is picked up.
    db.execute(
        "UPDATE cmap.entity SET embedding = "
        "(SELECT embedding FROM cmap.entity WHERE id = %s) WHERE id = %s",
        (first, bare),
    )
    db.commit()
    again = cache.load_all()
    assert set(again) == {first, bare}
    assert again[first] is loaded[first]


def test_grouping_holds_no_transaction_open(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: an open one stops index builds and vacuum for the whole grouping."""
    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    _fake(monkeypatch)
    db.commit()
    open_elsewhere: list[int] = []
    real = communities_mod._level0_membership

    def count_open() -> None:
        open_elsewhere.append(
            db.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state = 'idle in transaction'"
            ).fetchone()[0]
        )
        db.commit()

    def spy(*args: Any, **kwargs: Any) -> Any:
        count_open()  # before the vectors are loaded
        result = real(*args, **kwargs)
        count_open()
        return result

    monkeypatch.setattr(communities_mod, "_level0_membership", spy)
    monkeypatch.setattr(communities_mod, "MIN_COMMUNITY", 4)
    run_communities()
    assert open_elsewhere and set(open_elsewhere) == {0}




def test_a_restarted_build_keeps_its_grouping_when_names_moved(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1921: ingestion must not make every restart group again. What was
    restricted meanwhile still leaves the reports."""
    _fake(monkeypatch)
    _seed_approval_map(db)
    _seed_second_cluster(db)
    db.commit()
    run_project()
    since = db.execute("SELECT (now() - interval '1 second')::text").fetchone()[0]
    db.commit()

    def _stop(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("restarted")

    with monkeypatch.context() as patch:
        patch.setattr(communities_mod, "_previous_l0_rows", _stop)
        with pytest.raises(RuntimeError, match="restarted"):
            run_communities(build_since=since)
    saved = db.execute("SELECT clusters FROM cmap.community_clustering").fetchone()[0]
    gone = saved[0][1][0]
    hidden = str(
        db.execute(
            "SELECT c.source_id FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
            "WHERE m.entity_id = %s LIMIT 1",
            (gone,),
        ).fetchone()[0]
    )
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (hidden,)
    )
    db.execute("DELETE FROM cmap.entity_function WHERE entity_id = %s", (gone,))
    _entity(db, "Vendor", "Late Vendor")
    db.commit()

    monkeypatch.setattr(communities_mod, "_level0_membership", _stop)
    stats = run_communities(build_since=since)
    assert stats["clustering_reused"] == 1
    listed = db.execute(
        "SELECT count(*) FROM cmap.community WHERE %s::uuid = ANY(source_ids)", (hidden,)
    ).fetchone()[0]
    assert listed == 0


def test_a_build_takes_its_start_from_its_job(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = db.execute(
        "INSERT INTO cmap.job (kind) VALUES ('communities') RETURNING id"
    ).fetchone()[0]
    created = db.execute(
        "SELECT created_at::text FROM cmap.job WHERE id = %s", (job_id,)
    ).fetchone()[0]
    db.commit()
    seen: list[Any] = []
    monkeypatch.setattr(
        communities_mod,
        "run_communities",
        lambda **kwargs: seen.append(kwargs["build_since"]) or {"reports": 0},
    )
    communities_mod.handle_communities({"id": job_id, "payload": {}})
    assert seen == [created]


def test_loading_for_grouping_drops_nothing(db: Any) -> None:
    """#1921: a name linking added after the list was read stays."""
    cache = EntityVectorCache()
    late = "00000000-0000-0000-0000-000000001921"
    cache.add_vectors([(late, "Vendor", 0, np.ones(2, dtype=np.float32))])
    assert late in cache.load_all()


def test_two_loads_at_once_read_each_vector_once(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("Sample Vendor", "Other Vendor"):
        _entity(db, "Vendor", name)
    db.execute(
        "UPDATE cmap.entity SET embedding = "
        "(SELECT array_agg(0.5)::vector FROM generate_series(1, %s))",
        (get_settings().brain_embed_dims,),
    )
    db.commit()
    cache = EntityVectorCache()
    read: list[str] = []
    monkeypatch.setattr(cache, "_save", lambda entries: read.extend(e[0] for e in entries))
    monkeypatch.setattr(index_mod, "pause_job_thread", lambda: time.sleep(0.2))
    threads = [threading.Thread(target=cache.load_all) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(read) == len(set(read)) == 2


def test_a_report_build_reads_with_the_long_limit(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#1921: a lookup by id passed the role's 2 minutes under load and ended the build."""
    _fake(monkeypatch)
    _seed_approval_map(db)
    db.commit()
    run_project()
    limits: list[str] = []
    real = communities_mod._area_people_bulk

    def spy(conn: Any, entity_ids: list[str]) -> Any:
        limits.append(conn.execute("SHOW statement_timeout").fetchone()[0])
        return real(conn, entity_ids)

    monkeypatch.setattr(communities_mod, "_area_people_bulk", spy)
    run_communities()
    assert limits and set(limits) == {"20min"}


def test_the_pool_takes_the_long_limit_back(db: Any) -> None:
    with db_mod.get_pool().connection() as conn:
        usual = conn.execute("SHOW statement_timeout").fetchone()[0]
        conn.execute("SET statement_timeout = '20min'")
        conn.commit()
        conn.limits_set = True
        db_mod._restore_session(conn)
        assert conn.execute("SHOW statement_timeout").fetchone()[0] == usual


def test_an_entity_line_names_a_document_that_mentions_it() -> None:
    """#2448: the entity's document was not among the quotes, so the writer borrowed one."""
    own = "11111111-0000-0000-0000-000000000000"
    row = ("q", "t", own, "observed_practice", "standard", date(2026, 1, 1))
    others = [
        (f"q{i}", "t", f"22222222-0000-0000-0000-{i:012d}", "observed_practice", "standard",
         date(2026, 6, 1))
        for i in range(30)
    ]  # newer, so they take every quote
    members = [
        {"id": "a", "type": "Artifact", "name": "Order 7", "description": "Counted twice."},
        {"id": "b", "type": "Artifact", "name": "Catalog", "description": "A list."},
    ]
    lines = communities_mod._context_l0_lines(
        None,  # type: ignore[arg-type]
        members,
        [],
        quotes_by_entity={"a": [row], "b": others},
        disagreements_by_entity={},
    )
    line = next(line for line in lines if "Order 7" in line)
    assert own in line  # the true citation
    assert "22222222" not in line  # another entity's document would be a wrong one
    assert sum(own in other for other in lines) == 1  # the quotes never showed it
    shown = communities_mod._shown_quote_sources(
        {"member_ids": ["a", "b"], "members": members}, {"a": [row], "b": others}
    )
    assert own in shown  # so a question written from it is hidden with it (#2342)


def test_the_document_that_states_the_description_is_named_first() -> None:
    """#2465: a newer passing mention took the place of the document behind the text."""
    stated, newer = "11111111-0000-0000-0000-000000000000", "2" * 8 + "-0000-0000-0000-" + "0" * 12
    member = {"name": "Order 7", "description": "Counted twice."}
    rows = [
        ("Order 7: counted  twice", "t", stated, "observed_practice", "standard", date(2026, 1, 1)),
        ("Order 7 again", "t", newer, "observed_practice", "standard", date(2026, 6, 1)),
    ]
    assert communities_mod._member_source(member, rows) == stated
    # Nobody states it word for word: still a document that mentions it.
    assert communities_mod._member_source(member, rows[1:]) == newer
    assert communities_mod._member_source({"name": "x", "description": None}, rows) == newer
    assert communities_mod._member_source(member, []) is None


def test_a_parent_report_is_shown_which_source_stands_behind_each_finding() -> None:
    """#2448: one pooled list per topic report left the writer to guess."""
    invoices = "11111111-0000-0000-0000-000000000000"
    samples = "22222222-0000-0000-0000-000000000000"
    findings = [
        {"kind": "rule", "text": "Invoices wait for proof.", "source_ids": [invoices]},
        {"kind": "flow", "text": "Samples go to Design.", "source_ids": [samples]},
    ]
    row = {"title": "T", "summary": "S", "findings": findings, "source_ids": [invoices, samples]}
    block = communities_mod._render_report_block([row], {})
    line = next(line for line in block if "Invoices wait" in line)
    assert invoices in line  # the true citation
    assert samples not in line  # the other finding's source would be a wrong one


def _held(db: Any, run_after: str = "now()", state: str = "queued") -> str:
    """One held topic report and the job that checks it."""
    row_id = db.execute(
        "INSERT INTO cmap.community (id, level, entity_ids, graph_version) "
        "VALUES (gen_random_uuid(), 0, '{}', 1) RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.held_report (community_id, report_md, content_hash, incomplete, "
        "entity_ids, source_ids, closed, replaced) "
        "VALUES (%s, 'text', 'h', false, '{}', '{}', '{}', '{}')",
        (row_id,),
    )
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, run_after) "
        f"VALUES ('check_held_reports', '{{}}', %s, {run_after})",
        (state,),
    )
    db.commit()
    return row_id


def _sleeps(monkeypatch: pytest.MonkeyPatch, on_sleep: Callable[[], None]) -> list[float]:
    """Time that passes only while the build sleeps."""
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        on_sleep()

    clock = SimpleNamespace(monotonic=lambda: sum(slept), sleep=sleep)
    monkeypatch.setattr(communities_mod, "time", clock)
    return slept


def _wait(row_ids: list[str]) -> None:
    with db_mod.get_pool().connection() as conn:
        communities_mod._wait_for_held(conn, row_ids)


def test_the_build_waits_until_its_held_topic_is_checked(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    row_id = _held(db, state="running")

    def check() -> None:
        if len(slept) == 3:
            db.execute("DELETE FROM cmap.held_report")
            db.commit()

    slept = _sleeps(monkeypatch, check)
    _wait([row_id])
    assert len(slept) == 3


def test_the_build_does_not_wait_for_a_report_that_is_not_its_own(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _held(db)
    slept = _sleeps(monkeypatch, lambda: None)
    _wait(["00000000-0000-0000-0000-000000000000"])
    assert not slept


@pytest.mark.parametrize("why", ["put off", "no money", "no job"])
def test_the_build_does_not_wait_for_a_stopped_check(
    monkeypatch: pytest.MonkeyPatch, db: Any, why: str
) -> None:
    row_id = _held(db, run_after="now() + interval '30 minutes'" if why == "put off" else "now()")
    if why == "no job":
        db.execute("DELETE FROM cmap.job")
        db.commit()
    if why == "no money":
        monkeypatch.setattr(
            communities_mod,
            "kinds_waiting_for_money",
            lambda _: (("check_held_reports",), None),
        )
    slept = _sleeps(monkeypatch, lambda: None)
    _wait([row_id])
    assert not slept


def test_the_wait_for_held_reports_ends_after_thirty_minutes(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    row_id = _held(db)
    slept = _sleeps(monkeypatch, lambda: None)
    _wait([row_id])
    assert sum(slept) == 30 * 60


def test_the_wait_for_held_reports_ends_at_once_on_a_drain(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    row_id = _held(db, state="running")

    def drain() -> None:
        db.execute("UPDATE cmap.worker_setting SET draining = true WHERE id")
        db.commit()

    slept = _sleeps(monkeypatch, drain)
    _wait([row_id])
    assert len(slept) == 1


def test_departments_are_written_after_the_wait_for_held_topics(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _fake(monkeypatch)
    _seed_approval_map(db)
    seen: list[tuple[set[str], int]] = []

    def wait(conn: Any, row_ids: list[str]) -> None:
        parents = conn.execute(
            "SELECT count(*) FROM cmap.community WHERE level > 0"
        ).fetchone()[0]
        seen.append((set(row_ids), parents))

    monkeypatch.setattr(communities_mod, "_wait_for_held", wait)
    run_communities(get_settings())
    topics = {r[0] for r in db.execute("SELECT id::text FROM cmap.community WHERE level = 0")}
    assert seen == [(topics, 0)]


def _hold_topic(db: Any) -> tuple[str, dict[str, str]]:
    """A written topic goes on view hold: its source was cut mid-build."""
    row_id, old = db.execute(
        "SELECT id::text, source_ids[1]::text FROM cmap.community "
        "WHERE level = 0 AND report_md IS NOT NULL ORDER BY id LIMIT 1"
    ).fetchone()
    new = str(_seed_text(db, "The cut copy of the message.", "cut copy"))
    private_reports.hold(db, {old: new})
    mail_copies._clear_reports(db, " AND id = %s::uuid", (row_id,))
    db.commit()
    return row_id, {old: new}


def _return_topic(db: Any, row_id: str, replaced: dict[str, str]) -> None:
    """What the check does when it finds nothing private."""
    assert private_reports._put_back(db, row_id, replaced, set(), [])
    db.execute("DELETE FROM cmap.held_report WHERE community_id = %s", (row_id,))
    db.commit()


def test_a_topic_returned_during_the_wait_reaches_its_department_as_it_is_now(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#2718: the department was written from the text the check had just changed."""
    _two_topic_map(db)
    _fake(monkeypatch)
    copies: list[str] = []

    def wait(*_: Any) -> None:
        row_id, replaced = _hold_topic(db)
        _return_topic(db, row_id, replaced)
        copies.extend(replaced.values())

    monkeypatch.setattr(communities_mod, "_wait_for_held", wait)
    run_communities()
    assert db.execute(
        "SELECT count(*) FROM cmap.community WHERE level = 1 AND %s::uuid = ANY(source_ids)",
        (copies[0],),
    ).fetchone()[0]


def _build_holding_a_topic(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    during: Callable[[str, dict[str, str]], None] | None = None,
) -> tuple[str, dict[str, str]]:
    """One build in which the wait gives up on a held topic."""
    _two_topic_map(db)
    _fake(monkeypatch)
    held: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(
        communities_mod, "_wait_for_held", lambda *_: held.append(_hold_topic(db))
    )
    ask = communities_mod._ask_with_retry

    def asking(*args: Any) -> Any:
        if during and args[1] == communities_mod.SCOPE_L2:
            during(*held[0])
        return ask(*args)

    monkeypatch.setattr(communities_mod, "_ask_with_retry", asking)
    run_communities()
    return held[0]


def _topic(db: Any, row_id: str) -> tuple[bool, bool]:
    """Whether it has text, and whether answers read its version."""
    return db.execute(
        "SELECT report_md IS NOT NULL, graph_version = (SELECT max(graph_version) "
        "FROM cmap.community WHERE level = 0) FROM cmap.community WHERE id = %s",
        (row_id,),
    ).fetchone()


def test_a_topic_returned_during_the_build_keeps_its_text(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    row_id, _ = _build_holding_a_topic(
        monkeypatch, db, lambda *held: _return_topic(db, *held)
    )
    assert _topic(db, row_id) == (True, True)


def test_a_topic_returned_after_the_build_is_read(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    row_id, replaced = _build_holding_a_topic(monkeypatch, db)
    _return_topic(db, row_id, replaced)
    assert _topic(db, row_id) == (True, True)
    assert db.execute(
        "SELECT 1 FROM cmap.community c JOIN cmap.function f ON f.id = c.parent_id "
        "WHERE c.id = %s AND f.key = 'licensing'",
        (row_id,),
    ).fetchone()


def test_a_topic_still_held_stands_in_the_new_version(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    row_id, _ = _build_holding_a_topic(monkeypatch, db)
    assert _topic(db, row_id) == (False, True)


@pytest.mark.parametrize("cleared", [False, True])
def test_a_returned_topic_whose_source_is_gone_is_not_chosen(
    monkeypatch: pytest.MonkeyPatch, db: Any, cleared: bool
) -> None:
    def returned_then_dead(row_id: str, replaced: dict[str, str]) -> None:
        _return_topic(db, row_id, replaced)
        source = next(iter(replaced.values()))
        if cleared:
            db.execute(
                "UPDATE cmap.community SET cleared_ids = ARRAY[%s::uuid] WHERE id = %s",
                (source, row_id),
            )
        db.execute(
            "UPDATE cmap.source SET retracted_at = now() WHERE id = %s",
            (source,),
        )
        db.commit()

    row_id, _ = _build_holding_a_topic(monkeypatch, db, returned_then_dead)
    assert _topic(db, row_id) == (False, False)


def test_a_returned_topic_on_a_cleared_closed_source_is_still_chosen(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    def returned_then_closed(row_id: str, replaced: dict[str, str]) -> None:
        _return_topic(db, row_id, replaced)
        source = next(iter(replaced.values()))
        db.execute(
            "UPDATE cmap.community SET cleared_ids = ARRAY[%s::uuid] WHERE id = %s",
            (source, row_id),
        )
        db.execute(
            "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s",
            (source,),
        )
        db.commit()

    row_id, _ = _build_holding_a_topic(monkeypatch, db, returned_then_closed)
    assert _topic(db, row_id) == (True, True)


def test_an_unchosen_topic_waiting_for_a_rewrite_is_still_blanked(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_topic_map(db)
    _fake(monkeypatch)
    added: list[str] = []

    def add_unchosen(*_: Any) -> None:
        added.append(
            db.execute(
                "INSERT INTO cmap.community (id, level, report_md, entity_ids, "
                "graph_version, source_ids, rewrite_sources) SELECT gen_random_uuid(), 0, "
                "'left over', '{}', graph_version, source_ids, source_ids "
                "FROM cmap.community WHERE level = 0 LIMIT 1 RETURNING id::text"
            ).fetchone()[0]
        )
        db.commit()

    monkeypatch.setattr(communities_mod, "_wait_for_held", add_unchosen)
    run_communities()
    assert _topic(db, added[0]) == (False, False)


def _two_topic_map(db: Any) -> None:
    """Two topics, their one department and the company."""
    entities = _seed_approval_map(db)
    licensing = _seed_function(db, "licensing", "Licensing")
    _seed_second_cluster(db)
    others = [_entity_id(db, name) for name in ("Acme Factory", "Big Box", "Line 7")]
    for entity_id in [*entities.values(), *others]:
        _assign_function(db, entity_id, licensing)
    run_project()


def _written_levels(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    _fake(monkeypatch)
    ask = communities_mod._ask_with_retry
    scopes: list[str] = []

    def noted(*args: Any) -> Any:
        scopes.append(args[1])
        return ask(*args)

    monkeypatch.setattr(communities_mod, "_ask_with_retry", noted)
    return scopes


def _check_stops_at(monkeypatch: pytest.MonkeyPatch, fail_at: int) -> None:
    """The check answers until its ``fail_at``th call, then cannot be asked."""
    lock = threading.Lock()
    calls: list[int] = []

    def asked(texts: list[str], **kwargs: Any) -> set[int] | None:
        with lock:
            calls.append(1)
            return None if len(calls) >= fail_at else set()

    monkeypatch.setattr(report_check, "private_texts", asked)


def _per_level(scopes: list[str]) -> tuple[int, ...]:
    levels = (communities_mod.SCOPE_L0, communities_mod.SCOPE_L1, communities_mod.SCOPE_L2)
    return tuple(scopes.count(scope) for scope in levels)


def _stored_per_level(db: Any) -> tuple[int, ...]:
    counts = dict(
        db.execute(
            "SELECT level, count(*) FROM cmap.community WHERE report_md IS NOT NULL "
            "GROUP BY level"
        ).fetchall()
    )
    db.commit()
    return tuple(counts.get(level, 0) for level in (0, 1, 2))


@pytest.mark.parametrize(
    "fail_at, written, stored",
    [
        (1, (0, 0, 0), (0, 0, 0)),  # before the topics
        (3, (2, 0, 0), (1, 0, 0)),  # inside their batch: what passed is stored
        (4, (2, 0, 0), (2, 0, 0)),  # before the department
        (5, (2, 1, 0), (2, 0, 0)),  # on the department
        (6, (2, 1, 0), (2, 1, 0)),  # before the company
        (7, (2, 1, 1), (2, 1, 0)),  # on the company
    ],
)
def test_a_build_stops_writing_when_the_check_cannot_be_asked(
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
    fail_at: int,
    written: tuple[int, ...],
    stored: tuple[int, ...],
) -> None:
    """#1921: nothing is shown unchecked, and a retry pays only for what is missing."""
    _two_topic_map(db)
    scopes = _written_levels(monkeypatch)
    _check_stops_at(monkeypatch, fail_at)
    job = {"id": None, "payload": {}}
    with pytest.raises(report_check.CheckUnavailableError):
        communities_mod.handle_communities(job)
    assert _per_level(scopes) == written
    assert _stored_per_level(db) == stored

    scopes.clear()
    monkeypatch.setattr(report_check, "private_texts", lambda texts, **kw: set())
    stats = run_communities()

    assert _per_level(scopes) == (2 - stored[0], 1 - stored[1], 1)
    assert stats["reports_not_asked"] == stats["reports_refused_private"] == 0
    assert _stored_per_level(db) == (2, 1, 1)


def test_a_build_waiting_for_the_check_uses_no_try(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    _two_topic_map(db)
    _fake(monkeypatch)
    _check_stops_at(monkeypatch, 1)
    db.execute("DELETE FROM cmap.job")
    db.execute("INSERT INTO cmap.job (kind, payload) VALUES ('communities', '{}')")
    db.commit()
    job = worker.claim_next_job()
    assert job is not None

    with pytest.raises(report_check.CheckUnavailableError) as stopped:
        communities_mod.handle_communities(job)
    worker.record_result(
        job["id"], str(stopped.value), billing_wait=worker._is_billing_error(stopped.value)
    )

    state, attempts, wait = db.execute(
        "SELECT state, attempts, extract(epoch FROM run_after - now())::float "
        "FROM cmap.job WHERE id = %s",
        (job["id"],),
    ).fetchone()
    assert (state, attempts) == ("queued", 0)
    assert 0 < wait <= 30 * 60


def _texts(db: Any) -> dict[str, tuple[int, str | None, int]]:
    db.commit()
    return {
        str(row[0]): (row[1], row[2], row[3])
        for row in db.execute(
            "SELECT id, level, report_md, graph_version FROM cmap.community"
        ).fetchall()
    }


def test_a_repair_writes_only_what_has_no_text(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3070: no new grouping and no other report written again."""
    from brain.graph.communities import blank_reports
    from brain.intake.mail_copies import _clear_reports

    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    built = _texts(db)
    blanked = _community_of(db, "Acme Factory")
    _clear_reports(db, " AND id = %s::uuid", (blanked,))
    db.commit()
    assert blank_reports(db) == [blanked]
    db.commit()
    # The map moves on: a build would write the other topic again.
    source = _seed_text(db, "The buyer approves the step.", "moved-on")
    step = _mention(db, source, "Step", "approval step", _entity_id(db, "approval step"))
    boss = _mention(
        db,
        source,
        "Role",
        "Jessica Smith (Licensing Manager)",
        _entity_id(db, "Jessica Smith (Licensing Manager)"),
    )
    _relation(db, source, boss, step, "PERFORMS", "she approves", confidence=0.9)
    run_project()
    asked = len(fake.prompts)

    stats = run_communities(only=frozenset({blanked}))

    after = _texts(db)
    assert after[blanked][1] and blank_reports(db) == []
    assert {k: v for k, v in after.items() if k != blanked} == {
        k: v for k, v in built.items() if k != blanked
    }
    assert after[blanked][2] == built[blanked][2]  # the same map version
    assert stats["l0_completed"] == 1 and len(fake.prompts) == asked + 1
    db.commit()
    assert run_communities(only=frozenset({blanked}))["l0_completed"] == 0
    assert len(fake.prompts) == asked + 1


def test_a_new_topic_that_failed_is_left_for_the_repair(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3070: with no row, nothing but the next night's build would write it."""
    from brain.graph import communities
    from brain.graph.communities import blank_reports

    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    _fake(monkeypatch)
    real = communities._ask_many

    def fail_one(frontier: Any, items: list[Any]) -> list[Any]:
        return [
            None if "Acme Factory" in item[2] else report
            for item, report in zip(items, real(frontier, items), strict=True)
        ]

    with monkeypatch.context() as patch:
        patch.setattr(communities, "_ask_many", fail_one)
        assert run_communities()["reports_failed"] == 1
    db.commit()
    (blank,) = [k for k in blank_reports(db) if _texts(db)[k][0] == 0]
    assert blank == _community_of(db, "Acme Factory")
    db.commit()
    run_communities(only=frozenset({blank}))
    assert _texts(db)[blank][1]


def _blanked_vendor_topic(monkeypatch: pytest.MonkeyPatch, db: Any) -> tuple[str, Any]:
    from brain.intake.mail_copies import _clear_reports

    _seed_approval_map(db)
    _seed_second_cluster(db)
    run_project()
    fake = _fake(monkeypatch)
    run_communities()
    topic = _community_of(db, "Acme Factory")
    _clear_reports(db, " AND id = %s::uuid", (topic,))
    db.commit()
    return topic, fake


def _members(db: Any, topic: str) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT e.canonical_name FROM cmap.community c "
            "JOIN cmap.entity e ON e.id = ANY(c.entity_ids) WHERE c.id = %s",
            (topic,),
        ).fetchall()
    }


def test_a_repair_follows_names_joined_or_deleted_since_the_build(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3070: a stored topic's names may be gone by the time it is written."""
    topic, _fake_model = _blanked_vendor_topic(monkeypatch, db)
    factory, line, box = (_entity_id(db, n) for n in ("Acme Factory", "Line 7", "Big Box"))
    successor = _entity(db, "Vendor", "Acme Works", mentions=2, sources=1)
    db.execute("UPDATE cmap.mention SET entity_id = %s WHERE entity_id = %s", (successor, factory))
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES ('resolve', '{}', 'done') RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.entity_repair (job_id, table_name, from_id, to_id) "
        "VALUES (%s, 'entity', %s, %s)",
        (job, factory, successor),
    )
    db.execute("UPDATE cmap.mention SET entity_id = NULL WHERE entity_id = %s", (line,))
    db.execute("DELETE FROM cmap.entity WHERE id = ANY(%s::uuid[])", ([factory, line],))
    db.commit()

    run_communities(only=frozenset({topic}))

    assert _texts(db)[topic][1]
    assert _members(db, topic) == {"Acme Works", "Big Box"}
    assert box


def test_a_repair_shows_no_description_from_a_closed_source(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3070: only what everyone may read when it is written."""
    topic, fake = _blanked_vendor_topic(monkeypatch, db)
    closed = _seed_text(db, "A private note.", "closed-note")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (closed,)
    )
    db.execute(
        "UPDATE cmap.entity SET description = 'SECRETWORD from the note', "
        "description_sources = ARRAY[%s]::uuid[] WHERE canonical_name = 'Big Box'",
        (closed,),
    )
    db.commit()
    asked = len(fake.prompts)

    run_communities(only=frozenset({topic}))

    assert _texts(db)[topic][1]
    assert fake.prompts[asked:] and not any("SECRETWORD" in p for p in fake.prompts[asked:])


def test_a_repaired_department_rests_on_no_closed_source(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """#3070: a topic cleared for a closed source is not read by a repair."""
    source = _locked_source_map(monkeypatch, db)
    other = _seed_text(db, "The line feeds Acme, which ships to Big Box.", "still-open")
    acme, box, line = (
        _mention(db, other, kind, name, _entity_id(db, name))
        for kind, name in (
            ("Vendor", "Acme Factory"),
            ("Customer", "Big Box"),
            ("System", "Line 7"),
        )
    )
    _relation(db, other, acme, box, "PRODUCES", "the factory ships", confidence=0.9)
    _relation(db, other, line, acme, "DEPENDS_ON", "the line feeds", confidence=0.9)
    db.commit()
    run_project()
    run_communities()
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false "
        "WHERE id = %s",
        (source,),
    )
    db.execute(
        "UPDATE cmap.community SET cleared_ids = ARRAY[%s::uuid] "
        "WHERE level = 0 AND %s = ANY(source_ids::text[])",
        (source, source),
    )
    parents = [
        row[0]
        for row in db.execute(
            "UPDATE cmap.community SET content_hash = NULL, report_md = NULL "
            "WHERE level IN (1, 2) AND graph_version = "
            "(SELECT max(graph_version) FROM cmap.community) RETURNING id::text"
        ).fetchall()
    ]
    db.commit()

    run_communities(only=frozenset(parents))

    _written_departments(db, source, levels=(1,))


def test_a_blank_topic_that_changed_keeps_its_new_members(db: Any) -> None:
    from brain.graph.communities import _keep_blank_topics

    row, old, new = (str(uuid.uuid4()) for _ in range(3))
    db.execute(
        "INSERT INTO cmap.community (id, level, entity_ids, graph_version, incomplete, "
        "source_ids) VALUES (%s, 0, %s::uuid[], 1, true, %s::uuid[])",
        (row, [old], []),
    )
    cluster = {"row_id": row, "member_ids": [new], "source_ids": [], "function_id": None}
    assert _keep_blank_topics(db, 2, [cluster]) == [row]
    assert db.execute(
        "SELECT graph_version, entity_ids::text[] FROM cmap.community WHERE id = %s",
        (row,),
    ).fetchone() == (2, [new])
    db.rollback()
