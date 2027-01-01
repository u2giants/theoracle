"""#768 Step 3.4 gate: the relation-mix metric. Synthetic data only."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from graph_sql_seed import _chunk_of, _entity, _mention, _relation
from test_flat import _seed_text

from brain import chain, worker
from brain import relation_quality as rq
from brain.relation_quality import count_relations
from brain.versions import recompute_relation_status


def _edge(
    db: Any,
    source: str,
    a: tuple[str, str, str],
    b: tuple[str, str, str],
    rel: str,
    tag: str,
) -> None:
    _relation(
        db,
        source,
        _mention(db, source, a[0], a[1], a[2]),
        _mention(db, source, b[0], b[1], b[2]),
        rel,
        tag,
    )


def _seed(db: Any) -> dict[str, str]:
    person = ("Person", "Pat Sample", _entity(db, "Person", "Pat Sample"))
    role = ("Role", "Buyer", _entity(db, "Role", "Buyer"))
    proc = ("Process", "Ordering", _entity(db, "Process", "Ordering"))
    step_a = ("Step", "Draft PO", _entity(db, "Step", "Draft PO"))
    step_b = ("Step", "Send PO", _entity(db, "Step", "Send PO"))
    system = ("System", "ERP", _entity(db, "System", "ERP"))
    _entity(db, "Person", "Idle Person")  # no relation

    src_a = _seed_text(db, "Pat drafts the PO; the buyer sends it.", "rq-a")
    _edge(db, src_a, person, step_a, "PERFORMS", "who1")
    _edge(db, src_a, role, proc, "APPLIES_TO", "who2")
    _edge(db, src_a, step_a, step_b, "PRECEDES", "s2s")
    src_b = _seed_text(db, "The ERP applies to ordering.", "rq-b")
    _edge(db, src_b, system, proc, "APPLIES_TO", "ca1")
    _edge(db, src_b, system, step_b, "APPLIES_TO", "ca2")
    # Inactive rows never count.
    _edge(db, src_b, system, step_a, "APPLIES_TO", "gone")
    db.execute(
        "UPDATE cmap.relation SET retracted_at = now() WHERE description = 'gone'"
    )
    recompute_relation_status(db)
    db.commit()
    return {"a": src_a, "b": src_b}


def test_relation_mix_counts_catch_all_and_who_does_what(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(db)
    monkeypatch.setattr(rq, "CHUNKS_PER_READ", 1)
    monkeypatch.setattr(rq, "ENTITIES_PER_READ", 2)
    mix = count_relations()
    overall = mix["overall"]
    assert overall["total"] == 5
    assert overall["by_type"] == {"APPLIES_TO": 3, "PERFORMS": 1, "PRECEDES": 1}
    assert overall["catch_all_share"] == 0.6
    assert overall["who_does_what"] == 2
    assert overall["step_to_step"] == 1
    assert overall["coverage"]["Person"] == {
        "total": 2,
        "with_relation": 1,
        "share": 0.5,
    }
    assert overall["coverage"]["Step"]["with_relation"] == 2


def test_relation_mix_is_per_function(db: Any) -> None:
    sources = _seed(db)
    fid = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('rq-sales', 'RQ Sales') "
        "RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight) "
        "VALUES (%s, %s, 1.0)",
        (_chunk_of(db, sources["a"]), fid),
    )
    db.commit()
    everything = count_relations()
    per = {f["id"]: f for f in everything["functions"]}
    assert (per[fid]["total"], per[fid]["catch_all"]) == (3, 1)
    # Coverage of a function is over its own names, and none is assigned here.
    assert per[fid]["coverage"]["Step"]["total"] == 0
    db.execute(
        "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
        "SELECT id, %s, 1 FROM cmap.entity WHERE entity_type IN ('Step', 'Person')",
        (fid,),
    )
    db.commit()
    mine = next(f for f in count_relations()["functions"] if f["id"] == fid)
    assert mine["coverage"]["Step"] == {"total": 2, "with_relation": 2, "share": 1.0}
    assert mine["coverage"]["Person"]["with_relation"] == 1
    assert everything["overall"]["total"] == 5


def test_scoped_links_count_either_endpoint_once(db: Any) -> None:
    fid = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('rq', 'RQ') RETURNING id::text"
    ).fetchone()[0]
    for index, assigned in enumerate([("person", "role"), ("role",), ()]):
        person = _entity(db, "Person", f"Person {index}")
        role = _entity(db, "Role", f"Role {index}")
        db.execute(
            "INSERT INTO cmap.person_role_map (person_entity_id, role_entity_id, origin) "
            "VALUES (%s, %s, 'admin')",
            (person, role),
        )
        for endpoint in assigned:
            db.execute(
                "INSERT INTO cmap.entity_function (entity_id, function_id, weight) "
                "VALUES (%s, %s, 1)",
                (person if endpoint == "person" else role, fid),
            )
    db.commit()
    counted = count_relations()
    assert counted["person_role_links"] == 3
    assert {f["id"]: f["person_role_links"] for f in counted["functions"]}[fid] == 2


def test_relation_mix_counts_an_unlinked_name_and_reads_no_mention(db: Any) -> None:
    sources = _seed(db)
    _relation(
        db,
        sources["b"],
        _mention(db, sources["b"], "Step", "Unlinked step", None),
        _mention(db, sources["b"], "Process", "Ordering", _entity(db, "Process", "Packing")),
        "PRECEDES",
        "unlinked",
    )
    recompute_relation_status(db)
    db.commit()
    # The mention table is far too large to read here.
    db.execute("ALTER TABLE cmap.mention RENAME TO mention_away")
    db.execute(
        "CREATE VIEW cmap.mention AS SELECT id, "
        "(1 / (random() * 0)::int)::text::uuid AS entity_id FROM cmap.mention_away"
    )
    db.commit()
    try:
        overall = count_relations()["overall"]
    finally:
        db.rollback()
        db.execute("DROP VIEW cmap.mention")
        db.execute("ALTER TABLE cmap.mention_away RENAME TO mention")
        db.commit()
    assert (overall["total"], overall["by_type"]["PRECEDES"]) == (6, 2)
    # Only a linked name has a type, so the new edge is no step-to-step edge.
    assert overall["step_to_step"] == 1
    assert overall["coverage"]["Process"]["with_relation"] == 2


def _run_waiting_count(db: Any) -> None:
    job_id = db.execute(
        "UPDATE cmap.job SET state = 'running' WHERE kind = 'relation_quality' "
        "AND state = 'queued' RETURNING id"
    ).fetchone()[0]
    db.commit()
    rq.handle_relation_quality({"id": job_id})
    db.execute(
        "UPDATE cmap.job SET state = 'done', finished_at = now() WHERE id = %s", (job_id,)
    )
    db.commit()


def test_page_uses_the_stored_result(
    db: Any, client: Any, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening the page counts nothing; an administrator's click queues one count."""
    _seed(db)
    db.execute("INSERT INTO cmap.function (key, name) VALUES ('rq-page', 'RQ Page')")
    db.commit()
    path = "/relations/quality"
    assert client.get(path, headers=admin_headers).json() == {
        "counted_at": None, "counting": False,
    }
    assert client.post(f"{path}/count", headers=admin_headers).json() == {"queued": True}
    assert client.post(f"{path}/count", headers=admin_headers).json() == {"queued": False}
    assert client.get(path, headers=admin_headers).json()["counting"] is True
    _run_waiting_count(db)

    monkeypatch.setattr(rq, "_read", lambda *_: pytest.fail("the page counted"))
    body = client.get(path, headers=admin_headers).json()
    assert body["overall"]["total"] == 5 and body["counted_at"] and not body["counting"]
    function = body["functions"][0]["id"]
    one = client.get(path, params={"function_id": function}, headers=admin_headers).json()
    assert [f["id"] for f in one["functions"]] == [function]


