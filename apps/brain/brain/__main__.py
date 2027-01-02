"""Run the API, the worker loops, or both."""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import gettempdir
from types import FrameType
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from fastapi.responses import JSONResponse
from psycopg import Connection
from psycopg.rows import TupleRow
from pydantic import TypeAdapter, ValidationError

from brain import decisions, embed, kept_log, llm, route_guard
from brain.config import Settings, get_settings, openrouter_api_key
from brain.daily_spending import check_operational_spending, cost_by_purpose
from brain.db import (
    INTAKE_BACKFILL_LANE,
    INTAKE_LANE,
    INTERVIEW_LANE,
    MAIN_LANE,
    end_job_reads,
)
from brain.intake.gate import _request_cost
from brain.intake.spend import usd_per_token
from brain.main import app
from brain.migrate import after_start_up, migrate
from brain.passage_index import keep_signatures_cached, run_backfill
from brain.seats import ops_seat
from brain.stage_chat import stage_chat
from brain.worker import (
    CLASSIFY_READER_KINDS,
    FRESH_READER_KINDS,
    LINKER_KINDS,
    READER_KINDS,
    WHOLE_MAP_KINDS,
    is_draining,
    relations_worker_kinds,
    run_worker,
    scheduled_worker_kinds,
    wait_for_boot_time,
)
from ops.db import connect
from ops.extract_observations import (
    ContextChanged,
    ObservationDraft,
    ReadInput,
    extract_observations,
)
from ops.fold_obligations import (
    BlindDecision,
    BlindInput,
    deliver_once,
    rebuild_obligations,
    verify_before_alert,
)
from ops.migrate import migrate as migrate_ops
from ops.queue import (
    BudgetExceeded,
    JobLease,
    OutcomeUnknown,
    Queue,
    RightsWithdrawn,
    _check_lease,
    check_rights,
    consume,
    worker_ready,
)
from ops.triage import (
    ModelProvenance,
    PrivateVerdict,
    TriageDecision,
    triage_revision,
)

HOST = "0.0.0.0"
PORT = 8000
WORKER_READY = Path(gettempdir()) / "oracle-worker-ready"


class _InvalidReply(ValueError):
    pass


def _ask_ops[T](
    settings: Settings, seat: str, model: str, backup: str | None,
    prompt: str, evidence: object, adapter: TypeAdapter[T],
    before_send: Callable[[dict[str, object]], None],
) -> T:
    def parse(content: str) -> T:
        try:
            parsed = llm.parse_json_reply(content)
            try:
                return adapter.validate_python(parsed)
            except ValidationError:
                if isinstance(parsed, dict) and isinstance(parsed.get("observations"), list):
                    return adapter.validate_python(parsed["observations"])
                raise
        except (ValueError, ValidationError) as exc:
            raise _InvalidReply("invalid operational reply") from exc

    reply = stage_chat(
        seat,
        [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(evidence, default=str)},
        ],
        settings, model=model, fallback_model=backup, timeout=25,
        error_cls=_InvalidReply, label=seat, temperature=None, max_tokens=2500,
        parse=parse, before_send=before_send,
    )
    return parse(llm.message_content(reply))


class _ReadContext(Exception):
    def __init__(self, prompt: str, data: ReadInput) -> None:
        self.prompt = prompt
        self.data = data


def _capture_read(prompt: str, data: ReadInput) -> tuple[ObservationDraft, ...]:
    raise _ReadContext(prompt, data)


_TRIAGE_DOMAINS = (
    "licensing",
    "sampling",
    "production",
    "shipping",
    "sales",
    "design",
    "finance",
    "general",
)
_TRIAGE_QUESTIONS: dict[str, dict[str, object]] = {
    "private_talk": {
        "type": "choice",
        "instructions": (
            "Does this message contain personal health, illness, PTO/vacation/leave, family, "
            "pay, salary, tax, bank, retirement, hiring/firing, individual performance, or "
            "freelancer rate details about a named or identifiable person?"
        ),
        "criteria": {
            "yes": "Contains personal, health, PTO/leave, family, pay, tax, bank, HR, performance, or freelancer-charge info.",
            "no": "Purely company business: products, orders, samples, licensing, production, shipping, schedules, greetings, or system notices.",
        },
    },
    "is_operations": {
        "type": "choice",
        "instructions": (
            "Does this message concern POP Creations / Spruce Line wholesale importing operations "
            "(orders, production POs, samples, licensing approvals, buyers, factories, shipping, customs, or business rules)?"
        ),
        "criteria": {
            "yes": "Relates to wholesale product development, licensing, sampling, production, orders, shipping, or business operations.",
            "no": "Purely social chatter, spam, marketing newsletters, or unrelated non-operational content.",
        },
    },
    "is_automated_alert": {
        "type": "choice",
        "instructions": "Is this an automated notification, bot alert, newsletter, or machine-generated status digest?",
        "criteria": {
            "yes": "Machine-generated alert, bounce, calendar auto-notice, or automated newsletter.",
            "no": "Written by a human colleague, customer, licensor, factory, or partner.",
        },
    },
    "business_domain": {
        "type": "choice",
        "instructions": "Choose the single closest POP business domain for this message.",
        "criteria": {domain: f"Primarily about {domain}." for domain in _TRIAGE_DOMAINS},
    },
}


