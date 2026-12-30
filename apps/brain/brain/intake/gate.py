"""Thread relevance gate: deterministic metadata, OpenRouter Decisions / LLM gate,
and verdict rules (#607).

Maintains all pure Step 1.5 helpers (`slices`, `thread_verdict`, `sample`,
`predicted_drop_share`, `run_probe`) while running the Phase 1 4-way pre-ingest
thread classifier (`knowledge`, `transactional_routine`,
`drop_marketing_auto`, `drop_irrelevant_internal`) with the resolved
``intake_gate`` model. The seat selects Decisions or chat/batch. An empty seat
falls back to ``BRAIN_DECISION_MODEL`` when OpenRouter credentials are set.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Json

from brain.config import Settings, get_settings, intake_spend_cap
from brain.db import NETWORK_LIMITS
from brain.decisions import (
    decision_model,
    decisions_available,
    is_decision_model,
    post_decision,
)
from brain.intake import work_look
from brain.intake.clean import (
    _is_internal_human,
    portal_template_domain,
    sender_domain,
    thread_evidence,
)
from brain.intake.screen import REMOVED_MARKER, contains_secret, safe_title
from brain.intake.spend import RunBudget, usd_per_token
from brain.llm import (
    has_credit_fallback,
    is_credit_exhausted,
    message_content,
)
from brain.llm_batch import (
    FLEX_UNSUPPORTED_ERROR,
    BatchError,
    BatchItem,
    build_responses_batch_jsonl,
    is_openai_batch_model,
    openai_batch_key,
    run_flex,
    submit_and_wait_batch,
)
from brain.read.chunk import count_tokens
from brain.seats import stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

SLICE_TOKENS = 1500
MAX_GATE_SLICES = 3
MIN_DROP_THRESHOLD = 0.9
BATCH_MIN_THREADS = 20
# Threads judged per gate run when the caller sets no limit. A bounded run
# finishes and saves its verdicts within one batch window; an unbounded one
# (13k threads after the roster widened, #768) never finished between releases.
GATE_MAX_THREADS_PER_RUN = 2000
SYNC_GATE_WORKERS = 8
GATE_MAX_OUTPUT_TOKENS = 1200
MIN_IRRELEVANT_INTERNAL_CONFIDENCE = 0.70
MIN_EMPLOYEE_REPLY_MARKETING_CONFIDENCE = 0.90

GATE_PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "intake_gate.md"

VALID_CATEGORIES = frozenset(
    {
        "knowledge",
        "transactional_routine",
        "drop_marketing_auto",
        "drop_irrelevant_internal",
    }
)
_AUTOMATED_HEADER_NAMES = frozenset(
    {
        "auto-submitted",
        "list-id",
        "list-unsubscribe",
        "list-unsubscribe-post",
        "precedence",
        "x-autoreply",
        "x-campaign-id",
        "x-hubspot-email-id",
        "x-mailgun-variables",
        "x-mc-user",
    }
)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")
_PLACEHOLDER_RE = re.compile(r"\{\{(metadata_json|thread_text)\}\}")


class IntakeGateError(RuntimeError):
    """Raised when the pre-ingest gate response is missing or malformed."""


def load_gate_prompt() -> str:
    """Return the intake gate prompt template from disk."""
    return GATE_PROMPT_PATH.read_text(encoding="utf-8")


def gate_prompt_hash() -> str:
    """Stable SHA-256 hash of ``prompts/intake_gate.md`` for re-gating audits."""
    return hashlib.sha256(load_gate_prompt().encode("utf-8")).hexdigest()


def slices(messages: list[str], limit: int = SLICE_TOKENS) -> list[str]:
    """Join messages into slices of at most ``limit`` tokens, never splitting one.

    A single message over the limit becomes its own slice (cut at the limit
    by words, for classification only; stored text is never changed).
    """
    out: list[str] = []
    cur: list[str] = []
    n = 0
    for m in messages:
        t = count_tokens(m)
        if t > limit:
            if cur:
                out.append("\n".join(cur))
                cur, n = [], 0
            words = m.split()
            out.append(" ".join(words[: max(1, len(words) * limit // t)]))
            continue
        if cur and n + t > limit:
            out.append("\n".join(cur))
            cur, n = [], 0
        cur.append(m)
        n += t
    if cur:
        out.append("\n".join(cur))
    return out


def gate_slices(messages: list[str], limit: int = SLICE_TOKENS) -> list[str]:
    """First and trailing slices capped at ``MAX_GATE_SLICES`` for gate judgment."""
    all_slices = slices(messages, limit=limit)
    if len(all_slices) <= MAX_GATE_SLICES:
        return all_slices
    return [all_slices[0], *all_slices[-(MAX_GATE_SLICES - 1) :]]


def thread_metadata_header(
    origin: str,
    title: str | None,
    items: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Build deterministic thread-level metadata passed alongside text to the gate."""
    external_domains: list[str] = []
    seen_ext: set[str] = set()
    internal_msgs = 0
    external_msgs = 0
    has_automated_headers = False

    for it in items:
        raw = it.get("raw") or {}
        if origin == "email":
            from_ea = (raw.get("from") or {}).get("emailAddress") or {}
            sender_ea = (raw.get("sender") or {}).get("emailAddress") or {}
            addr = str(
                from_ea.get("address")
                or sender_ea.get("address")
                or it.get("author_ref")
                or ""
            ).strip()
            if _is_internal_human(addr):
                internal_msgs += 1
            elif addr:
                external_msgs += 1
                dom = sender_domain(addr)
                if dom and dom not in seen_ext:
                    seen_ext.add(dom)
                    external_domains.append(dom)
            for hdr in raw.get("internetMessageHeaders") or ():
                if not isinstance(hdr, dict):
                    continue
                hname = str(hdr.get("name") or "").strip().lower()
                if hname in _AUTOMATED_HEADER_NAMES:
                    has_automated_headers = True
                    break
        elif origin == "teams_chat":
            internal_msgs += 1

    item_count = len(items)
    if origin == "teams_chat":
        sender_mix = "internal_teams_chat"
    elif origin == "clickup":
        sender_mix = "clickup"
    elif external_msgs == 0:
        sender_mix = "internal_only"
    elif internal_msgs == 0:
        sender_mix = "external_1msg" if item_count <= 1 else "external_multi"
    else:
        sender_mix = "mixed_internal_external"

    employee_replied = bool(
        (sender_mix == "mixed_internal_external" and internal_msgs > 0)
        or (origin == "email" and internal_msgs > 1)
    )
    has_structured_fields = origin == "clickup" and any(
        "\nField [" in (it.get("body_text") or "")
        or (it.get("body_text") or "").startswith("Field [")
        for it in items
    )
    return {
        "origin": origin,
        "title": (safe_title(title) or "")[:240],
        "item_count": item_count,
        "sender_mix": sender_mix,
        "employee_replied": employee_replied,
        "external_domains": external_domains[:10],
        "portal_template_domain": portal_template_domain(external_domains),
        "has_automated_headers": has_automated_headers,
        "has_structured_fields": has_structured_fields,
    }


