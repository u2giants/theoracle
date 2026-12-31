"""Opt-in proactive jobs (#768 Step 8.1).

Four jobs, each off until BOTH ``BRAIN_PROACTIVE_JOBS_ENABLED=true`` and its
own ``cmap.proactive_job.enabled`` row are on:

* ``daily_stream_anomalies`` — what changed in the last 24 hours.
* ``role_change_gap_trigger`` — people whose role changed become open questions.
* ``doctor_remediate`` — retry failed passages, re-embed missing vectors,
  flag stalled connectors and unmapped people.
* ``offboarding_handover_check`` — departed people who still own flows or decisions.

Every run is written to ``cmap.proactive_run``. That table IS the admin feed:
``GET /proactive/runs`` reads it and ``/map/sources`` shows it. Nothing is
sent anywhere. A run with zero findings is ``skipped`` and the feed hides it.
No job sends a Teams message.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg.types.json import Json

from brain.config import Settings, get_settings
from brain.constitution import sanitize
from brain.db import get_pool
from brain.intake import clickup_docs_daily
from brain.llm import message_content, parse_json_reply
from brain.recommend.follow_up import recent_results
from brain.stage_chat import stage_chat
from brain.visibility import source_visible_sql, visible_names

logger = logging.getLogger(__name__)

MAX_RUN_SECONDS = 30 * 60
TICK_INTERVAL_SECONDS = 1800
# Conservative ceiling for one summary call (small prompt, short reply).
SUMMARY_CALL_USD = 0.02
# A reembed of N chunks costs about this much per chunk (embedding only).
REEMBED_USD_PER_CHUNK = 0.00002
RETRY_USD_PER_CHUNK = 0.0032
STALL_HOURS = 6
SUMMARY_SEAT = "reports"
PROMPT_PATH = Path(__file__).parent / "prompts" / "proactive_summary.md"


class ProactiveError(RuntimeError):
    """Raised when a proactive run cannot finish."""


class Budget:
    """Spend and time guard for one run; a step that would exceed it is skipped."""

    def __init__(self, max_usd: float) -> None:
        self.max_usd = max_usd
        self.spent = 0.0
        self.started = time.monotonic()

    def allows(self, usd: float) -> bool:
        if time.monotonic() - self.started > MAX_RUN_SECONDS:
            return False
        return self.spent + usd <= self.max_usd + 1e-9

    def spend(self, usd: float) -> None:
        self.spent += usd


# ------------------------------------------------------------------ helpers


def _exists(conn: Any, regclass: str) -> bool:
    return bool(
        conn.execute("SELECT to_regclass(%s) IS NOT NULL", (regclass,)).fetchone()[0]
    )


def _has_column(conn: Any, table: str, column: str) -> bool:
    return bool(
        conn.execute(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'cmap' AND table_name = %s AND column_name = %s)",
            (table, column),
        ).fetchone()[0]
    )


def _open_question(
    conn: Any,
    question: str,
    why: str,
    entity_ids: list[str],
    department: str | None = None,
    source_ids: list[str] | None = None,
) -> bool:
    """Insert one ``open`` question unless the same question already exists in any state.

    ``source_ids``: every document it quotes from; ``None`` when it quotes none.
    """
    row = conn.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, department, "
        "source_ids) SELECT %s, %s, %s::uuid[], 'open', %s, %s::uuid[] WHERE NOT EXISTS ("
        "  SELECT 1 FROM cmap.open_question WHERE question = %s) "
        "RETURNING id",
        (question, why, entity_ids, department, source_ids, question),
    ).fetchone()
    return row is not None


# ------------------------------------------------------------------ jobs


def daily_stream_anomalies(
    conn: Any, budget: Budget, settings: Settings
) -> dict[str, Any]:
    """Last 24h: contradictions, precedents, glossary drift, connectors, plus gauges."""
    findings: list[dict[str, Any]] = []
    source_ids: set[str] = set()
    graph_row = conn.execute("SELECT MAX(graph_version) FROM cmap.community").fetchone()
    graph_version = graph_row[0] if graph_row else None

    # The feed is shared, so every document must be open to everyone (#2081, #2428).
    visible, visible_params = source_visible_sql("s")
    rows = conn.execute(
        "SELECT ct.id::text, ct.kind, ct.summary, array_agg(DISTINCT ch.source_id::text) "
        "FROM cmap.contradiction ct "
        "JOIN cmap.relation r ON r.id IN (ct.relation_a, ct.relation_b) "
        "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
        "JOIN cmap.source s ON s.id = ch.source_id "
        "WHERE ct.detected_at > now() - interval '24 hours' AND ct.status = 'open' "
        f"GROUP BY ct.id HAVING bool_and({visible}) LIMIT 50",
        visible_params,
    ).fetchall()
    for cid, kind, summary, srcs in rows:
        findings.append(
            {"type": "new_contradiction", "id": cid, "kind": kind, "text": summary}
        )
        source_ids.update(srcs or [])

    if _exists(conn, "cmap.decision_record"):
        rows = conn.execute(
            "SELECT d.id::text, d.kind, d.title, d.source_id::text FROM cmap.decision_record d "
            "JOIN cmap.source s ON s.id = d.source_id "
            "WHERE d.created_at > now() - interval '24 hours' AND d.retracted_at IS NULL "
            f"AND {visible} ORDER BY d.created_at DESC LIMIT 50",
            visible_params,
        ).fetchall()
        for did, kind, title, sid in rows:
            findings.append(
                {"type": "new_precedent", "id": did, "kind": kind, "text": title}
            )
            source_ids.add(sid)
        from brain.api.decisions import stale_precedent_count  # noqa: PLC0415

        stale = stale_precedent_count(conn)
        if stale:
            findings.append({"type": "stale_precedents", "count": stale})

    if _exists(conn, "cmap.business_term"):
        rows = conn.execute(
            "SELECT t.id::text, t.term, t.evidence_source_ids::text[] FROM cmap.business_term t "
            "WHERE t.status = 'proposed' AND t.updated_at > now() - interval '24 hours' "
            "AND NOT EXISTS (SELECT 1 FROM unnest(t.evidence_source_ids) AS used(id) "
            f"WHERE NOT EXISTS (SELECT 1 FROM cmap.source s WHERE s.id = used.id AND {visible})) "
            "LIMIT 50",
            visible_params,
        ).fetchall()
        for tid, term, evidence_ids in rows:
            source_ids.update(evidence_ids)
            findings.append({"type": "glossary_drift", "id": tid, "text": term})

    rows = conn.execute(
        "SELECT origin, status, last_error FROM cmap.connector_state "
        "WHERE status NOT IN ('healthy', 'paused')"
    ).fetchall()
    for origin, status, error in rows:
        findings.append(
            {
                "type": "connector_degraded",
                "origin": origin,
                "status": status,
                "text": (error or "")[:200],
            }
        )

    # #520 J3: whether a carried-out recommendation worked.
    for result in recent_results(conn):
        # Withdrawing one of its sources then withdraws this summary too.
        source_ids.update(result.pop("source_ids"))
        findings.append(result)

    # Gauges from other steps, each only when that step's data exists.
    row = conn.execute(
        "SELECT accepted, mean_score, models #> '{relation_quality,overall,catch_all_share}' "
        "FROM cmap.eval_run "
        "ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    if row is not None:
        # #768 Step 5.5: the latest gate result always reaches the admin feed.
        findings.append(
            {
                "type": "eval_gate_result",
                "accepted": bool(row[0]),
                "mean_score": row[1],
            }
        )
        if row[2] is not None:
            findings.append(
                {
                    "type": "catch_all_relation_share",
                    "share": row[2],
                }
            )
    if _exists(conn, "cmap.process_reality_snapshot") and _has_column(
        conn, "process_reality_snapshot", "coverage_regressed"
    ):
        count = conn.execute(
            "SELECT count(*) FROM cmap.process_reality_snapshot "
            "WHERE coverage_regressed AND invalidated_at IS NULL"
        ).fetchone()[0]
        if count:
            findings.append({"type": "coverage_regressed", "count": count})

    if not findings:
        return {"findings": [], "summary_md": "", "source_ids": []}
    summary = _plain_summary(findings)
    if budget.allows(SUMMARY_CALL_USD):
        try:
            summary = summarize(findings, settings) or summary
            budget.spend(SUMMARY_CALL_USD)
        except ProactiveError as exc:
            logger.warning("proactive summary fell back to plain list: %s", exc)
    summary += f"\n\n_Graph version {graph_version}._" if graph_version else ""
    return {
        "findings": findings,
        "summary_md": summary,
        "source_ids": sorted(source_ids),
    }


def _plain_summary(findings: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for f in findings:
        label = f["type"]
        if label == "eval_gate_result":
            label = "eval_gate_passed" if f["accepted"] else "eval_gate_failed"
        counts[label] = counts.get(label, 0) + 1
    return "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in sorted(counts.items()))


def summarize(findings: list[dict[str, Any]], settings: Settings) -> str:
    """One short summary call on the reports seat; every text field sanitized."""
    clean = [
        {k: (sanitize(v, 300) if isinstance(v, str) else v) for k, v in f.items()}
        for f in findings[:60]
    ]
    prompt = PROMPT_PATH.read_text(encoding="utf-8").replace(
        "{{findings_json}}", json.dumps(clean, ensure_ascii=False, default=str)
    )
    body = stage_chat(
        SUMMARY_SEAT,
        [{"role": "user", "content": prompt}],
        settings,
        temperature=0,
        max_tokens=600,
        response_format={"type": "json_object"},
        timeout=120.0,
        error_cls=ProactiveError,
        label="proactive summary",
        missing_model="no reports seat configured",
    )
    try:
        parsed = parse_json_reply(message_content(body))
    except ValueError as exc:
        raise ProactiveError(str(exc)) from exc
    return str(parsed.get("summary_md") or "") if isinstance(parsed, dict) else ""


def role_change_gap_trigger(
    conn: Any, budget: Budget, settings: Settings
) -> dict[str, Any]:
    """People whose mapped role changed in the last 24h → structured open questions."""
    del budget, settings
    findings: list[dict[str, Any]] = []
    if not _has_column(conn, "person_role_map", "role_changed_at"):
        return {"findings": [], "summary_md": "", "source_ids": []}
    rows = conn.execute(
        "SELECT p.id::text, p.canonical_name, nr.id::text, nr.canonical_name, "
        "orl.id::text, orl.canonical_name "
        "FROM cmap.person_role_map m "
        "JOIN cmap.entity p ON p.id = m.person_entity_id "
        "JOIN cmap.entity nr ON nr.id = m.role_entity_id "
        "LEFT JOIN cmap.entity orl ON orl.id = m.previous_role_entity_id "
        "WHERE m.role_changed_at > now() - interval '24 hours' "
        "AND m.previous_role_entity_id IS NOT NULL"
    ).fetchall()
    shown = visible_names(conn, {row[i] for row in rows for i in (0, 2, 4)})
    for pid, person, new_id, new_role, old_id, old_role in rows:
        if not {pid, new_id, old_id} <= shown.keys():
            continue
        question = (
            f"{person} moved from {old_role} to {new_role}. Who now does the work "
            f"{old_role} used to own, and what changes for {new_role}?"
        )
        entity_ids = [x for x in (pid, old_id, new_id) if x]
        created = _open_question(
            conn,
            question,
            "role change detected by the directory or role lifting",
            entity_ids,
        )
        findings.append(
            {
                "type": "role_change",
                "person_entity_id": pid,
                "from": old_role,
                "to": new_role,
                "question_created": created,
            }
        )
    summary = (
        f"- {len(findings)} role change(s) queued as open questions" if findings else ""
    )
    return {"findings": findings, "summary_md": summary, "source_ids": []}


def doctor_remediate(conn: Any, budget: Budget, settings: Settings) -> dict[str, Any]:
    """Self-healing: retry failed passages, re-embed missing vectors, flag stalls."""
    del settings
    findings: list[dict[str, Any]] = []
    # 1. Sources whose failed passages can be retried (re-queue relations).
    rows = conn.execute(
        "SELECT c.source_id::text, count(DISTINCT e.chunk_id) "
        "FROM cmap.extraction e JOIN cmap.chunk c ON c.id = e.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        "WHERE e.stage = 'relations' AND e.error IS NOT NULL AND s.retracted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM cmap.job j WHERE j.kind IN ('classify_extract','relations') "
        "  AND j.payload->>'source_id' = c.source_id::text AND j.state IN ('queued','running')) "
        "GROUP BY c.source_id ORDER BY count(*) LIMIT 50"
    ).fetchall()
    for sid, failed in rows:
        cost = failed * RETRY_USD_PER_CHUNK
        if not budget.allows(cost):
            findings.append(
                {"type": "retry_deferred_budget", "source_id": sid, "chunks": failed}
            )
            continue
        conn.execute(
            "INSERT INTO cmap.job (kind, payload) VALUES ('relations', jsonb_build_object('source_id', %s::text))",
            (sid,),
        )
        budget.spend(cost)
        findings.append({"type": "retry_queued", "source_id": sid, "chunks": failed})
    # 2. Chunks of live sources with no vector → one missing-only reembed.
    missing = conn.execute(
        "SELECT count(*) FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
        "WHERE c.embedding IS NULL AND c.text <> '' AND s.retracted_at IS NULL "
        "AND s.origin IS DISTINCT FROM 'clickup_activity'"
    ).fetchone()[0]
    if missing:
        cost = missing * REEMBED_USD_PER_CHUNK
        waiting = conn.execute(
            "SELECT 1 FROM cmap.job WHERE kind = 'reembed' AND state IN ('queued','running')"
        ).fetchone()
        if waiting:
            findings.append({"type": "reembed_already_queued", "chunks": missing})
        elif budget.allows(cost):
            conn.execute(
                "INSERT INTO cmap.job (kind, payload) VALUES ('reembed', '{\"missing_only\": true}'::jsonb)"
            )
            budget.spend(cost)
            findings.append({"type": "reembed_queued", "chunks": missing})
        else:
            findings.append({"type": "reembed_deferred_budget", "chunks": missing})
    # 3. Stalled connectors (flag only).
    rows = conn.execute(
        "SELECT cs.origin, cs.status, cs.last_success_at FROM cmap.connector_state cs "
        "WHERE status <> 'paused' AND (last_success_at IS NULL OR "
        "last_success_at < now() - make_interval(hours => %s)) AND EXISTS ("
        "  SELECT 1 FROM cmap.intake_roster r WHERE r.active AND cs.origin = ANY(r.origins))",
        (STALL_HOURS,),
    ).fetchall()
    for origin, status, last in rows:
        findings.append(
            {
                "type": "connector_stalled",
                "origin": origin,
                "status": status,
                "last_success_at": last.isoformat() if last else None,
            }
        )
    for late in clickup_docs_daily.without_success(conn):
        findings.append(
            {
                "type": "connector_stalled",
                "origin": late["stage"],
                "status": "late",
                "last_success_at": late["last_success_at"],
            }
        )
    # 4. Person entities with no role mapping (flag only, count).
    if _exists(conn, "cmap.person_role_map"):
        unmapped = conn.execute(
            "SELECT count(*) FROM cmap.entity e WHERE e.entity_type = 'Person' "
            "AND e.mention_count > 0 AND NOT EXISTS (SELECT 1 FROM cmap.person_role_map m "
            "WHERE m.person_entity_id = e.id)"
        ).fetchone()[0]
        if unmapped:
            findings.append({"type": "unmapped_people", "count": unmapped})
    summary = _plain_summary(findings) if findings else ""
    return {"findings": findings, "summary_md": summary, "source_ids": []}


def offboarding_handover_check(
    conn: Any, budget: Budget, settings: Settings
) -> dict[str, Any]:
    """Departed employees who still appear on active flows or decisions."""
    del budget, settings
    findings: list[dict[str, Any]] = []
    from brain.extract.normalize import normalize_name  # noqa: PLC0415

    source_ids: set[str] = set()
    gone = conn.execute(
        "SELECT id::text, COALESCE(name, '') FROM public.employees "
        "WHERE disabled_at IS NOT NULL AND disabled_at > now() - interval '30 days'"
    ).fetchall()
    for employee_id, name in gone:
        key = normalize_name(name, "Person")
        if not key:
            continue
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT entity_id::text FROM cmap.entity_alias "
                "WHERE entity_type = 'Person' AND normalized_name = %s",
                (key,),
            ).fetchall()
        ]
        if not ids:
            continue
        flows = conn.execute(
            "SELECT DISTINCT pf.id::text, pf.title, pf.sources::text[] FROM cmap.process_flow pf "
            "JOIN cmap.flow_step fs ON fs.flow_id = pf.id "
            "WHERE pf.lifecycle_state NOT IN ('deprecated','superseded') "
            "AND (fs.observed_person_entity_ids && %s::uuid[] "
            "  OR fs.performer_entity_id = ANY(%s::uuid[])) LIMIT 20",
            (ids, ids),
        ).fetchall()
        decisions: list[tuple] = []
        if _exists(conn, "cmap.decision_record"):
            decisions = conn.execute(
                "SELECT id::text, title, source_id::text FROM cmap.decision_record "
                "WHERE retracted_at IS NULL AND lifecycle_state = 'active' "
                "AND decider_person_entity_id = ANY(%s::uuid[]) LIMIT 20",
                (ids,),
            ).fetchall()
        if not flows and not decisions:
            continue
        quoted = {sid for flow in flows for sid in flow[2] or []}
        quoted.update(d[2] for d in decisions if d[2])
        source_ids.update(quoted)
        titles = [f[1] for f in flows] + [d[1] for d in decisions]
        question = (
            f"{name} has left. Who now owns: "
            + "; ".join(titles[:5])
            + ("…" if len(titles) > 5 else "")
            + "?"
        )
        created = _open_question(
            conn,
            question,
            "offboarding: departed person still owns active work",
            ids,
            source_ids=sorted(quoted),
        )
        findings.append(
            {
                "type": "handover_needed",
                "employee_id": employee_id,
                "flows": [f[0] for f in flows],
                "decisions": [d[0] for d in decisions],
                "question_created": created,
            }
        )
    summary = (
        f"- {len(findings)} departed person(s) still own active flows or decisions"
        if findings
        else ""
    )
    return {
        "findings": findings,
        "summary_md": summary,
        "source_ids": sorted(source_ids),
    }


JOBS = {
    "daily_stream_anomalies": daily_stream_anomalies,
    "role_change_gap_trigger": role_change_gap_trigger,
    "doctor_remediate": doctor_remediate,
    "offboarding_handover_check": offboarding_handover_check,
}


# ------------------------------------------------------------------ runner


def _cron_due(cron: str, last_run: datetime | None, now: datetime) -> bool:
    """Minimal daily cron check: ``M H * * *`` is due once per day after H:M UTC."""
    parts = cron.split()
    try:
        minute, hour = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return False
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now < slot:
        return False
    return last_run is None or last_run < slot


def run_job(
    key: str, settings: Settings | None = None, *, force: bool = False
) -> dict[str, Any]:
    """Run one job if both switches allow it; write one ``proactive_run`` row."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_proactive_jobs_enabled:
        return {"status": "off", "reason": "BRAIN_PROACTIVE_JOBS_ENABLED is false"}
    with get_pool().connection() as conn:
        job = conn.execute(
            "SELECT enabled, max_usd_per_run, delivery FROM cmap.proactive_job WHERE key = %s",
            (key,),
        ).fetchone()
        if job is None:
            raise ProactiveError(f"unknown proactive job {key}")
        if not job[0]:
            return {"status": "off", "reason": "job disabled"}
        budget = Budget(float(job[1]))
        started = datetime.now(UTC)
        try:
            result = JOBS[key](conn, budget, cfg)
            findings = result["findings"]
            status = "done" if findings else "skipped"
            run_id = conn.execute(
                "INSERT INTO cmap.proactive_run (job_key, status, summary_md, findings, "
                "estimated_usd, started_at, finished_at, source_ids) "
                "VALUES (%s, %s, %s, %s, %s, %s, now(), %s::uuid[]) RETURNING id::text",
                (
                    key,
                    status,
                    result["summary_md"],
                    Json(findings),
                    budget.spent,
                    started,
                    result["source_ids"],
                ),
            ).fetchone()[0]
            error = None
        except Exception as exc:  # noqa: BLE001 - record the failure, never crash the tick
            conn.rollback()
            status, error = "failed", str(exc)[:500]
            run_id = conn.execute(
                "INSERT INTO cmap.proactive_run (job_key, status, started_at, finished_at, "
                "error, estimated_usd) VALUES (%s, 'failed', %s, now(), %s, %s) RETURNING id::text",
                (key, started, error, budget.spent),
            ).fetchone()[0]
        conn.execute(
            "UPDATE cmap.proactive_job SET last_run_at = now() WHERE key = %s", (key,)
        )
        conn.commit()
    # delivery='teams_admin' is accepted in the schema but this step sends
    # nothing: the admin feed is the only delivery (Teams briefings deferred, #520 I4).
    return {
        "status": status,
        "run_id": run_id,
        "estimated_usd": budget.spent,
        "error": error,
    }