def _embed_ops_span_rows(
    settings: Settings,
    conn: Connection[TupleRow],
    rows: list[tuple[int, str]],
) -> int:
    """Embed newly arriving non-bridged ops.evidence_span rows via POP Admin ops_embed."""
    if not rows:
        return 0
    model, _ = ops_seat(settings, "ops_embed")
    api_key = openrouter_api_key(settings) if model else None
    if not model or not api_key:
        return 0
    texts = [text[:12000] for _, text in rows]
    try:
        response = httpx.post(
            f"{embed.OPENROUTER_BASE_URL}/embeddings",
            headers={"Authorization": f"Bearer {api_key}"},
            json=embed._embeddings_payload(texts, settings, model, input_type="document"),
            timeout=15.0,
        )
        response.raise_for_status()
        vectors, _ = embed._parse_embeddings(response.json(), texts)
    except Exception as exc:
        logging.getLogger(__name__).warning("ops_embed failed: %s", type(exc).__name__)
        return 0
    updated = 0
    with conn.transaction(), conn.cursor() as cur:
        for (span_id, _), vector in zip(rows, vectors, strict=True):
            if len(vector) != settings.brain_embed_dims:
                continue
            cur.execute(
                "UPDATE ops.evidence_span SET embedding = %s::public.halfvec(1024) "
                "WHERE id = %s AND embedding IS NULL",
                (embed.vector_literal(vector), span_id),
            )
            updated += cur.rowcount
    return updated


def _embed_fresh_ops_spans(settings: Settings, conn: Connection[TupleRow], *, limit: int = 32) -> int:
    """Backfill embeddings only for newly arrived non-bridged spans that passed privacy gates."""
    rows = conn.execute(
        """
        SELECT s.id, s.span_text
        FROM ops.evidence_span s
        JOIN ops.evidence_revision r ON r.id = s.revision_id AND r.erased_at IS NULL
        JOIN ops.evidence_item i ON i.id = s.evidence_id
        CROSS JOIN LATERAL ops.evidence_access(i.id, NULL) a
        WHERE s.embedding IS NULL
          AND a.usable_for_reasoning
          AND s.span_text IS NOT NULL AND length(btrim(s.span_text)) > 0
          AND coalesce(r.raw_meta->>'bridged_from', '') = ''
          AND r.recorded_at >= '2027-01-01T16:00:00Z'::timestamptz
          AND (
              a.raw_display_allowed
              OR EXISTS (
                  SELECT 1 FROM ops.triage_result t
                  WHERE t.evidence_id = s.evidence_id
                    AND t.revision_id = s.revision_id
                    AND NOT t.needs_span_cut
              )
          )
        ORDER BY s.id DESC
        LIMIT %s
        """,
        (limit,),
    ).fetchall()
    return _embed_ops_span_rows(settings, conn, [(int(r[0]), str(r[1])) for r in rows])


_TRIAGE_WINDOW_CHARS = 8000
_TRIAGE_OVERLAP_CHARS = 200


def _triage_windows(text: str) -> list[str]:
    if len(text) <= _TRIAGE_WINDOW_CHARS:
        return [text]
    step = _TRIAGE_WINDOW_CHARS - _TRIAGE_OVERLAP_CHARS
    return [text[i : i + _TRIAGE_WINDOW_CHARS] for i in range(0, len(text), step)]