def build_gate_prompt(header: dict[str, Any], sliced_texts: Sequence[str]) -> str:
    """Fill ``prompts/intake_gate.md`` with metadata JSON and thread text slices."""
    template = load_gate_prompt()
    body = "\n\n---\n\n".join(s for s in sliced_texts if s.strip())
    replacements = {
        "metadata_json": json.dumps(header, ensure_ascii=False, indent=2),
        "thread_text": body,
    }
    return _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], template)


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in {"true", "1", "yes"}
    return bool(val)


def parse_gate_response(text: str) -> dict[str, Any]:
    """Parse and validate a gate model JSON response."""
    raw = _FENCE_RE.sub("", (text or "").strip())
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise IntakeGateError(
            f"gate response is not valid JSON: {raw[:200]!r}"
        ) from exc
    if not isinstance(data, dict):
        raise IntakeGateError("gate response is not a JSON object")
    category = str(data.get("category") or "").strip()
    if category not in VALID_CATEGORIES:
        raise IntakeGateError(f"invalid gate category {category!r}")
    try:
        conf = float(data.get("confidence", 0.5))
    except (TypeError, ValueError) as exc:
        raise IntakeGateError(f"invalid confidence {data.get('confidence')!r}") from exc
    conf = max(0.0, min(1.0, conf))
    return {
        "category": category,
        "has_process_rule_or_role": _as_bool(data.get("has_process_rule_or_role")),
        "has_operational_problem_or_decision": _as_bool(
            data.get("has_operational_problem_or_decision")
        ),
        "is_automated_or_bulk_template": _as_bool(
            data.get("is_automated_or_bulk_template")
        ),
        "employee_substantively_engaged": _as_bool(
            data.get("employee_substantively_engaged")
        ),
        "confidence": conf,
        "reason": str(data.get("reason") or "").strip()[:500],
    }


def decide_thread_verdict(
    parsed: dict[str, Any], header: dict[str, Any]
) -> tuple[str, str]:
    """Map model output + metadata safety guards to ``(verdict, tier)``."""
    category = parsed["category"]
    conf = float(parsed.get("confidence") or 0.0)
    if category == "knowledge":
        return "kept", "knowledge"
    if category == "transactional_routine":
        return "kept", "transactional_routine"
    if category == "drop_marketing_auto":
        if header.get("origin") == "clickup" and header.get("has_structured_fields"):
            return "kept", "transactional_routine"
        # Protect forwarded marketing where an internal employee added guidance.
        if (
            header.get("employee_replied")
            and conf < MIN_EMPLOYEE_REPLY_MARKETING_CONFIDENCE
        ):
            return "kept", "transactional_routine"
        return "dropped", "drop_marketing_auto"
    if category == "drop_irrelevant_internal":
        if (
            (header.get("origin") == "clickup" and header.get("has_structured_fields"))
            or conf < MIN_IRRELEVANT_INTERNAL_CONFIDENCE
            or parsed.get("has_process_rule_or_role")
            or parsed.get("has_operational_problem_or_decision")
        ):
            return "kept", "transactional_routine"
        return "dropped", "drop_irrelevant_internal"
    raise IntakeGateError(f"unhandled gate category {category!r}")


