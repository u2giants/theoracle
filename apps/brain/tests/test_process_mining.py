"""Process reality and conformance (#768 Step 9.1). Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

from brain.config import get_settings
from brain.extract.events import refresh_coverage, upsert_event
from brain.intake.retract import retract_or_delete_source_data
from brain.process_mining import (
    compute_slice,
    discover,
    due_slices,
    evaluate_rule,
    mark_regressions,
    reality_items,
    variants_for_zoom,
)

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def _ev(
    i: int, act: str, h: float, *, bounded=False, actor=None, role=None, attrs=None
):
    return {
        "id": f"e{i}",
        "activity": act,
        "at": T0 + timedelta(hours=h),
        "bounded": bounded,
        "actor": actor,
        "role": role,
        "attributes": attrs or {},
        "quote": f"q{i}",
        "source_id": "s",
    }


def _orders(db: Any, n: int, *, rework_every: int = 0) -> None:
    """Seed normalized milestones and complete coverage for synthetic cases."""
    source, chunk = _event_source(
        db, f"Miner fixture ({n} orders)", "Sales order line entered\nPO sent to factory\nInvoiced"
    )
    for i in range(n):
        key = f"9-{i}"
        line = f"{key}#1"
        days = timedelta(days=i % 20)
        milestones = [
            ("Sales order line entered", T0 + days),
            ("PO sent to factory", datetime(2026, 2, 1, tzinfo=UTC)),
            ("Invoiced", datetime(2026, 3, 1, tzinfo=UTC) + days),
        ]
        if rework_every and i % rework_every == 0:
            milestones.append(("Invoiced", datetime(2026, 3, 5, tzinfo=UTC) + days))
        for j, (activity, at) in enumerate(milestones):
            upsert_event(
                db, origin="order_history", scope="order_history", external_event_key=f"{key}/{j}",
                activity=activity, occurred_at=at, source_id=source, chunk_id=chunk, quote=activity,
                objects=[("order", key, "subject"), ("order_line", line, "subject")],
            )
        for kind, case in (("order", key), ("order_line", line)):
            refresh_coverage(
                db, scope="order_history", object_type=kind, object_key=case,
                activity_family="order_lifecycle", origin="order_history",
                completeness_kind="full_export", function_id=None, assumptions={},
            )
    db.commit()


def _event_source(db: Any, title: str, text: str) -> tuple[str, str]:
    from test_flat import _seed_text

    source = _seed_text(db, text, title)
    chunk = db.execute("SELECT id FROM cmap.chunk WHERE source_id = %s", (source,)).fetchone()[0]
    return source, str(chunk)


def test_slice_requires_30_complete_cases_and_marks_unknowns(db: Any) -> None:
    _orders(db, 29)
    snap = compute_slice(db, "order", None)
    assert not snap["coverage_qualified"]
    assert snap["dfg_edges"] == [] and snap["top_variants"] == []
    _orders(db, 31)
    snap = compute_slice(db, "order", None)
    assert snap["coverage_qualified"] and snap["qualifying_case_count"] >= 30


def test_dfg_variants_80_pct_and_rework_loop_detected() -> None:
    cases = {}
    for i in range(10):
        evs = [_ev(1, "A", 0), _ev(2, "B", 5)]
        if i < 2:
            evs += [_ev(3, "C", 6), _ev(4, "B", 9)]
        cases[("s", str(i))] = evs
    found = discover(cases, [*cases, ("s", "missing")])
    assert found["top_variants"][0]["path"] == ["A", "B"]
    assert len(variants_for_zoom(found["top_variants"], 0.8)) == 1
    assert len(variants_for_zoom(found["top_variants"], 1.0)) == 2
    assert found["rework_loops"][0]["activity"] == "B"
    edge = next(e for e in found["dfg_edges"] if (e["from"], e["to"]) == ("A", "B"))
    assert edge["cases"] == 10 and edge["median_hours"] == 5.0


def test_declarative_rules_distinguish_violation_unknown_pending_and_actor_gap() -> (
    None
):
    prec = {"rule_kind": "precedence", "activity_a": "A", "activity_b": "B"}
    assert evaluate_rule(prec, [_ev(1, "B", 1)], "full_export", False)[0] == "violated"
    assert (
        evaluate_rule(prec, [_ev(1, "B", 1)], "partial_snapshot", True)[0] == "unknown"
    )
    assert (
        evaluate_rule(prec, [_ev(1, "A", 1), _ev(2, "B", 1)], "full_export", False)[0]
        == "unknown"
    )  # tied times
    resp = {"rule_kind": "response", "activity_a": "A", "activity_b": "B"}
    assert (
        evaluate_rule(resp, [_ev(1, "A", 1)], "prospective_poll", True)[0] == "pending"
    )
    pair = {"rule_kind": "forbidden_actor_pair", "activity_a": "A", "activity_b": "B"}
    assert (
        evaluate_rule(pair, [_ev(1, "A", 1), _ev(2, "B", 2)], "full_export", False)[0]
        == "unknown"
    )
    assert (
        evaluate_rule(
            pair,
            [_ev(1, "A", 1, actor="x"), _ev(2, "B", 2, actor="x")],
            "full_export",
            False,
        )[0]
        == "violated"
    )
    thr = {
        "rule_kind": "attribute_threshold",
        "activity_a": "A",
        "filter_json": {
            "attr": "usd",
            "op": ">=",
            "value": 100,
            "require_approval_activity": "Approve",
        },
    }
    assert evaluate_rule(thr, [_ev(1, "A", 1)], "full_export", False)[0] == "unknown"
    assert (
        evaluate_rule(thr, [_ev(1, "A", 1, attrs={"usd": 500})], "full_export", False)[
            0
        ]
        == "violated"
    )
    role = {
        "rule_kind": "allowed_role",
        "activity_a": "A",
        "filter_json": {"allowed_roles": ["r1"]},
    }
    assert evaluate_rule(role, [_ev(1, "A", 1)], "full_export", False)[0] == "unknown"


def test_poll_bounds_never_fabricate_durations_and_retraction_invalidates_snapshot_and_j1(
    db: Any,
) -> None:
    cases = {("s", "1"): [_ev(1, "A", 0, bounded=True), _ev(2, "B", 4)]}
    edge = discover(cases, list(cases))["dfg_edges"][0]
    assert edge["median_hours"] is None
    mx = {
        "rule_kind": "max_duration",
        "activity_a": "A",
        "activity_b": "B",
        "max_hours": 1,
    }
    assert evaluate_rule(mx, cases[("s", "1")], "full_export", False)[0] == "unknown"
    _orders(db, 31)
    compute_slice(db, "order", None)
    db.commit()
    ids = [r[0] for r in db.execute("SELECT id::text FROM cmap.source").fetchall()]
    retract_or_delete_source_data(db, ids[:1])
    db.commit()
    assert (
        db.execute(
            "SELECT count(*) FROM cmap.process_reality_snapshot WHERE invalidated_at IS NULL"
        ).fetchone()[0]
        == 0
    )


def test_process_reality_surfaces_only_when_qualified(db: Any, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "brain_process_mining_enabled", True)
    _orders(db, 10)
    compute_slice(db, "order", None)
    db.commit()
    assert reality_items() == []
    _orders(db, 31)
    compute_slice(db, "order", None)
    db.commit()
    items = reality_items()
    assert items and items[0].startswith(
        "[OBSERVED PROCESS REALITY — qualifying cases: "
    )


def test_mining_triggers_once_per_slice_on_new_events_only(db: Any) -> None:
    _orders(db, 31)
    assert ("order", None) in due_slices(db)
    compute_slice(db, "order", None)
    db.commit()
    assert ("order", None) not in due_slices(db)  # just computed, nothing new
    db.execute(
        "UPDATE cmap.process_reality_snapshot SET computed_at = now() - interval '1 hour'"
    )
    assert ("order", None) not in due_slices(db)  # old, but no new events
    _orders(db, 33)
    assert ("order", None) in due_slices(db)


def test_coverage_regression_flags_snapshot_and_hides_it(db: Any, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "brain_process_mining_enabled", True)
    _orders(db, 31)
    assert compute_slice(db, "order", None)["coverage_qualified"]
    db.commit()
    db.execute(
        "UPDATE cmap.process_event SET retracted_at = now() "
        "WHERE origin = 'order_history' AND external_event_key = ANY(%s)",
        ([f"9-{order}/{event}" for order in range(5) for event in (1, 2)],),
    )
    from brain.extract.events import prune_coverage

    prune_coverage(db)
    assert mark_regressions(db) == 1
    db.commit()
    assert reality_items() == []


def test_rules_report_passing_and_runs_are_diffable(db: Any) -> None:
    db.execute(
        "INSERT INTO cmap.conformance_rule (name, object_type, rule_kind, activity_a, "
        "activity_b) VALUES ('invoice after PO', 'order_line', 'precedence', "
        "'PO sent to factory', 'Invoiced')"
    )
    _orders(db, 31, rework_every=10)
    first = compute_slice(db, "order_line", None)
    second = compute_slice(db, "order_line", None)
    o = first["rule_outcomes"][0]
    assert o["passing"] == o["denominator"] and o["violated"] == 0
    assert first["top_variants"] == second["top_variants"]
    assert first["rework_loops"] == second["rework_loops"]
    assert first["rework_loops"][0]["activity"] == "Invoiced"


def test_process_mining_disabled_by_default() -> None:
    assert get_settings().brain_process_mining_enabled is False


def test_replay_counts_and_order_line_membership(db: Any) -> None:
    """The miner's counts on the replay fixture equal the recorded PM4Py output,
    and every order-line case holds only its own order's events (as OCPA found)."""
    import importlib.util
    from pathlib import Path

    from brain.process_mining import discover, load_cases

    path = (
        Path(__file__).resolve().parents[1]
        / "eval/process_tools/replay/export_fixture.py"
    )
    spec = importlib.util.spec_from_file_location("export_fixture", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.build(db)
    expected_lines = {f"F-{order}#{line}" for order in range(6) for line in (1, 2)}
    for line in sorted(expected_lines):
        refresh_coverage(
            db, scope="order_history", object_type="order_line", object_key=line,
            activity_family="order_lifecycle", origin="order_history",
            completeness_kind="partial_snapshot", function_id=None, assumptions={},
        )
    cases, _ = load_cases(db, "order_line", None)
    assert set(cases) == {("order_history", line) for line in expected_lines}
    counts = {
        f"{e['from']}|{e['to']}": e["occurrences"]
        for e in discover(cases, list(cases))["dfg_edges"]
    }
    # Recorded from pm4py_dfg.py on this fixture (PM4Py 2.7.23.16).
    assert counts == {
        "Invoiced|Invoiced": 1,
        "Left factory port (ETD)|Invoiced": 4,
        "PO sent to factory|Left factory port (ETD)": 5,
        "Sales order line entered|Invoiced": 2,
        "Sales order line entered|PO sent to factory": 5,
    }
    # Membership: each line's events come only from its own order's source.
    for (_, key), evs in cases.items():
        order = key.split("#")[0]
        titles = {
            db.execute(
                "SELECT title FROM cmap.source WHERE id = %s", (e["source_id"],)
            ).fetchone()[0]
            for e in evs
        }
        assert titles == {f"Sales order {order}"}

def test_unobserved_target_cannot_count_as_kept():
    from brain.process_mining import run_rules

    conn = MagicMock()
    kinds = ["precedence", "response", "absence_after", "max_duration", "forbidden_actor_pair"]
    conn.execute.return_value.fetchall.return_value = [
        ("id", kind, kind, "A", "missing", 5, {}) for kind in kinds
    ]
    key = ("s", "case")
    outcomes, _ = run_rules(conn, "order", None, {key: [_ev(1, "A", 0)]}, [key],
                            {"kinds": {key: "full_export"}})
    assert [o["passing"] for o in outcomes] == [0] * len(kinds)
    assert outcomes[1]["violated"] == 1


def test_disabled_reads_skip_snapshot(monkeypatch):
    from brain.api.process_reality import reality

    monkeypatch.setattr(get_settings(), "brain_process_mining_enabled", False)
    assert reality() == {"slices": []}
    assert reality_items() == []


def test_agent_reality_bounds_text_and_resolves_live_evidence(monkeypatch):
    from brain.api import mcp_capabilities as caps
    from brain.api import process_reality as api

    monkeypatch.setattr(get_settings(), "brain_process_mining_enabled", True)
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    monkeypatch.setattr(api, "get_pool", lambda: pool)
    monkeypatch.setattr(caps, "get_pool", lambda: pool)
    monkeypatch.setattr(caps, "constitution_version", lambda _: 1)
    monkeypatch.setattr(caps, "provenance", lambda *args, **kwargs: [])
    label = "a" * 700
    violation = {"rule": label, "object_key": label, "evidence": [
        {"event_id": "live", "quote": "stale"}, {"event_id": "gone", "quote": "removed"}
    ]}
    row = ["snapshot", "order", None, label, 30, 0, True, False, 30, 1,
           [{"path": [label], "cumulative_share": 1}], [{"from": label, "to": label}],
           [{"activity": label}], [violation], [{"rule": label}], T0, {}]

    def execute(sql, params):
        result = MagicMock()
        if "FROM cmap.process_reality_snapshot" in sql:
            assert sql.endswith("LIMIT %s") and params == [1]
            result.fetchall.return_value = [row]
        else:
            assert "e.retracted_at IS NULL" in sql and caps.LIVE_SOURCE_SQL in sql
            assert set(params[0]) == {"live", "gone"}
            result.fetchall.return_value = [("live", "source", "current quote")]
        return result

    conn.execute.side_effect = execute
    sl = caps.get_process_reality_and_conformance({"limit": 1})["slices"][0]
    wrapped = caps.untrusted(label)
    assert sl["variants"][0]["path"] == [wrapped]
    assert sl["dfg_edges"][0] == {"from": wrapped, "to": wrapped}
    assert sl["rework_loops"][0]["activity"] == sl["rule_outcomes"][0]["rule"] == wrapped
    assert sl["violations"][0]["evidence"] == [
        {"event_id": "live", "source_id": "source", "quote": caps.untrusted("current quote")}
    ]