def _triage_one_window(
    settings: Settings, model: str, backup: str | None, window: str,
) -> tuple[TriageDecision, ModelProvenance]:
    if decisions.is_decision_model(model, settings):
        body = decisions.post_decision(
            window,
            _TRIAGE_QUESTIONS,
            settings=settings,
            label="ops_triage",
            model=model,
            backup_model=backup,
            timeout=20.0,
        )
        answers = body["answers"]
        priv_probs = answers["private_talk"]["probabilities"]
        yes_p = float(priv_probs.get("yes", 1.0))
        no_p = float(priv_probs.get("no", 0.0))
        verdict: PrivateVerdict = (
            "no" if yes_p < 0.05 and no_p >= 0.90 else ("yes" if yes_p >= 0.50 else "uncertain")
        )
        ops_probs = answers["is_operations"]["probabilities"]
        auto_probs = answers["is_automated_alert"]["probabilities"]
        dom_probs = answers["business_domain"]["probabilities"]
        domain = max(_TRIAGE_DOMAINS, key=lambda d: float(dom_probs.get(d, 0.0)))
        return (
            TriageDecision(
                private_talk_verdict=verdict,
                is_operations=float(ops_probs.get("yes", 0.0)) >= 0.50,
                business_domain=domain,
                is_automated_alert=float(auto_probs.get("yes", 0.0)) >= 0.50,
            ),
            ModelProvenance(model, "openrouter"),
        )
    with llm.operational_usage() as usage:
        decision = _ask_ops(
            settings,
            "ops_triage",
            model,
            backup,
            (
                "Classify the message and return JSON with keys: "
                "private_talk_verdict ('yes'|'no'|'uncertain'), is_operations (bool), "
                "business_domain (string), is_automated_alert (bool). "
                "Use 'uncertain' whenever you cannot give a clear 'no' on privacy."
            ),
            {"text": window},
            TypeAdapter(TriageDecision),
            lambda _payload: None,
        )
    return decision, ModelProvenance(usage.model or model, usage.host or "configured")


def _run_live_triage(
    settings: Settings, model: str, backup: str | None, text: str,
) -> tuple[TriageDecision, ModelProvenance]:
    """Screen every window of the full message via POP Admin ops_triage; fail closed on privacy."""
    windows = _triage_windows(text)
    worst_privacy: PrivateVerdict = "no"
    any_ops = False
    all_automated = True
    chosen_domain = "general"
    provenance = ModelProvenance(model, "openrouter")
    for window in windows:
        decision, provenance = _triage_one_window(settings, model, backup, window)
        if decision.private_talk_verdict == "yes":
            worst_privacy = "yes"
        elif decision.private_talk_verdict == "uncertain" and worst_privacy == "no":
            worst_privacy = "uncertain"
        if decision.is_operations:
            any_ops = True
            if chosen_domain == "general" and decision.business_domain != "general":
                chosen_domain = decision.business_domain
        if not decision.is_automated_alert:
            all_automated = False
    return (
        TriageDecision(
            private_talk_verdict=worst_privacy,
            is_operations=any_ops,
            business_domain=chosen_domain,
            is_automated_alert=all_automated,
        ),
        provenance,
    )


def _ensure_triaged(
    queue: Queue,
    settings: Settings,
    revisions: list[int] | None,
    evidence: int | None,
) -> bool:
    """Triage untriaged job revisions via ops_triage; fail closed if unavailable."""
    with connect(queue.dsn) as conn:
        pending = conn.execute(
            """
            SELECT r.evidence_id, r.id, r.body_text
            FROM ops.evidence_revision r
            CROSS JOIN LATERAL ops.evidence_access(r.evidence_id, NULL) a
            WHERE r.erased_at IS NULL AND a.usable_for_reasoning
              AND r.body_text IS NOT NULL AND length(btrim(r.body_text)) > 0
              AND (%s::bigint[] IS NULL OR r.id = ANY(%s))
              AND (%s::bigint IS NULL OR r.evidence_id = %s)
              AND NOT EXISTS (
                  SELECT 1 FROM ops.triage_result t
                  WHERE t.evidence_id = r.evidence_id AND t.revision_id = r.id
              )
            ORDER BY r.id
            """,
            (revisions, revisions, evidence, evidence),
        ).fetchall()
    if not pending:
        return True
    triage_model, triage_backup = ops_seat(settings, "ops_triage")
    if not triage_model:
        return False
    for ev_id, rev_id, body_text in pending:
        decision, provenance = _run_live_triage(settings, triage_model, triage_backup, str(body_text))

        def _return_decision(_prompt: str, _text: str, resolved: TriageDecision = decision) -> TriageDecision:
            return resolved

        with connect(queue.dsn) as conn:
            triage_revision(
                conn,
                int(ev_id),
                int(rev_id),
                model=provenance,
                decision_fn=_return_decision,
            )
    return True