GATE_DECISION_CRITERIA: dict[str, str] = {
    "knowledge": (
        "Company workflow, policy, compliance rule, licensor portal rule change, "
        "role ownership handoff, multi-step approval, or recurring operational issue."
    ),
    "transactional_routine": (
        "Normal everyday single-SKU execution, automated DesignFlow/Disney/GoFreight/OOCL "
        "status notification, routine artwork note, or informal chat with no general rule."
    ),
    "drop_marketing_auto": (
        "Mass marketing newsletter, promo, cold pitch, automated M365 Teams "
        "add-to-team alert, or automated SharePoint/Loop link notification."
    ),
    "drop_irrelevant_internal": (
        "Non-work chatter, casual greeting, social link, or empty forwarded email "
        "with no business content."
    ),
}


def _gate_decision_questions() -> dict[str, Any]:
    return {
        "category": {
            "type": "choice",
            "instructions": "Classify this workplace message thread.",
            "criteria": GATE_DECISION_CRITERIA,
        },
        "has_process_rule_or_role": {
            "type": "noul",
            "instructions": "Does it state a workflow, policy rule, or role handoff?",
        },
        "has_operational_problem_or_decision": {
            "type": "noul",
            "instructions": "Does it state an operational breakdown, blocker, exception, or decision?",
        },
        "is_automated_or_bulk_template": {
            "type": "noul",
            "instructions": "Is this an automated notification or bulk marketing template?",
        },
        "employee_substantively_engaged": {
            "type": "noul",
            "instructions": "Did an employee write a substantive business reply or instruction?",
        },
    }


class StaleVerdict(Exception):
    """The thread changed after it was judged; the verdict is discarded."""


class _GateBudgetExhausted(RuntimeError):
    """A request could not be reserved before dispatch."""


def _gate_decision_one(
    cid: str,
    header: dict[str, Any],
    sliced: Sequence[str],
    model: str,
    settings: Settings,
    *,
    before_send: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, dict[str, Any]]:
    raw = post_decision(
        work_look.thread_text(header, sliced),
        _gate_decision_questions(),
        settings=settings,
        timeout=30.0,
        error_cls=IntakeGateError,
        label="intake gate decision",
        model=model,
        before_send=before_send,
    )
    ans = raw.get("answers") or {}
    cat_ans = ans.get("category") or {}
    category = str(cat_ans.get("choice") or "").strip()
    if category not in VALID_CATEGORIES:
        raise IntakeGateError(f"invalid decision gate category {category!r}")
    try:
        conf = max(0.0, min(1.0, float(cat_ans.get("confidence", 0.5))))
    except (TypeError, ValueError):
        conf = 0.5

    def _flag(key: str) -> bool:
        try:
            return float((ans.get(key) or {}).get("noul") or 0.0) >= 0.5
        except (TypeError, ValueError):
            return False

    return cid, {
        "category": category,
        "has_process_rule_or_role": _flag("has_process_rule_or_role"),
        "has_operational_problem_or_decision": _flag(
            "has_operational_problem_or_decision"
        ),
        "is_automated_or_bulk_template": _flag("is_automated_or_bulk_template"),
        "employee_substantively_engaged": _flag("employee_substantively_engaged"),
        "confidence": conf,
        "reason": "decision-model",
    }


def _gate_sync_one(
    cid: str,
    prompt: str,
    model: str,
    settings: Settings,
    *,
    before_send: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, dict[str, Any]]:
    body = stage_chat(
        "intake_gate",
        [{"role": "user", "content": prompt}],
        settings,
        model=model,
        temperature=0,
        max_tokens=GATE_MAX_OUTPUT_TOKENS,
        response_format={"type": "json_object"},
        reasoning={"effort": "low", "exclude": True},
        timeout=90.0,
        error_cls=IntakeGateError,
        label="intake gate",
        parse=parse_gate_response,
        before_send=before_send,
    )
    return cid, parse_gate_response(message_content(body))


# Names of the files captured on one message (alias ``i``). Pictures pasted in a
# body carry no useful name.
_FILE_NAMES_SQL = (
    "SELECT f.name_key FROM cmap.message_file f WHERE f.origin = i.origin "
    "AND f.message_ref = i.external_id AND f.status = 'ready' "
    "AND f.surface IN ('attachment', 'reference', 'link') AND f.name_key IS NOT NULL"
)


