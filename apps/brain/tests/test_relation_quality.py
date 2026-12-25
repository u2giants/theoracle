"""#768 Step 3.4 gate: the relation-mix metric. Synthetic data only."""

from __future__ import annotations

from typing import Any

from test_flat import _seed_text
from test_project import _chunk_of, _entity, _mention, _relation

from brain.relation_quality import relation_mix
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


def test_relation_mix_counts_catch_all_and_who_does_what(db: Any) -> None:
    _seed(db)
    mix = relation_mix(db)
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
    scoped = relation_mix(db, fid)
    assert scoped["overall"]["total"] == 3
    assert scoped["overall"]["catch_all"] == 1
    assert [f["id"] for f in scoped["functions"]] == [fid]
    everything = relation_mix(db)
    per = {f["id"]: f for f in everything["functions"]}
    assert per[fid]["total"] == 3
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
    assert relation_mix(db, fid)["person_role_links"] == 2
    assert relation_mix(db)["person_role_links"] == 3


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
    scans = "SELECT seq_scan + idx_scan FROM pg_stat_xact_user_tables WHERE relid = 'cmap.mention'::regclass"
    before = db.execute(scans).fetchone()
    overall = relation_mix(db)["overall"]
    assert db.execute(scans).fetchone() == before, "the mention table is far too large to read here"
    assert (overall["total"], overall["by_type"]["PRECEDES"]) == (6, 2)
    # Only a linked name has a type, so the new edge is no step-to-step edge.
    assert overall["step_to_step"] == 1
    assert overall["coverage"]["Process"]["with_relation"] == 2