def _read_job(
    queue: Queue, settings: Settings, lease: JobLease, stop: threading.Event,
    tick: Callable[[], None],
) -> bool:
    seat = "ops_extract"
    model, backup = ops_seat(settings, seat)
    if not model:
        stop.wait(5)
        return False
    with connect(queue.dsn) as conn:
        check_rights(conn, lease, lock=False)
        raw_revisions = lease.payload.get("batch_ids") or (
            [lease.payload["revision_id"]] if "revision_id" in lease.payload else None
        )
        revisions = [int(v) for v in raw_revisions] if isinstance(raw_revisions, list) else None
        raw_evidence = lease.payload.get("evidence_id")
        evidence = int(raw_evidence) if isinstance(raw_evidence, int) and not isinstance(raw_evidence, bool) else None
        if revisions is None and evidence is None:
            raise RightsWithdrawn("observation job requires an evidence reference")
    if not _ensure_triaged(queue, settings, revisions, evidence):
        stop.wait(5)
        return False
    ceiling = _spend_limit(settings)
    with connect(queue.dsn) as conn:
        check_rights(conn, lease, lock=False)
        day = datetime.now(ZoneInfo("America/New_York")).date()
        spent_today = sum((Decimal(str(usd)) for _, _, usd, _ in cost_by_purpose(conn, day, day)), Decimal(0))
        if ceiling > 0 and spent_today < ceiling:
            unembedded = conn.execute(
                """
                SELECT s.id, s.span_text
                FROM ops.readable_obligation_span s
                JOIN ops.evidence_revision r ON r.id = s.revision_id AND r.erased_at IS NULL
                WHERE s.embedding IS NULL
                  AND s.span_text IS NOT NULL AND length(btrim(s.span_text)) > 0
                  AND coalesce(r.raw_meta->>'bridged_from', '') = ''
                  AND (%s::bigint[] IS NULL OR s.revision_id = ANY(%s))
                  AND (%s::bigint IS NULL OR s.evidence_id = %s)
                ORDER BY s.id
                """,
                (revisions, revisions, evidence, evidence),
            ).fetchall()
            if unembedded:
                _embed_ops_span_rows(settings, conn, [(int(r[0]), str(r[1])) for r in unembedded])
        spans = conn.execute(
            """SELECT s.id FROM ops.readable_obligation_span s
               JOIN ops.triage_result t
                 ON t.evidence_id = s.evidence_id AND t.revision_id = s.revision_id
               WHERE s.said_at IS NOT NULL AND t.reading_tier = 'deep'
                 AND (%s::bigint[] IS NULL OR s.revision_id = ANY(%s))
                 AND (%s::bigint IS NULL OR s.evidence_id = %s)
               ORDER BY s.id""",
            (revisions, revisions, evidence, evidence),
        ).fetchall()
    maximum = _item_limit()
    observation_list = TypeAdapter(list[ObservationDraft])
    for (span_id,) in spans:
        if stop.is_set():
            return False
        tick()
        if not _read_item(queue, settings, lease, span_id, seat, model, backup, ceiling, maximum,
                          observation_list, stop):
            return False
    return True