def handle_proactive_tick(job: dict[str, Any]) -> None:
    """Worker job ``proactive_tick``: run every enabled job that is due."""
    payload = job.get("payload") or {}
    cfg = get_settings()
    if not cfg.brain_proactive_jobs_enabled:
        return
    only = payload.get("job_key")
    now = datetime.now(UTC)
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT key, schedule_cron, last_run_at FROM cmap.proactive_job WHERE enabled"
        ).fetchall()
    for key, cron, last in rows:
        if only and key != only:
            continue
        if only or _cron_due(cron, last, now):
            logger.info("proactive %s: %s", key, run_job(key, cfg))


def maybe_queue_proactive_tick(settings: Settings | None = None) -> bool:
    """Queue one tick every 30 minutes, only while the global switch is on."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.brain_proactive_jobs_enabled:
        return False
    with get_pool().connection() as conn:
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'proactive_tick', '{}'::jsonb "
            "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'proactive_tick' "
            "AND (state IN ('queued','running') "
            "OR created_at > now() - make_interval(secs => %s))) RETURNING id",
            (TICK_INTERVAL_SECONDS,),
        ).fetchone()
        conn.commit()
    return row is not None


def feed(conn: Any, limit: int = 20) -> list[dict[str, Any]]:
    """The admin feed: latest non-invalidated, non-skipped runs, newest first."""
    cur = conn.execute(
        "SELECT r.id::text, r.job_key, j.name, r.status, r.summary_md, r.findings, "
        "r.estimated_usd, r.started_at, r.finished_at, r.error "
        "FROM cmap.proactive_run r JOIN cmap.proactive_job j ON j.key = r.job_key "
        "WHERE r.invalidated_at IS NULL AND r.status <> 'skipped' "
        "ORDER BY r.started_at DESC LIMIT %s",
        (limit,),
    )
    names = [d.name for d in cur.description]
    out = []
    for row in cur.fetchall():
        item = dict(zip(names, row, strict=True))
        for k in ("started_at", "finished_at"):
            if item[k] is not None:
                item[k] = item[k].isoformat()
        out.append(item)
    return out
