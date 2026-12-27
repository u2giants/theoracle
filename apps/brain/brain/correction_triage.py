"""AI triage for employee-submitted Company Map correction notes."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from brain.config import Settings, get_settings
from brain.db import get_pool
from brain.llm import (
    message_content,
    parse_json_reply,
    provider_name,
    resolve_provider,
    strip_provider_prefix,
)
from brain.provider_registry import ProviderRegistryUnavailable
from brain.seats import stage_fallback_model, stage_model
from brain.stage_chat import stage_chat

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "correction_triage.md"

VALID_SUGGESTED_ACTIONS = frozenset(
    {
        "apply_ideal_policy",
        "apply_observed_practice",
        "needs_clarification",
        "dismiss",
    }
)

MAX_SUMMARY_CHARS = 500
MAX_REASON_CHARS = 500
MAX_CONTEXT_CHARS = 1500
MAX_TRIAGE_ERROR_CHARS = 500
MAX_ATTEMPT_ERROR_CHARS = 160
TRIAGE_FALLBACK_STAGES = ("intake_gate", "flat", "relations")


class CorrectionTriageError(RuntimeError):
    """Raised when AI triage cannot produce a valid summary and action."""


_FALLBACK_EXCEPTIONS = (
    CorrectionTriageError,
    httpx.HTTPError,
    ProviderRegistryUnavailable,
)


def _candidate_models(cfg: Settings) -> list[tuple[str, str]]:
    """Return ordered, deduplicated (stage, model) candidates across fallback stages.

    Each stage resolves through ``stage_model`` (admin-inspectable page /
    shared / env seats). Candidates that resolve to the exact same
    ``(provider_base_url, stripped_model)`` target are skipped so stages
    pointing at the same upstream endpoint and model are only attempted once.
    """
    models: list[tuple[str, str]] = []
    seen_targets: set[tuple[str, str]] = set()
    for stage in TRIAGE_FALLBACK_STAGES:
        raw = stage_model(cfg, stage)
        model = raw.strip() if isinstance(raw, str) else ""
        if not model:
            continue
        base_url, _api_key = resolve_provider(model, cfg)
        target = (base_url, strip_provider_prefix(model, base_url))
        if target not in seen_targets:
            seen_targets.add(target)
            models.append((stage, model))
    if not models:
        raise CorrectionTriageError("no model configured for correction triage")
    return models


def _format_failure(model: str, exc: BaseException) -> str:
    detail = str(exc).strip()
    if isinstance(exc, _FALLBACK_EXCEPTIONS):
        summary = detail or type(exc).__name__
    else:
        summary = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return f"{model}: {summary[:MAX_ATTEMPT_ERROR_CHARS]}"


def _record_triage_error(note_id: str, err_msg: str) -> None:
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.correction_note "
            "SET ai_triage_error = %s "
            "WHERE id = %s::uuid",
            (err_msg[:MAX_TRIAGE_ERROR_CHARS], note_id),
        )
        conn.commit()


def _parse_triage(raw: str) -> dict[str, str]:
    try:
        parsed = parse_json_reply(raw)
    except ValueError as exc:
        raise CorrectionTriageError(f"correction triage reply is not JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CorrectionTriageError("correction triage reply must be a JSON object")
    summary = str(parsed.get("summary") or "").strip()[:MAX_SUMMARY_CHARS]
    action = str(parsed.get("suggested_action") or "").strip()
    reason = str(parsed.get("reason") or "").strip()[:MAX_REASON_CHARS]
    if not summary:
        raise CorrectionTriageError("correction triage reply missing summary")
    if action not in VALID_SUGGESTED_ACTIONS:
        raise CorrectionTriageError(
            f"correction triage invalid suggested_action {action!r}"
        )
    if not reason:
        raise CorrectionTriageError("correction triage reply missing reason")
    return {
        "summary": summary,
        "suggested_action": action,
        "reason": reason,
    }


def _load_function_context(conn: Any, function_id: str | None) -> str:
    if not function_id:
        return "(none)"
    row = conn.execute(
        "SELECT title, report_md, findings "
        "FROM cmap.community "
        "WHERE level = 1 AND function_id = %s::uuid "
        "ORDER BY graph_version DESC, created_at DESC LIMIT 1",
        (function_id,),
    ).fetchone()
    if row is None:
        return "(none)"
    title, report_md, findings = row
    parts: list[str] = []
    if title:
        parts.append(str(title).strip())
    if report_md:
        parts.append(str(report_md).strip())
    if isinstance(findings, list):
        for item in findings[:5]:
            if isinstance(item, dict) and item.get("text"):
                parts.append(f"- {str(item['text']).strip()}")
    joined = "\n".join(part for part in parts if part)
    return joined[:MAX_CONTEXT_CHARS] or "(none)"


def triage_correction_note(
    note_id: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Generate and persist an AI summary + suggested action for one correction note."""
    cfg = settings if settings is not None else get_settings()
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT cn.id::text, cn.function_id::text, COALESCE(f.name, 'Company-wide'), "
            "COALESCE(cn.page_ref, '(none)'), cn.what_is_wrong, cn.correction_text "
            "FROM cmap.correction_note cn "
            "LEFT JOIN cmap.function f ON f.id = cn.function_id "
            "WHERE cn.id = %s::uuid",
            (note_id,),
        ).fetchone()
        if row is None:
            return {"skipped": True}
        _cid, function_id, function_name, page_ref, what_is_wrong, correction_text = row
        existing_context = _load_function_context(conn, function_id)

    try:
        template = PROMPT_PATH.read_text(encoding="utf-8")
        prompt = (
            template.replace("{{department}}", str(function_name or "Company-wide"))
            .replace("{{page_ref}}", str(page_ref or "(none)"))
            .replace("{{what_is_wrong}}", str(what_is_wrong or ""))
            .replace("{{correction_text}}", str(correction_text or ""))
            .replace("{{existing_context}}", existing_context)
        )
        models = _candidate_models(cfg)
    except CorrectionTriageError as exc:
        err_msg = (str(exc).strip() or type(exc).__name__)[:MAX_TRIAGE_ERROR_CHARS]
        logger.warning("correction triage failed for %s: %s", note_id, err_msg)
        _record_triage_error(note_id, err_msg)
        raise
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {str(exc).strip()}"[:MAX_TRIAGE_ERROR_CHARS]
        logger.exception("unexpected correction triage setup failure for %s", note_id)
        _record_triage_error(note_id, err_msg)
        raise

    triage: dict[str, str] | None = None
    last_exc: Exception | None = None
    failures: list[str] = []
    refused: set[tuple[str, str]] = set()
    sent_model = ""

    def was_refused(candidate: str) -> bool:
        base_url, _ = resolve_provider(candidate, cfg)
        return (provider_name(base_url), strip_provider_prefix(candidate, base_url)) in refused

    def remember_request(payload: dict[str, Any]) -> None:
        nonlocal sent_model
        # A JSON repair sends a different conversation.
        sent_model = payload["model"] if len(payload["messages"]) == 1 else ""

    for stage, model in models:
        sent_model = ""
        try:
            # A refused backup can be the next stage's primary (#2233).
            # Keep that stage's own backup, with the usual one-backup limit.
            use_backup = bool(refused) and was_refused(model)
            if use_backup:
                backup = stage_fallback_model(cfg, stage, primary_model=model)
                if not backup or was_refused(backup):
                    continue
                model = backup
            body = stage_chat(
                stage,
                [{"role": "user", "content": prompt}],
                cfg,
                model=model,
                temperature=0.1,
                max_tokens=800,
                timeout=45.0,
                error_cls=CorrectionTriageError,
                label="correction_triage",
                parse=_parse_triage,
                before_send=remember_request,
                _allow_model_fallback=not use_backup,
            )
            triage = _parse_triage(message_content(body))
            break
        except _FALLBACK_EXCEPTIONS as exc:
            if sent_model and getattr(exc, "non_retryable", False):
                refused.add((getattr(exc, "provider", ""), sent_model))
            last_exc = exc
            failures.append(_format_failure(model, exc))
            logger.warning(
                "correction triage candidate model %r failed for %s: %s",
                model,
                note_id,
                str(exc)[:300],
            )
        except Exception as exc:
            failures.append(_format_failure(model, exc))
            err_msg = "; ".join(failures)[:MAX_TRIAGE_ERROR_CHARS]
            logger.exception(
                "unexpected correction triage failure for %s on model %r",
                note_id,
                model,
            )
            _record_triage_error(note_id, err_msg)
            raise
    if triage is None:
        err_msg = ("; ".join(failures) or "triage failed")[:MAX_TRIAGE_ERROR_CHARS]
        logger.warning("correction triage failed for %s: %s", note_id, err_msg)
        _record_triage_error(note_id, err_msg)
        raise CorrectionTriageError(err_msg) from last_exc

    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.correction_note "
            "SET ai_summary = %s, ai_suggested_action = %s, ai_reason = %s, "
            "ai_triaged_at = now(), ai_triage_error = NULL "
            "WHERE id = %s::uuid",
            (
                triage["summary"],
                triage["suggested_action"],
                triage["reason"],
                note_id,
            ),
        )
        conn.commit()
    return {"note_id": note_id, **triage}


def handle_triage_correction_note(job: dict[str, Any]) -> None:
    """Worker handler for queued ``triage_correction_note`` jobs."""
    payload = job.get("payload") or {}
    note_id = str(payload.get("note_id") or "").strip()
    if not note_id:
        return
    triage_correction_note(note_id)