def _read_item(
    queue: Queue, settings: Settings, lease: JobLease, span_id: int,
    seat: str, model: str, backup: str | None, ceiling: Decimal, maximum: Decimal,
    observation_list: TypeAdapter[list[ObservationDraft]], stop: threading.Event,
) -> bool:
    with connect(queue.dsn) as conn:
        snapshot_version = check_rights(conn, lease, lock=False, span_id=span_id)
        try:
            extract_observations(
                conn, span_id, model=ModelProvenance(seat, "unassigned"),
                reader_fn=_capture_read,
            )
        except _ReadContext as captured:
            context = captured
        else:
            return True
        available = _queue_limit(conn, ceiling)
    try:
        item = queue.begin_item(lease, span_id, seat, available, maximum)
    except BudgetExceeded:
        stop.wait(15)
        return False
    if item is None:
        return True
    attempt, version = item
    if snapshot_version != version:
        queue.record_interrupted_item(lease, span_id, attempt, Decimal(0), rejected=True)
        raise RightsWithdrawn("rights changed during the evidence read")
    send_deadline = time.monotonic() + 55
    sends = 0

    def before_send(payload: dict[str, object]) -> None:
        nonlocal sends
        _check_send(usage, payload, maximum)
        with connect(queue.dsn) as conn:
            _check_lease(conn, lease)
            if check_rights(conn, lease, lock=False, span_id=span_id) != version:
                raise RightsWithdrawn("evidence rights changed before provider dispatch")
        if time.monotonic() >= send_deadline or sends >= 6:
            raise OutcomeUnknown("could not reserve another provider call")
        sends += 1

    try:
        with llm.operational_usage() as usage:
            schema_text = json.dumps(observation_list.json_schema(), separators=(",", ":"))
            drafts = _ask_ops(
                settings,
                seat,
                model,
                backup,
                (
                    context.prompt
                    + "\nReturn ONLY a raw JSON array of observations (return [] if none), "
                    "with no markdown fences or prose, matching this JSON Schema:\n"
                    + schema_text
                ),
                asdict(context.data),
                observation_list,
                before_send,
            )
    except Exception as exc:
        rejected = not usage.unknown and not usage.host and (
            isinstance(exc, (RightsWithdrawn, BudgetExceeded)) or llm.is_billing_refusal(exc)
            or getattr(exc, "http_status", None) == 429
        )
        queue.record_interrupted_item(
            lease, span_id, attempt, Decimal(str(usage.usd)), rejected=rejected,
        )
        if isinstance(exc, BudgetExceeded) and not rejected:
            raise OutcomeUnknown("no budget left to retry a billed request") from exc
        if rejected and not isinstance(exc, RightsWithdrawn):
            stop.wait(5)
            return False
        raise
    if not usage.host:
        queue.record_interrupted_item(
            lease, span_id, attempt, Decimal(str(usage.usd)), rejected=False,
        )
        raise OutcomeUnknown("provider returned no price or provenance")
    provenance = ModelProvenance(usage.model, usage.host)

    def apply(conn: Connection[TupleRow]) -> bool:
        try:
            extract_observations(
                conn, span_id, model=provenance, expected=context.data,
                reader_fn=lambda _prompt, _current: tuple(drafts),
            )
        except ContextChanged:
            return False
        return True

    return queue.finish_item(
        lease, span_id, attempt, version, Decimal(str(usage.usd)), provenance, apply,
        keep_reservation=usage.unknown,
    )


def _check_send(usage: llm.OperationalUsage, payload: dict[str, object], maximum: Decimal) -> None:
    """A charged retry must fit alongside all earlier replies in the reservation."""
    if usage.unknown:
        raise OutcomeUnknown("previous provider charge is unknown")
    # For an unpriced route, allow only the full, untouched reservation.
    prices = usd_per_token(str(payload.get("model", "")))
    bound = Decimal(str(_request_cost(payload, prices))) if prices else maximum
    if Decimal(str(usage.usd)) + bound > maximum:
        raise BudgetExceeded("request would exceed the reserved item budget")


def _queue_limit(conn: Connection[TupleRow], ceiling: Decimal) -> Decimal:
    day = datetime.now(ZoneInfo("America/New_York")).date()
    outside_queue = sum(
        (Decimal(str(usd)) for _, purpose, usd, _ in cost_by_purpose(
            conn, day, day,
        ) if not purpose.startswith("ops ")),
        Decimal(0),
    )
    return max(Decimal(0), ceiling - outside_queue)


def _item_limit() -> Decimal:
    maximum = Decimal(os.getenv("OPS_MAX_ITEM_USD", "0.25"))
    if not maximum.is_finite() or maximum <= 0:
        raise ValueError("OPS_MAX_ITEM_USD must be positive and finite")
    return maximum


def _spend_limit(settings: Settings) -> Decimal:
    configured = os.getenv("OPS_DAILY_LIMIT_USD")
    default = settings.brain_old_work_daily_limit_usd
    limit = Decimal(configured) if configured else Decimal(str(default)) if default is not None else Decimal(0)
    if not limit.is_finite() or limit < 0:
        raise ValueError("OPS_DAILY_LIMIT_USD must be finite and nonnegative")
    return limit


def _maintenance(settings: Settings, stop: threading.Event, dsn: str) -> None:
    from ops.analytics_igraph import refresh_workspace_analytics
    from ops.conformance import run_conformance
    from ops.spine.runner import refresh_spine

    next_analytics = next_refresh = 0.0
    after_request = ""
    while not stop.is_set():
        if time.monotonic() >= next_refresh:
            try:
                with connect(dsn) as conn:
                    if os.getenv("OPS_SPINE_DESIGNFLOW_DATABASE_URL") or os.getenv("DFLOW_DIRECTORY_DATABASE_URL"):
                        refresh_spine(conn)
                    run_conformance(conn, datetime.now(UTC))
                next_refresh = time.monotonic() + 1800
            except Exception as exc:
                logging.getLogger(__name__).warning("Operational refresh: %s", type(exc).__name__)
        try:
            with connect(dsn) as conn:
                with conn.transaction():
                    rebuild_obligations(conn)
                employee = os.getenv("OPS_ANALYTICS_EMPLOYEE_ID")
                if employee and time.monotonic() >= next_analytics:
                    with conn.transaction():
                        refresh_workspace_analytics(conn, UUID(employee))
                    next_analytics = time.monotonic() + 86400
                limit = _spend_limit(settings)
                spent = float(limit)
                if limit and settings.brain_web_base_url and settings.brain_shared_token:
                    spent = check_operational_spending(conn, settings, float(limit))
                if spent < float(limit) and not stop.is_set():
                    _embed_fresh_ops_spans(settings, conn)
                if spent < float(limit) and settings.brain_proactive_jobs_enabled and not stop.is_set():
                    after_request = _check_overdue(settings, conn, after_request)
        except Exception as exc:
            logging.getLogger(__name__).warning("Operational maintenance: %s", type(exc).__name__)
        stop.wait(60)


