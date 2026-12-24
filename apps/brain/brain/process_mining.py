"""Per-slice process reality and declarative conformance (#768 Step 9.1).

Pure deterministic Python and SQL: zero LLM calls, no PM4Py at serving time.

A slice is ``(object_type, function_id)``. It is *qualified* only with at
least 30 distinct complete cases and either 14 days of span or a full export.
Unqualified slices publish their counts and no claims at all.

Durations come only from exact (or date) timestamps; poll-bounded events
never yield a duration. Missing history, actors or attributes are reported
``unknown``, never as violations.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.extract.events import FULL_KINDS, GATE_MIN_CASES, GATE_MIN_DAYS

logger = logging.getLogger(__name__)

MINER_VERSION = "process_mining:v1"
WINDOW_DAYS = 365
TRIGGER_MIN_SECONDS = 30 * 60
ZOOM_LEVELS = (0.5, 0.8, 1.0)


# ------------------------------------------------------------------ input


def load_cases(
    conn: Any, object_type: str, function_id: str | None
) -> tuple[dict[tuple[str, str], list[dict[str, Any]]], dict[str, Any]]:
    """Live events per case of one slice, plus coverage facts.

    Returns ``(cases, coverage)``; ``cases`` maps ``(scope, key)`` to that
    case's events sorted by (time, activity, id) so ties are deterministic.
    """
    fn_clause = (
        "pc.function_id IS NULL" if function_id is None else "pc.function_id = %(fn)s"
    )
    cov = conn.execute(
        "SELECT DISTINCT ON (pc.scope_key, pc.object_key) pc.scope_key, pc.object_key, "
        "CASE WHEN pc.origin = 'clickup' AND NOT (pc.assumptions ? 'projection') "
        "THEN 'partial_snapshot' ELSE pc.completeness_kind END, "
        "pc.observed_from, pc.observed_to, pc.origin "
        "FROM cmap.process_coverage pc "
        f"WHERE pc.object_type = %(t)s AND {fn_clause} "
        "ORDER BY pc.scope_key, pc.object_key, "
        "(pc.assumptions ? 'projection') DESC, "
        "(pc.completeness_kind <> 'partial_snapshot') DESC, pc.updated_at DESC, pc.id",
        {"t": object_type, "fn": function_id},
    ).fetchall()
    cases: dict[tuple[str, str], list[dict[str, Any]]] = {}
    kinds: dict[tuple[str, str], str] = {}
    lo: datetime | None = None
    hi: datetime | None = None
    full = False
    for scope, key, kind, frm, to, _origin in cov:
        kinds[(scope, key)] = kind
        if kind == "partial_snapshot":
            continue
        lo = frm if lo is None or frm < lo else lo
        hi = to if hi is None or to > hi else hi
        full = full or kind in FULL_KINDS
    if kinds:
        rows = conn.execute(
            "SELECT eo.scope_key, eo.object_key, e.id::text, e.activity, e.occurred_at, "
            "e.occurred_at_lower, e.occurred_at_upper, e.actor_person_entity_id::text, "
            "e.actor_role_entity_id::text, e.attributes, e.quote, e.source_id::text "
            "FROM cmap.process_event_object eo JOIN cmap.process_event e "
            "ON e.id = eo.event_id AND e.retracted_at IS NULL "
            "WHERE eo.object_type = %(t)s AND eo.qualifier = 'subject' "
            "AND EXISTS (SELECT 1 FROM cmap.process_coverage pc WHERE pc.scope_key = eo.scope_key "
            "AND pc.object_type = eo.object_type AND pc.object_key = eo.object_key "
            f"AND pc.origin = e.origin AND {fn_clause}) "
            "AND COALESCE(e.attributes->>'process_step', 'true') = 'true' ",
            {"t": object_type, "fn": function_id},
        ).fetchall()
        for scope, key, eid, act, at, elo, ehi, actor, role, attrs, quote, src in rows:
            cases.setdefault((scope, key), []).append(
                {
                    "id": eid,
                    "activity": act,
                    "at": at,
                    "bounded": elo is not None or ehi is not None,
                    "actor": actor,
                    "role": role,
                    "attributes": attrs or {},
                    "quote": quote,
                    "source_id": src,
                }
            )
    for evs in cases.values():
        evs.sort(key=lambda e: (e["at"], e["activity"], e["id"]))
    span = (hi - lo).total_seconds() / 86400.0 if lo and hi else 0.0
    return cases, {"kinds": kinds, "span_days": span, "full_export": full}


def case_is_complete(kind: str | None, events: list[dict[str, Any]]) -> bool:
    return (
        kind is not None
        and kind != "partial_snapshot"
        and len(events) >= 2
        and not any(e.get("attributes", {}).get("ordering_uncertain") for e in events)
    )


def qualify(cases: dict, coverage: dict) -> tuple[list, int, bool]:
    """(complete case keys, excluded/unknown count, qualified?)."""
    complete = [
        k for k, evs in cases.items() if case_is_complete(coverage["kinds"].get(k), evs)
    ]
    excluded = len(coverage["kinds"]) - len(complete)
    ok = len(complete) >= GATE_MIN_CASES and (
        coverage["span_days"] >= GATE_MIN_DAYS or coverage["full_export"]
    )
    return complete, excluded, ok


# ------------------------------------------------------------- discovery


def _hours(a: dict[str, Any], b: dict[str, Any]) -> float | None:
    if (
        a["bounded"]
        or b["bounded"]
        or a.get("attributes", {}).get("duration_excluded")
        or b.get("attributes", {}).get("duration_excluded")
    ):
        return None  # poll bounds never fabricate a duration
    return (b["at"] - a["at"]).total_seconds() / 3600.0


def _p90(values: list[float]) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(0.9 * (len(s) - 1))))]


def discover(cases: dict, keys: list) -> dict[str, Any]:
    """DFG edges, ranked variants with cumulative share, rework loops."""
    edges: dict[tuple[str, str], dict[str, Any]] = {}
    variants: Counter = Counter()
    loops: dict[str, dict[str, Any]] = {}
    for k in keys:
        evs = cases.get(k)
        if not evs:
            continue
        seq = tuple(e["activity"] for e in evs)
        variants[seq] += 1
        for a, b in zip(evs, evs[1:], strict=False):
            edge = edges.setdefault(
                (a["activity"], b["activity"]),
                {"cases": set(), "hours": [], "event_ids": [], "n": 0},
            )
            edge["cases"].add(k)
            edge["n"] += 1
            h = _hours(a, b)
            if h is not None:
                edge["hours"].append(h)
            if len(edge["event_ids"]) < 20:
                edge["event_ids"].append([a["id"], b["id"]])
        seen: dict[str, dict[str, Any]] = {}
        for e in evs:
            if e["activity"] in seen:
                loop = loops.setdefault(e["activity"], {"cases": 0, "hours": []})
                loop["cases"] += 1
                h = _hours(seen[e["activity"]], e)
                if h is not None:
                    loop["hours"].append(h)
            seen[e["activity"]] = e
    dfg = []
    for (a, b), v in sorted(
        edges.items(), key=lambda kv: (-len(kv[1]["cases"]), kv[0])
    ):
        item: dict[str, Any] = {
            "from": a,
            "to": b,
            "cases": len(v["cases"]),
            "occurrences": v["n"],
            "event_ids": v["event_ids"],
        }
        if v["hours"]:
            item["median_hours"] = round(median(v["hours"]), 1)
            item["p90_hours"] = round(_p90(v["hours"]), 1)
        else:
            item["median_hours"] = None  # unknown: no exact timestamps
        dfg.append(item)
    total = sum(variants.values()) or 1
    ranked = []
    cum = 0
    for seq, n in sorted(variants.items(), key=lambda kv: (-kv[1], kv[0])):
        cum += n
        ranked.append(
            {"path": list(seq), "cases": n, "cumulative_share": round(cum / total, 4)}
        )
    rework = [
        {
            "activity": act,
            "cases": v["cases"],
            "median_hours": round(median(v["hours"]), 1) if v["hours"] else None,
        }
        for act, v in sorted(loops.items(), key=lambda kv: (-kv[1]["cases"], kv[0]))
    ]
    return {"dfg_edges": dfg, "top_variants": ranked, "rework_loops": rework}


def variants_for_zoom(top_variants: list[dict[str, Any]], share: float) -> list:
    """The smallest prefix of ranked variants that covers ``share`` of cases."""
    out = []
    for v in top_variants:
        out.append(v)
        if v["cumulative_share"] >= share:
            break
    return out


# ------------------------------------------------------------ conformance


def _first(evs: list[dict[str, Any]], act: str) -> dict[str, Any] | None:
    return next((e for e in evs if e["activity"] == act), None)


def _ev_ref(e: dict[str, Any]) -> dict[str, str]:
    return {"event_id": e["id"], "quote": e["quote"]}


def evaluate_rule(  # noqa: C901 - over the limit before the check existed
    rule: dict[str, Any], evs: list[dict[str, Any]], kind: str | None, open_case: bool
) -> tuple[str, list[dict[str, str]]]:
    """``(status, evidence)`` with status passing|violated|unknown|pending."""
    a, b = rule["activity_a"], rule.get("activity_b")
    rk = rule["rule_kind"]
    ea, eb = _first(evs, a), (_first(evs, b) if b else None)
    full_history = kind in FULL_KINDS
    if rk == "precedence":  # b requires an earlier a
        if eb is None:
            return "passing", []
        if ea is not None and (ea["at"], ea["activity"]) <= (eb["at"], eb["activity"]):
            if ea["at"] == eb["at"]:
                return "unknown", [_ev_ref(ea), _ev_ref(eb)]  # tied: order unproven
            return "passing", []
        if not full_history:
            return "unknown", [_ev_ref(eb)]
        return "violated", [_ev_ref(eb)] + ([_ev_ref(ea)] if ea else [])
    if rk == "response":  # a must be followed by b
        if ea is None:
            return "passing", []
        if eb is not None and eb["at"] >= ea["at"]:
            return "passing", []
        return ("pending" if open_case else "violated"), [_ev_ref(ea)]
    if rk == "absence_after":  # no b after a
        if ea is None:
            return "passing", []
        later = [e for e in evs if e["activity"] == b and e["at"] > ea["at"]]
        return (
            ("violated", [_ev_ref(ea), _ev_ref(later[0])]) if later else ("passing", [])
        )
    if rk == "max_duration":
        if ea is None:
            return "passing", []
        if eb is None:
            return ("pending" if open_case else "unknown"), [_ev_ref(ea)]
        h = _hours(ea, eb)
        if h is None:
            return "unknown", [_ev_ref(ea), _ev_ref(eb)]
        if h > float(rule["max_hours"]):
            return "violated", [_ev_ref(ea), _ev_ref(eb)]
        return "passing", []
    if rk == "forbidden_actor_pair":
        if ea is None or eb is None:
            return "passing", []
        if not ea["actor"] or not eb["actor"]:
            return "unknown", [_ev_ref(ea), _ev_ref(eb)]
        if ea["actor"] == eb["actor"]:
            return "violated", [_ev_ref(ea), _ev_ref(eb)]
        return "passing", []
    if rk == "attribute_threshold":
        f = rule.get("filter_json") or {}
        if ea is None:
            return "passing", []
        raw = ea["attributes"].get(f.get("attr"))
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return "unknown", [_ev_ref(ea)]
        limit = float(f.get("value", 0))
        over = {
            ">=": val >= limit,
            ">": val > limit,
            "<=": val <= limit,
            "<": val < limit,
        }
        if not over.get(f.get("op", ">="), False):
            return "passing", []
        need = f.get("require_approval_activity")
        if need and _first(evs, need) is None:
            return ("pending" if open_case else "violated"), [_ev_ref(ea)]
        return "passing", []
    if rk == "allowed_role":
        allowed = set((rule.get("filter_json") or {}).get("allowed_roles") or [])
        if ea is None:
            return "passing", []
        if not ea["role"]:
            return "unknown", [_ev_ref(ea)]
        return ("passing", []) if ea["role"] in allowed else ("violated", [_ev_ref(ea)])
    return "unknown", []


def run_rules(
    conn: Any,
    object_type: str,
    function_id: str | None,
    cases: dict,
    keys: list,
    coverage: dict,
) -> tuple[list, list]:
    """Per-rule outcome counts and the non-passing entries (with quotes)."""
    rules = conn.execute(
        "SELECT id::text, name, rule_kind, activity_a, activity_b, max_hours, filter_json "
        "FROM cmap.conformance_rule WHERE active AND object_type = %s "
        "AND (function_id IS NULL OR function_id IS NOT DISTINCT FROM %s) ORDER BY name",
        (object_type, function_id),
    ).fetchall()
    observed = {e["activity"] for k in keys for e in cases[k]}
    outcomes, entries = [], []
    for rid, name, rk, a, b, mh, fj in rules:
        rule = {
            "rule_kind": rk,
            "activity_a": a,
            "activity_b": b,
            "max_hours": mh,
            "filter_json": fj or {},
        }
        tally: Counter = Counter()
        for k in keys:
            evs = cases[k]
            open_case = coverage["kinds"].get(k) not in FULL_KINDS
            status, ev = evaluate_rule(rule, evs, coverage["kinds"].get(k), open_case)
            if status == "passing" and b and b not in observed:
                status = "unknown"
            tally[status] += 1
            if status != "passing" and len(entries) < 500:
                entries.append(
                    {
                        "rule": name,
                        "status": status,
                        "object_key": k[1],
                        "denominator": len(keys),
                        "evidence": ev,
                    }
                )
        outcomes.append(
            {
                "rule_id": rid,
                "rule": name,
                "denominator": len(keys),
                **{
                    s: tally.get(s, 0)
                    for s in ("passing", "violated", "unknown", "pending")
                },
            }
        )
    return outcomes, entries


# ------------------------------------------------------------- snapshot


def case_hash(keys: list) -> str:
    return hashlib.sha256(json.dumps(sorted(map(list, keys))).encode()).hexdigest()


def compute_slice(
    conn: Any, object_type: str, function_id: str | None
) -> dict[str, Any]:
    """Compute and store one snapshot. Does not commit."""
    from brain.intake.mail_copies import (
        current_rights_version,
        require_current_report_inputs,
    )

    rights_version = current_rights_version(conn)
    cases, coverage = load_cases(conn, object_type, function_id)
    keys, excluded, ok = qualify(cases, coverage)
    snap: dict[str, Any] = {
        "object_type": object_type,
        "function_id": function_id,
        "qualifying_case_count": len(keys),
        "excluded_unknown_count": excluded,
        "coverage_qualified": ok,
        "case_count": len(coverage["kinds"]),
        "top_variants": [],
        "dfg_edges": [],
        "rework_loops": [],
        "violations": [],
        "rule_outcomes": [],
        "variant_count": 0,
    }
    if ok:  # zero claims while unqualified
        found = discover(cases, keys)
        snap.update(found)
        snap["variant_count"] = len(found["top_variants"])
        snap["rule_outcomes"], snap["violations"] = run_rules(
            conn, object_type, function_id, cases, keys, coverage
        )
    newest = max((e["at"] for k in keys for e in cases[k]), default=None)
    manifest = {
        "miner_version": MINER_VERSION,
        "input_case_hash": case_hash(keys),
        "replay_status": "pending",
        "assumptions": "dates at noon UTC; ties ordered by activity name; "
        "poll-bounded transitions carry no duration",
    }
    require_current_report_inputs(conn, rights_version)
    conn.execute(
        "UPDATE cmap.process_reality_snapshot SET invalidated_at = now() "
        "WHERE object_type = %s AND function_id IS NOT DISTINCT FROM %s "
        "AND invalidated_at IS NULL",
        (object_type, function_id),
    )
    row = conn.execute(
        "INSERT INTO cmap.process_reality_snapshot (object_type, function_id, window_days, "
        "qualifying_case_count, excluded_unknown_count, coverage_qualified, case_count, "
        "variant_count, top_variants, dfg_edges, rework_loops, violations, rule_outcomes, "
        "replay_manifest, input_case_hash, input_event_max) VALUES "
        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id::text",
        (
            object_type,
            function_id,
            WINDOW_DAYS,
            snap["qualifying_case_count"],
            excluded,
            ok,
            snap["case_count"],
            snap["variant_count"],
            Json(snap["top_variants"]),
            Json(snap["dfg_edges"]),
            Json(snap["rework_loops"]),
            Json(snap["violations"]),
            Json(snap["rule_outcomes"]),
            Json(manifest),
            manifest["input_case_hash"],
            newest,
        ),
    ).fetchone()
    snap["id"] = row[0]
    return snap


def mark_regressions(conn: Any) -> int:
    """Flag current snapshots whose slice no longer qualifies. Does not commit."""
    rows = conn.execute(
        "SELECT id::text, object_type, function_id::text FROM cmap.process_reality_snapshot "
        "WHERE invalidated_at IS NULL AND coverage_qualified AND NOT coverage_regressed"
    ).fetchall()
    n = 0
    for sid, ot, fn in rows:
        cases, coverage = load_cases(conn, ot, fn)
        _, _, ok = qualify(cases, coverage)
        if not ok:
            conn.execute(
                "UPDATE cmap.process_reality_snapshot SET coverage_regressed = true "
                "WHERE id = %s",
                (sid,),
            )
            n += 1
    return n


def due_slices(conn: Any) -> list[tuple[str, str | None]]:
    """Slices that qualify and have new events since their last snapshot,
    at most once per 30 minutes per slice."""
    slices = conn.execute(
        "SELECT DISTINCT object_type, function_id::text FROM cmap.process_coverage"
    ).fetchall()
    due = []
    for ot, fn in slices:
        cases, coverage = load_cases(conn, ot, fn)
        keys, _, ok = qualify(cases, coverage)
        last = conn.execute(
            "SELECT computed_at, input_case_hash, input_event_max "
            "FROM cmap.process_reality_snapshot WHERE object_type = %s "
            "AND function_id IS NOT DISTINCT FROM %s AND invalidated_at IS NULL "
            "ORDER BY computed_at DESC LIMIT 1",
            (ot, fn),
        ).fetchone()
        if not ok:
            continue
        newest = max((e["at"] for k in keys for e in cases[k]), default=None)
        if last is None:
            due.append((ot, fn))
            continue
        recent = conn.execute(
            "SELECT now() - %s < make_interval(secs => %s)",
            (last[0], TRIGGER_MIN_SECONDS),
        ).fetchone()[0]
        if recent:
            continue
        if last[1] != case_hash(keys) or last[2] != newest:
            due.append((ot, fn))
    return due


def run_process_mining(settings: Settings | None = None) -> dict[str, Any]:
    cfg = settings if settings is not None else get_settings()
    out: dict[str, Any] = {"enabled": cfg.brain_process_mining_enabled, "slices": []}
    if not cfg.brain_process_mining_enabled:
        return out
    with get_pool(cfg).connection() as conn:
        out["regressed"] = mark_regressions(conn)
        for ot, fn in due_slices(conn):
            snap = compute_slice(conn, ot, fn)
            out["slices"].append(
                {
                    "object_type": ot,
                    "qualified": snap["coverage_qualified"],
                    "cases": snap["qualifying_case_count"],
                }
            )
        conn.commit()
    return out


def handle_process_mining(job: dict[str, Any]) -> None:
    logger.info("process_mining %s: %s", job.get("id"), run_process_mining())


def maybe_queue_process_mining(settings: Settings | None = None) -> bool:
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_process_mining_enabled:
        return False
    with get_pool(cfg).connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'process_mining', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'process_mining' "
            "AND (state IN ('queued', 'running') "
            "OR finished_at > now() - make_interval(secs => %s))) RETURNING id",
            (TRIGGER_MIN_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None


# ------------------------------------------------------------ answer path


def reality_items(object_types: list[str] | None = None) -> list[str]:
    """Answer-context lines for qualified, current, non-regressed snapshots only."""
    if not get_settings().brain_process_mining_enabled:
        return []
    with get_pool().connection() as conn:
        if (
            conn.execute(
                "SELECT to_regclass('cmap.process_reality_snapshot')"
            ).fetchone()[0]
            is None
        ):
            return []
        rows = conn.execute(
            "SELECT s.object_type, f.name, s.qualifying_case_count, "
            "s.excluded_unknown_count, s.top_variants, s.rework_loops, s.rule_outcomes "
            "FROM cmap.process_reality_snapshot s LEFT JOIN cmap.function f "
            "ON f.id = s.function_id WHERE s.invalidated_at IS NULL "
            "AND s.coverage_qualified AND NOT s.coverage_regressed "
            "ORDER BY s.object_type"
        ).fetchall()
    items: list[str] = []
    for ot, fname, n, m, variants, loops, outcomes in rows:
        if object_types and ot not in object_types:
            continue
        items.append(
            f"[OBSERVED PROCESS REALITY — qualifying cases: {n}, excluded/unknown: {m}] "
            f"{ot}{' / ' + fname if fname else ''}"
        )
        for v in variants_for_zoom(variants or [], 0.8)[:5]:
            items.append(
                f"  path ({v['cases']} cases, cum {v['cumulative_share']:.0%}): "
                + " → ".join(v["path"])
            )
        for lp in (loops or [])[:3]:
            items.append(f"  rework: {lp['activity']} repeated in {lp['cases']} cases")
        for o in outcomes or []:
            items.append(
                f"  rule {o['rule']}: violated {o['violated']}, unknown {o['unknown']}, "
                f"pending {o['pending']}, passing {o['passing']} of {o['denominator']}"
            )
    return items


__all__ = [
    "ZOOM_LEVELS",
    "compute_slice",
    "discover",
    "evaluate_rule",
    "handle_process_mining",
    "load_cases",
    "mark_regressions",
    "maybe_queue_process_mining",
    "qualify",
    "reality_items",
    "run_process_mining",
    "variants_for_zoom",
]

_ = defaultdict  # kept for future grouping helpers