def test_until_the_first_count_the_page_shows_what_an_evaluation_kept(db: Any) -> None:
    db.execute(
        "INSERT INTO cmap.eval_run (graph_version, prompt_hashes, results, mean_score, models) "
        "VALUES (1, '{}', '[]', 0.5, '{\"relation_quality\": {\"person_role_links\": 7}}')"
    )
    kept = rq.stored_quality(db)
    assert kept is not None and kept["person_role_links"] == 7 and kept["counted_at"]


def test_the_count_does_not_wait_behind_reads_or_hold_up_the_syncs() -> None:
    assert worker.HANDLERS[rq.JOB] is rq.handle_relation_quality
    assert rq.JOB in worker.PRIORITY_KINDS and rq.JOB in worker.WHOLE_MAP_KINDS
    assert rq.JOB not in worker.scheduled_worker_kinds(5)


def test_one_count_a_week(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def counts() -> int:
        return int(
            db.execute("SELECT count(*) FROM cmap.job WHERE kind = 'relation_quality'").fetchone()[0]
        )

    # The night to Saturday, Sunday by day, then the night to Sunday January 3, 2027.
    for now in (datetime(2027, 1, 2, 2), datetime(2027, 1, 3, 14)):
        monkeypatch.setattr(rq, "_new_york_now", lambda now=now: now)
        chain.handle_ensure_chain({})
        assert counts() == 0
    monkeypatch.setattr(rq, "_new_york_now", lambda: datetime(2027, 1, 3, 2))
    chain.handle_ensure_chain({})
    chain.handle_ensure_chain({})
    assert counts() == 1
    _run_waiting_count(db)
    chain.handle_ensure_chain({})
    assert counts() == 1
    db.execute(
        "UPDATE cmap.job SET created_at = now() - interval '7 days' "
        "WHERE kind = 'relation_quality'"
    )
    db.commit()
    chain.handle_ensure_chain({})
    assert counts() == 2


def test_a_failed_count_leaves_the_last_result(db: Any) -> None:
    _seed(db)
    assert rq.queue_count(db)
    _run_waiting_count(db)
    before = rq.stored_quality(db)
    assert before is not None and before["overall"]["total"] == 5
    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, finished_at) "
        "VALUES ('relation_quality', '{}', 'failed', now())"
    )
    assert rq.stored_quality(db) == before