def _check_overdue(settings: Settings, conn: Connection[TupleRow], after_request: str = "") -> str:
    seat = "ops_blind_verify"
    model, backup = ops_seat(settings, seat)
    if not model or not settings.brain_shared_token or not settings.brain_web_base_url:
        return ""
    now = datetime.now(UTC)
    with conn.transaction():
        pending = conn.execute(
            """SELECT s.request_key, s.due_at,
                      'overdue:' || s.request_key || ':' || extract(epoch FROM s.due_at)::text
               FROM ops.obligation_state s
               WHERE s.state = 'open_in_held_evidence' AND s.due_at < %s
                 AND NOT EXISTS (SELECT FROM ops.alert_outbox o WHERE o.alert_key =
                    'overdue:' || s.request_key || ':' || extract(epoch FROM s.due_at)::text)
               ORDER BY s.request_key <= %s, s.request_key LIMIT 1""", (now, after_request),
        ).fetchone()
    if pending is None:
        return ""
    request, _, key = pending
    with conn.transaction():
        rights = conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton").fetchone()

        def check_version(*, lock: bool = False) -> bool:
            query = "SELECT rights_version FROM ops.privacy_state WHERE singleton"
            if lock:
                query += " FOR SHARE"
            return conn.execute(query).fetchone() == rights

        def before_send(payload: dict[str, object]) -> None:
            _check_send(usage, payload, maximum)
            if not check_version():
                raise RightsWithdrawn("alert evidence rights changed")

        def verify(prompt: str, data: BlindInput) -> BlindDecision:
            with connect(settings.database_url) as ledger:
                available = _queue_limit(ledger, _spend_limit(settings))
                job_id, attempt = Queue.reserve_verification(ledger, seat, available, maximum)
            success = False
            try:
                decision = _ask_ops(
                    settings, seat, model, backup,
                    prompt + "\nReturn a JSON object with verdict and supporting_span_ids.",
                    asdict(data), TypeAdapter(BlindDecision), before_send,
                )
                success = True
                return decision
            finally:
                with connect(settings.database_url) as ledger:
                    Queue.settle(
                        ledger, attempt, Decimal(str(usage.usd)),
                        ModelProvenance(usage.model or model, usage.host or "unknown"),
                        keep_reservation=usage.unknown,
                    )
                    if success:
                        ledger.execute("UPDATE ops.job SET status = 'done' WHERE id = %s", (job_id,))

        maximum = _item_limit()
        with llm.operational_usage() as usage:
            verified = verify_before_alert(conn, request, cutoff_at=now, verifier_fn=verify)
    if verified.alert_allowed:
        deliver_once(
            conn, key, lambda: route_guard.send_to_owner(
                "Oracle verified an overdue request. Review open requests in the Oracle map.", settings,
            ), authorized=lambda: check_version(lock=True),
        )
    elif verified.alert_suppressed_reason not in {
        "incomplete_coverage", "evidence_changed", "not_open_and_overdue",
    }:
        with conn.transaction():
            conn.execute(
                """INSERT INTO ops.alert_outbox (alert_key, outcome) VALUES (%s, 'suppressed')
                   ON CONFLICT DO NOTHING""", (key,),
            )
    return str(request)


def _start_ops(settings: Settings, stop: threading.Event, instance: UUID) -> list[threading.Thread]:
    dsn = settings.database_url or os.environ["DATABASE_URL"]
    migrate_ops(dsn)
    queue = Queue(dsn)
    def run(lease: JobLease, event: threading.Event, tick: Callable[[], None]) -> bool:
        return _read_job(queue, settings, lease, event, tick)


    return [
        *(threading.Thread(target=consume, args=(queue, stop, instance, lane, run),
                           name=f"ops-{lane}", daemon=True)
          for lane in ("fresh", "general")),
        threading.Thread(target=_maintenance, args=(settings, stop, dsn),
                         name="ops-maintenance", daemon=True),
    ]