def without_erased_quotes(
    conn: Any, origin: str, key: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A quote may repeat an erased email (#2408): keep only each reply's own text.

    Returns copies. The stored messages keep their history.
    """
    erased = origin == "email" and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM cmap.intake_item WHERE origin = 'email' "
        "AND thread_key = %s AND withdrawal_reason = 'mandatory_erasure')",
        (key,),
    ).fetchone()[0]
    if not erased:
        return rows
    return [
        {**r, "raw": {k: v for k, v in (r["raw"] or {}).items() if k != "body"}} for r in rows
    ]


def _load_gate_candidates(
    conn: Any,
    *,
    origin: str | None = None,
    limit: int | None = None,
    thread_prefix: str | None = None,
    since: datetime | None = None,
    recheck_prompt: bool = False,
    prompt_hash: str = "",
) -> list[dict[str, Any]]:
    where = (
        [
            "(verdict = 'pending' OR gate_prompt_hash IS DISTINCT FROM %(prompt_hash)s)",
            "(gate_scores->>'rule') IS DISTINCT FROM 'too_short'",
        ]
        if recheck_prompt
        else ["verdict = 'pending'"]
    )
    # Only threads with gateable text: an empty thread is skipped below, and
    # left in the LIMIT it starves the run (9,349 of 18,879 pending, #768).
    where.append(
        "EXISTS (SELECT 1 FROM cmap.intake_item i WHERE i.origin = "
        "intake_thread.origin AND i.thread_key = intake_thread.thread_key "
        "AND i.drop_reason IS NULL AND (i.body_text <> '' OR (i.origin = 'email' AND i.raw ? 'body') "
        f"OR EXISTS ({_FILE_NAMES_SQL})) "
        "AND i.retracted_at IS NULL AND NOT i.restricted_review)"
    )
    if origin:
        where.append("origin = %(origin)s")
    if thread_prefix is not None:
        where.append("starts_with(thread_key, %(thread_prefix)s)")
    if since is not None:
        where.append("COALESCE(ended_at, started_at, updated_at) >= %(since)s")
    sql = (
        "SELECT origin, thread_key, title, input_digest FROM cmap.intake_thread WHERE "
        + " AND ".join(where)
        + " ORDER BY started_at NULLS LAST, thread_key"
        + (" LIMIT %(limit)s" if limit else "")
    )
    # The text filter scans past thousands of empty pending threads; on the
    # disk-bound database it can pass the 2-minute default (#768, 2026-12-08).
    conn.execute("SET LOCAL statement_timeout = '10min'")
    rows = conn.execute(
        sql,
        {
            "origin": origin,
            "limit": limit,
            "thread_prefix": thread_prefix,
            "since": since,
            "prompt_hash": prompt_hash,
        },
    ).fetchall()
    out: list[dict[str, Any]] = []
    for th_origin, th_key, th_title, th_digest in rows:
        item_rows = conn.execute(
            f"SELECT i.author_ref, i.body_text, i.raw, ARRAY({_FILE_NAMES_SQL} "
            "ORDER BY f.name_key) FROM cmap.intake_item i "
            "WHERE i.origin = %s AND i.thread_key = %s "
            "AND i.drop_reason IS NULL AND (i.body_text <> '' "
            "OR (i.origin = 'email' AND i.raw ? 'body') "
            f"OR EXISTS ({_FILE_NAMES_SQL})) "
            "AND i.retracted_at IS NULL AND NOT i.restricted_review "
            "ORDER BY i.sent_at NULLS LAST, i.id",
            (th_origin, th_key),
        ).fetchall()
        items = []
        file_names = [names for *_, names in item_rows]
        for author, body, raw, _names in item_rows:
            if contains_secret(body, raw) or contains_secret(author, None):
                items.append(
                    {"author_ref": None, "body_text": REMOVED_MARKER, "raw": {}}
                )
            else:
                items.append(
                    {"author_ref": author, "body_text": body, "raw": raw or {}}
                )
        if th_origin == "email":
            items = without_erased_quotes(conn, "email", th_key, items)
            for item, (text, _) in zip(items, thread_evidence(items), strict=True):
                item["body_text"] = text
        for item, names in zip(items, file_names, strict=True):
            if names and item["body_text"] != REMOVED_MARKER:
                # #1545: "see attached" alone says nothing about the business.
                item["body_text"] = (
                    f"{item['body_text'] or ''}\n[Attached files: {', '.join(names)}]"
                ).strip()
        if not items:
            continue
        out.append(
            {
                "origin": str(th_origin),
                "thread_key": str(th_key),
                "title": th_title,
                "input_digest": th_digest,
                "items": items,
            }
        )
    return out


_Prepared = tuple[str, dict[str, Any], dict[str, Any], list[str], str]


def _look_at_work(
    prepared: list[_Prepared],
    model: str,
    settings: Settings,
    work: dict[str, float],
    parsed_by_cid: dict[str, dict[str, Any]],
    options: dict[str, Any],
) -> tuple[list[_Prepared], int, int]:
    """Ask of each thread whether it is about the work; a clear no gets its verdict.

    Returns the threads left for the seat, and how many failed or met the cap.
    Those two stay ``pending``.
    """
    failed = capped = 0
    with ThreadPoolExecutor(
        thread_name_prefix="brain-job", max_workers=min(SYNC_GATE_WORKERS, len(prepared))
    ) as pool:
        futs = {
            pool.submit(
                copy_context().run,
                partial(work_look.about_work, header, sliced, model, settings, **options),
            ): (cid, header)
            for cid, _cand, header, sliced, _prompt in prepared
        }
        for fut in as_completed(futs):
            cid, header = futs[fut]
            try:
                work[cid] = said = fut.result()
            except _GateBudgetExhausted:
                capped += 1
            except Exception as exc:  # noqa: BLE001 - leave pending on failure
                failed += 1
                logger.warning("intake_gate work question %s failed: %s", cid, exc)
            else:
                if work_look.dropped(said, header):
                    parsed_by_cid[cid] = work_look.no_answer(said)
    left = [item for item in prepared if item[0] in work and item[0] not in parsed_by_cid]
    return left, failed, capped


def gate_pending_threads(  # noqa: C901 - over the limit before the check existed
    conn: Any,
    settings: Settings,
    *,
    origin: str | None = None,
    limit: int | None = None,
    thread_prefix: str | None = None,
    since: datetime | None = None,
    recheck_prompt: bool = False,
    budget: RunBudget | None = None,
) -> dict[str, Any]:
    """Classify pending threads via Decisions or chat, with batch when eligible.

    Batch failures get a synchronous chat retry. A failed Decisions request
    or synchronous chat call leaves the thread ``pending`` for a later run.
    Before a chat seat, a decision model asks whether a thread is about the work
    (``work_look``): a clear no is dropped, the seat only sorts the rest.
    With ``budget``, each attempt reserves its cost before dispatch. Threads
    that cannot be judged within the cap stay ``pending`` (#768).
    """
    # See PR #897 for the #768 bake-off behind intake_gate seat precedence.
    seat_model = stage_model(settings, "intake_gate")
    dec_model = (
        decision_model(settings)
        if not seat_model and decisions_available(settings)
        else None
    )
    use_decisions = dec_model is not None or is_decision_model(seat_model, settings)
    if use_decisions:
        questions_json = json.dumps(_gate_decision_questions(), sort_keys=True)
        prompt_hash = hashlib.sha256(questions_json.encode("utf-8")).hexdigest()
    else:
        prompt_hash = gate_prompt_hash()
    look_model = None if use_decisions else work_look.looker(settings)
    if look_model:
        prompt_hash = work_look.question_hash(prompt_hash)
    candidates = _load_gate_candidates(
        conn,
        origin=origin,
        limit=limit or GATE_MAX_THREADS_PER_RUN,
        thread_prefix=thread_prefix,
        since=since,
        recheck_prompt=recheck_prompt,
        prompt_hash=prompt_hash,
    )
    # End the read transaction before the model calls: a batch can wait a long
    # time, and an open transaction must not sit idle across it (#768).
    conn.commit()
    stats: dict[str, Any] = {
        "judged": 0,
        "kept": 0,
        "dropped": 0,
        "errors": 0,
        "knowledge": 0,
        "transactional_routine": 0,
        "drop_marketing_auto": 0,
        "drop_irrelevant_internal": 0,
    }
    if not candidates:
        return stats

    effective_model = seat_model or dec_model
    if not effective_model:
        raise RuntimeError(
            "intake_gate stage has no model configured "
            "(set BRAIN_DECISION_MODEL, BRAIN_INTAKE_GATE_MODEL, BRAIN_FRONTIER_MODEL, or seat in /models)"
        )

    prepared: list[tuple[str, dict[str, Any], dict[str, Any], list[str], str]] = []
    for idx, cand in enumerate(candidates):
        cid = f"t{idx}"
        header = thread_metadata_header(cand["origin"], cand["title"], cand["items"])
        sliced = gate_slices([str(it["body_text"]) for it in cand["items"]])
        prompt = "" if use_decisions else build_gate_prompt(header, sliced)
        prepared.append((cid, cand, header, sliced, prompt))

    prices = usd_per_token(effective_model) if budget is not None else None
    if budget is not None and prices is None:
        logger.warning(
            "intake_gate: no verified price for %s; left pending", effective_model
        )
        stats.update(usd=0.0, left_unpriced=len(prepared), left_at_cap=0)
        return stats

    initial_spend = budget.spent if budget is not None else 0.0
    left_at_cap = 0

    def reserve(body: dict[str, Any]) -> bool:
        if budget is None or prices is None:
            return True
        return budget.try_charge(_request_cost(body, prices))

    def before_send(body: dict[str, Any]) -> None:
        if not reserve(body):
            raise _GateBudgetExhausted

    sync_options = {"before_send": before_send} if budget is not None else {}
    flex_options = {"reserve_flex": reserve} if budget is not None else {}

    parsed_by_cid: dict[str, dict[str, Any]] = {}
    work: dict[str, float] = {}  # how likely each thread is about the work
    saved: set[str] = set()
    by_cid = {cid: (cand, header) for cid, cand, header, _s, _p in prepared}

    def save_parsed() -> None:
        """Save every parsed verdict not yet saved, each on its own commit."""
        for cid, parsed in list(parsed_by_cid.items()):
            if cid in saved:
                continue
            saved.add(cid)
            cand, header = by_cid[cid]
            model = effective_model
            if cid in work:
                parsed = {**parsed, "about_work": round(work[cid], 5)}
                if work_look.dropped(work[cid], header):
                    model = look_model or model
                elif parsed["category"].startswith("drop_"):
                    parsed["category"] = "transactional_routine"
            _save_one(conn, cand, header, parsed, prompt_hash, model, stats)

    if look_model:
        prepared, failed, capped = _look_at_work(
            prepared, look_model, settings, work, parsed_by_cid, sync_options
        )
        stats["errors"] += failed
        left_at_cap += capped
        save_parsed()

    if use_decisions:
        with ThreadPoolExecutor(
            thread_name_prefix="brain-job", max_workers=min(SYNC_GATE_WORKERS, len(prepared))
        ) as pool:
            futs = {
                pool.submit(
                    copy_context().run,
                    _gate_decision_one,
                    cid,
                    header,
                    sliced,
                    effective_model,
                    settings,
                    **sync_options,
                ): cid
                for cid, _cand, header, sliced, _prompt in prepared
            }
            for fut in as_completed(futs):
                cid = futs[fut]
                try:
                    _cid, parsed = fut.result()
                    parsed_by_cid[cid] = parsed
                except _GateBudgetExhausted:
                    left_at_cap += 1
                except Exception as exc:  # noqa: BLE001 - leave pending on failure
                    stats["errors"] += 1
                    logger.warning("intake_gate thread %s failed: %s", cid, exc)
    else:
        use_openai = (
            is_openai_batch_model(effective_model)
            and openai_batch_key(settings) is not None
        )
        use_flex = settings.brain_intake_gate_flex and use_openai
        use_batch = (
            not use_flex
            and settings.brain_intake_gate_batch_enabled
            and use_openai
            and len(prepared) >= BATCH_MIN_THREADS
        )
        batch_items = [
            BatchItem(
                custom_id=cid,
                prompt=prompt,
                max_output_tokens=GATE_MAX_OUTPUT_TOKENS,
                reasoning_effort="low",
                stage="intake_gate",
            )
            for cid, _cand, _hdr, _sliced, prompt in prepared
        ]
        credit_failed_cids: set[str] = set()
        no_flex_cids: set[str] = set()
        if use_flex:

            def keep_and_save(res: Any) -> None:
                nonlocal left_at_cap
                if res.status == "ok" and res.payload is not None:
                    parsed_by_cid[res.custom_id] = res.payload
                    save_parsed()
                elif res.status == "capped":
                    left_at_cap += 1
                elif (
                    res.error
                    and is_credit_exhausted(res.error)
                    and has_credit_fallback(effective_model, settings)
                ):
                    credit_failed_cids.add(res.custom_id)
                    logger.warning(
                        "intake_gate flex item %s hit direct credit limit; falling back via sync provider chain: %s",
                        res.custom_id,
                        res.error,
                    )
                elif res.error == FLEX_UNSUPPORTED_ERROR:
                    no_flex_cids.add(res.custom_id)
                else:
                    # Left pending: the next hourly run retries it on flex,
                    # never at full price.
                    stats["errors"] += 1
                    logger.warning(
                        "intake_gate flex item %s %s: %s",
                        res.custom_id,
                        res.status,
                        res.error,
                    )

            try:
                run_flex(
                    effective_model,
                    batch_items,
                    settings=settings,
                    parse=parse_gate_response,
                    on_result=keep_and_save,
                    **flex_options,
                )
            except BatchError as exc:
                if is_credit_exhausted(str(exc)) and has_credit_fallback(
                    effective_model, settings
                ):
                    for cid, _cand, _hdr, _sliced, _prompt in prepared:
                        if cid not in parsed_by_cid:
                            credit_failed_cids.add(cid)
                    logger.warning(
                        "intake_gate flex hit direct credit limit (%s); falling back via sync provider chain",
                        exc,
                    )
                else:
                    logger.warning("intake_gate flex failed (%s); left pending", exc)
        if no_flex_cids and settings.brain_intake_gate_batch_enabled:
            # Same price by batch, for a seat OpenAI does not serve on flex (#1081).
            logger.warning("intake_gate %s has no flex tier; using batch", effective_model)
            # The refused flex calls already reserved this budget, and with
            # use_flex kept on, a failed batch stays pending, never full price.
            use_batch = True
            batch_items = [item for item in batch_items if item.custom_id in no_flex_cids]
        elif use_batch and budget is not None:
            batch_items, left_at_cap = _fit_batch_budget(
                effective_model, batch_items, reserve
            )
            admitted = {item.custom_id for item in batch_items}
            prepared = [item for item in prepared if item[0] in admitted]
        if use_batch and batch_items:
            try:
                batch_results = submit_and_wait_batch(
                    effective_model,
                    batch_items,
                    settings=settings,
                    parse=parse_gate_response,
                    salvage_with_flex=True,
                    on_partial=_keep_ok_then(parsed_by_cid, save_parsed),
                    **flex_options,
                )
                for cid, res in batch_results.items():
                    if res.status == "ok" and res.payload is not None:
                        parsed_by_cid[cid] = res.payload
                    else:
                        logger.warning(
                            "intake_gate batch item %s %s: %s",
                            cid,
                            res.status,
                            res.error,
                        )
            except BatchError as exc:
                logger.warning(
                    "intake_gate batch failed (%s); falling back to sync calls", exc
                )

        missing = (
            [
                item
                for item in prepared
                if item[0] in credit_failed_cids and item[0] not in parsed_by_cid
            ]
            if use_flex
            else [item for item in prepared if item[0] not in parsed_by_cid]
        )
        if missing:
            with ThreadPoolExecutor(
                thread_name_prefix="brain-job", max_workers=min(SYNC_GATE_WORKERS, len(missing))
            ) as pool:
                futs = {
                    pool.submit(
                        copy_context().run,
                        _gate_sync_one,
                        cid,
                        prompt,
                        effective_model,
                        settings,
                        **sync_options,
                    ): cid
                    for cid, _cand, _hdr, _sliced, prompt in missing
                }
                for fut in as_completed(futs):
                    cid = futs[fut]
                    try:
                        _cid, parsed = fut.result()
                        parsed_by_cid[cid] = parsed
                    except _GateBudgetExhausted:
                        left_at_cap += 1
                    except Exception as exc:  # noqa: BLE001 - leave pending on failure
                        stats["errors"] += 1
                        logger.warning("intake_gate thread %s failed: %s", cid, exc)

    save_parsed()
    if budget is not None:
        stats.update(
            usd=round(budget.spent - initial_spend, 4), left_at_cap=left_at_cap
        )
    return stats


def _request_cost(body: dict[str, Any], prices: tuple[float, float]) -> float:
    """Bound text tokens by request bytes, with room for provider framing."""
    messages = body.get("messages") or body.get("input") or []
    input_bound = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    input_bound += 256 + 64 * len(messages)
    # Decisions uses a single forward pass and generates no completion tokens.
    output_limit = (
        body.get("max_completion_tokens")
        or body.get("max_output_tokens")
        or body.get("max_tokens")
        or 0
    )
    return input_bound * prices[0] + output_limit * prices[1]


def _fit_batch_budget(
    model: str,
    items: list[BatchItem],
    reserve: Callable[[dict[str, Any]], bool],
) -> tuple[list[BatchItem], int]:
    """Reserve each item submitted in the initial batch, in candidate order."""
    requests = build_responses_batch_jsonl(model, items).splitlines()
    kept = []
    for item, request in zip(items, requests, strict=True):
        if not reserve(json.loads(request)["body"]):
            break
        kept.append(item)
    return kept, len(items) - len(kept)


def _keep_ok_then(
    parsed_by_cid: dict[str, dict[str, Any]], then: Callable[[], None]
) -> Callable[[dict[str, Any]], None]:
    """Batch ``on_partial`` hook: keep the ok results, then save them (#768)."""

    def hook(results: dict[str, Any]) -> None:
        for cid, res in results.items():
            if res.status == "ok" and res.payload is not None:
                parsed_by_cid[cid] = res.payload
        then()

    return hook


def _save_one(
    conn: Any,
    cand: dict[str, Any],
    header: dict[str, Any],
    parsed: dict[str, Any],
    prompt_hash: str,
    effective_model: str,
    stats: dict[str, int],
) -> None:
    verdict, tier = decide_thread_verdict(parsed, header)
    scores_payload = {
        "category": parsed["category"],
        "confidence": parsed["confidence"],
        "has_process_rule_or_role": parsed["has_process_rule_or_role"],
        "has_operational_problem_or_decision": parsed[
            "has_operational_problem_or_decision"
        ],
        "is_automated_or_bulk_template": parsed["is_automated_or_bulk_template"],
        "employee_substantively_engaged": parsed["employee_substantively_engaged"],
        "sender_mix": header["sender_mix"],
        "portal_template_domain": header["portal_template_domain"],
    }
    if "about_work" in parsed:
        scores_payload["about_work"] = parsed["about_work"]
    try:
        _save_verdict(
            conn,
            cand,
            verdict,
            tier,
            scores_payload,
            prompt_hash,
            parsed,
            effective_model,
        )
    except StaleVerdict:
        stats["stale"] = stats.get("stale", 0) + 1
        return
    except psycopg.Error as exc:
        # One row stuck behind a collector's lock must not throw away every
        # other paid verdict (#768: 4 runs lost ~9k verdicts this way).
        conn.rollback()
        stats["errors"] += 1
        logger.warning("intake_gate verdict save failed: %s", type(exc).__name__)
        return
    stats["judged"] += 1
    stats[verdict] += 1
    stats[tier] = stats.get(tier, 0) + 1


def _save_verdict(
    conn: Any,
    cand: dict[str, Any],
    verdict: str,
    tier: str,
    scores_payload: dict[str, Any],
    prompt_hash: str,
    parsed: dict[str, Any],
    effective_model: str,
) -> None:
    """Write one thread's verdict and commit it on its own."""
    cur = conn.execute(
        "UPDATE cmap.intake_thread SET verdict = %s, tier = %s, "
        "gate_scores = %s, gate_prompt_hash = %s, gate_reason = %s, "
        "gate_model = %s, updated_at = now() "
        "WHERE origin = %s AND thread_key = %s "
        # B3 compare-and-set: only the input this verdict judged may publish.
        "AND input_digest IS NOT DISTINCT FROM %s",
        (
            verdict,
            tier,
            Json(scores_payload),
            prompt_hash,
            parsed["reason"],
            effective_model,
            cand["origin"],
            cand["thread_key"],
            cand.get("input_digest"),
        ),
    )
    stale = cur.rowcount == 0
    conn.commit()
    if stale:
        raise StaleVerdict


def thread_verdict(
    slice_scores: list[tuple[str | None, dict[str, float]]], threshold: float
) -> str:
    """'dropped' only if every slice is chatter at >= threshold; else 'kept'."""
    if threshold < MIN_DROP_THRESHOLD:
        raise ValueError("drop threshold may never be below 0.9 (plan L2)")
    if not slice_scores:
        return "kept"
    for top, scores in slice_scores:
        if top != "chatter" or scores.get("chatter", 0.0) < threshold:
            return "kept"
    return "dropped"


def sample(
    threads: list[dict[str, Any]], n: int, min_per_origin: int = 30
) -> list[dict[str, Any]]:
    """Stratified sample: per origin a share by thread count (at least
    ``min_per_origin``), spread evenly across that origin's length order."""
    by: dict[str, list[dict[str, Any]]] = {}
    for t in threads:
        by.setdefault(t["origin"], []).append(t)
    total = sum(len(v) for v in by.values()) or 1
    out: list[dict[str, Any]] = []
    for _origin, ts in sorted(by.items()):
        k = min(len(ts), max(min_per_origin, round(n * len(ts) / total)))
        ts = sorted(ts, key=lambda t: (t["tokens"], t["thread_key"]))
        step = len(ts) / k
        out.extend(ts[int(i * step)] for i in range(k))
    return out


def predicted_drop_share(
    probed: list[dict[str, Any]],
    origin_tokens: dict[str, int],
    threshold: float,
) -> tuple[float, dict[str, float]]:
    """Token share predicted dropped, each origin weighted by its full token total."""
    per: dict[str, float] = {}
    for origin in origin_tokens:
        rows = [p for p in probed if p["origin"] == origin]
        tok = sum(p["tokens"] for p in rows)
        drop = sum(
            p["tokens"]
            for p in rows
            if thread_verdict(p["scores"], threshold) == "dropped"
        )
        per[origin] = drop / tok if tok else 0.0
    grand = sum(origin_tokens.values()) or 1
    return sum(per[o] * origin_tokens[o] for o in origin_tokens) / grand, per


def run_probe(
    threads: list[dict[str, Any]],
    classify: Callable[[str], tuple[str | None, dict[str, float]]],
    max_calls: int,
) -> tuple[list[dict[str, Any]], int]:
    """Classify each slice of each sampled thread; stop at ``max_calls``."""
    calls = 0
    done: list[dict[str, Any]] = []
    for t in threads:
        sl = slices(t["messages"])
        if calls + len(sl) > max_calls:
            break
        t = dict(t, scores=[classify(s) for s in sl])
        calls += len(sl)
        done.append(t)
    return done, calls


def _load(conn: Any) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT t.origin, t.thread_key, i.body_text FROM cmap.intake_thread t "
        "JOIN cmap.intake_item i ON i.origin = t.origin AND i.thread_key = t.thread_key "
        "WHERE t.verdict = 'pending' AND i.drop_reason IS NULL AND i.body_text <> '' "
        "AND i.retracted_at IS NULL "
        "ORDER BY t.origin, t.thread_key, i.sent_at, i.id"
    ).fetchall()
    by: dict[tuple[str, str], dict[str, Any]] = {}
    for origin, key, body in rows:
        t = by.setdefault(
            (origin, key),
            {"origin": origin, "thread_key": key, "messages": [], "tokens": 0},
        )
        t["messages"].append(body)
        t["tokens"] += count_tokens(body)
    return list(by.values())


def main(argv: list[str] | None = None) -> None:
    import psycopg

    from brain.extract.flat import classify_questions

    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", type=int, default=200)
    ap.add_argument("--max-calls", type=int, default=0)
    ap.add_argument(
        "--run", action="store_true", help="run Tier 1 LLM gate on pending threads"
    )
    ap.add_argument("--origin", choices=["clickup", "teams_chat", "email"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--recheck", action="store_true")
    a = ap.parse_args(argv)
    settings = get_settings()
    if a.run:
        cap = intake_spend_cap(settings)  # refuses to run without a cap
        with psycopg.connect(settings.database_url, **NETWORK_LIMITS) as conn:
            stats = gate_pending_threads(
                conn,
                settings,
                origin=a.origin,
                limit=a.limit,
                recheck_prompt=a.recheck,
                budget=RunBudget(cap),
            )
        print("# intake_gate", stats)
        return
    if a.max_calls <= 0:
        raise SystemExit("--max-calls is required with --probe")
    if not decisions_available(settings):
        raise SystemExit("--probe requires BRAIN_DECISION_MODEL and OPENROUTER_API_KEY")
    intake_spend_cap(settings)  # refuses to run without a cap
    with psycopg.connect(settings.database_url, **NETWORK_LIMITS) as conn:
        threads = _load(conn)
    origin_tokens: dict[str, int] = {}
    for t in threads:
        origin_tokens[t["origin"]] = origin_tokens.get(t["origin"], 0) + t["tokens"]
    picked = sample(threads, a.probe)
    questions = classify_questions()

    def classify(text: str) -> tuple[str | None, dict[str, float]]:
        ans = (
            post_decision(text, questions, settings=settings).get("answers") or {}
        ).get("passage_kind") or {}
        probs = ans.get("probabilities") or {}
        return ans.get("choice"), {str(k): float(v) for k, v in probs.items()}

    probed, calls = run_probe(picked, classify, a.max_calls)
    print(f"# gate probe: {len(probed)} threads, {calls} decision calls")
    print("pending threads", len(threads), "tokens by origin", origin_tokens)
    for thr in (0.9, 0.95):
        share, per = predicted_drop_share(probed, origin_tokens, thr)
        dropped = sum(
            1 for p in probed if thread_verdict(p["scores"], thr) == "dropped"
        )
        print(
            f"threshold {thr}: threads dropped {dropped}/{len(probed)}  "
            f"predicted token share dropped {share:.3f}  by origin "
            + ", ".join(f"{o} {v:.3f}" for o, v in sorted(per.items()))
        )
    chatter_top = sum(1 for p in probed for top, _ in p["scores"] if top == "chatter")
    print("slices with chatter on top", chatter_top, "of", calls)


if __name__ == "__main__":
    main()
