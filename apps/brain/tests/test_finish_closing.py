"""#2263: a document closed directly in the table ends like one the app closed."""

from __future__ import annotations

from typing import Any

import pytest
from flow_seed import make_flow, mention, source
from psycopg.types.json import Json

from brain.intake import finish_closing
from brain.visibility import PRIVATE_PAPER, _set_visibility, close_private_paper

DAY = "2026-12-01"


@pytest.fixture(autouse=True)
def _no_messages(db: Any) -> None:
    db.execute(
        "TRUNCATE cmap.intake_item, cmap.intake_thread, cmap.email_conversation_alias CASCADE"
    )
    db.commit()


def _seed(db: Any, tag: str) -> tuple[str, str]:
    """A document and an open one, and shared text of every kind written from them."""
    closing, other = source(db, f"{tag} closing"), source(db, f"{tag} open")
    flow = make_flow(
        db,
        f"{tag} approval",
        [
            {"name": f"{tag} send", "input": "private words"},
            {"name": f"{tag} check", "input": "private words"},
            {"name": f"{tag} file", "input": "open words", "source_id": other},
        ],
        trigger="private words",
        source_id=closing,
    )
    step = db.execute(
        "SELECT step_entity_id::text FROM cmap.flow_step WHERE flow_id = %s AND ordinal = 2",
        (flow["id"],),
    ).fetchone()[0]
    also = mention(db, other, step, f"{tag} check", "Step", f"{tag} check, too.")
    db.execute(
        "UPDATE cmap.flow_step SET evidence_relation_ids = evidence_relation_ids || %s::uuid "
        "WHERE flow_id = %s AND ordinal = 2",
        (also, flow["id"]),
    )
    db.execute(
        "UPDATE cmap.process_flow SET sources = ARRAY[%s, %s]::uuid[] WHERE id = %s",
        (closing, other, flow["id"]),
    )
    db.execute(
        "UPDATE cmap.entity SET description = 'words', described_at_count = 1 "
        "WHERE canonical_name LIKE %s",
        (f"{tag}%",),
    )
    db.execute(
        "INSERT INTO cmap.proactive_run (job_key, status, summary_md, source_ids) "
        "VALUES ('daily_stream_anomalies', 'done', %s, ARRAY[%s, %s]::uuid[])",
        (tag, closing, other),
    )
    for name, used in (("both", [closing, other]), ("open", [other])):
        db.execute(
            "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
            "graph_version, source_ids) VALUES (0, %s, '# words', '[]', '{}', 1, %s::uuid[])",
            (f"{tag} {name}", used),
        )
    db.commit()
    return closing, other


def _state(db: Any, tag: str) -> dict[str, Any]:
    """The shared text, without ids, so that two seeds can be compared."""

    def rows(sql: str) -> list[tuple[Any, ...]]:
        found = db.execute(sql, (f"{tag}%",)).fetchall()
        return [tuple(str(v).replace(tag, "T") for v in row) for row in found]

    return {
        "steps": rows(
            "SELECT s.ordinal, s.input, s.branch_of, cardinality(s.evidence_relation_ids) "
            "FROM cmap.flow_step s JOIN cmap.process_flow f ON f.id = s.flow_id "
            "WHERE f.title LIKE %s ORDER BY 1"
        ),
        "flows": rows(
            "SELECT title, trigger, main_steps, understood_version, cardinality(sources) "
            "FROM cmap.process_flow WHERE title LIKE %s"
        ),
        "names": rows(
            "SELECT canonical_name, description, described_at_count FROM cmap.entity "
            "WHERE canonical_name LIKE %s ORDER BY 1"
        ),
        "reports": rows(
            "SELECT title, report_md FROM cmap.community WHERE title LIKE %s ORDER BY 1"
        ),
        "digests": rows(
            "SELECT summary_md, invalidated_at IS NULL FROM cmap.proactive_run "
            "WHERE summary_md LIKE %s"
        ),
    }


def _close_by_sql(db: Any, source_id: str) -> None:
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', quarantine_reason = %s "
        "WHERE id = %s",
        (PRIVATE_PAPER, source_id),
    )
    db.commit()


def _run(db: Any, payload: dict[str, Any]) -> dict[str, Any]:
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload, state) VALUES (%s, %s, 'running') RETURNING id",
        (finish_closing.KIND, Json(payload)),
    ).fetchone()[0]
    db.commit()
    finish_closing.handle_finish_closing({"id": job, "payload": payload})
    return db.execute("SELECT payload->'report' FROM cmap.job WHERE id = %s", (job,)).fetchone()[0]