def _worker_probe() -> bool:
    try:
        if not WORKER_READY.is_file():
            return False
        with connect(get_settings().database_url) as conn:
            return worker_ready(conn, UUID(WORKER_READY.read_text().split()[0]))
    except Exception:
        return False


@app.get("/health/ready", include_in_schema=False)
def _serving_ready() -> JSONResponse:
    seat = getattr(app.state, "ops_answer_seat", None)
    try:
        available = bool(seat and seat.synthesize and seat.ready and seat.ready())
    except Exception:
        available = False
    return _api_ready(answer_ready=available)


def _api_ready(*, answer_ready: bool = True) -> JSONResponse:
    from brain.proactive import STALL_HOURS

    db_ready = workers_ready = connectors_ready = False
    try:
        with connect(get_settings().database_url) as conn:
            db_ready = conn.execute("SELECT to_regclass('ops.job') IS NOT NULL").fetchone() == (True,)
            workers_ready = conn.execute(
                """SELECT EXISTS (
                       SELECT FROM ops.worker_heartbeat
                       WHERE checked_at >= clock_timestamp() - interval '90 seconds'
                       GROUP BY instance HAVING count(*) = 2
                   )"""
            ).fetchone() == (True,)
            connectors_ready = conn.execute(
                """SELECT NOT EXISTS (
                       SELECT FROM cmap.intake_roster r
                       CROSS JOIN LATERAL unnest(r.origins) AS active(origin)
                       LEFT JOIN cmap.connector_state c ON c.origin = active.origin
                       WHERE r.active AND c.status IS DISTINCT FROM 'paused'
                         AND (c.status IS DISTINCT FROM 'healthy' OR c.last_success_at IS NULL
                              OR c.last_success_at < now() - make_interval(hours => %s))
                   )""", (STALL_HOURS,),
            ).fetchone() == (True,)
    except Exception:
        pass
    return JSONResponse(
        {"db": db_ready, "worker": workers_ready, "connectors": connectors_ready, "answer": answer_ready},
        status_code=200 if db_ready and workers_ready and connectors_ready and answer_ready else 503,
    )


@app.get("/version", include_in_schema=False)
def _live_version() -> dict[str, str]:
    sha = os.getenv("ORACLE_IMAGE_SHA", "")
    worker = ""
    try:
        with connect(get_settings().database_url) as conn:
            row = conn.execute(
                """SELECT image_sha FROM ops.worker_heartbeat
                   WHERE checked_at >= clock_timestamp() - interval '90 seconds'
                   GROUP BY instance, image_sha HAVING count(*) = 2
                   ORDER BY min(checked_at) DESC LIMIT 1"""
            ).fetchone()
            if row is not None:
                worker = str(row[0])
    except Exception:
        pass
    return {"sha": sha, "worker_sha": worker}


def _drain_seconds() -> int:
    return min(1795, max(0, int(os.getenv("BRAIN_DRAIN_SECONDS", "55"))))


def _reader_kinds(n: int) -> tuple[str, ...]:
    """Reader 0 reads new sources; odd readers read first, even ones classify first."""
    if n == 0:
        return FRESH_READER_KINDS
    return READER_KINDS if n % 2 else CLASSIFY_READER_KINDS


def _warm_searches() -> None:
    """Load what the first question reads; a failure never stops the start (#1920)."""
    try:
        keep_signatures_cached()
    except Exception as exc:
        logging.getLogger(__name__).warning("start-up warm-up failed: %s", exc)


class _Server(uvicorn.Server):
    """uvicorn, ending the jobs' statements the moment the stop signal arrives."""

    def __init__(self, config: uvicorn.Config, stop: threading.Event) -> None:
        super().__init__(config)
        self.stop = stop
        self.drain_started: float | None = None

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # Here, not after serving: uvicorn first waits for the open requests (#1920).
        if self.drain_started is None:
            self.drain_started = time.monotonic()
        self.stop.set()
        # Not a daemon: the process does not end before the cancel is sent.
        threading.Thread(target=end_job_reads, name="stop-reads").start()
        super().handle_exit(sig, frame)


def _serve(stop: threading.Event) -> float | None:
    # No log setup of its own, so a failed request reaches the kept log too (#2601).
    config = uvicorn.Config(
        app, host=HOST, port=PORT, log_config=None, timeout_graceful_shutdown=_drain_seconds(),
    )
    server = _Server(config, stop)
    server.run()
    if not server.started:
        sys.exit(3)  # as ``uvicorn.run`` does
    return server.drain_started


def _worker_threads(settings: Settings, stop: threading.Event) -> list[threading.Thread]:
    # Read before any worker can claim a job (#1226).
    booted_at = wait_for_boot_time(stop)
    if stop.is_set():
        return []
    lanes = [MAIN_LANE]
    if settings.brain_interview_lane_enabled and settings.brain_interview_enabled:
        lanes.append(INTERVIEW_LANE)
    if settings.brain_intake_collect_enabled:
        lanes.append(INTAKE_LANE)
        lanes += [INTAKE_BACKFILL_LANE] * settings.brain_intake_backfill_workers
    workers = [
        threading.Thread(
            target=run_worker,
            args=(stop, lane, None, booted_at),
            name=f"brain-worker-{lane}-{n}",
            daemon=True,
        )
        for n, lane in enumerate(lanes)
    ]
    # Extra readers so per-source reading never waits behind one long
    # whole-map job on the main lane (#768).
    workers += [
        threading.Thread(
            target=run_worker,
            # Reader 0 only reads new sources, so slow classify_extract
            # backlogs never stop fresh mail from being read (#768). Even
            # readers drain classify_extract first so it never starves.
            args=(stop, MAIN_LANE, _reader_kinds(n)),
            name=f"brain-reader-{n}",
            daemon=True,
        )
        for n in range(settings.brain_main_readers)
    ]
    # Relations workers: each may wait hours on an OpenAI batch, so several run
    # side by side and none of them blocks reading or classifying (#768).
    workers += [
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, relations_worker_kinds(n, settings.brain_decisions_helpers)),
            name=f"brain-relations-{n}",
            daemon=True,
        )
        for n in range(settings.brain_relations_workers)
    ]
    # One linker, so entity linking never waits behind a long main-lane job.
    workers.append(
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, LINKER_KINDS),
            name="brain-linker",
            daemon=True,
        )
    )
    # One scheduled-jobs worker, so syncs and housekeeping never wait behind
    # the decisions backlog on the main worker (#768, 2026-12-13).
    workers.append(
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, scheduled_worker_kinds(settings.brain_main_readers)),
            name="brain-scheduled",
            daemon=True,
        )
    )
    # One rebuild worker for the whole-map jobs, so the main worker
    # drains decisions (#768, 2026-12-13).
    workers.append(
        threading.Thread(
            target=run_worker,
            args=(stop, MAIN_LANE, WHOLE_MAP_KINDS),
            name="brain-rebuild",
            daemon=True,
        )
    )
    # The one-time fill of the passage search tables (#1920).
    workers.append(
        threading.Thread(
            target=run_backfill,
            args=(stop, is_draining),
            name="brain-passage-index",
            daemon=True,
        )
    )
    return workers


def main() -> None:
    settings = get_settings()
    mode = settings.brain_run_mode
    logging.basicConfig(level=logging.INFO)
    kept_log.start(settings.brain_log_dir)
    stop = threading.Event()

    def stop_worker(_sig: int, _frame: FrameType | None) -> None:
        stop.set()

    if mode == "worker":
        WORKER_READY.unlink(missing_ok=True)
        signal.signal(signal.SIGTERM, stop_worker)
        signal.signal(signal.SIGINT, stop_worker)

    workers: list[threading.Thread] = []
    drain_started: float | None = None
    try:
        if mode != "api":
            migrate()
            logging.getLogger(__name__).info("cmap schema applied")
            if stop.is_set():
                return
            after_start = threading.Thread(
                target=after_start_up, name="after-start-up", daemon=True
            )
            after_start.start()
            workers = _worker_threads(settings, stop)
            instance = uuid4()
            workers.extend(_start_ops(settings, stop, instance))
            for worker in workers:
                worker.start()
        if mode == "worker":
            if not stop.is_set():
                WORKER_READY.touch()
                WORKER_READY.write_text(str(instance), encoding="ascii")
                stop.wait()
        else:
            threading.Thread(target=_warm_searches, name="start-warm-up", daemon=True).start()
            drain_started = _serve(stop)
    finally:
        stop.set()
        started = drain_started if isinstance(drain_started, float) else time.monotonic()
        deadline = started + _drain_seconds()
        if mode == "worker":
            WORKER_READY.unlink(missing_ok=True)
            end_job_reads()
        for worker in workers:
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
        if mode == "worker":
            from brain.main import flush_runtime_observations

            flush_runtime_observations()


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker-ready"]:
        sys.exit(0 if _worker_probe() else 1)
    main()