def test_the_job_ends_where_the_app_ends(db: Any) -> None:
    by_app, _ = _seed(db, "Appside")
    by_hand, _ = _seed(db, "Handside")
    before = _state(db, "Handside")
    close_private_paper(db, by_app)
    db.commit()
    _close_by_sql(db, by_hand)
    assert _state(db, "Handside") == before  # the words are still there

    counted = _run(db, {"source_ids": [by_hand]})
    assert _state(db, "Handside") == before
    assert counted["documents"] == 1 and "outcomes" not in counted
    rows = counted["rows"]
    assert (rows["flow_step"], rows["process_flow"], rows["entity"]) == (2, 1, 2)
    assert (rows["community"], rows["proactive_run"]) == (1, 1)

    done = _run(db, {"source_ids": [by_hand], "act": True})
    assert done["outcomes"] == {"finished": 1, "open": 0, "busy": 0} and done["left"] == 0
    after = _state(db, "Handside")
    assert after == _state(db, "Appside") != before
    assert "private words" not in str(after)
    # What rests on the open document alone stays.
    assert "open words" in str(after["steps"]) and ("T open", "# words") in after["reports"]


def test_a_count_in_parts_is_the_count_at_once(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = _seed(db, "Parts")
    db.execute(
        "UPDATE cmap.entity SET description_sources = ARRAY[%s::uuid] "
        "WHERE canonical_name = 'Parts check'",  # both documents mention it
        (one,),
    )
    for source_id in (one, two):
        _close_by_sql(db, source_id)
    ask = {"source_ids": [one, two]}
    at_once = _run(db, ask)["rows"]
    monkeypatch.setattr(finish_closing, "PER_RUN", 1)
    assert _run(db, ask)["rows"] == at_once
    assert (at_once["entity"], at_once["entity_stays"], at_once["flow_step"]) == (3, 0, 3)


def test_replacement_without_a_mention_counts_across_parts(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, replacement = _seed(db, "Rewrite")
    name = db.execute(
        "UPDATE cmap.entity SET description_sources = ARRAY[%s::uuid], "
        "rewrite_sources = ARRAY[%s::uuid] WHERE canonical_name = 'Rewrite send' RETURNING id",
        (source(db, "Earlier copy"), replacement),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.translation (kind, ref_id, field, lang, text) "
        "VALUES ('entity', %s, 'description', 'zh-CN', 'words')",
        (name,),
    )
    for source_id in (original, replacement):
        _close_by_sql(db, source_id)
    ask = {"source_ids": [original, replacement]}
    at_once = _run(db, ask)["rows"]
    assert (at_once["entity"], at_once["entity_stays"], at_once["translation"]) == (3, 0, 1)
    monkeypatch.setattr(finish_closing, "PER_RUN", 1)
    assert _run(db, ask)["rows"] == at_once


def test_an_open_document_is_never_touched(db: Any) -> None:
    closing, _ = _seed(db, "Reopened")
    before = _state(db, "Reopened")
    assert _run(db, {"source_ids": [closing], "act": True})["documents"] == 0
    assert finish_closing.finish(db, closing) == "open"  # opened after it was found
    db.commit()
    assert _state(db, "Reopened") == before


def test_a_run_takes_a_part_and_the_next_goes_on(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(finish_closing, "PER_RUN", 1)
    for tag in ("First", "Second"):
        _close_by_sql(db, _seed(db, tag)[0])
    assert _run(db, {"private": True, "act": True})["left"] == 1
    assert _run(db, {"private": True, "act": True})["left"] == 0
    assert _run(db, {"private": True, "act": True})["documents"] == 0
    assert "private words" not in str((_state(db, "First"), _state(db, "Second")))


def test_an_old_withdrawal_loses_its_steps_only(db: Any) -> None:
    gone, _ = _seed(db, "Oldtime")
    db.execute("UPDATE cmap.source SET retracted_at = %s WHERE id = %s", (DAY, gone))
    db.commit()
    before = _state(db, "Oldtime")
    assert _run(db, {"withdrawn_since": "2026-12-02"})["documents"] == 0
    counted = _run(db, {"withdrawn_since": DAY})
    assert counted["rows"]["flow_step"] == 2 and counted["rows"]["entity"] == 0
    _run(db, {"withdrawn_since": DAY, "act": True})
    after = _state(db, "Oldtime")
    assert "private words" not in str(after["steps"])
    # Written again from open documents since that withdrawal.
    assert after["names"] == before["names"] and after["reports"] == before["reports"]


def test_only_a_description_that_may_hold_the_words_goes(db: Any) -> None:
    closing, other = _seed(db, "Known")
    for name, used in (("Known send", [other]), ("Known check", [closing, other])):
        db.execute(
            "UPDATE cmap.entity SET description_sources = %s::uuid[] WHERE canonical_name = %s",
            (used, name),
        )
    db.commit()
    _close_by_sql(db, closing)
    rows = _run(db, {"source_ids": [closing]})["rows"]
    assert (rows["entity"], rows["entity_no_record"], rows["entity_stays"]) == (1, 0, 1)
    _run(db, {"source_ids": [closing], "act": True})
    left = {row[0]: row[1] for row in _state(db, "Known")["names"]}
    assert left["T send"] == "words" and left["T check"] == "None"


def test_a_run_goes_on_by_itself_until_done(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(finish_closing, "PER_RUN", 1)
    ids = [_seed(db, tag)[0] for tag in ("Uno", "Duo")]
    for one in ids:
        _close_by_sql(db, one)

    def waiting() -> list[Any]:
        return [
            row[0]
            for row in db.execute(
                "SELECT payload FROM cmap.job WHERE kind = %s AND state = 'queued'",
                (finish_closing.KIND,),
            ).fetchall()
        ]

    _run(db, {"source_ids": ids, "act": True, "until_done": True})
    (rest,) = waiting()
    assert len(rest["source_ids"]) == 1 and rest["act"] and rest["until_done"]
    _run(db, rest)
    assert waiting() == [rest]  # nothing new
    assert "private words" not in str((_state(db, "Uno"), _state(db, "Duo")))


def test_a_newer_open_copy_keeps_the_words(db: Any) -> None:
    old, _ = _seed(db, "Replaced")
    new = source(db, "Newer copy")
    db.execute(
        "UPDATE cmap.source SET retracted_at = %s, replaced_by = %s WHERE id = %s",
        (DAY, new, old),
    )
    db.commit()
    assert _run(db, {"source_ids": [old], "act": True})["documents"] == 0
    # The copy closes: now the words have nobody left to stand for them.
    _set_visibility(db, new, "restricted", [], "synthetic", False)
    db.commit()
    assert _run(db, {"source_ids": [old]})["documents"] == 1


def test_names_of_a_withdrawn_document_lose_descriptions_without_a_record(db: Any) -> None:
    gone, other = _seed(db, "Leftover")
    rebuilt, _ = _seed(db, "Rebuilt")
    newer = source(db, "Newer version")
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now()), (%s, %s, 'auto_similarity', NULL)",
        (newer, rebuilt, newer, gone),
    )
    db.execute(
        "UPDATE cmap.source SET retracted_at = %s WHERE id = ANY(%s::uuid[])",
        (DAY, [gone, rebuilt]),
    )
    db.execute(
        "UPDATE cmap.entity SET description_sources = ARRAY[%s::uuid] "
        "WHERE canonical_name = 'Leftover check'",
        (other,),
    )
    db.commit()
    before = _state(db, "Leftover")
    counted = _run(db, {"withdrawn_names": True})
    assert counted["documents"] == 1  # only the rebuilt one's replacement is confirmed
    assert (counted["rows"]["entity"], counted["rows"]["entity_stays"]) == (1, 1)
    done = _run(db, {"withdrawn_names": True, "act": True})
    assert done["no_record"] == counted["no_record"] - 1
    after = _state(db, "Leftover")
    assert {r[0]: r[1] for r in after["names"]}["T send"] == "None"
    assert {r[0]: r[1] for r in after["names"]}["T check"] == "words"
    assert after["steps"] == before["steps"] and after["reports"] == before["reports"]
    assert _run(db, {"withdrawn_names": True})["documents"] == 0


def test_a_document_one_person_may_read_loses_shared_descriptions_only(db: Any) -> None:
    limited, _ = _seed(db, "Limited")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = ARRAY[gen_random_uuid()] WHERE id = %s",
        (limited,),
    )
    db.commit()
    before = _state(db, "Limited")
    assert _run(db, {"closed": True})["documents"] == 0  # it is not closed
    done = _run(db, {"limited_names": True, "act": True})
    assert (done["documents"], done["outcomes"]["finished"]) == (1, 1)
    after = _state(db, "Limited")
    assert {r[0]: r[1] for r in after["names"]}["T send"] == "None"
    assert after["steps"] == before["steps"] and after["reports"] == before["reports"]
    assert _run(db, {"limited_names": True})["documents"] == 0
    _close_by_sql(db, limited)
    db.execute("UPDATE cmap.source SET allowed_employee_ids = '{}' WHERE id = %s", (limited,))
    db.commit()
    assert _run(db, {"closed": True})["documents"] == 1  # closed later: still to finish


def test_the_most_mentioned_names_are_marked_and_keep_their_text(db: Any) -> None:
    _seed(db, "Often")
    db.execute(
        "UPDATE cmap.entity SET mention_count = 900 WHERE canonical_name = 'Often file'"
    )
    db.commit()

    def marked() -> list[Any]:
        return db.execute(
            "SELECT canonical_name, description FROM cmap.entity "
            "WHERE rewrite_sources = '{}'::uuid[]"
        ).fetchall()

    assert _run(db, {"most_mentioned": 1})["names"] == 1 and marked() == []
    assert _run(db, {"most_mentioned": 1, "act": True})["marked"] == 1
    assert marked() == [("Often file", "words")]


def test_every_closed_document_can_be_finished(db: Any) -> None:
    closing, _ = _seed(db, "Other reason")
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'quarantined', quarantine_reason = 'other' "
        "WHERE id = %s",
        (closing,),
    )
    db.commit()
    assert _run(db, {"private": True})["documents"] == 0
    _run(db, {"closed": True, "act": True})
    assert "private words" not in str(_state(db, "Other reason"))


def test_the_payload_names_one_group(db: Any) -> None:
    for payload in ({}, {"act": True}, {"private": True, "withdrawn_since": DAY}):
        with pytest.raises(ValueError, match="give one of"):
            finish_closing.handle_finish_closing({"id": None, "payload": payload})
